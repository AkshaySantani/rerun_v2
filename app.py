"""Web API and sign-in. Run: python app.py"""
import hashlib
import os
import secrets
import sqlite3
import subprocess
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints, Field

import core

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.environ.get("PROOFDESK_REPO", HERE)
WEEK = 7 * 86400


@asynccontextmanager
async def lifespan(app):
    core.init()
    stop = threading.Event()
    if os.environ.get("PROOFDESK_WORKER", "1") == "1":
        threading.Thread(target=core.worker, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Proofdesk", lifespan=lifespan)


@app.middleware("http")
async def headers(request: Request, call_next):
    r = await call_next(request)
    if not request.url.path.startswith(("/docs", "/openapi")):
        r.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Cache-Control"] = "no-cache"
    return r


# ---------- sign-in ----------
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=20000)]
Needed = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]
Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[^@\s]+@[^@\s]+$", max_length=200)]
Password = Annotated[str, StringConstraints(min_length=8, max_length=200)]


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def check_pw(pw, stored):
    return secrets.compare_digest(hash_pw(pw, bytes.fromhex(stored.split(":")[0])), stored)


DUMMY = hash_pw("no such member")
failures = defaultdict(list)  # shortcut: in memory, one process; share it if you run several


def token_hash(request):
    return hashlib.sha256(request.cookies.get("proofdesk", "").encode()).hexdigest()


def member(request: Request):
    with core.tx() as c:
        m = c.execute("""SELECT m.* FROM sessions s JOIN members m ON m.id=s.member_id
                         WHERE s.token=? AND s.expires>? AND m.active=1""", (token_hash(request), time.time())).fetchone()
    if not m:
        raise HTTPException(401, "Sign in to continue.")
    return dict(m)


def owner(m=Depends(member)):
    if m["role"] != "owner":
        raise HTTPException(403, "Only an owner can change this.")
    return m


Member = Annotated[dict, Depends(member)]
Owner = Annotated[dict, Depends(owner)]


