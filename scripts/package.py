"""Package the source tree from a checkout or unpacked release, including startup dotfiles."""

import argparse
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT.parent / "section-source.zip"
REQUIRED = (
    ".gitignore",
    ".env.example",
    "docker-compose.yml",
    "docker-compose.prod.yml",
    "ruff.toml",
    "mypy.ini",
    "reports/checks.txt",
    "docs/*.png",
    "memory/**/*.md",
    "scripts/*.py",
    "scripts/*.sh",
    "scripts/pg-init.sql",
    "scripts/requirements-dev.txt",
    "tests/*.py",
    "frontend/.dockerignore",
    "frontend/.gitignore",
    "frontend/Dockerfile",
    "frontend/nginx.conf",
    "frontend/package*.json",
    "frontend/index.html",
    "frontend/tsconfig.json",
    "frontend/vite.config.ts",
    "frontend/src/**/*.tsx",
    "frontend/src/**/*.ts",
    "frontend/src/**/*.css",
    "selection-service/.env.example",
    "selection-service/.gitignore",
    "selection-service/catalog.json",
    "selection-service/schemas/*.json",
    "identity-service/identity/migrations/*.sql",
    "identity-service/identity/**/*.py",
    *(
        f"selection-service/{module}/**/*.py"
        for module in ("api", "application", "cfp", "delivery", "domain_schema")
    ),
    *(
        f"{folder}/{item}"
        for folder in ("identity-service", "selection-service")
        for item in (
            "*.py",
            "requirements.txt",
            "tests/*.py",
            "Dockerfile",
            ".dockerignore",
        )
    ),
)


def sources(root: Path) -> list[Path]:
    paths: set[Path] = set()
    for pattern in REQUIRED:
        matches = list(root.glob(pattern))
        if not matches:
            raise SystemExit(f"Отсутствует обязательная часть проекта {pattern}")
        for path in matches:
            if not path.is_file() or path.resolve() != path:
                raise SystemExit(f"Ожидался обычный файл {path}")
            paths.add(path)
    return sorted(paths)


def package(target: Path, replace: bool = False) -> None:
    if target.exists() and not replace:
        raise SystemExit(
            f"Архив {target.name} уже существует. Для обновления укажите --replace."
        )
    files = sources(ROOT)
    with NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        with ZipFile(temp, "w", ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(
                    path, "microservices/" + path.relative_to(ROOT).as_posix()
                )
        with ZipFile(temp) as archive:
            error = archive.testzip()
            if error:
                raise SystemExit(f"Ошибка проверки CRC в {error}")
        if replace:
            temp.replace(target)
        else:
            os.link(temp, target)
        print(f"Архив {target.name} проверен. Всего файлов {len(files)}")
    finally:
        temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replace", action="store_true")
    package(TARGET, parser.parse_args().replace)
