import hashlib
import hmac
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from types import SimpleNamespace

os.environ["PROOFDESK_WORKER"] = "0"

import httpx
import pytest
from fastapi.testclient import TestClient

import agent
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
            c.post("/api/briefs", json={"title": "Launch", "client_id": 2, "assistant_id": 1})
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
    cl.post("/api/briefs/2/messages", json={"body": "write"})
    assert agent.run_next()
    return cl.get("/api/briefs/2").json()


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
    zoned = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc).timestamp()
    assert core.reset_time("resets 7:30pm (Asia/Kolkata)", zoned) == zoned + 2 * 3600 + 30  # Windows needs tzdata for this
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
    cl.post("/api/briefs/2/messages", json={"body": "hi"})
    agent.run_next()
    assert used == ["Claude Sonnet", "Claude Haiku"]
    assert cl.get("/api/briefs/2").json()["job"]["note"] == "Claude Haiku"

    used = says(monkeypatch, core.LimitError("out", soon + 500), "back again")
    cl.post("/api/briefs/2/messages", json={"body": "more"})
    agent.run_next()
    job = cl.get("/api/briefs/2").json()["job"]
    assert used == ["Claude Haiku"] and job["state"] == "waiting" and job["run_after"] == soon
    core.init()  # the wait survives a restart
    assert agent.run_next() is False
    monkeypatch.setattr(core.time, "time", lambda: soon + 1)
    assert agent.run_next() and used == ["Claude Haiku", "Claude Sonnet"]
    assert cl.get("/api/briefs/2").json()["job"]["state"] == "done"


def test_account_limit_skips_sibling_models(cl, monkeypatch):
    used = says(monkeypatch, core.LimitError("out", time.time() + 99, whole_account=True))
    cl.post("/api/briefs/2/messages", json={"body": "hi"})
    agent.run_next()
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
    cl.put("/api/briefs/2/auto", json={"on": True})
    b = write(cl, monkeypatch, POST, POST + " today", OTHER)
    assert sent == [POST, OTHER]
    held = b["proofs"][1]
    assert held["state"] == "pending" and "similar" in held["note"] and held["match"] == POST
    assert cl.post("/api/proofs/2/approve", json={"text": POST + " today"}).status_code == 409
    assert cl.post("/api/proofs/2/approve", json={"text": POST + " today", "override": True}).status_code == 200
    b = write(cl, monkeypatch, "Winter mugs are back in the shop, glazed by hand in forest green")
    assert b["proofs"][0]["state"] == "pending" and "limit of 3" in b["proofs"][0]["note"]
    cl.put("/api/briefs/2/auto", json={"on": False})
    assert len(sent) == 3


def test_imported_posts_are_checked(cl, monkeypatch):
    assert cl.post("/api/clients/2/library", json={"text": OTHER + "\n---\n" + POST}).json() == {"added": 2}
    assert write(cl, monkeypatch, POST)["proofs"][0]["score"] == 1


@pytest.mark.parametrize("kw,state", [({"error": httpx.ReadTimeout("")}, "unknown"), ({"status": 503}, "unknown"),
                                      ({"error": httpx.ConnectError("")}, "pending"), ({"status": 404}, "pending")])
def test_failed_delivery_is_never_retried_blindly(cl, monkeypatch, kw, state):
    write(cl, monkeypatch, POST)
    hook(monkeypatch, **kw)
    assert cl.post("/api/proofs/1/approve", json={"text": POST}).json() == {"state": state}


def test_members_and_record(cl):
    cl.post("/api/members", json={"name": "Ben", "email": "ben@x.test", "password": "password2"})
    cl.put("/api/clients/2", json={"name": "Clay Co", "webhook_url": "https://hook.test/secret", "daily_cap": 9})
    cl.post("/api/login", json={"email": "ben@x.test", "password": "password2"})
    assert cl.post("/api/clients", json={"name": "Nope"}).status_code == 403
    assert cl.get("/api/state").json()["clients"][0]["webhook_url"] == ""
    cl.post("/api/briefs/2/messages", json={"body": "from Ben"})
    rec = cl.get("/api/record?member_id=2").json()
    assert [i["who"] for i in rec["items"]] == ["Ben"]
    everyone = cl.get("/api/record").text
    assert "daily_cap: 3" in everyone and "hook.test" not in everyone
    with pytest.raises(Exception, match="append-only"), core.tx() as c:
        c.execute("DELETE FROM events")
    cl.cookies.clear()
    assert cl.get("/api/record").status_code == 401


