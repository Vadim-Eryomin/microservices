# Implementation plan

- DONE — Inspect workspace and Event Storming board; no existing conference project or PRD found.
- DONE — Define A4 service boundary, persistence model, API and demo adapters.
- DONE — Implement service commands, HTTP API, local Docker setup and operational docs.
- DONE — Run automated acceptance-focused checks and fix defects.
- DONE — Independent critic review; no unresolved critical/high findings.
- DONE — Move the former `backend` into `selection-service` and add identity service with its own database, registration, JWT, group membership, and edition-scoped permissions.
- DONE — Connect React Admin login, registration and group management; expose a public rounds page.
- DONE — Rebuild all containers, run identity/domain tests and smoke-check routed authentication; resolve independent-audit findings and pass final review.
- TODO — Replace local mail/program adapters with external integrations after provider contracts are available.
- TODO — Add scheduled outbox and confirmation workers, migration framework, password recovery and production hardening.