def start_session(c, request, response, member_id):
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM sessions WHERE expires<?", (time.time(),))
    c.execute("INSERT INTO sessions VALUES(?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), member_id, time.time() + WEEK))
    response.set_cookie("proofdesk", token, max_age=WEEK, httponly=True, samesite="strict", secure=request.url.scheme == "https")


class SetupIn(BaseModel):
    name: Line
    email: Email
    password: Password


class LoginIn(BaseModel):
    email: Email
    password: str = Field(max_length=200)


@app.get("/api/start")
def start():
    with core.tx() as c:
        return {"needs_setup": not c.execute("SELECT 1 FROM members").fetchone()}


@app.post("/api/setup")
def setup(d: SetupIn, request: Request, response: Response):
    with core.tx() as c:
        if c.execute("SELECT 1 FROM members").fetchone():
            raise HTTPException(409, "This workspace already has an owner.")
        mid = c.execute("INSERT INTO members(name,email,role,pw) VALUES(?,?,'owner',?)", (d.name, d.email, hash_pw(d.password))).lastrowid
        for i, (name, model) in enumerate([("Claude Sonnet", "sonnet"), ("Claude Haiku", "haiku")]):
            c.execute("INSERT INTO models(name,kind,model,base_url,key_env,position) VALUES(?,'claude_cli',?,'','',?)", (name, model, i + 1))
        c.execute("INSERT INTO assistants(name,instructions,memory) VALUES(?,?,'')",
                  ("Social writer", "You turn short briefs into social posts. Write plainly, open with something specific, and keep each post to one idea."))
        core.log(c, mid, "opened the workspace", "Proofdesk")
        start_session(c, request, response, mid)
    return {}


@app.post("/api/login")
def login(d: LoginIn, request: Request, response: Response):
    failures[d.email] = [t for t in failures[d.email] if t > time.time() - 900]
    if len(failures[d.email]) >= 10:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    with core.tx() as c:
        m = c.execute("SELECT * FROM members WHERE email=? AND active=1", (d.email,)).fetchone()
    if not check_pw(d.password, m["pw"] if m else DUMMY) or not m:
        failures[d.email].append(time.time())
        raise HTTPException(401, "That email and password do not match.")
    failures.pop(d.email, None)
    with core.tx() as c:
        start_session(c, request, response, m["id"])
    return {}


@app.post("/api/logout")
def logout(request: Request, response: Response, me: Member):
    with core.tx() as c:
        c.execute("DELETE FROM sessions WHERE token=?", (token_hash(request),))
    response.delete_cookie("proofdesk")
    return {}


# ---------- setup records ----------
class ClientIn(BaseModel):
    name: Line
    voice: Text = ""
    webhook_url: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^(https?://\S+)?$", max_length=2000)] = ""
    daily_cap: int = Field(5, ge=0, le=1000)


class AssistantIn(BaseModel):
    name: Line
    instructions: Needed
    memory: Text = ""


class ModelIn(BaseModel):
    name: Line
    kind: Literal["claude_cli", "openai"]
    model: Line
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^(https?://\S+)?$", max_length=500)] = ""
    key_env: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^([A-Za-z_][A-Za-z0-9_]*)?$", max_length=100)] = ""
    position: int = Field(1, ge=1, le=100)
    enabled: bool = True


class MemberIn(BaseModel):
    name: Line
    email: Email
    role: Literal["owner", "member"] = "member"
    active: bool = True
    password: Password | None = None


class RoutineIn(BaseModel):
    prompt: Needed
    every_hours: int = Field(24, ge=1, le=24 * 31)
    enabled: bool = True


def save(c, me, table, row_id, data):
    """Create or update a row and record who changed which field. Table and column names come from code only."""
    label = data.get("name") or f"{table[:-1]} {row_id or ''}".strip()
    if row_id is None:
        row_id = c.execute(f"INSERT INTO {table}({','.join(data)}) VALUES({','.join('?' * len(data))})", list(data.values())).lastrowid
        core.log(c, me["id"], f"added {table[:-1]}", label)
        return row_id
    old = c.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if not old:
        raise HTTPException(404, "That no longer exists.")
    changed = {k: v for k, v in data.items() if old[k] != v}
    if changed:
        c.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in changed)} WHERE id=?", [*changed.values(), row_id])
        hidden = {"pw", "webhook_url", "next_run"}  # the record is visible to every member
        core.log(c, me["id"], f"changed {table[:-1]}", label,
                 "\n".join(f"{k}: changed" if k in hidden else f"{k}: {old[k]} \u2192 {v}" for k, v in changed.items()))
    return row_id


def upsert_routes(path, table, schema):
    def write(d, me, row_id=None):
        with core.tx() as c:
            return {"id": save(c, me, table, row_id, d.model_dump())}

    def create(d: schema, me: Owner):
        return write(d, me)

    def update(row_id: int, d: schema, me: Owner):
        return write(d, me, row_id)

    app.post(path)(create)
    app.put(path + "/{row_id}")(update)


upsert_routes("/api/clients", "clients", ClientIn)
upsert_routes("/api/assistants", "assistants", AssistantIn)


@app.post("/api/models")
def add_model(d: ModelIn, me: Owner):
    return put_model(None, d, me)


@app.put("/api/models/{row_id}")
def put_model(row_id: int | None, d: ModelIn, me: Owner):
    if d.kind == "openai" and not d.base_url:
        raise HTTPException(422, "Enter the model's web address.")
    with core.tx() as c:
        saved = save(c, me, "models", row_id, d.model_dump())
        core.wake(c)
    return {"id": saved}


@app.post("/api/wake")
def wake(me: Member):
    with core.tx() as c:
        core.wake(c)
        core.log(c, me["id"], "asked to try again now", "waiting work")
    return {}


@app.post("/api/members")
def add_member(d: MemberIn, me: Owner):
    return write_member(None, d, me)


@app.put("/api/members/{row_id}")
def write_member(row_id: int | None, d: MemberIn, me: Owner):
    data = d.model_dump(exclude={"password"})
    if d.password:
        data["pw"] = hash_pw(d.password)
    elif row_id is None:
        raise HTTPException(422, "Set a password of at least 8 characters.")
    if row_id == me["id"] and (d.role != "owner" or not d.active):
        raise HTTPException(409, "You cannot remove your own owner access.")
    with core.tx() as c:
        try:
            saved = save(c, me, "members", row_id, data)
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Someone already uses that email.")
        if row_id and (d.password or not d.active):
            c.execute("DELETE FROM sessions WHERE member_id=?", (row_id,))
    return {"id": saved}


class LibraryIn(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500000)]


