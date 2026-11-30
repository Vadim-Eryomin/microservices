# Testing

Selection domain tests: from `selection-service/`, run `python -m unittest discover -s tests -v`.

Identity HTTP tests: from the built project, run `docker run --rm -v "$PWD/identity-service/tests:/tests" -w /app agents-identity:latest python -m unittest discover -s /tests -v` (from `microservices/`).

Automated tests cover reviewer self-review rejection, direct access denial, conflict-of-interest blocking, complete review validation, post-deadline revision approval and re-review, decision persistence across email failure and independent retry, confirmation expiry, durable outbox retry with idempotent demo slot release and organizer notification, and hiding committee-only content from speakers.

The React Admin production build and Compose startup have been verified. A routed HTTP smoke check covers unauthenticated public rounds, registration/login, group creation, denial without JWT, and an authorized API command. Browser end-to-end, load, migration rollback, and real provider tests are not included. Domain tests use isolated SQLite memory databases; identity tests use a temporary SQLite file. External dependencies are demonstrative adapters only.
