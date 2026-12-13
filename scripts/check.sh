#!/usr/bin/env bash
# Use a test broker only. The Kafka test creates and removes its own topics.
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/local.sh --build-only
export PATH="$PWD/.local/venv/lib/python3.11/site-packages/nodejs_wheel/bin:$PWD/.local/venv/bin:$PATH"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$PWD/.local/uv-cache}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$PWD/.local/browsers}"
uv pip install --python .local/venv/bin/python playwright==1.66.0 ruff==0.17.7
ruff check identity-service selection-service scripts tests
(cd identity-service && python -m unittest discover -s tests -v)
(cd selection-service && python -m unittest discover -s tests -v)
python -m playwright install chromium --only-shell
FRONTEND_DIR="$PWD/.local/website" python tests/e2e.py
if command -v docker >/dev/null && docker compose version >/dev/null; then
    docker compose --env-file .env.example config --quiet
else
    echo "NOT RUN — Docker Compose не установлен"
fi
