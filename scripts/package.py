"""Build a source-only ZIP from an explicit set of deliverables."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT.parent / "section-source.zip"
PATTERNS = [
    "README.md",
    "IMPLEMENTATION_PLAN.md",
    "AGENTS_USED.md",
    ".gitignore",
    ".env.example",
    "docker-compose*.yml",
    "ruff.toml",
    "reports/checks.txt",
    "docs/*.png",
    "scripts/*.py",
    "scripts/*.sh",
    "tests/*.py",
    "frontend/.dockerignore",
    "frontend/.gitignore",
    "frontend/README.md",
    "frontend/Dockerfile",
    "frontend/nginx.conf",
    "frontend/package*.json",
    "frontend/index.html",
    "frontend/tsconfig.json",
    "frontend/vite.config.ts",
    "frontend/src/*.tsx",
    "frontend/src/*.ts",
    "frontend/src/*.css",
    "selection-service/.env.example",
    "selection-service/.gitignore",
    "selection-service/catalog.json",
    "selection-service/schemas/*.json",
]
for folder in ("identity-service", "selection-service"):
    for pattern in (
        "*.md",
        "*.py",
        "tests/*.py",
        "requirements.txt",
        "Dockerfile",
        ".dockerignore",
    ):
        PATTERNS.append(f"{folder}/{pattern}")


def main():
    files = set()
    for pattern in PATTERNS:
        matches = list(ROOT.glob(pattern))
        if not matches:
            raise SystemExit(f"Отсутствует обязательная часть проекта {pattern}")
        for path in matches:
            if not path.is_file() or path.resolve() != path:
                raise SystemExit(f"Ожидался обычный файл {path}")
            files.add(path)
    with ZipFile(TARGET, "x", ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, "microservices/" + path.relative_to(ROOT).as_posix())
    with ZipFile(TARGET) as archive:
        error = archive.testzip()
        if error:
            raise SystemExit(f"Ошибка проверки CRC в {error}")
        print(f"Архив {TARGET.name} проверен. Всего файлов {len(archive.namelist())}")


if __name__ == "__main__":
    main()
