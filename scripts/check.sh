#!/usr/bin/env bash
# Optional broker and Redis tests use only the explicitly supplied test endpoints.
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/local.sh --build-only
export PATH="$PWD/.local/venv/lib/python3.11/site-packages/nodejs_wheel/bin:$PWD/.local/venv/bin:$PATH"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PWD/.local/uv-cache}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$PWD/.local/browsers}"
uv pip install --python .local/venv/bin/python -r scripts/requirements-dev.txt
ruff check identity-service selection-service scripts tests
for folder in identity-service selection-service scripts tests; do
    (cd "$folder" && mypy --config-file ../mypy.ini --cache-dir "../.local/mypy/$folder" .)
done
python -m playwright install chromium --only-shell
export FRONTEND_DIR="$PWD/.local/website"
python scripts/postgres.py bash -euc '
    (cd identity-service && python -m unittest discover -s tests -v)
    (cd selection-service && python -m unittest discover -s tests -v)
    python tests/e2e.py
'
if command -v docker >/dev/null && docker compose version >/dev/null; then
    docker compose --env-file .env.example config --quiet
else
    echo "NOT RUN — Docker Compose не установлен"
fi
