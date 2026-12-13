# Offline demo release

## Delivered

- One-command Docker Compose demo and a Python entry point, no credentials required.
- Shared persistent approval queue, immutable input, serialized execution, local outputs and ordered audit events.
- Hunter scoring, fixture strategy draft and real synthetic PDF invoice.
- 32 offline tests with 95.74% line coverage, strict mypy, Ruff and a Docker HTTP smoke check.
- One CI workflow including Pages deployment; coverage badge checked against measured data.
- Actual UI screenshot and 30-second GIF, reused on the README and project homepage.
- Live prototypes isolated under examples; scratch tests converted to explicit manual probes.
- Updated vulnerable dependency pins; pip-audit found no known vulnerabilities in the supported environment.
- Sanitized invoice sample business details, ignored local output, redacted secret scanning and accurate security policy.

## Still missing

- Historical credential revocation cannot be established from repository access. Nine historical blobs were flagged by the scan. Issuer rotation and history/customer-data cleanup require account-owner follow-through. No force rewrite was performed.
- Live Agno/LangGraph connectors are archived reference examples, outside the supported demo checks. They need approved effect adapters and integration tests before live use.
- The demo intentionally has no authentication, multi-user review, live delivery, or cryptographic audit integrity.

Local and hosted verification outcomes are reported in the implementation handoff.
