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

- **Assistants:** 32 ready-made roles, or describe your own job. Each has memory, skills, routines, approval settings and its own order of models.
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
| Approvals per assistant | Hiring or adding an assistant asks which kinds of work need approval: posts, connected apps, websites, handbook pages, routines, hiring. Change it later under Edit. Everything needs approval until someone says otherwise, and a choice stops counting when the member who made it can no longer sign in. |
| Model shift | Each assistant can have its own order, such as Claude then ChatGPT, or Gemini then Claude. Without one it follows the order in Setup. When a model reports a limit, the next takes over. An assistant with its own order uses only the models in it. |
| Restart after a limit reset | When every model is out, the task waits until the earliest reset and then carries on by itself with its chat, results so far and the original request. This survives restarting Proofdesk. |
| Member-wise record | Tasks, approvals, declines, changes, edits (before and after) and git commits, per member, with a filter for each. Commits match by email. |

Claude's session and weekly limits cover every Claude model, so add a model from another provider if you want work to continue through them. Ollama is free and runs on your own computer: web address `http://localhost:11434/v1`.

## Publishing

Give a client a webhook address. Proofdesk sends `{"id", "client", "text"}` as JSON with an `Idempotency-Key` header. Without an address, approved posts are marked ready to copy.

If a connection drops halfway, Proofdesk does not send again. It asks a person to check the channel.

## Use it from another assistant app (MCP)

Proofdesk is an MCP server at `/mcp` (streamable HTTP, `Authorization: Bearer <key>`). It is off until you set `PROOFDESK_MCP_KEY`. It has three tools:

- `check_similarity`: compares a draft with a client's earlier, approved and waiting posts. 60% or more is too similar.
- `save_published_post`: keeps a published post, so later drafts are compared with it. It can add posts, not change, delete or publish them. The same text is kept once.
- `read_record`: tasks, approvals, changes and commits, member by member. It can be filtered by person and kind. Email addresses of members are left out of the people list.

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

## Record what happens in Rerun

Rerun's outgoing webhooks can report approvals and tasks to Proofdesk, which adds them to the record under each person's name. Proofdesk checks the signature on every event and keeps each event once.

1. Add `RERUN_WEBHOOKS_PRIVATE_URLS=on` to Rerun's `.env` and start its containers again. It lets every admin of that Rerun send webhooks to addresses on your network.
2. In Rerun, open **Settings**, **API & MCP**, **Webhooks**, **New webhook**. URL: `http://host.docker.internal:8000/rerun-events`. Choose the approval, question, run, coworker and member events.
3. Copy the **Signing secret** into the environment variable `PROOFDESK_RERUN_SECRET` and restart Proofdesk.

Rerun names a person when they answer an approval, and gives only an id when they start a task. Until someone has answered once, their tasks show as "A member (Rerun)". Rerun does not say who stopped a task or changed a coworker. It tries again for about two hours when Proofdesk is closed; later events are lost.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Where it listens |
| `PROOFDESK_DB` | `proofdesk.db` | Database file. Back this up. |
| `PROOFDESK_ALLOW_PRIVATE` | off | Set to `1` to let assistants open addresses on your own network |
| `PROOFDESK_MCP_KEY` | off | Key of 32 characters or more that lets another app use `/mcp` |
| `PROOFDESK_RERUN_SECRET` | off | Signing secret of the Rerun webhook that sends events to `/rerun-events` |
| `PROOFDESK_REPO` | this folder | Git repository whose commits appear in the record |

## Before you put it online

- Create the owner account first. The first visitor to an empty workspace becomes its owner.
- Put it behind HTTPS and run one process only.
- Clients, apps and shared records are visible to every member. Only assistants, chats, pages, tables and files follow teams.
- Anyone who can send a trigger can influence that chat. Do not switch approval off for assistants or chats that read web pages, mail or triggers from strangers.
- For a second, fully separate workspace, run another copy with its own `PROOFDESK_DB` and folder.
- A personal Claude plan is for your own use. Use API keys for a service you sell.

## Test

```bash
.venv/bin/python -m pytest
```
