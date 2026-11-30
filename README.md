# Conference CFP · микросервисы

MVP платформы конференций для подачи и отбора докладов. Репозиторий разделён на три компонента: сервис отбора заявок, отдельный сервис учётных записей и прав, и React Admin frontend.

## Структура

```text
microservices/
├── identity-service/     регистрация, вход, JWT, группы и права; собственная SQLite БД
├── selection-service/    раунды, заявки, версии, рецензирование, решения, события; собственная SQLite БД
├── frontend/             публичная страница, регистрация и админ-панель React Admin
├── docker-compose.yml
└── .env.example
```

Прежняя папка `backend` переименована в `selection-service`. Существующая БД отбора хранится в прежнем Docker volume `agents_cfp-data`. Identity использует отдельный volume `agents_identity-data`.

## Запуск

Требуется Docker Compose. Из этой папки:

```bash
cp .env.example .env
# Задайте разные случайные значения JWT_SECRET и BOOTSTRAP_ADMIN_TOKEN в .env.
# Например, сгенерируйте значения командой: openssl rand -hex 32
docker compose up --build
```

- Frontend и публичная страница: http://127.0.0.1:5173/public
- Документация API отбора: http://127.0.0.1:5173/api/docs
- Документация API авторизации: http://127.0.0.1:5173/auth/docs
- Identity API проксируется через frontend по `/auth`; внутренний порт сервиса — `8001`.

Локальный сервер использует HTTP: указывайте в адресной строке именно `http://`. Если Firefox переключает адрес на HTTPS, разрешите HTTP для локального адреса в настройках режима HTTPS-Only. Для HTTPS нужен отдельный TLS reverse proxy с сертификатом.

Регистрация: http://localhost:5173/register. Первый созданный аккаунт должен предъявить `BOOTSTRAP_ADMIN_TOKEN` из серверного `.env` и получает только право управлять группами; передайте этот одноразовый токен доверенному администратору отдельно. Остальные пользователи регистрируются без него и получают права только после добавления в группы. Подтверждение email кодом не используется.

Чтобы остановить контейнеры, используйте `docker compose down`. Команда сохраняет данные в volumes. Удаление volumes (`docker compose down -v`) необратимо удаляет обе базы.

## Авторизация и группы

Identity подписывает JWT HS256 обязательным случайным ключом из `.env`. Selection API проверяет JWT и права на каждом защищённом маршруте. Группы привязаны к `edition_id`, и разрешения работают только в соответствующем выпуске. Например, группа `conf-02-12-2026-org` может иметь `edition_id=conf-02-12-2026` и права `round.manage`, `proposal.manage`, `decision.manage`.

Основные права: `round.manage`; `proposal.submit`, `proposal.edit`, `proposal.withdraw`, `proposal.manage`; `review.assignment.manage`, `review.assignment.view`, `review.submit`; `discussion.internal`, `discussion.speaker`; `decision.manage`; `participation.confirm`, `participation.decline`, `participation.expire`; `notification.retry`, `outbox.manage`; `identity.groups.manage`. Их назначение и соответствие бизнес-ролям описаны в [identity-service/README.md](identity-service/README.md).

Публичный GET `/public/rounds` и экран `/public` не требуют токен и показывают только открытые раунды с ещё не истёкшим сроком и публичные критерии. Заявки и материалы ПК остаются защищёнными.

## Документы

- [Архитектура](selection-service/ARCHITECTURE.md)
- [API сервиса отбора](selection-service/API.md)
- [Модель данных](selection-service/DATABASE.md)
- [Допущения и открытые вопросы](selection-service/ASSUMPTIONS.md)
- [Безопасность](selection-service/SECURITY.md)
- [Независимый аудит](selection-service/AUDIT.md)
- [Развёртывание](selection-service/DEPLOYMENT.md)
- [Тестирование](selection-service/TESTING.md)
- [Identity service](identity-service/README.md)
- [Frontend](frontend/README.md)

## Ограничения MVP

Identity выдаёт permissions в JWT при входе. Изменение членства или прав группы действует для пользователя после следующего входа (текущий access token истекает за настроенное время). Нет восстановления пароля, подтверждения email, refresh-токенов и внешнего провайдера ролей. Почта и программа конференции пока представлены локальными адаптерами/outbox в сервисе отбора, это не полноценные интеграции с провайдерами.
