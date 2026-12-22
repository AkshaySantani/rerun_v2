import json
import os
import tempfile
import time
from datetime import datetime
from types import SimpleNamespace

os.environ["PROOFDESK_WORKER"] = "0"

import httpx
import pytest
from fastapi.testclient import TestClient

import app as web
import core

POST = "Our Leeds studio opens on Saturday with free pottery classes for kids under twelve"
OTHER = "Three glazing mistakes beginners make and how to fix each before the kiln heats up"


@pytest.fixture
def cl(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        monkeypatch.setattr(core, "DB", os.path.join(d, "t.db"))
        with TestClient(web.app) as c:
            assert c.post("/api/setup", json={"name": "Asha", "email": "asha@x.test", "password": "password1"}).status_code == 200
            c.post("/api/clients", json={"name": "Clay Co", "webhook_url": "https://hook.test/a", "daily_cap": 3})
            c.post("/api/briefs", json={"title": "Launch", "client_id": 1, "assistant_id": 1})
            yield c


def says(monkeypatch, *replies):
    """Replace the claude adapter with scripted replies; exceptions are raised."""
    replies, used = list(replies), []

    def fake(m, system, prompt):
        used.append(m["name"])
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setitem(core.ADAPTERS, "claude_cli", fake)
    return used


def hook(monkeypatch, status=200, error=None):
    sent = []

    def post(url, json, **kw):
        sent.append(json["text"])
        if error:
            raise error
        return httpx.Response(status)
    monkeypatch.setattr(core.httpx, "post", post)
    return sent


def write(cl, monkeypatch, *posts):
    says(monkeypatch, "Here:" + "".join(f"<post>{p}</post>" for p in posts))
    cl.post("/api/briefs/1/messages", json={"body": "write"})
    assert core.run_next()
    return cl.get("/api/briefs/1").json()


def test_similarity():
    assert core.similarity(POST, POST.upper()) == 1
    assert core.similarity(POST, "This Saturday our Leeds studio opens with free pottery classes for kids under twelve!") >= core.SIMILAR_LIMIT
    assert core.similarity(POST, OTHER + ". " + POST + ". " + OTHER + " and more besides, every single week of the year") >= core.SIMILAR_LIMIT
    assert core.similarity(POST, OTHER) < 0.2
    assert core.similarity("\U0001f389", "\U0001f525") == 0


def test_reset_time():
    now = datetime(2026, 12, 22, 14, 0).timestamp()  # a Tuesday
    at = lambda s: datetime.fromtimestamp(core.reset_time(s, now) - 30)
    assert at("You've hit your session limit \u00b7 resets 3:45pm") == datetime(2026, 12, 22, 15, 45)
    assert at("resets 9am") == datetime(2026, 12, 23, 9)
    assert at("You've hit your weekly limit \u00b7 resets Mon 12:00am") == datetime(2026, 12, 28)
    assert at("resets Jan 3, 3pm") == datetime(2027, 1, 3, 15)
    assert core.reset_time("limit", now) == now + core.UNKNOWN_RESET_WAIT
    assert core.reset_time("resets 3pm (Nowhere/Bad)", now) == now + core.UNKNOWN_RESET_WAIT


def test_claude_limit_is_recognised(monkeypatch):
    def run(text):
        out = SimpleNamespace(stdout=json.dumps({"is_error": True, "result": text}), stderr="")
        monkeypatch.setattr(core.subprocess, "run", lambda *a, **k: out)
        with pytest.raises(core.LimitError) as e:
            core.ask_claude_cli({"model": "sonnet"}, "s", "p")
        return e.value.whole_account
    assert run("You've hit your session limit \u00b7 resets 3:45pm") is True
    assert run("You've hit your Sonnet limit \u00b7 resets 3:45pm") is False


def test_switches_model_then_waits_then_restarts(cl, monkeypatch):
    soon = time.time() + 1000
    used = says(monkeypatch, core.LimitError("out", soon), "hello")
    cl.post("/api/briefs/1/messages", json={"body": "hi"})
    core.run_next()
    assert used == ["Claude Sonnet", "Claude Haiku"]
    assert cl.get("/api/briefs/1").json()["job"]["note"] == "Claude Haiku"

    used = says(monkeypatch, core.LimitError("out", soon + 500), "back again")
    cl.post("/api/briefs/1/messages", json={"body": "more"})
    core.run_next()
    job = cl.get("/api/briefs/1").json()["job"]
    assert used == ["Claude Haiku"] and job["state"] == "waiting" and job["run_after"] == soon
    core.init()  # the wait survives a restart
    assert core.run_next() is False
    monkeypatch.setattr(core.time, "time", lambda: soon + 1)
    assert core.run_next() and used == ["Claude Haiku", "Claude Sonnet"]
    assert cl.get("/api/briefs/1").json()["job"]["state"] == "done"


def test_account_limit_skips_sibling_models(cl, monkeypatch):
    used = says(monkeypatch, core.LimitError("out", time.time() + 99, whole_account=True))
    cl.post("/api/briefs/1/messages", json={"body": "hi"})
    core.run_next()
    assert used == ["Claude Sonnet"]


def test_approval_sends_exact_text_once(cl, monkeypatch):
    sent = hook(monkeypatch)
    assert write(cl, monkeypatch, POST)["proofs"][0]["state"] == "pending" and sent == []
    assert cl.post("/api/proofs/1/approve", json={"text": "something else"}).status_code == 409
    assert cl.post("/api/proofs/1/approve", json={"text": POST}).json() == {"state": "published"}
    assert cl.post("/api/proofs/1/approve", json={"text": POST}).status_code == 409
    assert sent == [POST]


def test_auto_publish_stops_on_similar_and_cap(cl, monkeypatch):
    sent = hook(monkeypatch)
    cl.put("/api/briefs/1/auto", json={"on": True})
    b = write(cl, monkeypatch, POST, POST + " today", OTHER)
    assert sent == [POST, OTHER]
    held = b["proofs"][1]
    assert held["state"] == "pending" and "similar" in held["note"] and held["match"] == POST
    assert cl.post("/api/proofs/2/approve", json={"text": POST + " today"}).status_code == 409
    assert cl.post("/api/proofs/2/approve", json={"text": POST + " today", "override": True}).status_code == 200
    b = write(cl, monkeypatch, "Winter mugs are back in the shop, glazed by hand in forest green")
    assert b["proofs"][0]["state"] == "pending" and "limit of 3" in b["proofs"][0]["note"]
    cl.put("/api/briefs/1/auto", json={"on": False})
    assert len(sent) == 3


def test_imported_posts_are_checked(cl, monkeypatch):
    assert cl.post("/api/clients/1/library", json={"text": OTHER + "\n---\n" + POST}).json() == {"added": 2}
    assert write(cl, monkeypatch, POST)["proofs"][0]["score"] == 1


@pytest.mark.parametrize("kw,state", [({"error": httpx.ReadTimeout("")}, "unknown"), ({"status": 503}, "unknown"),
                                      ({"error": httpx.ConnectError("")}, "pending"), ({"status": 404}, "pending")])
def test_failed_delivery_is_never_retried_blindly(cl, monkeypatch, kw, state):
    write(cl, monkeypatch, POST)
    hook(monkeypatch, **kw)
    assert cl.post("/api/proofs/1/approve", json={"text": POST}).json() == {"state": state}


def test_members_and_record(cl):
    cl.post("/api/members", json={"name": "Ben", "email": "ben@x.test", "password": "password2"})
    cl.put("/api/clients/1", json={"name": "Clay Co", "webhook_url": "https://hook.test/secret", "daily_cap": 9})
    cl.post("/api/login", json={"email": "ben@x.test", "password": "password2"})
    assert cl.post("/api/clients", json={"name": "Nope"}).status_code == 403
    assert cl.get("/api/state").json()["clients"][0]["webhook_url"] == ""
    cl.post("/api/briefs/1/messages", json={"body": "from Ben"})
    rec = cl.get("/api/record?member_id=2").json()
    assert [i["who"] for i in rec["items"]] == ["Ben"]
    everyone = cl.get("/api/record").text
    assert "daily_cap: 3" in everyone and "hook.test" not in everyone
    with pytest.raises(Exception, match="append-only"), core.tx() as c:
        c.execute("DELETE FROM events")
    cl.cookies.clear()
    assert cl.get("/api/record").status_code == 401


def test_routine_runs_once_per_interval(cl, monkeypatch):
    cl.post("/api/briefs/1/routines", json={"prompt": "weekly idea", "every_hours": 1})
    later = time.time() + 3700
    monkeypatch.setattr(core.time, "time", lambda: later)
    core.due_routines()
    core.due_routines()
    with core.tx() as c:
        assert c.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
