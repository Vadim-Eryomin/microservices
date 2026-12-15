# Selection · отбор докладов

Контекст A4 отвечает за раунд выпуска, обработку заявок, версии, обсуждения, назначения, оценки, решения и участие. Внешние системы получают события после фиксации изменений. Учётные записи обслуживает [Identity](../identity-service/README.md).

## Запуск

Для всего приложения используйте [инструкцию проекта](../README.md). Для отдельного процесса подготовьте две базы PostgreSQL с правами создания таблиц, представлений, функций и схем. Экспортируйте `DATABASE_URL`, `SHARD_1_URL`, `IDENTITY_URL` и общий `JWT_SECRET`. При наличии доступного обоим процессам защищённого каталога задайте `AUTH_EPOCH_PATH`, как в [Identity](../identity-service/README.md). Из `selection-service` в окружении Python 3.11+ выполните

```bash
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Схемы создаются при запуске. Конфигурация рассчитана на один процесс со встроенным обработчиком очередей. Для подключения Kafka, Redis и рабочих шлюзов см. [развёртывание](DEPLOYMENT.md). [Swagger UI](http://127.0.0.1:8000/docs) описывает бизнес-команды.

## Где искать реализацию

| Модуль | Задача |
|---|---|
| [main.py](../../selection-service/main.py) и [api](../../selection-service/api) | Сборка приложения, зависимости, схемы, роутеры и обработка ошибок |
| [application](../../selection-service/application) | Сценарии, проверка JWT, кэш прав, каталог, команды, представления, выбор базы и фоновые задачи |
| [cfp](../../selection-service/cfp) и [domain_schema](../../selection-service/domain_schema) | Агрегаты, инварианты, переходы, журнал саги и обновление схемы |
| [delivery](../../selection-service/delivery) | Отправка событий, Kafka, очередь входящих сообщений, подтверждения, карантин, почта, HTTPS и демонстрационные адаптеры |
| [tests](../../selection-service/tests) | Регрессионные, интеграционные и доменные тесты |

См. [тестирование](TESTING.md), [REST](API.md), [данные](DATABASE.md), [события](EVENTS.md), [C4 и SAGA](ARCHITECTURE.md), [допущения](ASSUMPTIONS.md) и [аудит](AUDIT.md).