def test_routine_runs_once_per_interval(cl, monkeypatch):
    cl.post("/api/briefs/2/routines", json={"prompt": "weekly idea", "every_hours": 1})
    later = time.time() + 3700
    monkeypatch.setattr(core.time, "time", lambda: later)
    agent.due_routines()
    agent.due_routines()
    with core.tx() as c:
        assert c.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1


def act(name, **args):
    return f'<act tool="{name}">{json.dumps(args)}</act>'


def go(cl, monkeypatch, *replies, body="go"):
    says(monkeypatch, *replies)
    cl.post("/api/briefs/2/messages", json={"body": body})
    while agent.run_next():
        pass
    return cl.get("/api/briefs/2").json()


def test_actions_run_and_feed_back(cl, monkeypatch):
    b = go(cl, monkeypatch, act("write_table", table="leads", rows=[{"name": "Ana"}]) + act("read_table", table="leads"),
           act("write_table", table="leads", rows=[{"id": 1, "score": 5}]), "All saved.")
    assert [m["role"] for m in b["messages"]] == ["user", "assistant", "tool", "tool", "assistant", "tool", "assistant"]
    assert cl.get("/api/grids/1").json()["rows"] == [{"id": 1, "name": "Ana", "score": 5}]
    b = go(cl, monkeypatch, '<act tool="read_table">{oops}</act><act tool="nope">{}</act>' + act("read_table"), "Sorry.")
    assert "could not be read" in b["messages"][-4]["body"] and "no action called" in b["messages"][-3]["body"] and "needs" in b["messages"][-2]["body"]


def test_risky_action_waits_for_a_person(cl, monkeypatch):
    calls = []
    monkeypatch.setattr(agent.httpx, "request", lambda m, url, **k: calls.append((m, url)) or httpx.Response(200, text="made"))
    cl.post("/api/connections", json={"name": "CRM", "kind": "http", "url": "https://crm.test/v1"})
    make = act("call_api", app="crm", method="POST", path="/contacts", body={})
    go(cl, monkeypatch, make + act("call_api", app="crm", method="GET", path="/me"))
    assert calls == [("GET", "https://crm.test/v1/me")]
    ask = cl.get("/api/inbox").json()["asks"][0]
    says(monkeypatch, "Done.")
    assert cl.post(f"/api/asks/{ask['id']}", json={"approve": True}).status_code == 200
    assert cl.post(f"/api/asks/{ask['id']}", json={"approve": True}).status_code == 409
    while agent.run_next():
        pass
    assert calls[1:] == [("POST", "https://crm.test/v1/contacts")]
    go(cl, monkeypatch, make)
    says(monkeypatch, "Understood.")
    cl.post("/api/asks/2", json={"approve": False, "answer": "wrong list"})
    while agent.run_next():
        pass
    assert len(calls) == 2 and "wrong list" in cl.get("/api/briefs/2").text
    cl.put("/api/briefs/2/auto", json={"on": True})
    go(cl, monkeypatch, make, "Done.")
    assert len(calls) == 3
    go(cl, monkeypatch, act("call_api", app="crm", method="GET", path="@evil.test/"), "Ok.")
    assert len(calls) == 3


def test_question_even_when_approval_is_off(cl, monkeypatch):
    cl.put("/api/briefs/2/auto", json={"on": True})
    go(cl, monkeypatch, act("ask_person", question="Which city?", options=["Leeds"]))
    says(monkeypatch, "Leeds it is.")
    cl.post("/api/asks/1", json={"answer": "Leeds"})
    agent.run_next()
    assert cl.get("/api/briefs/2").json()["messages"][-1]["body"] == "Leeds it is."


