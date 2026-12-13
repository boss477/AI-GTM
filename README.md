# AI-GTM

**Turn seeded market signals into human-approved GTM work in one local command.**

![The real approval workbench: three fixture agents, explicit approval, local output and audit trail](docs/images/approval-gate.png)

[![CI](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml/badge.svg)](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml)
[![Coverage](docs/images/coverage.svg)](https://github.com/boss477/AI-GTM/actions/workflows/ci.yml)
[![MIT license](https://img.shields.io/github/license/boss477/AI-GTM)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Docker](https://img.shields.io/badge/Docker-demo-2496ED?logo=docker&logoColor=white)](Dockerfile)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)](CONTRIBUTING.md)
[![Last commit](https://img.shields.io/github/last-commit/boss477/AI-GTM)](https://github.com/boss477/AI-GTM/commits/main)
[![Ruff](https://img.shields.io/badge/lint-ruff-D7FF64)](https://docs.astral.sh/ruff/)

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
- No cryptographic audit integrity: SQLite triggers prevent application updates/deletes, but a
  machine owner can replace the database. This is a local demonstration, not a compliance system.
- No claim that archived live integrations are guarded or tested by the demo suite. Their former
  import-time scratch scripts are now opt-in `manual_*.py` probes under `examples/`.

**Security work still required:** nine historical blobs were flagged by the credential heuristic
scan during this change. No credential revocation could be verified. Issuer-side rotation and
coordinated history/customer-data cleanup remain open; see [SECURITY.md](SECURITY.md).
The current tracked tree passes the scan. A clean working tree does not make old credentials safe.
