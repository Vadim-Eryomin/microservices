"""Supervise the loopback development servers and their private PostgreSQL cluster."""

import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from types import FrameType
from urllib.error import URLError
from urllib.request import urlopen

from dotenv import dotenv_values
from postgres import ROOT, cluster, import_legacy, provision

LOOPBACK = "http://127.0.0.1:"


def start(
    processes: list[subprocess.Popen[bytes]],
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    check: str,
) -> None:
    child = subprocess.Popen(cmd, cwd=ROOT / cwd, env=env, start_new_session=True)
    processes.append(child)
    for _ in range(250):
        if child.poll() is not None:
            raise SystemExit(f"Остановлен процесс {cwd}")
        try:
            with urlopen(check, timeout=1) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError):
            time.sleep(0.1)
    raise SystemExit(f"Нет ответа от {cwd}")


def stop(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


def shutdown(processes: list[subprocess.Popen[bytes]]) -> None:
    for child in reversed(processes):
        if child.poll() is None:
            child.terminate()
    for child in processes:
        try:
            child.wait(timeout=35)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def main() -> None:
    values = {
        **{k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None},
        **os.environ,
    }
    if values.get("APP_ENV", "development") != "development":
        raise SystemExit("Для production используйте Compose.")
    web, auth, cfp = (
        values.get(k) or default
        for k, default in (
            ("WEB_PORT", "5173"),
            ("AUTH_PORT", "8001"),
            ("DOCS_PORT", "8000"),
        )
    )
    if len(set((web, auth, cfp))) != 3:
        raise SystemExit("WEB_PORT, AUTH_PORT и DOCS_PORT должны различаться")
    for port in (web, auth, cfp):
        with socket.socket() as test:
            if test.connect_ex(("127.0.0.1", int(port))) == 0:
                raise SystemExit(f"Порт {port} занят. Выберите другой порт в .env")

    base = ROOT / ".local/postgres"
    marker = base / "epoch"
    legacy = ROOT / ".local/data"
    if (
        any(
            (legacy / f).is_file() and not (base / ("imported-" + f)).exists()
            for f in ("identity.sqlite3", "cfp.sqlite3", "cfp-1.sqlite3")
        )
        and "--import-legacy" not in sys.argv
    ):
        raise SystemExit(
            "Найдены старые данные. Остановите старую версию и выполните ./scripts/local.sh --import-legacy для переноса в пустые базы."
        )
    processes: list[subprocess.Popen[bytes]] = []
    with ExitStack() as stack:
        dsn = stack.enter_context(cluster(base))
        urls = provision(dsn)
        if "--import-legacy" in sys.argv:
            import_legacy(legacy, urls, marker)
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        stack.callback(shutdown, processes)
        for folder, port in (("identity-service", auth), ("selection-service", cfp)):
            env = {
                **os.environ,
                "JWT_SECRET": values["JWT_SECRET"],
                "AUTH_EPOCH_PATH": str(marker),
            }
            if folder == "identity-service":
                env.update(
                    AUTH_DATABASE_URL=urls["AUTH_DATABASE_URL"],
                    BOOTSTRAP_ADMIN_TOKEN=values["BOOTSTRAP_ADMIN_TOKEN"],
                    ACCESS_TOKEN_MINUTES=values.get("ACCESS_TOKEN_MINUTES") or "30",
                )
            else:
                env.update(
                    APP_ENV="development",
                    DATABASE_URL=urls["DATABASE_URL"],
                    SHARD_1_URL=urls["SHARD_1_URL"],
                    IDENTITY_URL=LOOPBACK + auth,
                    AUTH_CACHE_SECONDS=values.get("AUTH_CACHE_SECONDS") or "30",
                )
                for name in (
                    "KAFKA_BOOTSTRAP_SERVERS",
                    "REDIS_URL",
                    "CATALOG_URL",
                    "CONFIRMATION_DAYS",
                    "DEMO_EMAIL_FAIL",
                    "DEMO_CRM_FAIL",
                    "DEMO_PROGRAM_FAIL",
                ):
                    env[name] = values.get(name) or ""
            start(
                processes,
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
                LOOPBACK + port + "/health/ready",
            )
        start(
            processes,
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
            {**os.environ, "CFP_PROXY": LOOPBACK + cfp, "AUTH_PROXY": LOOPBACK + auth},
            LOOPBACK + web,
        )
        print(
            f"Секция запущена на {LOOPBACK}{web} · PostgreSQL .local/postgres · остановка Ctrl+C",
            flush=True,
        )
        while all(p.poll() is None for p in processes):
            time.sleep(1)
        raise SystemExit("Один из процессов остановился")


if __name__ == "__main__":
    main()
