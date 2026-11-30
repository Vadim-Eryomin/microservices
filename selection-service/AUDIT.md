# Independent audit

The independent critic reviewed the service boundaries, identity flow, API authorization, React Admin routes, Docker setup, and tests. Findings were corrected and the relevant checks were rerun.

## Findings and status

| ID | Severity | Finding | Status |
|---|---|---|---|
| ID-01 | CRITICAL | Compose and local defaults exposed a predictable JWT signing secret. | Resolved: both services reject missing/weak keys; Compose requires a configured secret. |
| ID-02 | HIGH | First public registrant could claim global admin. | Resolved: first account requires a one-time server-side bootstrap token and receives only global group-management permission. |
| ID-03 | MEDIUM | Domain role inference was not scoped to the proposal edition. | Resolved: domain commands check the concrete permission for the target edition. |
| ID-04 | MEDIUM | Existing groups had no edit path in the admin UI. | Resolved: list and detail views link to group editing. |
| ID-05 | HIGH | A committee member who authored a proposal could read committee material or decide their own submission. | Resolved: owners/coauthors are recused in both HTTP and domain layers; their speaker view remains available. |
| ID-06 | MEDIUM | A user with multiple permissions in the same edition could be assigned only one inferred role. | Resolved: each domain command checks its own permission directly; multiple grants can coexist. |

No unresolved critical or high findings remain in the final audit pass.

## Final checks

- Compose configuration: PASSED.
- Docker image builds for selection, identity, and frontend: PASSED.
- Selection domain suite: PASSED (10 tests).
- Identity HTTP suite: PASSED (2 tests).
- Routed smoke check: PASSED for public pages and rounds, bootstrap enforcement, registration/login, group assignment, scoped JWT permissions, anonymous API denial, and an authorized command.

Known MVP limitations are documented in [README.md](README.md), [SECURITY.md](SECURITY.md), and [DEPLOYMENT.md](DEPLOYMENT.md).
