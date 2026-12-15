"""Concurrent tabs, private drafts and immutable decision evidence in Chromium."""

from secrets import token_hex
from typing import Any
from urllib.parse import urljoin

from playwright.sync_api import Dialog, Page, expect


def click(page: Page, name: str) -> None:
    page.get_by_role("button", name=name, exact=True).click()


def api(
    page: Page,
    path: str,
    data: dict[str, Any] | None = None,
    expected_error: int | None = None,
) -> Any:
    """Set up or verify state using the same account and gateway as the page."""
    token = page.evaluate("sessionStorage.getItem('section.token')")
    result = page.request.fetch(
        urljoin(page.url, "/api/" + path),
        method="GET" if data is None else "POST",
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": token_hex(16)},
        data=data,
    )
    if expected_error is not None:
        assert result.status == expected_error, (path, result.status)
    else:
        assert result.ok, (path, result.status, result.json().get("detail"))
    return result.json()


def tab(page: Page, path: str = "/proposals") -> Page:
    # An opener creates a distinct copy of sessionStorage, as in a duplicate tab.
    with page.expect_popup() as popup:
        page.evaluate("path => {window.open(path, '_blank')}", path)
    other = popup.value
    other.set_viewport_size({"width": 1280, "height": 864})
    other.set_default_timeout(10000)
    other.wait_for_url(urljoin(page.url, path))
    return other


def draft(speaker: Page, title: str) -> str:
    rid = api(speaker, "public/rounds")[0]["id"]
    saved = api(
        speaker,
        f"rounds/{rid}/proposals",
        {
            "title": title,
            "abstract": "Идемпотентность и гарантии доставки",
            "public_description": "Практические примеры",
            "committee_notes": "Материалы для ПК",
            "benefit": "Разбор ошибок",
            "audience": "Разработчики",
            "language": "Русский",
            "format": "Доклад",
            "duration_minutes": 30,
        },
    )
    return str(saved["id"])


def check_navigation(editor: Page, private: str) -> None:
    dialogs: list[str] = []

    def cancel(dialog: Dialog) -> None:
        dialogs.append(dialog.type)
        dialog.dismiss()

    editor.on("dialog", cancel)
    url = editor.url
    for target in (
        "nav a[href='/proposals']",
        "a.logo",
        "[aria-label='Выйти']",
        "history",
    ):
        with editor.expect_event("dialog"):
            if target == "history":
                editor.evaluate("history.back()")
            else:
                editor.locator(target).click()
        expect(editor).to_have_url(url)
        expect(editor.locator("[name=title]")).to_have_value(private)
    assert dialogs == ["confirm"] * 4
    editor.set_viewport_size({"width": 390, "height": 844})
    click(editor, "Меню")
    with editor.expect_event("dialog"):
        editor.locator("nav a[href='/proposals']").click()
    click(editor, "Меню")
    with editor.expect_event("dialog"):
        editor.evaluate("location.reload()")
    assert dialogs[-2:] == ["confirm", "beforeunload"]
    expect(editor.locator("[name=title]")).to_have_value(private)
    editor.remove_listener("dialog", cancel)


def assert_conflict(page: Page, command: str, button: str) -> None:
    with page.expect_response(lambda r: r.url.endswith("/" + command)) as response:
        click(page, button)
    assert response.value.status == 409


