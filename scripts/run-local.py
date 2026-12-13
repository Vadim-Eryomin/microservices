"""Local supervisor. Production uses nginx and Compose, not the Vite preview server."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from dotenv import dotenv_values

root = Path(__file__).resolve().parents[1]
state = root / ".local/data"
state.mkdir(parents=True, exist_ok=True)
values = {**dotenv_values(root / ".env"), **os.environ}
web, auth, cfp = (
    str(values.get(k) or default)
    for k, default in (("WEB_PORT", 5173), ("AUTH_PORT", 8001), ("DOCS_PORT", 8000))
)
loopback = "http://127.0.0.1:"
processes = []


def run(cmd, cwd, env, check):
    child = subprocess.Popen(cmd, cwd=root / cwd, env=env)
    processes.append(child)
    for _ in range(150):
        if child.poll() is not None:
            raise SystemExit(f"Остановлен процесс {cwd}")
        try:
            with urlopen(check, timeout=1) as response:
                if response.status == 200:
                    return
        except URLError:
            time.sleep(0.1)
    raise SystemExit(f"Нет ответа от {cwd}")


def stop(*_):
    raise SystemExit(0)


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
if len(set((web, auth, cfp))) != 3:
    raise SystemExit("WEB_PORT, AUTH_PORT и DOCS_PORT должны различаться")
for port in (web, auth, cfp):
    with socket.socket() as test:
        if test.connect_ex(("127.0.0.1", int(port))) == 0:
            raise SystemExit(f"Порт {port} занят. Выберите другой порт в .env")

try:
    for folder, port in (("identity-service", auth), ("selection-service", cfp)):
        env = {**os.environ, "JWT_SECRET": values["JWT_SECRET"]}
        if folder == "identity-service":
            env.update(
                AUTH_DATABASE_PATH=str(state / "identity.sqlite3"),
                BOOTSTRAP_ADMIN_TOKEN=values["BOOTSTRAP_ADMIN_TOKEN"],
                ACCESS_TOKEN_MINUTES=values.get("ACCESS_TOKEN_MINUTES") or "30",
            )
        else:
            env["APP_ENV"] = values.get("APP_ENV") or "development"
            env.update(
                DATABASE_PATH=str(state / "cfp.sqlite3"),
                SHARD_1_PATH=str(state / "cfp-1.sqlite3"),
                IDENTITY_URL=loopback + auth,
            )
            for name in (
                "PROGRAM_URL",
                "PROGRAM_TOKEN",
                "MAIL_URL",
                "MAIL_TOKEN",
                "CRM_URL",
                "CRM_TOKEN",
                "KAFKA_BOOTSTRAP_SERVERS",
                "REDIS_URL",
                "CATALOG_URL",
                "CONFIRMATION_DAYS",
                "DEMO_EMAIL_FAIL",
                "DEMO_CRM_FAIL",
                "DEMO_PROGRAM_FAIL",
            ):
                env[name] = values.get(name) or ""
        run(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                port,
            ],
            folder,
            env,
            loopback + port + "/health/ready",
        )
    run(
        [
            "node",
            "node_modules/vite/bin/vite.js",
            "preview",
            "--host",
            "127.0.0.1",
            "--port",
            web,
            "--strictPort",
        ],
        ".local/website",
        {**os.environ, "CFP_PROXY": loopback + cfp, "AUTH_PROXY": loopback + auth},
        loopback + web,
    )
    print(
        f"Секция запущена на {loopback}{web} · локальные данные .local/data · остановка Ctrl+C",
        flush=True,
    )
    while all(p.poll() is None for p in processes):
        time.sleep(1)
    raise SystemExit("Один из процессов остановился")
finally:
    for p in reversed(processes):
        if p.poll() is None:
            p.terminate()
    for p in processes:
        p.wait(timeout=35)
