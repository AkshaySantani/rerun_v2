# Proofdesk

A team of AI assistants for a business. Each one has a job, a memory, skills and its own browser. They work alone, hand work to each other, and stop when a person should decide.

An original product with its own code, name and design. It contains no Rerun code or artwork.

## Run it

You need Python 3.12 or newer. To use a Claude plan, install Claude Code and sign in by running `claude` once.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
.venv/bin/python app.py
```

The third line installs the assistants' browser. Skip it if you do not need one.

Open http://127.0.0.1:8000 and create the owner account. On Windows use `.venv\Scripts\` in place of `.venv/bin/`.

Then talk to the Team Lead, or hire someone from Assistants.

## What it does

- **Assistants:** 32 ready-made roles, or describe your own job. Each has memory, skills, routines and a preferred model.
- **Team Lead:** learns the business, hires, hands out work and reports back. Give it a daily routine for check-ins.
- **Working together:** assistants hand tasks over and get the answer back.
- **Browser:** each assistant has its own, stays signed in, and you can watch or take over. Assistants cannot type into password boxes.
- **Inbox:** every approval, question and post waiting for a person, across all chats.
- **Handbook, tables, files:** shared knowledge with page history, website import, .zip and CSV import.
- **Apps:** any web API that takes a key, and any MCP server that speaks streamable HTTP.
- **Routines:** by weekday and time, every so many hours, on the last day of the month, or when another app calls.
- **Teams:** limit a member to certain teams. Owners see everything.
- **Models:** Claude plan, ChatGPT plan through Codex, or any service with an OpenAI-style API.
- **Your brand:** your own name and colour. It installs to a phone or desktop from the browser menu.
- **Voice:** speak a message, in browsers that support it.

### The five extra features

| Feature | How it works |
|---|---|
| Similarity check before posting | Every proof is compared with that client's published, waiting and imported posts, when written and again when published. 60% or more needs "Publish anyway". |
| Do not ask for approval in this chat | A switch on each chat, off by default. App changes and browser clicks also run without asking. Similar posts, posts over the daily limit and questions still stop. |
| Model shift | Models are tried in the order set in Setup. When one reports a limit, the next takes over. |
| Restart after a limit reset | When every model is out, the work waits until the earliest reset and then runs. This survives restarting Proofdesk. |
| Member-wise record | Changes, edits (before and after), approvals and git commits, per member. Commits match by email. |

Claude's session and weekly limits cover every Claude model, so add a model from another provider if you want work to continue through them. Ollama is free and runs on your own computer: web address `http://localhost:11434/v1`.

## Publishing

Give a client a webhook address. Proofdesk sends `{"id", "client", "text"}` as JSON with an `Idempotency-Key` header. Without an address, approved posts are marked ready to copy.

If a connection drops halfway, Proofdesk does not send again. It asks a person to check the channel.

## Use it from another assistant app (MCP)

Proofdesk is an MCP server at `/mcp` (streamable HTTP, `Authorization: Bearer <key>`). It is off until you set `PROOFDESK_MCP_KEY`. It has three tools:

- `check_similarity`: compares a draft with a client's earlier, approved and waiting posts. 60% or more is too similar.
- `save_published_post`: keeps a published post, so later drafts are compared with it. It can add posts, not change, delete or publish them. The same text is kept once.
- `read_record`: who changed what, member by member, with commits. Email addresses of members are left out of the people list.

The key opens the record of every team and the text of every client's posts, and the other app passes what it reads to its own model. Give the key only to apps you trust with that.

For Rerun in Docker on Windows, make a key and start Proofdesk in PowerShell:

```powershell
$key = -join (1..2 | ForEach-Object { [guid]::NewGuid().ToString('N') })
[Environment]::SetEnvironmentVariable('PROOFDESK_MCP_KEY', $key, 'User')
$env:PROOFDESK_MCP_KEY = $key
$key | Set-Clipboard
.venv\Scripts\python app.py
```

In Rerun, open **Vault & Apps**, **Custom**, **MCP server**. Address: `http://host.docker.internal:8000/mcp`. Paste the key under **API key**, leave it on **Bearer**, click **Add server**, then switch it on for a coworker.

To check the connection from Rerun's container, run `docker exec rerun-engine-1 curl -s -X POST http://host.docker.internal:8000/mcp`. "Wrong or missing API key" means it gets through. If nothing answers, start Proofdesk with `HOST` set to `0.0.0.0`. That also opens it to other devices on your network, so keep Windows Firewall set to private networks only.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Where it listens |
| `PROOFDESK_DB` | `proofdesk.db` | Database file. Back this up. |
| `PROOFDESK_ALLOW_PRIVATE` | off | Set to `1` to let assistants open addresses on your own network |
| `PROOFDESK_MCP_KEY` | off | Key of 32 characters or more that lets another app use `/mcp` |
| `PROOFDESK_REPO` | this folder | Git repository whose commits appear in the record |

## Before you put it online

- Create the owner account first. The first visitor to an empty workspace becomes its owner.
- Put it behind HTTPS and run one process only.
- Clients, apps and shared records are visible to every member. Only assistants, chats, pages, tables and files follow teams.
- Anyone who can send a trigger can influence that chat. Do not switch approval off in chats that read web pages, mail or triggers from strangers.
- For a second, fully separate workspace, run another copy with its own `PROOFDESK_DB` and folder.
- A personal Claude plan is for your own use. Use API keys for a service you sell.

## Test

```bash
.venv/bin/python -m pytest
```
