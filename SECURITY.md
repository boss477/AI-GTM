# Security policy

## Supported surface

Security fixes target `main`, specifically the local fixture workbench in `gtm/`.
Archived `examples/` are reference integrations, not production-supported services, and bypass the
demo queue. Do not give them live credentials without reviewing and adding approval enforcement.

The demo binds to localhost (Docker publishes only 127.0.0.1). By default it uses no API keys, makes
no outbound calls, never sends email, and stores only synthetic data. Keys come from the process
environment and are never written to the database, the audit log or an error message. POST actions require a same-session CSRF
token; cookies are HttpOnly and SameSite=Strict. Trusted-host checks mitigate DNS rebinding.
This is a single-user local tool with **no authentication or reviewer identity verification**.
Do not expose it through a tunnel, reverse proxy, or public interface.

Plans have immutable input snapshots. Approval, execution, outputs and ordered audit events are
stored in SQLite transactions. Concurrent execution is serialized; an executed or failed plan cannot
be replayed. Audit rows reject SQL UPDATE/DELETE, but a person who controls the database file can
replace it or drop triggers. Audit rows are hash-chained, so `python -m gtm verify` detects edited,
inserted or removed rows. Someone who rebuilds the entire chain, or cuts its tail, is only detected
by comparing against a head hash you saved elsewhere (`--head`).

Messages are dry-run unless `GTM_SEND_MODE=live`. Live sends also need an allowlisted recipient that
is not suppressed, room under the daily cap, and the kill switch off, all checked when the plan is
executed. An approval is also tied to one Composio session URL and account label; it cannot detect a
different mailbox being connected to that same session. Only three fixed Composio tools can be
called, and the API key is only sent to `composio.dev`. The intent is committed before sending. An uncertain result is never retried.

## Threat model: untrusted text

Anyone can write text that ends up in a lead, an enrichment field or a competitor's website. We
assume an attacker controls that text completely and wants to change a score or draft, leak other
data, trigger a tool, or get something approved.

**What limits the damage, whether or not an attack is detected**

- Models in the approval queue get no tools. Untrusted text can influence wording, never call anything.
- The recipient comes from the lead record, never from model output.
- Nothing leaves the machine without a person approving the exact text and destination.
- Model replies must match a strict schema; anything else fails the plan.
- Instructions and data are separate messages. Data sits between randomly generated markers, with
  `<` and `>` escaped so it cannot forge them.

**Detection, as a second layer**

- Unicode is normalized, and common invisible or direction-changing characters are removed and flagged.
- Pattern rules look for instruction overrides, role spoofing, exfiltration, tool coercion, approval
  bypass and score manipulation. They also check lookalike letters, spaced letters, base64, hex,
  rot13, percent and HTML escapes, and attacks split across fields.
- An optional model check runs on enriched records. If it is unavailable, the plan fails.

**Known gaps**

- The rules miss polite paraphrases, attacks in other languages, leetspeak and new encodings.
  [docs/EVALS.md](docs/EVALS.md) lists examples that get through today.
- They sometimes block ordinary copy. There is no override; correct the source text and propose again.
- The corpus was written by this project, so its results are not an independent benchmark.
- Draft checks compare quotes, numbers and capitalized words with saved evidence. They are
  heuristics and cannot judge a model's other words, so model drafts are flagged. Read them before approving.

## Optional fixture research

The separate research-teardown CLI deliberately bypasses queue creation, not approval
enforcement: it performs no side effects. The default uses no model. Its opt-in Deep
Agents loop only reads bounded, guard-screened fictional fixture evidence via an in-memory
tool and returns strict selections. It has no actual filesystem, shell, subagent,
external integration, persistent memory or approval capabilities. A runtime tool
allowlist and a four-call budget fail closed; citations are checked against saved notes
before rendering, and invalid results fall back to the deterministic report.
The optional model endpoint is loopback only, with proxy environment and redirects
disabled, and LangSmith tracing disabled. A trusted local model server is required;
the program cannot verify that a local process is not itself forwarding data elsewhere.
Exact citation checks do not establish that a suggested criterion is semantically
supported. The feature is not live research and is not wired to outbound actions.

## Reporting

Use [private vulnerability reporting](https://github.com/boss477/AI-GTM/security/advisories/new)
when GitHub offers it. If unavailable, contact the maintainer through their GitHub profile to arrange
a private channel; do not post secrets in a public issue. No response-time SLA is promised.

## Historical exposure: branch history rewritten; issuer rotation still required

Earlier commits contained credential-like values and customer, seller and bank details.
The published branch history was rewritten on 2026-12-14. A fresh mirror of all 14 public branch
heads reports zero findings from the repository's credential heuristic scan. This does not revoke
keys, remove forks/caches, or prove that historical credentials were ever dead. **Do not treat
GitHub pull-request refs or cached views as cleaned.**

Run `python scripts/scan_secrets.py` for the tracked working tree and
`python scripts/scan_secrets.py --history` for reachable Git history. The latter deliberately exits
nonzero on legacy findings and prints only blob IDs, never matching credentials. The scan uses
heuristics and is not a complete secret-detection or revocation service. CI gates the tracked tree;
it does not claim the full history is clean.

The account owner must still revoke/rotate every exposed Exa, Supabase, model, Telegram and mail
credential with its issuer, review Supabase RLS and access logs, and confirm customer-data handling.
Existing clones must be discarded or carefully rebased. GitHub's server-managed pull-request refs
and cached sensitive views require GitHub Support cleanup; the owner should request that separately.
History rewriting alone cannot satisfy revocation. This remains an explicit release limitation.

## Local files and dependencies

`.demo/`, `.env*` (except `.env.example`), generated PDFs, SQLite databases and coverage outputs
are ignored. Reset **synthetic demo state only** with `docker compose down -v`.
`.dockerignore` admits only the supported package and its manifest, so examples and local secrets
cannot enter the image. The container runs as an unprivileged user with all Linux capabilities dropped.
Dependabot checks the package, retained example manifests and GitHub Actions weekly.

The supported demo environment (including test dependencies) was checked with `pip-audit` on
2026-12-14 after updating Flask to 3.1.3, pytest to 9.0.3 and pypdf to 6.21.4. No known
vulnerabilities were reported for its published dependencies at that time. The local `ai-gtm`
package itself is not a PyPI audit target. Archived example environments were not certified.
