# Identity Service

Отдельный микросервис регистрации, входа, JWT и управления permission-группами. Он владеет учётными записями, хешами паролей, группами и членством, хранит данные в собственной SQLite базе (`/data/identity.sqlite3`) и не имеет прямого доступа к БД отбора.

## Локальный запуск

Основной способ: `docker compose up --build` из `microservices/`. Контейнер слушает внутренний порт `8001`; frontend reverse proxy публикует identity endpoints под `/auth`. Health endpoints: `/health/live`, `/health/ready`.

Локально без Compose: установите `requirements.txt`, задайте `AUTH_DATABASE_PATH`, `JWT_SECRET`, `ACCESS_TOKEN_MINUTES`, затем `uvicorn main:app --host 0.0.0.0 --port 8001`.

## Пользовательские операции

- `POST /register`: `email`, `display_name`, `password` (минимум 10 символов). Выдаёт bearer JWT. Проверочных кодов нет.
- `POST /login`: проверка email/пароля и выпуск JWT.
- `GET /me`: текущий пользователь, группы и эффективные разрешения.
- `GET /admin/permission-catalog`: каталог действий.
- `GET/POST /admin/groups`, `GET/PUT/DELETE /admin/groups/{id}`: группы и права.
- `POST /admin/groups/{id}/members` с email; `DELETE /admin/groups/{id}/members/{user_id}`.

Операции администратора требуют глобальный `identity.groups.manage` (`edition_id=*`). В браузере endpoints имеют префикс `/auth` (например `/auth/register`), который reverse proxy удаляет перед передачей сервису. Первый аккаунт может зарегистрироваться только с одноразовым `BOOTSTRAP_ADMIN_TOKEN` из серверной конфигурации. Передайте его доверенному администратору отдельно и не публикуйте: после первой регистрации он больше не принимается. Первый аккаунт получает защищённую группу `platform-admin` только с правом управлять группами; права конференций нужно назначить отдельно. Последующие аккаунты регистрируются без bootstrap-кода и изначально не имеют прав конференций.

## Группы и права

Каждая группа имеет имя, `edition_id` и набор действий. Пример: `conf-02-12-2026-org` с `edition_id=conf-02-12-2026`. Permission применяются только к указанному выпуску. Основные действия:

| Роль процесса | Назначаемые права |
|---|---|
| Организатор / координатор ПК | `round.manage`, `proposal.manage`, `review.assignment.manage`, `discussion.internal`, `decision.manage`, `participation.expire`, `notification.retry`, `outbox.manage` |
| Спикер | `proposal.submit`, `proposal.edit`, `proposal.withdraw`, `discussion.speaker`, `participation.confirm`, `participation.decline` |
| Рецензент | `review.assignment.view`, `review.submit` |
| Администратор доступа | `identity.groups.manage` глобально; может назначать любые перечисленные права |

Права не заменяют доменные проверки сервиса отбора: владелец видит свою заявку, рецензент — только назначенную, конфликт блокирует рецензию, а состояние заявки ограничивает команды.

## Токены и ограничения

JWT HS256 подписан общим `JWT_SECRET` длиной не менее 32 символов, содержит `sub`, `iss`, `exp` и снимок прав в момент входа. Секрет обязателен, слабый или демонстрационный ключ отклоняется при старте. Selection service проверяет подпись, issuer и срок действия. Изменение состава группы начинает действовать при новом входе или после истечения текущего JWT (по умолчанию 30 минут). Регистрация и логин публичны; административные endpoint требуют JWT.

Пароли хешируются PBKDF2-HMAC-SHA256 с индивидуальной 16-байтовой солью и 600 000 итерациями. В production нужны HTTPS и менеджер секретов. В MVP отсутствуют подтверждение email, сброс пароля, refresh tokens, блокировка перебора и внешняя SSO.

## Проверка

```bash
python -m unittest discover -s tests -v
```
