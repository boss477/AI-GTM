# AI-GTM

**Turn seeded market signals into human-approved GTM work in one local command.**

![The real approval workbench: three fixture agents, explicit approval, local output and audit trail](docs/images/approval-gate.png)

[![CI](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml/badge.svg)](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml)
[![Coverage](docs/images/coverage.svg)](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml)
[![MIT license](docs/images/license.svg)](LICENSE)
[![Python 3.10+](docs/images/python.svg)](pyproject.toml)
[![Docker](docs/images/docker.svg)](Dockerfile)
[![PRs welcome](docs/images/prs.svg)](CONTRIBUTING.md)
[![Last commit](docs/images/last-commit.svg)](https://github.com/boss477/AI-GTM/commits/main)
[![Ruff](docs/images/ruff.svg)](https://docs.astral.sh/ruff/)

## See the gate in 30 seconds

![30-second recording of actual browser states: inspect input, approve, execute, download the invoice and inspect the audit log](docs/images/approval-flow.gif)

[Project page with the same demo and screenshots](https://boss477.github.io/AI-GTM/).
The demo uses deterministic fixture adapters for the hunter and strategist, plus a real PDF generator.
The original Agno / LangGraph integrations are retained under [examples/](examples/README.md).
No API keys, model download, Supabase account, or `.env` setup is needed.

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
The dashboard, hunter, invoice system and strategist run together in one process, sharing one queue.

1. Inspect any seeded plan's input. There are three synthetic leads with intent scores 9, 7 and 4.
2. Click **Approve plan**. Execution is still a separate action.
3. Click **Execute locally**. See ranked leads, an evidence-based strategy draft, or a downloadable
   synthetic USD 250 invoice PDF. Every transition appears in the decision trail.
4. Propose another fixture plan to repeat. No email, outreach, payment or database API call is sent.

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
`GTM_DATA_DIR` and `GTM_HOST` are optional process-environment overrides. No `.env` is loaded.
Keep the demo on localhost: it has no authentication or verified reviewer identities.

## How approval is enforced

```mermaid
flowchart LR
    F[Seeded fixture inputs] --> H[Hunter / Strategist / Invoice adapters]
    H --> P[Proposed plan + immutable input snapshot]
    P --> A[Explicit human approval]
    A --> E[Execute once in SQLite transaction]
    E --> O[Local lead ranking / strategy / PDF bytes]
    P -.-> L[Ordered append-only audit table]
    A -.-> L
    E -.-> L
    B[Premature or repeated execution] --> X[409 blocked + audit event]
    X -.-> L
```

Every agent uses the same `Queue.transition` boundary. Execution before approval returns 409 and
writes a blocked event. Concurrent requests cannot execute twice. Approval cannot replace the saved
input. A failed plan is recorded as failed and needs a new proposal and approval to retry.
PDF bytes and results commit with the execution audit event; no external effect needs rolling back.

API: `GET /health`, `GET /api/state`, `POST /api/plans` with `{"kind":"hunter"}` (also `strategist`
or `invoice`), `POST /api/plans/<id>/approve`, `POST /api/plans/<id>/execute`, and
`GET /api/plans/<id>/invoice.pdf`. POSTs require the dashboard session cookie and the
`X-CSRF-Token` from its `csrf-token` meta element. Transition POSTs take no body.
There is no arbitrary tool, shell command or payload execution endpoint.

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
input (SHA-256) for 24 hours. Changing `GTM_SEND_MODE` never turns a dry-run approval into a send.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GTM_SEND_MODE` | `dry_run` | `live` allows real sends |
| `GTM_RECIPIENT_ALLOWLIST` | empty | Live recipients, e.g. `me@co.example,@co.example`. Empty blocks all; `*` allows all |
| `GTM_DAILY_SEND_CAP` | `20` | Messages per rolling 24 hours |
| `GTM_KILL_SWITCH` | off | `1` blocks all outbox work; the dashboard cannot override it |
| `GTM_APPROVAL_TTL_MINUTES` | `1440` | How long an approval lasts |

### Enrichment

**Enrich** asks providers in order (a waterfall). The first confident answer for each field wins and
later providers fill gaps. Every value keeps its source, date and confidence. The default providers
are offline fixtures. Live lookups send lead data to a third party, so they also need approval.

| Variable | Meaning |
| --- | --- |
| `GTM_LEADS_FILE` | Your own leads: CSV or JSON with `company`, `email`, `signal` |
| `GTM_ENRICHMENT_PROVIDERS` | Order to try, e.g. `hunter,clay`. Empty uses fixtures |
| `HUNTER_API_KEY` | Hunter combined person and company lookup |
| `CLAY_WEBHOOK_URL`, `CLAY_WEBHOOK_TOKEN` | A Clay table's webhook source |
| `GTM_ENRICHMENT_BUDGET_USD`, `GTM_LOOKUP_COST_USD` | Stop when estimated spend reaches the budget (1.00). Set the cost per lookup (0.05) to match your plan |

Clay fills tables asynchronously: the webhook only queues rows. When the table is finished, export it
and run `python -m gtm import-clay export.csv`, then approve the import in the dashboard. Column
names should match the field names, such as `industry`, `employees` and `contact_title`.

### From lead to message

1. **Enrich** fills in company and contact details.
2. **Rank leads** scores each lead against your ideal customer profile. Every point has a reason,
   missing data earns nothing, and disqualified leads sink to the bottom.
3. **Draft outreach** writes a three-step sequence for each good fit. A sentence is either copy you
   approved or a word-for-word quote from saved evidence; invented numbers and names are rejected.
4. **Prepare message** turns one draft into a plan. You can edit it, which shows what changed and
   needs a fresh approval. Then approve and execute it: a dry run by default.
5. **Record what happened.** Replies and meetings are counted by signal type, and an unsubscribe or
   bounce suppresses the address.

**Teardown** compares competitors from dated, sourced notes and exports Markdown.

Copy a file from `gtm/fixtures/`, edit it and point to it with `GTM_ICP_FILE` (weights, industries,
size, countries), `GTM_OFFER_FILE` (approved sentences) or `GTM_MARKET_FILE` (competitor notes).
If a model endpoint is configured it writes the drafts, under the same evidence rules, and falls
back to the template when a draft breaks them. The model never sees the recipient's address.

`python -m gtm eval` measures injection detection, strategy grading and draft traceability offline.
[Current results](docs/EVALS.md) include the cases it gets wrong, and CI fails if they get worse.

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
```

The suite covers approval bypass, replay, concurrency, failure, immutable input/audit rows,
case-insensitive lead scoring, readable PDF contents/totals and API routes. All tests run offline
with socket connections blocked. Coverage must stay at least **90%**; the badge is generated from
`coverage.xml` and CI rejects a stale number. The single [CI workflow](.github/workflows/ci.yml)
runs Ruff, strict mypy over all supported agent/app code in `gtm/`, pytest on Python 3.10 and 3.12,
a tracked-tree credential scan, Docker build and an HTTP smoke test against the running container.
Coverage XML is uploaded with each run. Pages deploys after those checks pass.

[Contributing and media regeneration](CONTRIBUTING.md) · [Security policy](SECURITY.md)

## What this deliberately does not do

- No live web research, LLM inference, email delivery, Telegram messaging, CRM writes or payments.
- No autonomous approval, authenticated multi-user review, hosted backend or production deployment.
- No protection from the machine owner: the hash chain exposes edits, but someone with file access
  can rebuild the whole chain. Only a head hash saved elsewhere catches that.
- No claim that archived live integrations are guarded or tested by the demo suite. Their former
  import-time scratch scripts are now opt-in `manual_*.py` probes under `examples/`.

**Security work still required:** the published branch history was rewritten and a fresh mirror of
all public branch heads passes the credential heuristic scan. Issuer-side rotation remains
unverified, and GitHub pull-request refs/cached views still need owner-coordinated cleanup; see
[SECURITY.md](SECURITY.md). A clean branch history does not revoke old credentials.
