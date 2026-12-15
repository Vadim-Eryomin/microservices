#!/usr/bin/env bash
# Standalone development build. Never opens Docker volumes.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
root=$PWD
command -v uv >/dev/null || { echo "Для локального запуска установите uv."; exit 1; }
mkdir -p .local
export UV_CACHE_DIR="${UV_CACHE_DIR:-$root/.local/uv-cache}"
export NPM_CONFIG_CACHE="${NPM_CONFIG_CACHE:-$root/.local/npm-cache}"
venv="$root/.local/venv"
if [[ ! -x "$venv/bin/python" ]]; then uv venv --python 3.11 "$venv"; fi
uv pip install --python "$venv/bin/python" -r identity-service/requirements.txt -r selection-service/requirements.txt nodejs-wheel==22.20.0 pgserver==0.1.4
export PATH="$venv/lib/python3.11/site-packages/nodejs_wheel/bin:$venv/bin:$PATH"
if [[ "${1:-}" != "--build-only" ]]; then python scripts/init-env.py --add-postgres; fi
mkdir -p .local/website
if ! cmp -s frontend/package-lock.json .local/website/package-lock.json || [[ ! -x .local/website/node_modules/.bin/vite ]]; then
  cp frontend/package*.json .local/website/
  (cd .local/website && "$venv/bin/npm" ci --no-fund --no-audit)
fi
cp frontend/{index.html,vite.config.ts,tsconfig.json,package.json} .local/website/
python - <<'PY'
from pathlib import Path
import shutil
source = Path("frontend/src")
target = Path(".local/website/src")
shutil.copytree(source, target, dirs_exist_ok=True)
PY
(cd .local/website && "$venv/bin/npm" run build)
if [[ "${1:-}" == "--build-only" ]]; then exit 0; fi
exec python scripts/run-local.py "$@"
