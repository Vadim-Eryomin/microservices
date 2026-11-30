# Architecture

## Services and ownership

The MVP uses three deployables. `identity-service` owns accounts, password hashes, groups, memberships, and JWT issuance. `selection-service` owns conference selection data: rounds, proposals, versions, assignments, conflicts, reviews, messages, decisions, notifications, and the transactional outbox. `frontend` serves the React Admin application and public pages, and proxies browser requests to the APIs. Each backend owns a separate SQLite database and Docker volume.

The selected A4 bounded context remains one deployable domain service; separate services are justified for identity and the frontend, while individual entities are not split into microservices. The service does not own the conference catalog, account directory, email delivery, or public program.

## Identity and authorization

Registration/login happen through identity. It returns an HS256 JWT with an issuer, subject, expiry, and edition-scoped permission claims. Selection validates signature/issuer/expiry and checks permissions against the proposal's conference edition. The user ID in the token is the owner/reviewer identity; caller-supplied role headers are not used. Public round listing is unauthenticated and exposes only published intake metadata.

Group changes are reflected when a new JWT is issued; the token lifetime is configurable. Group management requires a global administrator permission. See [identity service documentation](../identity-service/README.md) and [security notes](SECURITY.md).

## Data and invariants

SQLite is the durable source for each single-instance MVP service. The selection schema has unique constraints for one round per edition, one reviewer assignment and review per proposal/version, and one notification row per decision. Versions are append-only. Public descriptions and committee notes are separate columns; speaker responses never include committee notes, internal messages, or reviewer scores.

Lifecycle is `draft → submitted → in_review → accepted | rejected | revision_requested → confirmed | declined | declined_after_confirmation`; `withdrawn` and `not_confirmed` are terminal. State changes go through domain commands. Intake checks the configured deadline and round state. Decisions require closed/expired intake and the per-round number of reviews.

An outbox record is committed with decision/participation changes. Delivery is at-least-once; each event has a stable ID. The local program adapter applies confirmed-decline slot release once per event ID. Production consumers must also deduplicate by event ID. There is no exactly-once guarantee.

## Request path

```mermaid
flowchart LR
  Browser --> Frontend[React Admin / nginx]
  Frontend -->|/auth/*| Identity[Identity API]
  Frontend -->|/api/*| Selection[Selection API]
  Identity --> AuthDB[(Identity SQLite)]
  Selection --> CfpDB[(Selection SQLite)]
  Selection --> Outbox[Transactional outbox]
  Outbox --> Mail[Local mail adapter]
  Outbox --> Program[Local program adapter]
```

## Reliability and limits

Both APIs provide liveness/readiness endpoints. SQLite uses persistent volumes; each service must run as one instance. HTTP operations serialize access to each service's local connection. Safe HTTP errors are returned. There is no external message broker, scheduled outbox worker, production telemetry, or real provider integration.
