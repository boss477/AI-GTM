# AI-GTM

**Find good leads, write outreach you can back up, and send nothing until a person says yes.**

![The approval workbench: enriched leads, outreach drafts with evidence, an edited message and a blocked prompt injection](docs/images/approval-gate.png)

[![CI](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml/badge.svg)](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml)
[![Coverage](docs/images/coverage.svg)](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml)
[![License: MIT + No Claude](docs/images/license.svg)](LICENSE)
[![Python 3.10+](docs/images/python.svg)](pyproject.toml)
[![Docker](docs/images/docker.svg)](Dockerfile)
[![PRs welcome](docs/images/prs.svg)](CONTRIBUTING.md)
[![Last commit](docs/images/last-commit.svg)](https://github.com/boss477/AI-GTM/commits/main)
[![Ruff](docs/images/ruff.svg)](https://docs.astral.sh/ruff/)

- **Approval is enforced in code.** One queue guards every agent. An approval covers one exact input,
  expires, and cannot be reused.
- **Claims have sources.** Each draft quotes saved evidence with its source and confidence, and its date when known.
- **Hostile text is expected.** Leads and web data are screened for prompt injection, and models that
  read them have no tools.
- **Offline by default.** The demo needs no keys and sends nothing. Live services are opt-in.

## See it in 30 seconds

![30-second recording: a poisoned lead is blocked, leads are enriched and ranked, a draft is edited, approved and dry-run, and the audit trail records each step](docs/images/approval-flow.gif)

[Project page](https://boss477.github.io/AI-GTM/) · [Eval results](docs/EVALS.md) · [Threat model](SECURITY.md#threat-model-untrusted-text)

## Run it

Prerequisites: **Git and Docker with Compose v2**, running Linux containers. Internet is needed for
the initial image/dependency build; the running demo makes no external calls. Allow port 5000.

```sh
git clone https://github.com/boss477/AI-GTM.git
cd AI-GTM
docker compose up --build
```

Once cloned, **`make demo`** runs the same command (Make is optional). Open
**[http://localhost:5000](http://localhost:5000)** when the container is healthy.
Everything runs in one process with one queue.

1. Click **Try to hack it**. A lead carrying a prompt injection is blocked before any agent reads it.
2. Propose **Enrich**, then **Rank leads**, then **Draft outreach**. Approve and execute each one.
3. On a draft, click **Prepare gmail**. Check the evidence, edit the text if you like, then approve
   and execute it. The dry run shows exactly what would have been sent.
4. The three seeded plans (hunter, strategist and an invoice PDF) work the same way.

State survives restarts in a Docker volume. Stop with `Ctrl+C`; restart with the same command.
For a **fresh synthetic demo only**, run `docker compose down -v`, then start again. This removes
that Compose project's demo volume. If port 5000 is busy, stop the other local service first.
First build time depends on network speed; after the image is cached, startup is a few seconds.

Without Docker (Python **3.10+**):

```sh
python -m venv .venv
# Activate: source .venv/bin/activate (POSIX), .venv\Scripts\Activate.ps1 (PowerShell)
python -m pip install -e .
python -m gtm
```

This binds to 127.0.0.1:5000 and persists state in `.demo/queue.sqlite3`.
Settings come from the process environment; no `.env` file is loaded. [.env.example](.env.example)
lists them all.
Keep the demo on localhost: it has no authentication or verified reviewer identities.

## How it fits together

```mermaid
flowchart TB
    subgraph sources[Untrusted sources]
        L[Lead file or fixtures]
        E[Hunter / OpenGTM / Clay / fixtures]
        M[Competitor notes]
    end
    sources --> G[Guard: normalize, scan, block]
    G -- flagged --> X[blocked: possible prompt injection]
    G -- clean --> P[Plan with an immutable input snapshot]
    P --> A{Human approval of that exact input}
    A -- local work --> T[One SQLite transaction:<br>score, teardown, strategy, PDF]
    A -- outside work --> O[Outbox: safety checks, intent, call, result]
    O --> N[Enrichment and drafts]
    N --> P
    O -- dry run by default --> D[Recorded, not sent]
    O -- live, opt-in --> C[Composio MCP: Gmail, Slack, HubSpot]
    P & A & T & O & X -.-> H[(Hash-chained audit log)]
```

## How approval is enforced

Every agent uses the same `Queue.transition` boundary. Execution before approval returns 409 and
writes a blocked event. Concurrent requests cannot execute twice. Approval cannot replace the saved
input. A failed plan is recorded as failed and needs a new proposal and approval to retry.
PDF bytes and results commit with the execution audit event; no external effect needs rolling back.

<details><summary>HTTP API</summary>

Every POST needs the dashboard session cookie and the `X-CSRF-Token` from its `csrf-token` meta
element. Bodies are JSON with a strict schema.

| Request | Body |
| --- | --- |
| `GET /health`, `GET /api/state` | |
| `POST /api/plans` | `{"kind": "hunter"}`, or `strategist`, `invoice`, `enrich`, `icp`, `outreach`, `teardown`, `message`, `attack` |
| `POST /api/plans/<id>/approve`, `/execute` | none |
| `POST /api/plans/<id>/reject` | `{"reason": "..."}` |
| `POST /api/plans/<id>/messages` | `{"lead": 0, "step": 0, "connector": "gmail"}` |
| `POST /api/plans/<id>/revise` | `{"subject": "...", "body": "..."}` |
| `POST /api/plans/<id>/resolve` | `{"delivered": true}` |
| `POST /api/plans/<id>/outcome` | `{"outcome": "replied"}`, or `meeting`, `bounced`, `unsubscribed` |
| `POST /api/controls` | `{"paused": true}` |
| `POST /api/suppressions`, `/api/suppressions/remove` | `{"address": "...", "reason": "..."}`; remove takes only `address` |
| `GET /api/plans/<id>/invoice.pdf`, `/report.md` | |

There is no endpoint for an arbitrary tool, shell command or recipient.

</details>

### Work that leaves the machine

A database rollback cannot unsend an email, so messages use an outbox instead of one transaction:

```mermaid
flowchart LR
    A[Approved plan] --> C{Digest, expiry, kill switch,<br>suppression, allowlist, cap}
    C -- refused --> B[409 + audit event]
    C -- passed --> I[Commit intent]
    I --> S[Send with no lock held]
    S --> R[Commit result]
    S -- timeout or crash --> U[outcome_unknown]
    U --> H[A person checks the provider and settles it]
```

Sending is **dry-run by default** and never retried automatically. An approval covers one exact
input (SHA-256) for 24 hours by default. Changing `GTM_SEND_MODE` never turns a dry-run approval into a send.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GTM_SEND_MODE` | `dry_run` | `live` allows real sends |
| `GTM_RECIPIENT_ALLOWLIST` | empty | Live recipients, e.g. `me@co.example,@co.example`. Empty blocks all; `*` allows all |
| `GTM_DAILY_SEND_CAP` | `20` | Messages per rolling 24 hours |
| `GTM_KILL_SWITCH` | off | `1` blocks all outbox work; the dashboard cannot override it |
| `GTM_APPROVAL_TTL_MINUTES` | `1440` | How long an approval lasts |

### Connectors

| Connector | Composio tool | What it does |
| --- | --- | --- |
| `gmail` | `GMAIL_SEND_EMAIL` | Emails the lead |
| `slack` | `SLACK_SEND_MESSAGE` | Tells your team in `GTM_SLACK_CHANNEL` |
| `hubspot` | `HUBSPOT_CREATE_CONTACT` | Adds the lead to the CRM |

To send for real:

1. In [Composio](https://docs.composio.dev/docs/sessions-via-mcp), connect your accounts and create a
   session limited to the tools above. Use the direct-tools preset so they are listed by name:

   ```sh
   curl -s https://backend.composio.dev/api/v3.1/tool_router/session \
     -H "x-api-key: $COMPOSIO_API_KEY" -H "Content-Type: application/json" -d '{
       "user_id": "me", "toolkits": {"enable": ["gmail", "slack", "hubspot"]},
       "tools": {"gmail": {"enable": ["GMAIL_SEND_EMAIL"]},
                 "slack": {"enable": ["SLACK_SEND_MESSAGE"]},
                 "hubspot": {"enable": ["HUBSPOT_CREATE_CONTACT"]}},
       "manage_connections": {"enable": false}, "workbench": {"enable": false},
       "preload": {"tools": "all"}, "search": {"enable": false},
       "execute": {"enable_multi_execute": false}}'
   ```

2. Set `COMPOSIO_API_KEY` and `COMPOSIO_MCP_URL` (the session's MCP URL).
   `COMPOSIO_ACCOUNT` is a label shown to the reviewer.
3. Set `GTM_RECIPIENT_ALLOWLIST` to your own address, and add the Slack channel if you use it.
4. Set `GTM_SEND_MODE=live`, restart, and send yourself one message before widening the list.

Before each send, the tool's input names and types are checked. If they no longer fit, the plan
fails and nothing is sent. LinkedIn is left out on purpose because automated messaging risks account restrictions.
`GTM_CONNECTORS` limits which connectors are available.

> The connectors, Hunter, OpenGTM, Clay and the model endpoint are tested against stubbed responses, not live
> accounts. Treat your first live run as a test.

### Enrichment

**Enrich** asks providers in order (a waterfall). The first confident answer for each field wins and
later providers fill gaps. Every value keeps its source, date and confidence. The default providers
are offline fixtures. Live lookups send lead data to a third party, so they also need approval.

| Variable | Meaning |
| --- | --- |
| `GTM_LEADS_FILE` | Your own leads: CSV or JSON with `company`, `email`, `signal` |
| `GTM_ENRICHMENT_PROVIDERS` | Order to try, e.g. `hunter,opengtm`. Empty uses fixtures |
| `HUNTER_API_KEY` | Hunter combined person and company lookup |
| `OPENGTM_URL`, `OPENGTM_WORKBOOK_ID`, `OPENGTM_INGEST_TOKEN` | A workbook in your own OpenGTM server |
| `CLAY_WEBHOOK_URL`, `CLAY_WEBHOOK_TOKEN` | A Clay table's webhook source |
| `GTM_ENRICHMENT_BUDGET_USD`, `GTM_LOOKUP_COST_USD` | Stop when estimated spend reaches the budget (1.00). Set the cost per lookup (0.05) to match your plan |

#### OpenGTM, the open-source option

[OpenGTM](https://github.com/debpalash/OpenGTM) is a self-hosted alternative to Clay. It runs as its
own program and this app only calls its API, so its AGPL-3.0 code is not part of this project. The
software is free; any paid data provider you add inside it still charges you.

1. Install it (Docker, about 4 GB of memory) and set `INGEST_API_ENABLED=1` in its `.env`.
2. Create a workbook with **Company**, **Email** (or Work Email) and **Notes** columns, plus the ones to fill, such as
   Website, Industry Tags, Company Size, Contact Person and Contact Title. Notes carries the buying
   signal, so do not overwrite it.
3. [Create an ingest token](https://github.com/debpalash/OpenGTM/blob/main/apps/docs/src/content/docs/guides/ingest-api.md)
   for the workbook. It can only add rows to that one workbook.
4. Set `GTM_ENRICHMENT_PROVIDERS=opengtm` and the three `OPENGTM_` values, then approve and execute
   **Enrich** to queue your leads.
5. Run the workbook in OpenGTM, export it as CSV, run `python -m gtm import-opengtm export.csv`, and
   approve the import in the dashboard.

`OPENGTM_URL` must be `https://`, or `http://localhost:3000` on the same machine. From this app's
container, `localhost` is the container itself, so use the Python setup or an `https://` address.

#### Clay

Clay fills tables asynchronously: the webhook only queues rows. When the table is finished, export it
and run `python -m gtm import-clay export.csv`, then approve the import in the dashboard. Keep the
`company`, `email` and `signal` columns, and name the others after the fields, such as `industry`,
`employees` and `contact_title`.

### From lead to message

1. **Enrich** fills in company and contact details.
2. **Rank leads** scores each lead against your ideal customer profile. Every point has a reason,
   missing data earns nothing, and disqualified leads sink to the bottom.
3. **Draft outreach** writes a three-step sequence for each good fit. A sentence is either copy you
   approved or a word-for-word quote from saved evidence; unsupported numbers and
   capitalized names are rejected.
4. **Prepare message** turns one draft into a plan. You can edit it, which shows what changed and
   needs a fresh approval. Then approve and execute it: a dry run by default.
5. **Record what happened.** Replies and meetings are counted by signal type, and an unsubscribe or
   bounce suppresses the address.

**Teardown** compares competitors from dated, sourced notes and exports Markdown.

Copy a file from `gtm/fixtures/`, edit it and point to it with `GTM_ICP_FILE` (weights, industries,
size, countries), `GTM_OFFER_FILE` (approved sentences) or `GTM_MARKET_FILE` (competitor notes).
Custom files, including `GTM_LEADS_FILE`, need the Python setup; the container cannot see them.
If a model endpoint is configured it writes the drafts, under the same evidence rules, and falls
back to the template when a draft breaks them. Email addresses are removed from what the model sees.

`python -m gtm eval` measures injection detection, strategy grading and draft traceability offline.
[Current results](docs/EVALS.md) include the cases it gets wrong, and CI fails if they are stale or below their limits.

### Untrusted text

Click **Try to hack it** to see a poisoned lead stopped before any agent reads it. Leads, enrichment
and imports are normalized and scanned; a flagged record is removed and logged as
`blocked: possible prompt injection`, and the clean records continue. The threat model, including
what the detector misses, is in [SECURITY.md](SECURITY.md#threat-model-untrusted-text).

`GTM_MODEL_BASE_URL`, `GTM_MODEL_ID` and `GTM_MODEL_API_KEY` optionally add a second, model-based
check on enriched records (and write drafts) through any OpenAI-compatible endpoint, including a
local one.

Audit rows form a hash chain. `python -m gtm verify` checks it without writing to the database.
Save the printed head somewhere else and pass it back with `--head` to detect a removed tail.

## Checks you can reproduce

```sh
python -m pip install -e '.[dev]'
python -m ruff check .
python -m mypy
python -m pytest
python -m gtm eval --check
```

The suite covers approval bypass, replay, concurrency, crashes and timeouts during a send, tampering
with input and audit rows, the injection corpus, unsupported claims, provider and MCP failures, and
the API. All tests run offline
with socket connections blocked. Coverage must stay at least **90%**; the badge is generated from
`coverage.xml` and CI rejects a stale number. The single [CI workflow](.github/workflows/ci.yml)
runs Ruff, strict mypy over `gtm/`, pytest and the evals on Python 3.10 and 3.12,
a tracked-tree credential scan, Docker build and an HTTP smoke test against the running container.
Coverage XML is uploaded with each run. Pages deploys after those checks pass.

[Contributing and media regeneration](CONTRIBUTING.md) · [Security policy](SECURITY.md)

## What this deliberately does not do

- No external call by default, and none without an approved plan. No payments, ever.
- No autonomous approval, automatic retries, scheduled sending or LinkedIn automation.
- No logins or verified reviewer identity. This is a single-user tool for localhost, not a hosted
  service.
- No web crawling. It reads the lead, enrichment and competitor data you give it.
- No promise that injection detection is complete, or that a quoted source is true.
- No protection from the machine owner: the hash chain exposes edits, but someone with file access
  can rebuild the whole chain. Only a head hash saved elsewhere catches that.
- No claim that archived live integrations are guarded or tested by the demo suite. Their former
  import-time scratch scripts are now opt-in `manual_*.py` probes under `examples/`.

**Security work still required:** the published branch history was rewritten and a fresh mirror of
all public branch heads passes the credential heuristic scan. Issuer-side rotation remains
unverified, and GitHub pull-request refs/cached views still need owner-coordinated cleanup; see
[SECURITY.md](SECURITY.md). A clean branch history does not revoke old credentials.

## Optional local Deep Agents research

The existing deterministic fixture teardown can be run independently of the approval queue:

```bash
python -m gtm research-teardown
```

On Python 3.11+ install the research extra and use a trusted local, tool-calling model
already served at 127.0.0.1:11434 (do not use a proxy to a hosted model):

```bash
python -m pip install -e '.[research]'
python -m gtm research-teardown --deep-model YOUR_LOCAL_MODEL_ID
```

This optional loop reads only the bundled fictional market notes through an immutable
in-memory evidence tool. It has no shell, filesystem, delegate, browser, CRM or sending
tools, no persistent memory or checkpointer, and tracing is disabled. Four model calls
maximum; the output must select distinct note IDs with exact quotes and existing criteria.
The original report is retained on invalid results, provider failure or missing SDK.
The added criteria are suggestions for research, not verified semantic matches or market
claims. The local model's quality depends on your own validation. This workflow does not
write to the queue, modify approvals or send anything.