@app.post("/api/clients/{client_id}/library")
def import_posts(client_id: int, d: LibraryIn, me: Member):
    posts = [p.strip() for p in d.text.replace("\r\n", "\n").split("\n---\n") if p.strip()]
    with core.tx() as c:
        cl = c.execute("SELECT name FROM clients WHERE id=?", (client_id,)).fetchone()
        if not cl:
            raise HTTPException(404, "That client no longer exists.")
        c.executemany("INSERT INTO library(client_id,body) VALUES(?,?)", [(client_id, p) for p in posts])
        core.log(c, me["id"], "imported earlier posts", cl["name"], f"{len(posts)} post(s)")
    return {"added": len(posts)}


# ---------- briefs ----------
class BriefIn(BaseModel):
    title: Line
    client_id: int
    assistant_id: int


class MessageIn(BaseModel):
    body: Needed


class AutoIn(BaseModel):
    on: bool


class ApproveIn(BaseModel):
    text: str
    override: bool = False


class ProofIn(BaseModel):
    text: Needed


class ResolveIn(BaseModel):
    published: bool


def need_brief(c, brief_id):
    b = c.execute("SELECT * FROM briefs WHERE id=?", (brief_id,)).fetchone()
    if not b:
        raise HTTPException(404, "That chat no longer exists.")
    return b


@app.get("/api/state")
def state(me: Member):
    def rows(sql):
        return [dict(r) for r in c.execute(sql)]
    with core.tx() as c:
        out = {
            "me": {k: me[k] for k in ("id", "name", "role")},
            "members": rows("SELECT id,name,email,role,active FROM members ORDER BY name"),
            "clients": rows("SELECT c.*, (SELECT count(*) FROM library WHERE client_id=c.id) imported FROM clients c ORDER BY name"),
            "assistants": rows("SELECT * FROM assistants ORDER BY name"),
            "models": rows("SELECT * FROM models ORDER BY position,id"),
            "briefs": rows("""SELECT b.*, (SELECT count(*) FROM proofs WHERE brief_id=b.id AND state IN ('pending','unknown')) open,
                (SELECT state FROM jobs WHERE brief_id=b.id ORDER BY id DESC LIMIT 1) job FROM briefs b ORDER BY id DESC"""),
        }
    if me["role"] != "owner":  # publishing addresses usually contain a secret
        for cl in out["clients"]:
            cl["webhook_url"] = ""
    return out


@app.post("/api/briefs")
def add_brief(d: BriefIn, me: Member):
    with core.tx() as c:
        try:
            bid = c.execute("INSERT INTO briefs(title,client_id,assistant_id) VALUES(?,?,?)", (d.title, d.client_id, d.assistant_id)).lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(422, "Choose a client and an assistant.")
        core.log(c, me["id"], "started a chat", d.title)
    return {"id": bid}


@app.get("/api/briefs/{brief_id}")
def get_brief(brief_id: int, me: Member):
    with core.tx() as c:
        b = dict(need_brief(c, brief_id))
        many = lambda sql: [dict(r) for r in c.execute(sql, (brief_id,))]
        b["messages"] = many("SELECT * FROM messages WHERE brief_id=? ORDER BY id")
        b["proofs"] = many("SELECT p.*, m.name decided_name FROM proofs p LEFT JOIN members m ON m.id=p.decided_by WHERE brief_id=? ORDER BY p.id DESC")
        b["routines"] = many("SELECT * FROM routines WHERE brief_id=? ORDER BY id")
        b["job"] = next(iter(many("SELECT * FROM jobs WHERE brief_id=? ORDER BY id DESC LIMIT 1")), None)
    b["similar_limit"] = core.SIMILAR_LIMIT
    return b


@app.post("/api/briefs/{brief_id}/messages")
def add_message(brief_id: int, d: MessageIn, me: Member):
    with core.tx() as c:
        b = need_brief(c, brief_id)
        core.enqueue(c, brief_id, me["name"], d.body)
        core.log(c, me["id"], "sent a message", b["title"], d.body)
    return {}


@app.post("/api/briefs/{brief_id}/retry")
def retry(brief_id: int, me: Member):
    with core.tx() as c:
        c.execute("UPDATE jobs SET state='queued', run_after=0 WHERE state='failed' AND id=(SELECT max(id) FROM jobs WHERE brief_id=?)", (brief_id,))
    return {}


@app.put("/api/briefs/{brief_id}/auto")
def set_auto(brief_id: int, d: AutoIn, me: Member):
    with core.tx() as c:
        b = need_brief(c, brief_id)
        c.execute("UPDATE briefs SET auto_by=? WHERE id=?", (me["id"] if d.on else None, brief_id))
        core.log(c, me["id"], "turned approval off" if d.on else "turned approval on", b["title"])
    return {}


