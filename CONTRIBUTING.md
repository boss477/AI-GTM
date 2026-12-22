# Contributing

Install Python 3.10+ and run:

```sh
python -m venv .venv
# Activate: source .venv/bin/activate (POSIX), .venv\Scripts\Activate.ps1 (PowerShell)
python -m pip install -e '.[dev]'
python -m ruff check .
python -m ruff format --check gtm tests scripts
python -m mypy
python -m pytest
python -m gtm eval --write
python scripts/coverage_badge.py
python scripts/badges.py
python scripts/scan_secrets.py
```

Tests block socket connections and use isolated temporary databases. Keep coverage at or above 90%.
Commit the regenerated coverage badge when coverage changes. CI verifies it against the measured
number and uploads coverage.xml. CI also builds Docker and smoke-tests the running HTTP gate.

Small PRs welcome. Follow the [Code of Conduct](CODE_OF_CONDUCT.md). Never commit credentials,
customer data or generated customer invoices. Add environment variables to `.env.example`.
Keep new effects behind the queue's explicit approval transition; model output is never approval.
Do not introduce a direct tool execution route. Changes to live integrations in `examples/` require
their own integration validation and must not be presented as covered by the offline suite.

To regenerate the actual screenshot and 30-second GIF, install optional authoring dependencies
`playwright` and `Pillow`, run `python -m playwright install chromium`, then
`python scripts/capture_demo.py`. It starts an isolated temporary app, exercises all three agents,
downloads a PDF, checks the mobile layout and captures the real browser UI.

Use short commits with `feat:`, `fix:`, `docs:`, `test:`, `ci:`, `refactor:` or `security:` prefixes.