def test_hand_over_returns_the_answer(cl, monkeypatch):
    cl.post("/api/assistants", json={"name": "Researcher", "instructions": "x"})
    b = go(cl, monkeypatch, act("hand_over", to="researcher", task="count"), "42", "They said 42.")
    assert [m["body"] for m in b["messages"][-2:]] == ["42", "They said 42."] and b["children"][0]["reported"] == 1


def test_step_limit(cl, monkeypatch):
    b = go(cl, monkeypatch, *[act("remember", text="x")] * 30)
    assert b["job"]["state"] == "failed" and "15 steps" in b["job"]["note"]


def test_teams_are_kept_apart(cl, monkeypatch):
    cl.post("/api/assistants", json={"name": "Money", "instructions": "x", "team": "Finance"})
    cl.post("/api/briefs", json={"title": "Pay", "client_id": 1, "assistant_id": 2})
    cl.post("/api/pages", json={"title": "Salaries", "body": "secret", "team": "Finance"})
    cl.post("/api/files?name=pay.csv&team=Finance", content=b"secret")
    says(monkeypatch, act("ask_person", question="secret?"))
    cl.post("/api/briefs/3/messages", json={"body": "secret"})
    agent.run_next()
    cl.post("/api/members", json={"name": "Ben", "email": "ben@x.test", "password": "password2", "teams": "Sales"})
    cl.post("/api/login", json={"email": "ben@x.test", "password": "password2"})
    for path in ("briefs/3", "assistants/2", "pages/1/versions", "files/1"):
        assert cl.get("/api/" + path).status_code == 404, path
    for path in ("state", "inbox", "shared", "record"):
        assert "secret" not in cl.get("/api/" + path).text and "Salaries" not in cl.get("/api/" + path).text
    assert cl.post("/api/asks/1", json={"answer": "x"}).status_code == 404
    assert cl.post("/api/pages", json={"title": "x", "team": "Finance"}).status_code == 403


def test_next_run():
    tue = datetime(2026, 12, 22, 10, 0).timestamp()
    at = lambda **r: datetime.fromtimestamp(agent.next_run({"every_hours": 0, "days": "", "at_time": ""} | r, tue))
    assert at(at_time="09:00") == datetime(2026, 12, 23, 9)
    assert at(at_time="11:00", days="tue") == datetime(2026, 12, 22, 11)
    assert at(at_time="09:00", days="mon,tue") == datetime(2026, 12, 28, 9)
    assert at(at_time="18:00", days="last") == datetime(2026, 12, 31, 18)
    assert agent.next_run({"every_hours": 0, "days": "", "at_time": ""}, tue) == agent.NEVER


def test_trigger_address(cl, monkeypatch):
    cl.post("/api/briefs/2/routines", json={"prompt": "welcome them"})
    token = cl.get("/api/briefs/2").json()["routines"][0]["hook"]
    cl.cookies.clear()
    assert cl.post("/hooks/wrong", content="x").status_code == 404
    assert cl.post(f"/hooks/{token}", content="Ana joined").status_code == 200
    with core.tx() as c:
        assert "Ana joined" in c.execute("SELECT body FROM messages").fetchone()[0]


def test_uploads(cl):
    import io, zipfile
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("brand/voice.md", "Plain"), f.writestr("logo.png", "x")
    assert cl.post("/api/files?name=a.zip&into=handbook", content=z.getvalue()).json() == {"count": 1}
    assert cl.post("/api/files?name=people.csv&into=table", content=b"name,age\nAna,3\n").json() == {"count": 1}
    assert cl.post("/api/files?name=b.zip&into=handbook", content=b"junk").status_code == 422
    cl.put("/api/pages/1", json={"title": "brand/voice", "body": "Plainer"})
    assert [v["body"] for v in cl.get("/api/pages/1/versions").json()] == ["Plainer", "Plain"]


