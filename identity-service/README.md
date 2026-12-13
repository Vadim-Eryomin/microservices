# Identity · аккаунты и доступ

Отдельный FastAPI-сервис хранит в SQLite аккаунты, членство, группы, запросы спикеров и отозванные сеансы. Отбор обращается к нему по HTTP. У сервисов нет доступа к файлам БД друг друга.

## Запуск

Воспользуйтесь [общим запуском](../README.md) либо из этого каталога в окружении Python 3.11+ запустите

```bash
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8001 --env-file ../.env
```

Создайте `../.env` скриптом `python3 scripts/init-env.py` из родительского каталога. Нужны разные `JWT_SECRET` и `BOOTSTRAP_ADMIN_TOKEN` длиной от 32 символов. Срок `ACCESS_TOKEN_MINUTES` по умолчанию 30, допустимы 1–1440. Файл `AUTH_DATABASE_PATH` по умолчанию `./data/identity.sqlite3`. В Compose это `/data/identity.sqlite3` в `agents_identity-data`. Используйте один экземпляр.

## HTTP API

Ниже приведены внутренние пути. В браузере перед ними добавляется `/auth`. [Swagger UI](http://127.0.0.1:5173/auth/docs) и `/auth/openapi.json` показывают модели запросов. Для защищённых операций передавайте `Authorization: Bearer <JWT>`.

| Путь | Кто и что делает |
|---|---|
| `GET /registration` | Гость узнаёт, нужен ли ключ первого запуска, по `setup_required` |
| `POST /register` | `email`, `display_name` и пароль длиной 10–256. Для первого аккаунта также `bootstrap_token`. Ответ 201 с `access_token` и `user` |
| `POST /login` | Вход по `email` и `password` возвращает JWT и профиль |
| `GET /me`, `POST /logout` | Получение профиля, групп и актуальных прав. Выход отзывает конкретный сеанс до его истечения |
| `GET /access-requests`, `POST /access-requests` | Участник читает свои запросы или отправляет `{"edition_id":"devfest-2027"}`. Повтор безопасен. Максимум 20 ожидающих запросов |
| `GET /admin/access-requests`, `DELETE /admin/access-requests/{user_id}?edition_id=…` | Администратор видит ожидающие запросы и может закрыть конкретный запрос |
| `GET /admin/permission-catalog` | Администратор получает допустимые действия с русскими описаниями |
| `GET /admin/groups`, `POST /admin/groups` | Администратор читает группы или создаёт группу по `group_name`, `edition_id` и массиву `permissions` |
| `GET /admin/groups/{id}`, `PUT /admin/groups/{id}`, `DELETE /admin/groups/{id}` | Состав, изменение и удаление группы. Системная группа защищена |
| `POST /admin/groups/{id}/members` | Добавление зарегистрированного участника по `email`. При выдаче доступа спикера закрывается соответствующий запрос |
| `DELETE /admin/groups/{id}/members/{user_id}` | Удаление участника. Последнего члена `platform-admin` исключить нельзя |
| `GET /reviewers?edition_id=…` | Для `review.assignment.manage`. Доступны ID и имена рецензентов с правами просмотра и оценки этого выпуска |
| `POST /coauthors/resolve` | Для `proposal.submit`. По `edition_id` и `email` возвращаются ID и имя зарегистрированного соавтора |
| `POST /internal/names` | Только для отбора со служебным заголовком. Возвращает имена по массиву до 500 ID. Через nginx закрыт |
| `GET /health/live`, `GET /health/ready`, `GET /metrics` | Проверки процесса и БД публичны. Метрики HTTP по статусам доступны администраторам |

Коды 401 и 403 означают отсутствие действующего сеанса и отказ в доступе. Для дубликатов предусмотрен 409, для ошибок формы 422. Ошибки валидации не возвращают введённый пароль или ключ.

## Группы

Например, код `conf-02-12-2026-org` можно связать с выпуском `conf-02-12-2026`. Доступ определяется полями группы, код служит названием. Права разных групп суммируются. Значение `*` распространяет разрешение на все выпуски.

| Шаблон | Права |
|---|---|
| Спикеры | `proposal.submit`, `proposal.edit`, `proposal.withdraw`, `discussion.speaker`, `participation.confirm`, `participation.decline` |
| Рецензенты | `review.assignment.view`, `review.submit`, `discussion.internal` |
| Организаторы | `round.manage`, `proposal.manage`, `review.assignment.manage`, `decision.manage`, `discussion.internal`, `notification.retry`, `participation.expire` |
| Администраторы платформы | `identity.groups.manage` в глобальной группе. Первичная регистрация выдаёт только это право |

Право оператора очередей `outbox.manage` назначается отдельно глобально. При обращении к закрытым маршрутам сервер получает действующие права из БД. [Отбор](../selection-service/API.md) дополнительно проверяет автора, выпуск, назначение и конфликт.

## Данные и тестирование

Схема создаётся повторяемыми операциями в `Store` при старте. В `users` почта уникальна, `groups` уникальны по коду и выпуску. Состав хранится в `memberships` с внешними ключами и уникальной парой участника и группы. В `access_requests` уникальна пара пользователя и выпуска. В `revoked_tokens` хранится только отпечаток сеанса и время истечения. Регистрация администратора и добавление участника с закрытием запроса выполняются транзакционно. Перед обновлением сохраните закрытую БД вместе с журналами или сделайте копию через SQLite Backup API. При восстановлении проверьте целостность и связь ID с базами отбора.

```bash
python -m unittest discover -s tests -v
```

Тесты используют временный ключ и базу в памяти. Условия выпуска и ограничения описаны в [SECURITY.md](../selection-service/SECURITY.md).
