# HTTP API

Сервис слушает `8000`. Защищённые запросы используют `Authorization: Bearer <JWT>`, выданный `identity-service`. Все права ограничиваются `edition_id` выпуска. Ошибки используют `{"detail":"..."}`; OpenAPI доступна в `/docs`.

## Публичный API

- `GET /public/rounds` — открытые раунды до дедлайна; авторизация не нужна.

## Защищённый API

- `GET, POST /rounds`; `GET /rounds/{id}`; `POST /rounds/{id}/close` — `round.manage` (чтение списка и деталей также доступно `proposal.manage`).
- `GET /proposals`, `GET /proposals/{id}` — владелец с `proposal.submit`, назначенный рецензент с `review.assignment.view`, либо ПК с `proposal.manage`.
- `POST /rounds/{id}/proposals`, `POST /proposals/{id}/submit` — `proposal.submit`.
- `PUT /proposals/{id}/content` — `proposal.edit`; `POST /proposals/{id}/withdraw` — `proposal.withdraw`.
- `POST /proposals/{id}/assignments` и `DELETE /proposals/{id}/assignments/{reviewer_id}` — `review.assignment.manage`.
- `POST /proposals/{id}/conflict`, `POST /proposals/{id}/reviews` — `review.submit`, только для назначенного рецензента без конфликта.
- `POST /proposals/{id}/messages` — автору `discussion.speaker`, ПК `discussion.internal`; видимость сообщения проверяется сервисом.
- `POST /proposals/{id}/decisions`, `POST /proposals/{id}/revision-approval` — `decision.manage`.
- `POST /proposals/{id}/confirm`, `POST /proposals/{id}/decline` — владелец заявки с `participation.confirm` / `participation.decline`.
- `POST /confirmations/expire` — `participation.expire`; тело `{ "edition_id": "..." }`.
- `POST /notifications/{decision_id}/retry` — `notification.retry`.
- `POST /outbox/drain` — `outbox.manage`.
- `GET /health/live`, `GET /health/ready` — технические проверки без авторизации.

Identity API через frontend reverse proxy: `POST /auth/register`, `POST /auth/login`, `GET /auth/me`, `/auth/admin/groups`, `/auth/admin/permission-catalog`. Reverse proxy удаляет внешний префикс `/auth` перед передачей запросов сервису.