@app.post("/api/briefs/{brief_id}/routines")
def add_routine(brief_id: int, d: RoutineIn, me: Member):
    with core.tx() as c:
        need_brief(c, brief_id)
        rid = save(c, me, "routines", None, d.model_dump() | {"brief_id": brief_id, "member_id": me["id"], "next_run": time.time() + d.every_hours * 3600})
    return {"id": rid}


@app.put("/api/routines/{row_id}")
def put_routine(row_id: int, d: RoutineIn, me: Member):
    with core.tx() as c:
        save(c, me, "routines", row_id, d.model_dump() | {"next_run": time.time() + d.every_hours * 3600})
    return {}


# ---------- proofs ----------
@app.post("/api/proofs/{proof_id}/approve")
def approve(proof_id: int, d: ApproveIn, me: Member):
    try:
        return {"state": core.publish(proof_id, me["id"], d.text, d.override)}
    except core.Held as e:
        raise HTTPException(409, str(e))


def pending(c, proof_id, wanted="pending"):
    p = c.execute("SELECT * FROM proofs WHERE id=? AND state=?", (proof_id, wanted)).fetchone()
    if not p:
        raise HTTPException(409, "This proof has already been handled.")
    return p


@app.put("/api/proofs/{proof_id}")
def edit_proof(proof_id: int, d: ProofIn, me: Member):
    with core.tx() as c:
        p = pending(c, proof_id)
        score, match = core.closest(c, p["client_id"], d.text, proof_id)
        c.execute("UPDATE proofs SET body=?, score=?, match=?, note='' WHERE id=?", (d.text, score, match, proof_id))
        core.log(c, me["id"], "edited", f"proof {proof_id}", f"Before:\n{p['body']}\n\nAfter:\n{d.text}")
    return {}


@app.post("/api/proofs/{proof_id}/reject")
def reject(proof_id: int, me: Member):
    with core.tx() as c:
        p = pending(c, proof_id)
        c.execute("UPDATE proofs SET state='rejected', decided_by=?, decided_at=? WHERE id=?", (me["id"], time.time(), proof_id))
        core.log(c, me["id"], "rejected", f"proof {proof_id}", p["body"])
    return {}


@app.post("/api/proofs/{proof_id}/resolve")
def resolve(proof_id: int, d: ResolveIn, me: Member):
    """A person has looked at the channel and says whether the post went out."""
    with core.tx() as c:
        pending(c, proof_id, "unknown")
        c.execute("UPDATE proofs SET state=?, note='' WHERE id=?", ("published" if d.published else "pending", proof_id))
        core.log(c, me["id"], "confirmed it was published" if d.published else "confirmed it was not published", f"proof {proof_id}")
    return {}


# ---------- record ----------
def commits():
    try:
        out = subprocess.run(["git", "-C", REPO, "log", "-n", "300", "--format=%h%x1f%an%x1f%ae%x1f%at%x1f%s"],
                             capture_output=True, text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [dict(zip(("hash", "author", "email", "at", "subject"), l.split("\x1f"))) for l in out.splitlines()]


@app.get("/api/record")
def record(me: Member, member_id: int | None = None):
    with core.tx() as c:
        people = [dict(r) for r in c.execute("""SELECT m.id, m.name, m.email, count(e.id) changes,
            coalesce(sum(e.action LIKE 'approved%'),0) approved FROM members m LEFT JOIN events e ON e.member_id=m.id GROUP BY m.id ORDER BY m.name""")]
        where, args = ("WHERE e.member_id=?", (member_id,)) if member_id else ("", ())
        items = [dict(r) for r in c.execute(f"""SELECT e.at, e.action, e.target, e.detail, m.name who FROM events e
            LEFT JOIN members m ON m.id=e.member_id {where} ORDER BY e.id DESC LIMIT 300""", args)]
    by_email = {p["email"]: p for p in people}
    found = commits()
    for p in people:
        p["commits"] = sum(k["email"].lower() == p["email"] for k in found)
    for k in found:
        who = by_email.get(k["email"].lower())
        if member_id and (not who or who["id"] != member_id):
            continue
        items.append({"at": float(k["at"]), "action": "committed", "target": k["hash"], "detail": k["subject"], "who": who["name"] if who else k["author"]})
    return {"people": people, "items": sorted(items, key=lambda i: -i["at"])[:300]}


@app.get("/")
def index():
    return FileResponse(os.path.join(HERE, "static", "index.html"))


app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