def test_private_addresses_are_blocked():
    for url in ("http://127.0.0.1/", "http://169.254.169.254/x", "http://[::1]/", "file:///etc/passwd", "http://10.0.0.1"):
        with pytest.raises(agent.ToolError):
            agent.check_public(url)


def test_mcp_client(monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def stream(method, url, json, headers, timeout):
        if json["method"] == "initialize":
            r = httpx.Response(200, json={"id": json["id"], "result": {"protocolVersion": "2025-06-18"}}, headers={"mcp-session-id": "s1"})
        elif "id" not in json:
            r = httpx.Response(202)
        else:
            assert headers["Mcp-Session-Id"] == "s1"
            r = httpx.Response(200, text='event: message\ndata: {"id": 2, "result": {"tools": [{"name": "add"}]}}\n\n', headers={"content-type": "text/event-stream"})
        yield r
    monkeypatch.setattr(agent.httpx, "stream", stream)
    assert agent.Mcp({"url": "https://m.test", "key_env": "", "headers": ""}).send("tools/list", {})["tools"][0]["name"] == "add"


def test_old_database_is_upgraded(monkeypatch, tmp_path):
    import sqlite3
    monkeypatch.setattr(core, "DB", str(tmp_path / "old.db"))
    c = sqlite3.connect(core.DB)
    c.executescript("""CREATE TABLE assistants(id INTEGER PRIMARY KEY, name TEXT NOT NULL, instructions TEXT NOT NULL, memory TEXT NOT NULL);
                       INSERT INTO assistants VALUES(1,'Social writer','x','kept');""")
    c.close()
    core.init()
    core.init()
    with core.tx() as c:
        assert tuple(c.execute("SELECT memory,team,active FROM assistants").fetchone()) == ("kept", "", 1)


@pytest.mark.parametrize("prompt", ["hello \u0928\u092e\u0938\u094d\u0924\u0947", "x" * 40000])
def test_claude_gets_the_whole_chat(monkeypatch, prompt):
    def run(cmd, stdin, **k):
        with open(cmd[cmd.index("--system-prompt-file") + 1], encoding="utf-8") as f:
            assert f.read() == "rules"
        got = cmd[2] if len(prompt) < 15000 else stdin.read().decode()
        assert got.endswith(prompt) and sum(map(len, cmd)) < 32000
        return SimpleNamespace(stdout=json.dumps({"is_error": False, "result": "ok"}), stderr="")
    monkeypatch.setattr(core.subprocess, "run", run)
    assert core.ask_claude_cli({"model": "sonnet"}, "rules", prompt) == "ok"


KEY = "k" * 40


def rpc(cl, method, params=None, key=KEY, **extra):
    return cl.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}} | extra,
                   headers={"Authorization": f"Bearer {key}", "Host": "host.docker.internal:8000"})


def call(cl, name, **args):
    r = rpc(cl, "tools/call", {"name": name, "arguments": args}).json()["result"]
    text = r["content"][0]["text"]
    return text if r["isError"] else json.loads(text)


def test_mcp_server_needs_its_key(cl, monkeypatch):
    monkeypatch.delenv("PROOFDESK_MCP_KEY", raising=False)
    assert rpc(cl, "tools/list").status_code == 503
    monkeypatch.setenv("PROOFDESK_MCP_KEY", "short")
    assert rpc(cl, "tools/list", key="short").status_code == 503
    monkeypatch.setenv("PROOFDESK_MCP_KEY", KEY)
    # The signed-in owner's cookie is on this client: it must not open the door.
    assert cl.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    assert rpc(cl, "tools/list", key=KEY + "x").status_code == 401
    assert rpc(cl, "tools/list").status_code == 200
    cl.cookies.clear()
    assert rpc(cl, "tools/list").status_code == 200
    assert cl.get("/api/record", headers={"Authorization": f"Bearer {KEY}"}).status_code == 401


