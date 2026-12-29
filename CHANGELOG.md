# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Follow-ups stop once someone answers. Mark a reply yourself, or let the app find replies and bounces in
  Gmail through Composio. It also looks just before each live follow-up and does not send if it cannot.
  Existing Composio sessions need `GMAIL_FETCH_EMAILS` enabled, or live follow-ups are refused.
- A results page showing which emails get answers. It replaces "What is working" on the dashboard, and
  `/api/results` replaces `learning` in `/api/state`.
- OpenGTM, an open-source, self-hosted alternative to Clay, as an enrichment provider, and
  `python -m gtm import-opengtm FILE` to propose its finished workbook for approval. Enrichment and
  outreach plans approved but not yet executed must be proposed again after upgrading.

### Fixed in the archived examples

- The old unified agent and its Telegram bot start again. Their invoice and photo-order features are off
  because they emailed or invoiced people without approval.
- The old dashboard now uses a `FLASK_SECRET_KEY` saved in `.env`; before, it was ignored.
- The old dashboard and invoice pages no longer show raw error text to visitors.
- The old dashboard's invoice button, which always failed, now says why it is off: that prototype emails
  customers without approval.

### Fixed after review

- A dispatch that was already recovered or settled can no longer send.
- Approvals of enrichment and drafting are tied to the exact services that receive lead data. Plans
  approved before this change must be proposed again.
- Letter case in an address no longer hides a duplicate live message.
- Tool input types are checked before each Composio call, and a malformed schema fails safely.
- Stricter settings, dates, offers, profiles and market files, with clear command-line errors.
- `Settings` now takes keyword arguments only.

### Added: connectors

- Gmail, Slack and HubSpot through Composio MCP, dry-run by default and behind the same approval.
- The tool's live schema is checked before each send, and approvals are tied to one account.

### Changed

- License metadata, badge and project page now match `LICENSE` (MIT + No Claude). They still said MIT.

### Added: scoring, drafts, teardown and evals

- ICP scoring with a reason for every point, and a lead ranking on the dashboard.
- Three-step outreach drafts built from approved copy and quotes of saved evidence, with optional model drafts.
- Edit a message and see the change; an edit is a new plan that needs its own approval.
- Outcomes by signal type. Unsubscribes and bounces suppress the address.
- Competitor teardown with Markdown export.
- `python -m gtm eval` with published results in `docs/EVALS.md`, enforced by CI.

### Added: enrichment and prompt-injection defense

- Waterfall enrichment with per-field source, date and confidence, a budget, and Hunter and Clay
  providers. Offline fixtures remain the default. `python -m gtm import-clay FILE` proposes a Clay table for approval.
- Untrusted text is normalized, scanned and blocked before use, with an adversarial corpus, a
  threat model in `SECURITY.md` and a **Try to hack it** demo.
- Optional OpenAI-compatible model check. `GTM_LEADS_FILE` loads your own leads.

### Added: outbox and safety controls

- Messages run through an outbox: intent is committed before sending, and an uncertain result
  becomes `outcome_unknown` for a person to settle. Nothing is retried automatically.
- Approvals are bound to a SHA-256 of the exact input and expire. Approvals recorded by earlier
  versions have no digest, so those plans must be proposed again.
- Kill switch, suppression list, live recipient allowlist, daily send cap and plan rejection.
- Hash-chained audit log and `python -m gtm verify`.

### Security

- Removed hardcoded Supabase and Exa credentials from `dashboard/` and `hunter_agent/`; they are now
  read from environment variables. **Rotate the old keys:** they remain in Git history.
- Flask debug mode is now opt-in through `FLASK_DEBUG=1` (it was always on).
- `.env` and generated invoices are git-ignored.

### Added

- Project logo, a favicon for the dashboard, hunter and invoice web apps, and a GitHub social-preview image.
- `.env.example`, `LICENSE` (MIT), security policy, contributing guide, code of conduct, issue and
  PR templates, and a README with setup and run instructions.
- GitHub Actions CI: syntax check and a credential scan on the project's own code.
- Dependabot for pip (per component) and GitHub Actions.

### Changed

- Removed the bundled copies of `agno`, `langgraph` and `agno-llms-full.txt` (about 4,400 files). They are installed from PyPI through each component's `requirements.txt`.
- Generated invoice PDFs are no longer tracked (they stay git-ignored; they remain in Git history).

- `hunter_agent/requirements.txt` lists `python-dotenv`, which the app now uses.

## Earlier work

Strategist, hunter, furniture and invoice agents, the combined dashboard, the unified ARIA agent and
its Telegram front end.
