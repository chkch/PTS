"""Exercise fixed scenario drafts in Chromium with a synthetic control plane."""

import hashlib
import json
import socket
import sqlite3
import time
from threading import Thread

import pytest
from pts_platform.control_plane import app_from_environment
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft, parse_http_request_draft
from pts_platform.version_storage import SQLiteVersionRows, VersionTable

PROJECT = "b03"
OTHER_PROJECT = "elsewhere"
EDITOR = "E" * 43
VIEWER = "V" * 43
OTHER_EDITOR = "O" * 43
SCENARIO = "serial-check"
VERSION = "9" * 128
PRIVATE_INPUT = "synthetic-browser-private"
SECRET_ID = "synthetic-scenario-secret-ref"
TARGET = f"https://scenario.invalid/check?token={PRIVATE_INPUT}"


@pytest.fixture
def scenario_browser(chromium, tmp_path, monkeypatch):
    import uvicorn

    for name in (
        "PTS_PROJECT_WRITERS_FILE",
        "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN",
        "PTS_DATASET_POSTGRES_DSN",
        "PTS_EXECUTION_APPROVALS_FILE",
        "PTS_HTTP_DEBUG_FIXTURES_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    members = tmp_path / "members.json"
    members.write_text(
        json.dumps(
            [
                {
                    "member_id": name,
                    "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                    "project_roles": {project: role},
                }
                for name, token, project, role in (
                    ("editor", EDITOR, PROJECT, "editor"),
                    ("viewer", VIEWER, PROJECT, "viewer"),
                    ("other", OTHER_EDITOR, OTHER_PROJECT, "editor"),
                )
            ]
        ),
        encoding="utf-8",
    )
    database = tmp_path / "datasets.sqlite"
    monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
    monkeypatch.setenv("PTS_DATASET_DB", str(database))
    app = app_from_environment()
    store = HttpDraftVersionStore(
        SQLiteVersionRows(database, VersionTable.HTTP_DRAFT),
        SQLiteVersionRows(database, VersionTable.HTTP_PUBLICATION),
    )
    first_version = 10**127 + 1
    first = parse_http_request_draft(PROJECT, "lookup", TARGET).model_dump(mode="json")
    first["config"]["headers"] = [
        {"name": "authorization", "value": {"secret_id": SECRET_ID, "version": 2}},
    ]
    saved = store.save(PROJECT, "lookup", first_version, HttpRequestDraft.model_validate(first))
    a = store.publish(PROJECT, "lookup", first_version, saved.content_sha256)
    for project, request_id, version in (
        (PROJECT, "lookup", first_version + 1),
        (PROJECT, "confirm", 1),
        (OTHER_PROJECT, "foreign", 1),
    ):
        draft = parse_http_request_draft(project, request_id, TARGET)
        saved = store.save(project, request_id, version, draft)
        reference = store.publish(project, request_id, version, saved.content_sha256)
        if request_id == "confirm":
            b = reference
        if request_id == "foreign":
            foreign = reference

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address = listener.getsockname()
        origin = f"http://{address[0]}:{address[1]}"
        context = chromium.new_context(service_workers="block")
        context.set_default_timeout(5000)
        blocked = []
        resolve = socket.getaddrinfo
        connect = socket.socket.connect

        def local_only_resolve(host, *args, **kwargs):
            if host != address[0]:
                blocked.append("DNS outside the control plane")
                raise AssertionError(blocked[-1])
            return resolve(host, *args, **kwargs)

        def local_only_connect(sock, destination):
            if destination != address:
                blocked.append("connection outside the control plane")
                raise AssertionError(blocked[-1])
            return connect(sock, destination)

        def local_only_browser(route):
            if route.request.url.startswith(f"{origin}/"):
                route.continue_()
            else:
                blocked.append("browser request outside the control plane")
                route.abort()

        monkeypatch.setattr(socket, "getaddrinfo", local_only_resolve)
        monkeypatch.setattr(socket.socket, "connect", local_only_connect)
        context.route("**/*", local_only_browser)
        page = context.new_page()
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", access_log=False, ws="none")
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            yield page, origin, (a, b, foreign), database
        finally:
            context.close()
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert not blocked


def open_editor(page, origin):
    url = f"{origin}/projects/{PROJECT}/http-scenario-drafts"
    assert page.goto(url).status == 200, "B03 editor must be served by the control plane"
    return url


def fill_reference(page, reference, *, digest=None):
    page.get_by_label("已发布请求 ID").fill(reference.request_id)
    page.get_by_label("发布版本").fill(str(reference.version))
    page.get_by_label("发布内容摘要").fill(digest or reference.content_sha256)


def reference_text(reference):
    return (
        f"项目 {reference.project_id} · 请求 {reference.request_id} · "
        f"版本 {reference.version} · {reference.content_sha256}"
    )


def test_reorder_save_and_restore_exact_fixed_version(scenario_browser):
    from playwright.sync_api import expect

    page, origin, (a, b, _), _ = scenario_browser
    url = open_editor(page, origin)
    page.get_by_label("项目访问令牌").fill(EDITOR)
    page.get_by_label("场景 ID").fill(SCENARIO)
    page.get_by_label("场景版本").fill(VERSION)
    add = page.get_by_role("button", name="加入步骤")
    rows = page.locator("#steps li p")
    for index, reference in enumerate((a, b, a), start=1):
        fill_reference(page, reference)
        add.click()
        expect(rows).to_have_count(index)
    expect(rows).to_have_text([reference_text(a), reference_text(b), reference_text(a)])
    page.locator("#steps li").nth(1).get_by_role("button", name="上移").click()
    expected_steps = [b.model_dump(), a.model_dump(), a.model_dump()]
    expect(rows).to_have_text([reference_text(b), reference_text(a), reference_text(a)])

    path = f"{origin}/api/v1/projects/{PROJECT}/http-scenario-drafts/{SCENARIO}/versions/{VERSION}"
    save = page.get_by_role("button", name="保存草稿")
    with page.expect_response(path) as saved:
        save.click()
    assert saved.value.status == 200
    stored = saved.value.json()
    assert json.loads(saved.value.request.post_data) == {"mode": "serial", "steps": expected_steps}
    assert stored["version"] == int(VERSION)
    assert stored["draft"]["steps"] == [
        {**step, "on_failure": "stop_transaction"} for step in expected_steps
    ]
    assert saved.value.headers["cache-control"] == "no-store"
    status = page.get_by_role("status")
    expect(status).to_have_text(f"已保存草稿 · 版本 {VERSION} · {stored['content_sha256']}")

    page.locator("#steps li").first.get_by_role("button", name="下移").click()
    expect(status).to_have_text("")
    with page.expect_response(path) as conflict:
        save.click()
    assert conflict.value.status == 409
    expect(status).to_have_text("场景版本冲突。请使用新版本保存。")

    page.reload()
    expect(page).to_have_url(f"{url}?scenario={SCENARIO}&version={VERSION}")
    expect(page.get_by_label("项目访问令牌")).to_have_value("")
    expect(page.get_by_label("场景版本")).to_have_value(VERSION)
    expect(rows).to_have_count(0)
    page.get_by_label("项目访问令牌").fill(EDITOR)
    with page.expect_response(path) as loaded:
        page.get_by_role("button", name="读取固定版本").click()
    assert loaded.value.request.method == "GET"
    assert loaded.value.json() == stored
    expect(rows).to_have_text([reference_text(b), reference_text(a), reference_text(a)])
    expect(status).to_have_text(f"已读取草稿 · 版本 {VERSION} · {stored['content_sha256']}")

    for sensitive in (EDITOR, PRIVATE_INPUT, SECRET_ID, "scenario.invalid"):
        assert sensitive not in page.url
        assert sensitive not in page.locator("body").inner_text()
        assert sensitive not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")


def test_rejected_references_and_project_access_leave_no_draft(scenario_browser):
    from playwright.sync_api import expect

    page, origin, (reference, _, foreign), database = scenario_browser
    open_editor(page, origin)
    page.get_by_label("场景 ID").fill(SCENARIO)
    page.get_by_label("场景版本").fill("1")
    status = page.get_by_role("status")
    token_field = page.get_by_label("项目访问令牌")
    read = page.get_by_role("button", name="读取固定版本")
    add = page.get_by_role("button", name="加入步骤")
    save = page.get_by_role("button", name="保存草稿")
    path = f"{origin}/api/v1/projects/{PROJECT}/http-scenario-drafts/{SCENARIO}/versions/1"
    for token, code in (("", 401), (VIEWER, 403), (OTHER_EDITOR, 403)):
        token_field.fill(token)
        with page.expect_response(path) as denied:
            read.click()
        assert denied.value.status == code
        expect(status).to_have_text(
            "需要有效的项目访问令牌。" if code == 401 else "当前凭据没有此项目的编辑权限。"
        )

    token_field.fill(EDITOR)
    for ref, digest, code, message in (
        (reference, "0" * 64, 409, "发布内容摘要不匹配。请核对后重试。"),
        (foreign, foreign.content_sha256, 404, "未找到该固定版本的发布引用。"),
    ):
        fill_reference(page, ref, digest=digest)
        query = (
            f"{origin}/api/v1/projects/{PROJECT}/apis/{ref.request_id}/versions/{ref.version}"
            f"/publication?content_sha256={digest}"
        )
        with page.expect_response(query) as denied:
            add.click()
        assert denied.value.status == code
        expect(status).to_have_text(message)
        expect(save).to_be_disabled()
        expect(page.locator("#steps li")).to_have_count(0)

    fill_reference(page, reference)
    add.click()
    expect(save).to_be_enabled()
    for token, code in ((VIEWER, 403), (OTHER_EDITOR, 403)):
        token_field.fill(token)
        with page.expect_response(path) as denied:
            save.click()
        assert denied.value.status == code
        assert denied.value.json() == {"detail": {"code": "PERMISSION_DENIED"}}
        expect(status).to_have_text("当前凭据没有此项目的编辑权限。")

    page.locator("#steps li").first.get_by_role("button", name="移除").click()
    expect(page.locator("#steps li")).to_have_count(0)
    expect(save).to_be_disabled()

    with sqlite3.connect(database) as db:
        assert db.execute("SELECT COUNT(*) FROM http_scenario_draft_versions").fetchone() == (0,)