def test_mcp_server_protocol(cl, monkeypatch):
    monkeypatch.setenv("PROOFDESK_MCP_KEY", KEY)
    assert rpc(cl, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]["protocolVersion"] == "2025-06-18"
    assert rpc(cl, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == "2025-11-25"
    assert rpc(cl, "notifications/initialized", id=None).status_code == 202
    assert rpc(cl, "nope").json()["error"]["code"] == -32601
    assert rpc(cl, "tools/call", {"name": "nope"}).json()["error"]["code"] == -32602
    auth = {"Authorization": f"Bearer {KEY}"}
    assert cl.get("/mcp", headers=auth).status_code == 405
    for body in (b"{", b"[]", b'{"id":1}', b'{"id":1,"method":"ping","params":[]}'):
        assert cl.post("/mcp", content=body, headers=auth).status_code == 400
    assert cl.post("/mcp", content=b"x" * 200_001, headers=auth).status_code == 413


def test_mcp_check_similarity(cl, monkeypatch):
    monkeypatch.setenv("PROOFDESK_MCP_KEY", KEY)
    cl.post("/api/clients/2/library", json={"text": POST})
    r = call(cl, "check_similarity", client="clay co", text=POST + "!")
    assert r["too_similar"] and r["closest_post"] == POST and r["limit_percent"] == 60
    assert not call(cl, "check_similarity", client="Clay Co", text=OTHER)["too_similar"]
    assert not call(cl, "check_similarity", client="My business", text=POST)["too_similar"]
    write(cl, monkeypatch, OTHER)  # a proof that still waits for approval counts too
    assert call(cl, "check_similarity", client="Clay Co", text=OTHER)["too_similar"]
    assert "Clay Co, My business" in call(cl, "check_similarity", client="Nobody", text=POST)
    assert "text" in call(cl, "check_similarity", client="Clay Co")


def test_mcp_read_record(cl, monkeypatch):
    monkeypatch.setenv("PROOFDESK_MCP_KEY", KEY)
    monkeypatch.setattr(web, "commits", lambda: [{"hash": "abc", "author": "Asha", "email": "asha@x.test", "at": "1", "subject": "First"}])
    cl.post("/api/members", json={"name": "Ben", "email": "ben@x.test", "password": "password2"})
    r = call(cl, "read_record")
    assert [(p["name"], p["commits"]) for p in r["people"]] == [("Asha", 1), ("Ben", 0)]
    assert r["items"][-1]["detail"] == "First" and "T" in r["items"][0]["at"]
    assert "@x.test" not in json.dumps(r["people"])
    assert len(call(cl, "read_record", limit=1)["items"]) == 1
    assert call(cl, "read_record", member_id=2)["items"] == []
    assert "No member" in call(cl, "read_record", member_id=99)
    assert "limit" in call(cl, "read_record", limit=0)


def test_mcp_save_published_post(cl, monkeypatch):
    monkeypatch.setenv("PROOFDESK_MCP_KEY", KEY)
    draft = POST + "!"
    assert not call(cl, "check_similarity", client="Clay Co", text=draft)["too_similar"]
    assert call(cl, "save_published_post", client="clay co", text=f" {POST} ")["saved"]
    assert call(cl, "save_published_post", client="Clay Co", text=POST) == {"client": "Clay Co", "saved": False, "already_there": True}
    assert call(cl, "check_similarity", client="Clay Co", text=draft)["too_similar"]
    assert not call(cl, "check_similarity", client="My business", text=draft)["too_similar"]
    saved = [i for i in call(cl, "read_record")["items"] if i["action"].startswith("saved a published post")]
    assert [(i["target"], i["detail"], i["who"]) for i in saved] == [("Clay Co", POST, None)]
    assert "Clients:" in call(cl, "save_published_post", client="Nobody", text=POST)
    assert "text" in call(cl, "save_published_post", client="Clay Co", text="  ")
    assert rpc(cl, "tools/call", {"name": "save_published_post", "arguments": {"client": "Clay Co", "text": OTHER}}, key="x" * 40).status_code == 401


def assistant(**kw):
    return {"name": "Social writer", "instructions": "Write"} | kw


def test_approvals_are_chosen_per_assistant_and_kind(cl, monkeypatch):
    sent = hook(monkeypatch)
    aid = cl.post("/api/assistants", json=assistant(no_ask=["posts"])).json()["id"]
    cl.post("/api/briefs", json={"title": "Own", "client_id": 2, "assistant_id": aid})

    def reply(text):
        says(monkeypatch, text)
        cl.post("/api/briefs/3/messages", json={"body": "go"})
        agent.run_next()
        return cl.get("/api/briefs/3").json()
    b = reply(f'<post>{POST}</post><act tool="write_page">{{"title": "Tone", "body": "Warm"}}</act>')
    assert sent == [POST] and b["proofs"][0]["decided_name"] == "Asha"
    assert [a["state"] for a in b["asks"]] == ["pending"]  # pages were not waived
    assert reply(f"<post>{POST} now</post>")["proofs"][0]["state"] == "pending"  # too similar still stops
    cl.put(f"/api/assistants/{aid}", json=assistant())
    assert reply(f"<post>{OTHER}</post>")["proofs"][0]["state"] == "pending" and sent == [POST]
    text = cl.get("/api/record?kind=approval").text
    assert "Does not ask before it: publishes posts" in text and "Does not ask before it: nothing" in text
    assert cl.post("/api/assistants", json=assistant(no_ask=["everything"])).status_code == 422


def test_waiver_ends_with_the_person_who_gave_it(cl, monkeypatch):
    sent = hook(monkeypatch)
    cl.post("/api/members", json={"name": "Ben", "email": "ben@x.test", "password": "password2", "role": "owner"})
    cl.post("/api/login", json={"email": "ben@x.test", "password": "password2"})
    cl.put("/api/assistants/1", json=assistant(no_ask=["posts"]))
    cl.post("/api/login", json={"email": "asha@x.test", "password": "password1"})
    cl.put("/api/members/2", json={"name": "Ben", "email": "ben@x.test", "role": "owner", "active": False})
    assert write(cl, monkeypatch, POST)["proofs"][0]["state"] == "pending" and sent == []
    cl.put("/api/assistants/1", json=assistant(no_ask=["posts"]))  # Asha takes it over
    write(cl, monkeypatch, OTHER)
    assert sent == [OTHER]


def test_hiring_asks_for_choices(cl):
    aid = cl.post("/api/hire", json={"role": 0, "no_ask": ["browser"], "model_ids": [2]}).json()["id"]
    a = next(x for x in cl.get("/api/state").json()["assistants"] if x["id"] == aid)
    assert (a["no_ask"], a["model_ids"], a["no_ask_by"]) == ("browser", "2", 1)


def test_each_assistant_has_its_own_model_order(cl, monkeypatch):
    until = time.time() + 1000
    cl.put("/api/assistants/1", json=assistant(model_ids=[2, 1]))
    used = says(monkeypatch, core.LimitError("out", until), "hi")
    cl.post("/api/briefs/2/messages", json={"body": "hi"})
    agent.run_next()
    assert used == ["Claude Haiku", "Claude Sonnet"]
    cl.put("/api/assistants/1", json=assistant(model_ids=[2]))  # nothing outside the list is used
    used = says(monkeypatch, core.LimitError("out", until))
    cl.post("/api/briefs/2/messages", json={"body": "hi"})
    agent.run_next()
    assert used == ["Claude Haiku"] and cl.get("/api/briefs/2").json()["job"]["state"] == "waiting"
    assert cl.put("/api/assistants/1", json=assistant(model_ids=[99])).status_code == 422
    assert "Claude Haiku, then Claude Sonnet" in cl.get("/api/record").text


def test_a_long_task_keeps_its_request_through_a_limit(cl, monkeypatch):
    seen, until = [], time.time() + 1000

    def fake(m, system, prompt):
        seen.append(prompt)
        if len(seen) <= 2:
            raise core.LimitError("out", until)
        return "done"
    monkeypatch.setitem(core.ADAPTERS, "claude_cli", fake)
    cl.post("/api/briefs/2/messages", json={"body": "Plan the KILN-42 launch"})
    with core.tx() as c:
        for i in range(45):
            agent.add_result(c, 2, "read_web", f"step {i}")
    agent.run_next()
    core.init()  # the computer restarted while it waited
    assert agent.run_next() is False
    monkeypatch.setattr(core.time, "time", lambda: until + 1)
    assert agent.run_next()
    assert "KILN-42" in seen[-1] and "step 44" in seen[-1]
    did = [i["action"] for i in cl.get("/api/record?kind=task").json()["items"]]
    assert "paused a task" in did and "carried on with a task" in did


def test_model_to_try_first_becomes_an_order(cl):
    with core.tx() as c:
        c.execute("UPDATE assistants SET model_id=2")
    core.init()
    core.init()
    assert cl.get("/api/state").json()["assistants"][0]["model_ids"] == "2,1"


def rerun(cl, type, id, secret="whsec_" + "s" * 30, at=None, **data):
    body = json.dumps({"id": id, "type": type, "coworker": {"id": "c1", "name": "Caption Writer"}} | data).encode()
    t = str(int(at or time.time()))
    sign = hmac.new(secret.encode(), t.encode() + b"." + body, hashlib.sha256).hexdigest()
    return cl.post("/rerun-events", content=body, headers={"Rerun-Signature": f"t={t},v1={sign}"}).status_code


def test_rerun_events_reach_the_record(cl, monkeypatch):
    monkeypatch.delenv("PROOFDESK_RERUN_SECRET", raising=False)
    assert rerun(cl, "run.started", "e0") == 503
    monkeypatch.setenv("PROOFDESK_RERUN_SECRET", "whsec_" + "s" * 30)
    assert rerun(cl, "run.started", "e0", secret="whsec_wrong") == 401
    assert rerun(cl, "run.started", "e0", at=time.time() - 400) == 401
    assert cl.post("/rerun-events", content=b"{}").status_code == 401
    ash = {"id": "u1", "name": "Ashutosh"}
    assert rerun(cl, "approval.requested", "e1", request={"summary": "Post the Friday caption"}) == 200
    for _ in range(2):  # Rerun sends an event again after a slow answer
        assert rerun(cl, "approval.approved", "e2", answer={"kind": "approval", "by": ash}) == 200
    rerun(cl, "approval.refused", "e3", answer={"by": ash})
    rerun(cl, "run.started", "e4", run={"starter": {"kind": "person", "id": "u1"}})
    rerun(cl, "run.failed", "e5", run={"resumes_at": "2026-12-23T16:40:00Z"})
    for odd in ({"run": None}, {"answer": {"by": "x"}}, {"coworker": None}):
        assert rerun(cl, "approval.approved", f"o{odd}", **odd) == 200
    assert rerun(cl, "message.created", "e9") == 200
    r = cl.get("/api/record?person=Ashutosh (Rerun)").json()
    assert [(i["action"], i["kind"]) for i in r["items"]] == [("started a task", "task"), ("declined", "approval"), ("approved", "approval")]
    assert "Post the Friday caption" in r["items"][-1]["detail"]
    me = next(p for p in r["people"] if p["name"] == "Ashutosh (Rerun)")
    assert (me["tasks"], me["approved"], me["declined"]) == (1, 1, 1)
    assert "Carries on by itself" in cl.get("/api/record?kind=task").text


def test_restricted_member_cannot_read_rerun_people(cl, monkeypatch):
    monkeypatch.setenv("PROOFDESK_RERUN_SECRET", "whsec_" + "s" * 30)
    rerun(cl, "approval.approved", "e2", answer={"by": {"id": "u1", "name": "Ashutosh"}})
    cl.post("/api/members", json={"name": "Ben", "email": "ben@x.test", "password": "password2", "teams": "Sales"})
    cl.post("/api/login", json={"email": "ben@x.test", "password": "password2"})
    assert cl.get("/api/record?person=Ashutosh (Rerun)").json()["items"] == []
