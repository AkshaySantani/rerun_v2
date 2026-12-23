"""Storage, similarity check, model switching, and publishing. No web code here."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

DB = os.environ.get("PROOFDESK_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "proofdesk.db"))
SIMILAR_LIMIT = 0.6
UNKNOWN_RESET_WAIT = 30 * 60  # when a provider reports a limit without a reset time

SCHEMA = """
CREATE TABLE IF NOT EXISTS members(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL, pw TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, member_id INTEGER NOT NULL REFERENCES members, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS clients(id INTEGER PRIMARY KEY, name TEXT NOT NULL, voice TEXT NOT NULL,
  webhook_url TEXT NOT NULL, daily_cap INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS assistants(id INTEGER PRIMARY KEY, name TEXT NOT NULL, instructions TEXT NOT NULL, memory TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS models(id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, model TEXT NOT NULL,
  base_url TEXT NOT NULL, key_env TEXT NOT NULL, position INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  limited_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS briefs(id INTEGER PRIMARY KEY, title TEXT NOT NULL, client_id INTEGER NOT NULL REFERENCES clients,
  assistant_id INTEGER NOT NULL REFERENCES assistants, auto_by INTEGER REFERENCES members);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, brief_id INTEGER NOT NULL REFERENCES briefs, role TEXT NOT NULL,
  author TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, brief_id INTEGER NOT NULL REFERENCES briefs,
  state TEXT NOT NULL DEFAULT 'queued', run_after REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS proofs(id INTEGER PRIMARY KEY, brief_id INTEGER NOT NULL REFERENCES briefs,
  client_id INTEGER NOT NULL REFERENCES clients, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
  score REAL NOT NULL DEFAULT 0, match TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  decided_by INTEGER REFERENCES members, decided_at REAL);
CREATE TABLE IF NOT EXISTS library(id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS routines(id INTEGER PRIMARY KEY, brief_id INTEGER NOT NULL REFERENCES briefs, prompt TEXT NOT NULL,
  every_hours INTEGER NOT NULL, next_run REAL NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  member_id INTEGER NOT NULL REFERENCES members);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at REAL NOT NULL, member_id INTEGER REFERENCES members,
  action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS skills(id INTEGER PRIMARY KEY, assistant_id INTEGER NOT NULL REFERENCES assistants, name TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pages(id INTEGER PRIMARY KEY, title TEXT NOT NULL UNIQUE, team TEXT NOT NULL DEFAULT '', body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions(id INTEGER PRIMARY KEY, page_id INTEGER NOT NULL REFERENCES pages, body TEXT NOT NULL, author TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY, name TEXT NOT NULL, team TEXT NOT NULL DEFAULT '', data BLOB NOT NULL, author TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS grids(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, team TEXT NOT NULL DEFAULT '', columns TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS grid_rows(id INTEGER PRIMARY KEY, grid_id INTEGER NOT NULL REFERENCES grids, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS asks(id INTEGER PRIMARY KEY, brief_id INTEGER NOT NULL REFERENCES briefs, kind TEXT NOT NULL, title TEXT NOT NULL,
  payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', answer TEXT NOT NULL DEFAULT '', decided_by INTEGER REFERENCES members, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS connections(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, url TEXT NOT NULL,
  key_env TEXT NOT NULL, headers TEXT NOT NULL, ask_first INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS rerun_people(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'record is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'record is append-only'); END;
"""


# Columns added after the first release, so an existing database keeps working.
ADDED = {
    "members": {"teams": "TEXT NOT NULL DEFAULT ''"},  # comma-separated; empty means every team
    "assistants": {"team": "TEXT NOT NULL DEFAULT ''", "model_id": "INTEGER REFERENCES models", "active": "INTEGER NOT NULL DEFAULT 1",
                   # Model ids in the order to try, and the kinds of work it does without asking; empty means the shared order and ask about all.
                   "model_ids": "TEXT NOT NULL DEFAULT ''", "no_ask": "TEXT NOT NULL DEFAULT ''", "no_ask_by": "INTEGER REFERENCES members"},
    # person: someone known only in another app. ref: that app's id for the event, so a repeat is kept once.
    "events": {"person": "TEXT NOT NULL DEFAULT ''", "ref": "TEXT NOT NULL DEFAULT ''"},
    "briefs": {"parent_id": "INTEGER REFERENCES briefs", "reported": "INTEGER NOT NULL DEFAULT 0"},
    "routines": {"days": "TEXT NOT NULL DEFAULT ''", "at_time": "TEXT NOT NULL DEFAULT ''", "hook": "TEXT NOT NULL DEFAULT ''"},
}


@contextmanager
def tx():
    """One write transaction. BEGIN IMMEDIATE makes check-then-write steps (caps, claims) safe."""
    c = sqlite3.connect(DB, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("BEGIN IMMEDIATE")
        yield c
        c.execute("COMMIT")
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise
    finally:
        c.close()


def init():
    c = sqlite3.connect(DB)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    for table, columns in ADDED.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    c.commit()
    c.close()
    with tx() as c:
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_ref ON events(ref) WHERE ref<>''")
        # "Model to try first" became a full order: that model, then the others as they were.
        for a in c.execute("SELECT id, model_id FROM assistants WHERE model_id IS NOT NULL").fetchall():
            ids = [a["model_id"]] + [m["id"] for m in c.execute("SELECT id FROM models WHERE id<>? ORDER BY position,id", (a["model_id"],))]
            c.execute("UPDATE assistants SET model_ids=?, model_id=NULL WHERE id=?", (",".join(map(str, ids)), a["id"]))
        # Model calls have no side effects, so an interrupted job is safe to run again.
        c.execute("UPDATE jobs SET state='queued' WHERE state='running'")
        # An approved action may already have happened, so tell the assistant instead of repeating it.
        for a in c.execute("SELECT * FROM asks WHERE state='running'").fetchall():
            c.execute("UPDATE asks SET state='done' WHERE id=?", (a["id"],))
            c.execute("INSERT INTO messages(brief_id,role,author,body,at) VALUES(?,'tool','Proofdesk',?,?)",
                      (a["brief_id"], f"Stopped during: {a['title']}. It may or may not have happened. Check before repeating it.", time.time()))
            c.execute("INSERT INTO jobs(brief_id) VALUES(?)", (a["brief_id"],))
        # A delivery has side effects, so a person must check it.
        c.execute("UPDATE proofs SET state='unknown', note='Proofdesk stopped while sending. Check the channel.' WHERE state='sending'")


def log(c, member_id, action, target, detail="", person="", ref=""):
    c.execute("INSERT INTO events(at,member_id,action,target,detail,person,ref) VALUES(?,?,?,?,?,?,?)",
              (time.time(), member_id, action, target, detail, person, ref))


# ---------- similarity ----------
STOP = set("a an and are as at be but by for from in is it of on or our so that the this to we with you your".split())


def _grams(text):
    words = [w for w in re.findall(r"\w+", text.lower()) if w not in STOP]
    return Counter(words), Counter(zip(words, words[1:]))


def similarity(a, b):
    """0..1. shortcut: compares wording, not meaning; use embeddings if paraphrases slip through."""
    if a.strip().lower() == b.strip().lower():
        return 1.0
    (ua, ba), (ub, bb) = _grams(a), _grams(b)
    total = sum(ua.values()) + sum(ba.values()) + sum(ub.values()) + sum(bb.values())
    if not total:
        return 0.0
    dice = 2 * ((ua & ub).total() + (ba & bb).total()) / total
    shorter = min(ba.total(), bb.total())
    # A post pasted inside a longer one scores low on dice, so check containment too.
    inside = (ba & bb).total() / shorter if shorter >= 7 else 0
    return round(max(dice, inside), 3)


def closest(c, client_id, body, proof_id):
    rows = c.execute(
        """SELECT body FROM library WHERE client_id=:c UNION ALL
           SELECT body FROM proofs WHERE client_id=:c AND id<>:p AND
             (state IN ('sending','published','approved','unknown') OR (state='pending' AND id<:p))""",
        {"c": client_id, "p": proof_id}).fetchall()
    return max(((similarity(body, r["body"]), r["body"]) for r in rows), default=(0.0, ""))


# ---------- models ----------
class ModelError(Exception):
    pass


class LimitError(ModelError):
    def __init__(self, message, until, whole_account=False):
        super().__init__(message)
        self.until, self.whole_account = until, whole_account


DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def reset_time(text, now=None):
    """Read 'resets 3:45pm', 'resets Mon 12:00am' or 'resets Dec 25, 3pm (Asia/Kolkata)' as a timestamp."""
    now = now or time.time()
    m = re.search(r"resets\s+(?:at\s+)?(?:([a-z]{3})[a-z]*\.?\s+(?:(\d{1,2}),?\s+)?(?:at\s+)?)?(\d{1,2})(?::(\d\d))?\s*([ap]m)(?:\s*\(([^)]+)\))?",
                  text, re.I)
    if not m:
        return now + UNKNOWN_RESET_WAIT
    word, day, hour, minute, half, zone = m.groups()
    try:
        here = datetime.fromtimestamp(now, ZoneInfo(zone) if zone else None)
        when = here.replace(hour=int(hour) % 12 + (12 if half.lower() == "pm" else 0), minute=int(minute or 0), second=0, microsecond=0)
        word = (word or "").lower()
        if word in DAYS:
            when += timedelta(days=(DAYS.index(word) - when.weekday()) % 7)
            step = 7
        elif word in MONTHS and day:
            when = when.replace(month=MONTHS.index(word) + 1, day=int(day))
            if when < here - timedelta(days=1):
                when = when.replace(year=when.year + 1)
            step = 0
        else:
            step = 1
        if when <= here:
            when += timedelta(days=step)
        until = when.timestamp()
    except (ValueError, KeyError, OSError):  # unknown zone or impossible date
        return now + UNKNOWN_RESET_WAIT
    return until + 30 if now < until < now + 32 * 86400 else now + UNKNOWN_RESET_WAIT


def ask_claude_cli(model, system, prompt):
    # No tools, no MCP servers, no project files: the model can only write text back.
    prompt = "Conversation so far:\n\n" + prompt  # also keeps a leading dash from looking like an option
    # Piped input did not reach Claude on Windows, so send it as an argument. Windows allows about 32,000 characters
    # in a command; longer chats come from a file.
    short = len(prompt) < 15000
    try:
        with tempfile.TemporaryDirectory() as cwd:
            for name, text in (("system.txt", system), ("prompt.txt", prompt)):
                with open(os.path.join(cwd, name), "w", encoding="utf-8") as f:
                    f.write(text)
            cmd = ["claude", "-p", *([prompt] if short else []), "--output-format", "json", "--tools", "", "--strict-mcp-config",
                   "--safe-mode", "--no-session-persistence", f"--model={model['model']}",
                   "--system-prompt-file", os.path.join(cwd, "system.txt")]
            with open(os.devnull if short else os.path.join(cwd, "prompt.txt"), "rb") as stdin:
                r = subprocess.run(cmd, stdin=stdin, capture_output=True, encoding="utf-8", errors="replace", timeout=300, cwd=cwd)
    except FileNotFoundError:
        raise ModelError("Claude Code is not installed on this computer")
    except subprocess.TimeoutExpired:
        raise ModelError("Claude took longer than 5 minutes")
    try:
        out = json.loads(r.stdout)
        text, failed = out.get("result") or "", out.get("is_error")
    except (ValueError, AttributeError):
        text, failed = r.stdout + r.stderr, True
    if not failed and text:
        return text
    if re.search(r"hit your .*limit|usage limit|rate limit", text, re.I):
        # Session and weekly limits cover every Claude model; Opus and Sonnet limits cover one.
        raise LimitError(text[:200], reset_time(text), not re.search(r"your (opus|sonnet) limit", text, re.I))
    raise ModelError(text.strip()[:200] or "Claude returned nothing")


def ask_codex_cli(model, system, prompt):
    with tempfile.TemporaryDirectory() as cwd:
        answer = os.path.join(cwd, "answer.txt")
        cmd = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
               "--output-last-message", answer, *(["--model", model["model"]] if model["model"] != "default" else []), "-"]
        try:
            r = subprocess.run(cmd, input=system + "\n\n" + prompt, capture_output=True, encoding="utf-8", errors="replace", timeout=300, cwd=cwd)
        except FileNotFoundError:
            raise ModelError("Codex is not installed on this computer")
        except subprocess.TimeoutExpired:
            raise ModelError("ChatGPT took longer than 5 minutes")
        if r.returncode == 0 and os.path.exists(answer):
            with open(answer, encoding="utf-8") as f:
                if text := f.read().strip():
                    return text
    said = (r.stderr + r.stdout).strip()
    if re.search(r"usage limit|rate limit|quota", said, re.I):
        raise LimitError("ChatGPT plan limit reached", reset_time(said), True)
    raise ModelError(said[-200:] or "ChatGPT returned nothing")


def ask_openai_style(model, system, prompt):
    key = os.environ.get(model["key_env"], "") if model["key_env"] else ""
    if model["key_env"] and not key:
        raise ModelError(f"Environment variable {model['key_env']} is not set")
    try:
        r = httpx.post(model["base_url"].rstrip("/") + "/chat/completions", timeout=300,
                       headers={"Authorization": f"Bearer {key}"} if key else {},
                       json={"model": model["model"], "messages": [{"role": "system", "content": system},
                                                                   {"role": "user", "content": prompt}]})
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ModelError(f"Could not reach the model: {type(e).__name__}")
    if r.status_code in (402, 429):
        wait = r.headers.get("retry-after", "")
        raise LimitError("Out of credits" if r.status_code == 402 else "Rate limit reached",
                         time.time() + (int(wait) if wait.isdigit() else UNKNOWN_RESET_WAIT))
    try:
        text = r.json()["choices"][0]["message"]["content"] if r.is_success else ""
    except (ValueError, KeyError, IndexError, TypeError):
        text = ""
    if not text:
        raise ModelError(f"The model returned an error (HTTP {r.status_code})")
    return text


ADAPTERS = {"claude_cli": ask_claude_cli, "codex_cli": ask_codex_cli, "openai": ask_openai_style}


def ask(system, prompt, order=()):
    """Try the models in `order` (ids), or all of them in the shared order. Returns (text, model name). Raises LimitError when the only way forward is to wait."""
    with tx() as c:
        models = [dict(m) for m in c.execute("SELECT * FROM models WHERE enabled=1 ORDER BY position,id")]
    if order:
        models = sorted((m for m in models if m["id"] in order), key=lambda m: order.index(m["id"]))
        if not models:
            raise ModelError("None of this assistant's models is switched on. Choose others under Edit.")
    if not models:
        raise ModelError("No model is switched on. Add one in Setup.")
    limited_accounts, waits, errors = {}, [], []
    for m in models:
        until = max(m["limited_until"], limited_accounts.get(m["kind"], 0))
        if until > time.time():
            waits.append(until)
            continue
        try:
            return ADAPTERS[m["kind"]](m, system, prompt), m["name"]
        except LimitError as e:
            waits.append(e.until)
            with tx() as c:
                if e.whole_account:
                    limited_accounts[m["kind"]] = e.until
                    c.execute("UPDATE models SET limited_until=? WHERE kind=?", (e.until, m["kind"]))
                else:
                    c.execute("UPDATE models SET limited_until=? WHERE id=?", (e.until, m["id"]))
                log(c, None, "hit a limit", m["name"], str(e))
        except ModelError as e:
            errors.append(f"{m['name']}: {e}")
    if waits:
        raise LimitError("Every model is at its limit" + ("; " + "; ".join(errors) if errors else ""), min(waits))
    raise ModelError("; ".join(errors))


def wake(c):
    """Forget known limits and let waiting work try again now."""
    c.execute("UPDATE models SET limited_until=0")
    c.execute("UPDATE jobs SET run_after=0 WHERE state='waiting'")


# ---------- publishing ----------
class Held(Exception):
    """The proof was not sent and a person needs to look at it."""


def publish(proof_id, member_id, shown_text, override=False, auto=False):
    """Check, claim, then send exactly the text the approver saw, once."""
    held = None
    with tx() as c:
        p = c.execute("""SELECT p.*, c.name client, c.webhook_url, c.daily_cap, b.auto_by, a.no_ask, a.no_ask_by FROM proofs p
                         JOIN clients c ON c.id=p.client_id JOIN briefs b ON b.id=p.brief_id JOIN assistants a ON a.id=b.assistant_id WHERE p.id=?""", (proof_id,)).fetchone()
        if not p or p["state"] != "pending":
            raise Held("This proof has already been handled.")
        if p["body"] != shown_text:
            raise Held("The text changed since you opened it. Read it again before approving.")
        if auto and member_id not in (p["auto_by"], p["no_ask_by"] if "posts" in p["no_ask"].split(",") else None):
            raise Held("Approval was switched back on.")
        score, match = closest(c, p["client_id"], p["body"], proof_id)
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        used = c.execute("""SELECT count(*) FROM proofs WHERE client_id=? AND decided_at>=?
                            AND state IN ('sending','published','approved','unknown')""", (p["client_id"], today)).fetchone()[0]
        if score >= SIMILAR_LIMIT and not override:
            held = f"{round(score * 100)}% similar to an earlier post."
        elif used >= p["daily_cap"]:
            held = f"{p['client']} has reached its limit of {p['daily_cap']} posts today."
        c.execute("UPDATE proofs SET score=?, match=?, note=? WHERE id=?", (score, match, held or "", proof_id))
        if not held:
            c.execute("UPDATE proofs SET state='sending', decided_by=?, decided_at=? WHERE id=?", (member_id, time.time(), proof_id))
            log(c, member_id, "approved automatically" if auto else "approved", f"proof {proof_id} for {p['client']}",
                p["body"] + (f"\n\nSimilarity warning overridden ({round(score * 100)}%)" if score >= SIMILAR_LIMIT else ""))
    if held:
        raise Held(held)

    state, note = "approved", "Copy this into the channel yourself. No publishing address is set."
    if p["webhook_url"]:
        state, note = _deliver(p)
    with tx() as c:
        c.execute("UPDATE proofs SET state=?, note=? WHERE id=?", (state, note, proof_id))
        if state != "approved":
            log(c, None, {"published": "delivered", "pending": "could not deliver", "unknown": "lost track of"}[state],
                f"proof {proof_id} for {p['client']}", note or "sha256 " + hashlib.sha256(p["body"].encode()).hexdigest())
    return state


def _deliver(p):
    try:
        r = httpx.post(p["webhook_url"], json={"id": p["id"], "client": p["client"], "text": p["body"]},
                       headers={"Idempotency-Key": f"proofdesk-{p['id']}"}, timeout=20)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.InvalidURL, httpx.UnsupportedProtocol):
        return "pending", "Could not connect to the publishing address. Nothing was sent."
    except httpx.HTTPError:
        return "unknown", "The connection dropped while sending. Check the channel."
    if r.is_success:
        return "published", ""
    if r.status_code >= 500:
        return "unknown", f"The publishing service failed (HTTP {r.status_code}). Check the channel."
    return "pending", f"The publishing service refused it (HTTP {r.status_code}). Nothing was published."