def two_tabs(speaker: Page, coord: Page, reviewer: Page) -> tuple[str, str]:
    first = draft(speaker, "Доклад для согласования")
    second = draft(speaker, "Доклад для отклонения")
    private = "Черновой текст из другой вкладки"

    # An intervening submission changes status but does not increment the version.
    editor = tab(speaker)
    editor.get_by_role("heading", name="Доклад для согласования").click()
    submitter = tab(speaker, f"/proposals/{first}/show")
    click(editor, "Редактировать")
    expect(editor.get_by_role("button", name="Сохранить черновик")).to_be_disabled()
    editor.locator("[name=title]").fill(private)
    check_navigation(editor, private)
    click(submitter, "Подать заявку")
    expect(submitter.get_by_role("status")).to_contain_text("Заявка подана")
    assert_conflict(editor, "content", "Сохранить черновик")
    expect(editor.get_by_text("Проверьте актуальную заявку")).to_be_visible()
    expect(editor.locator(".proposal-diff")).to_contain_text(private)
    expect(editor.locator("[name=title]")).to_have_value(private)
    expect(editor.get_by_role("button", name="Сохранить черновик")).to_be_disabled()
    shared = api(coord, f"proposals/{first}")
    assert shared["current_version"]["title"] == "Доклад для согласования"
    assert private not in str(shared)
    editor.close()
    submitter.close()

    # An intervening save changes version while the proposal remains a draft.
    editor = tab(speaker, f"/proposals/{second}/show")
    submitter = tab(speaker, f"/proposals/{second}/show")
    expect(
        submitter.get_by_role("heading", name="Доклад для отклонения")
    ).to_be_visible()
    click(editor, "Редактировать")
    editor.locator("[name=title]").fill(private)
    click(editor, "Сохранить черновик")
    expect(editor.get_by_text("Черновик сохранён.")).to_be_visible()
    assert_conflict(submitter, "submit", "Подать заявку")
    expect(submitter.get_by_text("Проверка перед подачей")).to_be_visible()
    expect(submitter.locator(".proposal-diff")).to_contain_text(private)
    assert api(speaker, f"proposals/{second}")["status"] == "draft"
    api(coord, f"proposals/{second}", expected_error=403)
    click(editor, "Редактировать")
    editor.locator("[name=title]").fill("Публичная версия доклада")
    click(editor, "Подать заявку")
    expect(editor.get_by_text("Заявка подана.")).to_be_visible()
    editor.close()
    submitter.close()
    print(
        "PASSED: duplicate tabs, stale edit and submit, history, menu, logo and logout",
        flush=True,
    )

    reviewer_id = api(reviewer, "session")["id"]
    for pid in (first, second):
        api(coord, f"proposals/{pid}/assignments", {"reviewer_id": reviewer_id})
        version = api(coord, f"proposals/{pid}")["version"]
        api(
            reviewer,
            f"proposals/{pid}/reviews",
            {
                "scores": {"Новизна": 4},
                "justification": "Есть полезные примеры",
                "version": version,
            },
        )
    editor = tab(speaker, f"/proposals/{first}/show")
    click(editor, "Редактировать")
    expect(editor.get_by_role("button", name="Сохранить изменения")).to_be_disabled()
    editor.locator("[name=title]").fill("Доклад для согласования ")
    expect(editor.get_by_role("button", name="Сохранить изменения")).to_be_disabled()
    editor.locator("[name=title]").fill("Доклад для согласования")
    editor.locator("[name=committee_notes]").fill("Материалы для ПК")
    click(editor, "Сохранить изменения")
    expect(editor.get_by_text("Изменений нет.", exact=False)).to_be_visible()
    editor.close()
    unchanged = api(coord, f"proposals/{first}")
    assert unchanged["version"] == 1 and unchanged["completed_reviews"] == 1
    print("PASSED: unchanged content retains the rated version", flush=True)
    return first, second


def after_close(
    speaker: Page, coord: Page, reviewer: Page, first: str, second: str
) -> None:
    proposal = f"/proposals/{first}/show"
    editor = tab(speaker, proposal)
    click(editor, "Предложить правки")
    editor.locator("[name=title]").fill("Правки после закрытия")
    click(editor, "Отправить на согласование")
    expect(editor.get_by_text("Правки отправлены на согласование.")).to_be_visible()
    editor.close()

    assessor = tab(reviewer, proposal + "?role=reviewer")
    expect(assessor.get_by_text("Оценка приостановлена", exact=False)).to_be_visible()
    expect(assessor.get_by_role("radio")).to_have_count(0)
    click(assessor, "Заявить самоотвод")
    assessor.get_by_label("Причина самоотвода").fill("Работаю с автором")
    click(assessor, "Подтвердить самоотвод")
    expect(
        assessor.get_by_text("Самоотвод зарегистрирован.", exact=False)
    ).to_be_visible()
    assessor.close()

    chair = tab(coord, proposal)
    click(chair, "Отклонить правки")
    click(chair, "Отклонить")
    expect(chair.get_by_text("0 из 1", exact=True)).to_be_visible()
    expect(chair.get_by_label("Итог рассмотрения")).to_have_count(0)
    api(
        coord,
        f"proposals/{first}/decisions",
        {"outcome": "accepted", "version": 1},
        expected_error=409,
    )
    chair.goto(urljoin(coord.url, f"/proposals/{second}/show"))
    chair.get_by_label("Итог рассмотрения").select_option(value="rejected")
    chair.get_by_label("Комментарий спикеру").fill("Тема не подходит")
    click(chair, "Принять решение")
    click(chair, "Опубликовать решение")
    expect(chair.get_by_text("Учтена при принятии решения")).to_be_visible()
    summary = chair.get_by_text("Учтено при решении", exact=False)
    expect(summary).to_contain_text("1 из 1")
    summary.click()
    expect(chair.locator("details[open]")).to_contain_text("Есть полезные примеры")
    chair.close()
    assert "counted_reviews" not in api(speaker, f"proposals/{second}")["decisions"][0]
    print(
        "PASSED: recusal while approval pending and decision evidence after rejection",
        flush=True,
    )
