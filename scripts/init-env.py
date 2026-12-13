"""Only provision a new environment. Existing deployments keep their credentials."""

import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]
file = root / ".env"
try:
    descriptor = os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
except FileExistsError:
    print("Сохранён существующий .env")
else:
    with os.fdopen(descriptor, "w") as stream:
        for line in (root / ".env.example").read_text().splitlines():
            if line.startswith(("JWT_SECRET=", "BOOTSTRAP_ADMIN_TOKEN=")):
                line = line.split("=")[0] + "=" + secrets.token_hex(32)
            print(line, file=stream)
    print(
        "Создан .env. Для первого аккаунта введите BOOTSTRAP_ADMIN_TOKEN из этого файла."
    )
