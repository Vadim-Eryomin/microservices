"""Production bundle and live APIs with fresh PostgreSQL schemas for each run."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime, timedelta
from importlib import import_module
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from audit_ui import after_close, click, two_tabs
from playwright.sync_api import Browser, Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
UI = Path(os.getenv("FRONTEND_DIR", ROOT / "frontend")).resolve()
KEY = secrets.token_hex(32)
PASSWORD = secrets.token_urlsafe(24)
EDITION = "Инженерная конференция 2027"


def port() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def start(
    stack: ExitStack, cmd: list[str], cwd: Path, env: dict[str, str], url: str
) -> None:
    process = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.DEVNULL)

    def stop() -> None:
        if process.poll() is None:
            process.terminate()
            process.wait(20)

    stack.callback(stop)
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError(f"{cwd.name} did not start")
        try:
            with urlopen(url, timeout=1) as r:
                if r.status == 200:
                    return
        except URLError:
            time.sleep(0.1)
    raise RuntimeError("Readiness timeout")


def launch_nginx(
    stack: ExitStack, temp: Path, auth: str, cfp: str, ui: str, env: dict[str, str]
) -> str:
    """Keep production routing, access controls and CSP in the browser test."""
    host = "127.0.0.1:"
    docs = port()
    gateway = (ROOT / "frontend/nginx.conf").read_text()
    for source, target in (
        ("listen 80;", f"listen {host}{ui};"),
        ("listen 8000;", f"listen {host}{docs};"),
        ("cfp:8000", host + cfp),
        ("identity:8001", host + auth),
        ("/usr/share/nginx/html", str(UI / "dist")),
    ):
        gateway = gateway.replace(source, target)
    (temp / "logs").mkdir()
    config = temp / "gateway.conf"
    config.write_text(
        "worker_processes 1; events { worker_connections 128; } http { "
        "types { text/html html; text/css css; text/javascript js; font/woff2 woff2; }\n"
        + gateway
        + "\n}\n"
    )
    args = [env["CFP_TEST_NGINX"], "-p", str(temp), "-c", str(config)]
    subprocess.run([*args, "-t"], check=True, cwd=temp)
    url = "http://" + host + ui
    start(stack, [*args, "-g", "daemon off;"], temp, env, url)
    with urlopen("http://" + host + docs + "/docs", timeout=5) as response:
        assert b"openapi.json" in response.read()
    for path in ("/internal/metrics", "/health/ready"):
        try:
            with urlopen("http://" + host + docs + path, timeout=5):
                raise AssertionError(f"Technical route exposed via docs: {path}")
        except HTTPError as exc:
            assert exc.code == 404
    return url


def launch(stack: ExitStack) -> str:
    temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    sys.path.insert(0, str(ROOT / "selection-service"))
    test_dsn = import_module("tests.pg").test_dsn
    auth, cfp, ui = port(), port(), port()
    base = "http://127.0.0.1:"
    env = {
        **os.environ,
        "JWT_SECRET": secrets.token_hex(32),
        "BOOTSTRAP_ADMIN_TOKEN": KEY,
        "IDENTITY_URL": base + auth,
        "CFP_PROXY": base + cfp,
        "AUTH_PROXY": base + auth,
        "AUTH_DATABASE_URL": test_dsn(),
        "DATABASE_URL": test_dsn(),
        "SHARD_1_URL": test_dsn(),
        "AUTH_EPOCH_PATH": str(temp / "auth-epoch"),
        "APP_ENV": "development",
        "ACCESS_TOKEN_MINUTES": "30",
        "KAFKA_BOOTSTRAP_SERVERS": os.environ.get(
            "CFP_E2E_KAFKA_BOOTSTRAP_SERVERS", ""
        ),
        "REDIS_URL": os.environ.get("CFP_TEST_REDIS_URL", ""),
        "CATALOG_URL": "",
        "CATALOG_FILE": str(ROOT / "selection-service" / "catalog.json"),
        "DEMO_EMAIL_FAIL": "0",
        "DEMO_CRM_FAIL": "0",
        "DEMO_PROGRAM_FAIL": "0",
    }
    for service, p in (("identity", auth), ("selection", cfp)):
        start(
            stack,
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--port",
                p,
                "--log-level",
                "warning",
            ],
            ROOT / (service + "-service"),
            env,
            base + p + "/health/ready",
        )
    if os.getenv("CFP_TEST_NGINX"):
        return launch_nginx(stack, temp, auth, cfp, ui, env)
    start(
        stack,
        [
            "node",
            "node_modules/vite/bin/vite.js",
            "preview",
            "--host",
            "127.0.0.1",
            "--port",
            ui,
            "--strictPort",
        ],
        UI,
        env,
        base + ui + "/",
    )
    return base + ui


def see(page: Page, text: str) -> None:
    expect(page.get_by_text(text, exact=False).first).to_be_visible(timeout=9000)


def signup(page: Page, person: str, label: str) -> None:
    page.locator("[name=display_name]").fill(label)
    page.locator("[name=email]").fill(person + "@example.org")
    page.locator("[name=password]").fill(PASSWORD)
    if person == "admin":
        page.locator("[name=bootstrap_token]").fill(KEY)
    click(page, "Создать аккаунт")


def snapshot(page: Page, name: str) -> None:
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
    if os.getenv("SCREENSHOTS"):
        page.screenshot(
            path=str(Path(os.environ["SCREENSHOTS"]) / (name + ".png")), full_page=True
        )


def journey(browser: Browser, url: str) -> None:
    errors: list[str] = []

    def visit(path: str, width: int = 1366) -> Page:
        page = browser.new_page(
            locale="ru-RU", viewport={"width": width, "height": 864}
        )
        page.set_default_timeout(7000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.context.on(
            "page",
            lambda tab: tab.on("pageerror", lambda error: errors.append(str(error))),
        )
        page.goto(url + path)
        return page

    admin = visit("/register")
    for path in ("/api/internal/metrics", "/api/health/live", "/auth/health/ready"):
        assert admin.request.get(url + path).status == 404
    assert admin.request.post(url + "/auth/internal/names", data=[]).status == 404
    assert admin.request.get(url + "/api/proposals").status == 401
    if os.getenv("CFP_TEST_NGINX"):
        for prefix in ("/api", "/auth"):
            assert admin.request.get(url + prefix + "/openapi.json").json()["paths"]
            assert admin.request.get(url + prefix + "/docs").ok
        print(
            "PASSED: nginx, both docs, OpenAPI and internal route protection",
            flush=True,
        )
    signup(admin, "admin", "Вера Орлова")
    see(admin, "Администраторы платформы")
    coord = visit("/register")
    signup(coord, "coord", "Дарья Никифорова")
    reviewer = visit("/register")
    signup(reviewer, "reviewer", "Артём Семёнов")
    see(reviewer, "Начните с выбора конференции")
    for role, code in [
        ("Организаторы", "coord"),
        ("Рецензенты", "reviewer"),
        ("Спикеры", "speaker"),
    ]:
        admin.goto(url + "/groups/create")
        admin.get_by_label("Конференция").select_option(label=EDITION)
        admin.locator("[name=group_name]").fill("devfest-" + code)
        click(admin, role)
        click(admin, "Создать группу")
        see(admin, "Почта зарегистрированного участника")
        if code != "speaker":
            admin.get_by_label("Почта зарегистрированного участника").fill(
                code + "@example.org"
            )
            click(admin, "Добавить")
            see(admin, code + "@example.org")
    print("PASSED: registration, group templates and membership", flush=True)
    coord.goto(url + "/rounds/create")
    coord.get_by_label("Конференция").select_option(label=EDITION)
    coord.locator("[name=deadline]").fill(
        (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")
    )
    coord.locator("[name=min_reviews]").fill("1")
    coord.locator("[name=confirmation_days]").fill("3")
    coord.get_by_label("Критерий 1").fill("Новизна")
    click(coord, "Открыть приём заявок")
    see(coord, "Приём открыт")

    speaker = visit("/public", 390)
    speaker.get_by_role("link", name="Подать заявку", exact=True).click()
    speaker.get_by_role("link", name="Зарегистрироваться").click()
    signup(speaker, "speaker", "Анна Иванова")
    see(speaker, EDITION)
    click(speaker, "Запросить доступ")
    see(speaker, "Запрос отправлен")
    admin.goto(url + "/groups")
    see(admin, "Анна Иванова")
    click(admin, "Добавить в группу")
    expect(admin.get_by_text("Запросы спикеров")).to_have_count(0)
    see(admin, "devfest-speaker")
    click(speaker, "Проверить доступ")
    see(speaker, "Новая заявка")
    click(speaker, "Подать заявку")
    see(speaker, "Заполните это поле")
    title = "Как обрабатывать повторные события"
    speaker.locator("[name=title]").fill(title)
    click(speaker, "Сохранить черновик")
    see(speaker, "Черновик сохранён")
    speaker.reload()
    click(speaker, "Редактировать")
    for name, value in {
        "abstract": "Идемпотентная обработка событий",
        "public_description": "Примеры на Python",
        "benefit": "Практика повторной доставки",
        "audience": "Разработчики",
        "language": "Русский",
        "format": "Доклад",
        "duration_minutes": "30",
        "committee_notes": "Материал только для комитета",
    }.items():
        speaker.locator("[name=" + name + "]").fill(value)
    click(speaker, "Подать заявку")
    see(speaker, "Заявка подана")
    assert "Материал только для комитета" not in speaker.locator("body").inner_text()
    snapshot(speaker, "submitted390")
    print(
        "PASSED: round, selected edition, access request, incomplete draft and submission",
        flush=True,
    )

    coord.goto(url + "/proposals")
    coord.get_by_text(title).click()
    coord.get_by_label("Назначить рецензента").select_option(label="Артём Семёнов")
    with coord.expect_response(lambda r: "/auth/reviewers?" in r.url) as updated:
        click(coord, "Обновить")
    assert updated.value.ok
    click(coord, "Назначить")
    see(coord, "Рецензент назначен")
    coord.get_by_label("Внутренний комментарий").fill("Внутренний вопрос")
    click(coord, "Отправить комитету")
    see(coord, "Внутренний вопрос")
    coord.get_by_role("button", name="Со спикером").click()
    coord.get_by_label("Сообщение спикеру").fill("Будут примеры?")
    click(coord, "Отправить спикеру")
    see(coord, "Будут примеры?")
    speaker.reload()
    see(speaker, "Будут примеры?")
    assert "Внутренний вопрос" not in speaker.locator("body").inner_text()
    speaker.get_by_label("Сообщение комитету").fill("Да, на Python")
    click(speaker, "Отправить")
    see(speaker, "Да, на Python")
    reviewer.goto(url + "/proposals")
    notice = reviewer.locator(".assignments-notices summary")
    expect(notice).to_contain_text("Новые назначения", timeout=60000)
    notice.click()
    snapshot(reviewer, "notices1366")
    with reviewer.expect_response(
        lambda r: "/reviewer-notifications/" in r.url and r.url.endswith("/read")
    ) as read:
        reviewer.get_by_role("button", name="Вас назначили рецензентом").click()
    assert read.value.ok and read.value.json()["read_at"]
    see(reviewer, "Материал только для комитета")
    reviewer.get_by_role("radio", name="5").check(force=True)
    reviewer.get_by_label("Обоснование").fill("Разбор реального инцидента и примеры")
    snapshot(reviewer, "review1366")
    click(reviewer, "Отправить рецензию")
    see(reviewer, "Рецензия отправлена")
    print(
        "PASSED: assignment, confidential material, separate discussions and review",
        flush=True,
    )
    extra = two_tabs(speaker, coord, reviewer)
    coord.reload()
    see(coord, "1 из 1")
    click(coord, "Закрыть приём")
    click(coord, "Закрыть приём")
    see(coord, "Приём заявок закрыт.")
    after_close(speaker, coord, reviewer, *extra)
    coord.get_by_label("Итог рассмотрения").select_option(value="accepted")
    coord.get_by_label("Комментарий спикеру").fill("Ждём вас на конференции")
    click(coord, "Принять решение")
    see(coord, "Публикация решения")
    snapshot(coord, "decision1366")
    speaker.reload()
    see(speaker, "Изменения временно недоступны")
    assert "Ждём вас" not in speaker.locator("body").inner_text()
    click(coord, "Опубликовать решение")
    see(coord, "Решение опубликовано")
    speaker.reload()
    see(speaker, "Ждём вас на конференции")
    snapshot(speaker, "accepted390")
    click(speaker, "Подтвердить участие")
    see(speaker, "Участие подтверждено")
    expect(speaker.get_by_role("button", name="Отозвать заявку")).to_have_count(0)
    click(speaker, "Отказаться от участия")
    click(speaker, "Подтвердить отказ")
    see(speaker, "Отказ после подтверждения")
    for _ in range(60):
        coord.reload()
        see(coord, "Отказ после подтверждения")
        if "Организаторы уведомлены" in coord.locator("body").inner_text():
            break
        time.sleep(0.6)
    see(coord, "Организаторы уведомлены")
    snapshot(coord, "release1366")
    coord.get_by_role("button", name="Выйти", exact=True).click()
    coord.wait_for_url(url + "/")
    assert not errors, errors
    print(
        "PASSED: private decision, publication, confirmation, decline and slot release",
        flush=True,
    )
    guest = visit("/public", 320)
    guest.evaluate("sessionStorage.setItem('section.token','expired')")
    for path in ["/public", "/register"]:
        guest.goto(url + path)
        guest.wait_for_timeout(8500)
        assert guest.url == url + path
        snapshot(guest, "expired-" + path[1:])
    guest.goto(url + "/groups")
    guest.wait_for_url("**/login?**")
    assert not errors, errors
    print("PASSED: expired session, public routes and protected redirect", flush=True)


if __name__ == "__main__":
    with ExitStack() as stack:
        url = launch(stack)
        playwright = stack.enter_context(sync_playwright())
        browser = playwright.chromium.launch()
        stack.callback(browser.close)
        journey(browser, url)
