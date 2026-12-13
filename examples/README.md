# Live integration prototypes

These are archived Agno / LangGraph, Telegram, Supabase and email experiments, retained for reference.
They are **not** the default demo and do **not** enforce its approval gate. Do not run them against
real accounts without adding authentication, input validation and approval at every effect boundary.
They are not covered by the supported package's Ruff / mypy / pytest contract.

- `furniture-agent/`: original Streamlit / Agno / LangGraph furniture research experiments.
- `invoice_system/`: original invoice layout, Supabase workflow and email scheduler.
- `legacy/`: original dashboard, hunter, strategist, Telegram and unified-agent scripts.
- `manual_*.py`: former import-time scratch tests, renamed to opt-in manual probes. Some write to
  databases or send messages when run. They are not pytest tests. The offline regression suite in
  `tests/` replaces their role as a release check; it does not certify the live integrations.

Each prototype keeps its original dependency requirements where available. Install in a separate
virtual environment. Variables are catalogued in the root `.env.example`; no live keys are supplied.
The runnable, typed fixture agents and PDF generator are in `gtm/`.
