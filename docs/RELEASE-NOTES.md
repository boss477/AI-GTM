# Offline demo release

These notes describe the first offline demo. For later changes, see the [changelog](../CHANGELOG.md).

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

- Published branch history was rewritten with `git-filter-repo`; a fresh mirror of all 14 public branch heads reports zero heuristic findings. Issuer rotation remains unverified, and GitHub pull-request refs/cached views require owner-coordinated cleanup.
- Live Agno/LangGraph connectors are archived reference examples, outside the supported demo checks. They need approved effect adapters and integration tests before live use.
- The demo intentionally has no authentication, multi-user review, live delivery, or cryptographic audit integrity.

Local and hosted verification outcomes are reported in the implementation handoff.
