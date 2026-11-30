# Database

SQLite file (`DATABASE_PATH`, default `./data/cfp.sqlite3`) is owned exclusively by the CFP service. Tables: `rounds`, `proposals`, `versions`, `assignments`, `conflicts`, `reviews`, `messages`, `decisions`, `notifications`, `outbox`, and `program_slot_releases` (demo consumer idempotency ledger).

Accounts and group membership are stored separately in identity's `AUTH_DATABASE_PATH` (`/data/identity.sqlite3` in Compose); CFP stores only the authenticated subject ID on proposals and actions. Identity's database is not queried by this service.

The schema is initialized idempotently at process startup. This MVP has no schema migration framework yet; before evolving a deployed database, add numbered migrations and backups. Foreign keys and uniqueness constraints protect core relationships. Proposal version history is append-only. Back up the volume/file before upgrades.
