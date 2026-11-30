# Deployment

Full local stack: from `microservices/`, run `docker compose up --build`. The CFP API listens at `8000`, the frontend at `5173`; identity is reachable from frontend nginx at internal port `8001`. The selection database is in volume `agents_cfp-data`; identity has a separate `agents_identity-data` volume. Compose health checks gate frontend startup on both APIs.

Set `JWT_SECRET` to a long random value shared by `cfp` and `identity` before deployment. Optional configuration: `ACCESS_TOKEN_MINUTES` (default 30), `CONFIRMATION_DAYS` (unset means no configured confirmation expiry), `DEMO_EMAIL_FAIL` and `DEMO_PROGRAM_FAIL` (adapter failure simulation). Copy `.env.example` to `.env`; never commit real secrets.

Back up both volumes before upgrades. `docker compose down` preserves databases; `docker compose down -v` deletes both. This MVP uses one SQLite database per service and is single-instance. For production, add TLS at an ingress, secret management, scheduled outbox/expiry workers, monitoring, and tested backups. External email and program systems are not wired in this MVP.
