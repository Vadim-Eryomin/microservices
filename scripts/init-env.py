"""Create complete secrets atomically. Never replace an existing environment."""

import argparse
import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
AUTH = ("JWT_SECRET", "BOOTSTRAP_ADMIN_TOKEN")
DATABASE = ("AUTH_DB_PASSWORD", "CFP_0_DB_PASSWORD", "CFP_1_DB_PASSWORD")


def fields(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, sep, value = line.partition("=")
            name = key.strip().removeprefix("export ").strip()
            if not sep or name in result:
                raise SystemExit("Повтор или ошибка в .env. Проверьте конфигурацию.")
            result[name] = value.strip().strip("'\"")
    return result


def validate(data: dict[str, str]) -> None:
    for name in AUTH + DATABASE:
        value = data.get(name, "")
        if len(value) < 32 or value.startswith("replace-"):
            raise SystemExit(
                f"В .env отсутствует или некорректен {name}. Файл не изменён."
            )
    if len({data[key] for key in AUTH + DATABASE}) != len(AUTH + DATABASE):
        raise SystemExit("Ключи и пароли в .env должны различаться. Файл не изменён.")


def create(root: Path, add_postgres: bool = False) -> None:
    target, template = root / ".env", root / ".env.example"
    if target.exists():
        data = fields(target.read_text(encoding="utf-8"))
        additions: dict[str, str] = {}
        if add_postgres:
            additions = {k: secrets.token_hex(32) for k in DATABASE if k not in data}
        validate(data | additions)
        if additions:
            with target.open("a", encoding="utf-8") as handle:
                handle.write("\n" + "".join(f"{k}={v}\n" for k, v in additions.items()))
            print("Добавлены недостающие пароли PostgreSQL.")
        print("Проверен существующий .env. Ключи сохранены.")
        return
    if not template.is_file():
        raise SystemExit("Отсутствует .env.example. Файл .env не создан.")
    source = template.read_text(encoding="utf-8")
    required = AUTH + DATABASE
    if not set(required).issubset(fields(source)):
        raise SystemExit(
            "В .env.example отсутствуют обязательные параметры. Файл .env не создан."
        )
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=root, prefix=".env."
    ) as temp:
        for line in source.splitlines():
            key = line.partition("=")[0].strip()
            if key in required:
                line = key + "=" + secrets.token_hex(32)
            print(line, file=temp)
        temp.flush()
        os.fsync(temp.fileno())
        validate(fields(Path(temp.name).read_text(encoding="utf-8")))
        try:
            os.link(temp.name, target)
        except FileExistsError:
            validate(fields(target.read_text(encoding="utf-8")))
    print("Окружение готово. Для первого аккаунта нужен BOOTSTRAP_ADMIN_TOKEN из .env.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--add-postgres", action="store_true")
    create(ROOT, parser.parse_args().add_postgres)
