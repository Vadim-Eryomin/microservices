# Selection · отбор докладов

Контекст A4 отвечает за раунд выпуска, обработку заявок, версии, обсуждения, назначения, оценки, решения и участие. Внешние системы получают события после фиксации изменений. Учётные записи обслуживает [Identity](../identity-service/README.md).

## Запуск

Для всего приложения используйте [инструкцию проекта](../README.md). Для отдельного процесса сначала подготовьте корневой `.env` и запустите Identity. Из каталога `selection-service` в окружении Python 3.11+ выполните

```bash
python -m pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --env-file ../.env
```

Используйте один процесс. Оба API должны иметь один `JWT_SECRET`. Локальный адрес `IDENTITY_URL` по умолчанию `http://127.0.0.1:8001`. Отдельный запуск создаёт БД в `./data`. Параметры файлов, Kafka, Redis и внешних шлюзов см. в [развёртывании](DEPLOYMENT.md). Проверки процесса и открытия шардов доступны на `/health/live` и `/health/ready`. [Swagger UI](http://127.0.0.1:8000/docs) описывает HTTP-команды.

## Где искать реализацию

| Модуль | Задача |
|---|---|
| [cfp.py](cfp.py) и [domain_schema.py](domain_schema.py) | Агрегаты, инварианты, переходы, журнал саги и обновление схемы |
| [main.py](main.py) и [gateways.py](gateways.py) | FastAPI, проверка JWT и прав, каталог, команды, проверка дедлайнов и фоновые задачи |
| [projections.py](projections.py) | Маршрутизация двух шардов, ролевые представления и Redis |
| [delivery.py](delivery.py) и [delivery_kafka.py](delivery_kafka.py) | Доставка, проверка схем, подтверждения брокера и потребителей, DLQ |
| [delivery_adapters.py](delivery_adapters.py) и [delivery_https.py](delivery_https.py) | Локальные демонстрационные обработчики и рабочие клиенты по контракту HTTPS |

```bash
python -m unittest discover -s tests -v
```

Для живых Kafka и Redis предусмотрены отдельные настройки [тестирования](TESTING.md). См. также [REST](API.md), [данные](DATABASE.md), [события](EVENTS.md), [C4 и SAGA](ARCHITECTURE.md), [допущения](ASSUMPTIONS.md) и [аудит](AUDIT.md).
