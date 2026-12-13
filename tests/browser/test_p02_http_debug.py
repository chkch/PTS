"""Run P02 in Chromium against the control-plane factory and the loopback Go Mock."""

import hashlib
import json
import os
import selectors
import socket
import sqlite3
import subprocess
import time
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import httpx
import pytest
from pts_platform.control_plane import app_from_environment
from pts_platform.engines.batch import fixture_wire_digest
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft, parse_http_request_draft
from pts_platform.version_storage import SQLiteVersionRows, VersionTable

PAGE = "/http-request-debug"
EDITOR = "E" * 43
VIEWER = "V" * 43
SYNTHETIC = "synthetic-private-browser-value"
PROJECT = "p02"
NAMESPACE = "p02-browser"
TARGET_PATH = f"/v1/verify?namespace={NAMESPACE}"


@pytest.fixture(scope="module")
def chromium():
    executable = os.environ.get("PTS_TEST_CHROMIUM")
    if not executable:
        pytest.skip("set PTS_TEST_CHROMIUM to run the real browser regression")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable)
        yield browser
        browser.close()


@pytest.fixture
def setup(chromium, tmp_path, monkeypatch):
    import uvicorn

    mock_bin = Path(__file__).resolve().parents[2] / ".local/bin/mock-http"
    with (
        subprocess.Popen([str(mock_bin)], stdout=subprocess.PIPE, text=True) as mock,
        selectors.DefaultSelector() as selector,
    ):
        try:
            selector.register(mock.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=5), "Go Mock did not publish its loopback address"
            mock_origin = json.loads(mock.stdout.readline())["address"]
            for name in (
                "PTS_PROJECT_WRITERS_FILE",
                "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN",
                "PTS_DATASET_POSTGRES_DSN",
                "PTS_EXECUTION_APPROVALS_FILE",
            ):
                monkeypatch.delenv(name, raising=False)
            members = tmp_path / "members.json"
            members.write_text(
                json.dumps(
                    [
                        {
                            "member_id": role,
                            "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                            "project_roles": {PROJECT: role},
                        }
                        for role, token in (("editor", EDITOR), ("viewer", VIEWER))
                    ]
                ),
                encoding="utf-8",
            )
            fixtures = tmp_path / "fixtures.json"
            fixtures.write_text(
                json.dumps(
                    [
                        {
                            "project_id": PROJECT,
                            "port": urlsplit(mock_origin).port,
                            "path": "/v1/verify",
                            "namespace": NAMESPACE,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
            monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "datasets.sqlite"))
            monkeypatch.setenv("PTS_HTTP_DEBUG_FIXTURES_FILE", str(fixtures))
            with (
                socket.socket() as listener,
                httpx.Client(base_url=mock_origin, trust_env=False, timeout=2) as admin,
            ):
                listener.bind(("127.0.0.1", 0))
                origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
                server = uvicorn.Server(
                    uvicorn.Config(app_from_environment(), log_level="warning", access_log=False)
                )
                thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
                thread.start()
                try:
                    deadline = time.monotonic() + 5
                    while not server.started and thread.is_alive() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    assert server.started, "control plane did not start"
                    yield origin, mock_origin, admin
                finally:
                    server.should_exit = True
                    thread.join(timeout=5)
                    assert not thread.is_alive(), "control plane did not stop"
        finally:
            mock.terminate()
            mock.wait(timeout=5)


@pytest.fixture
def browser_page(chromium, setup):
    origin, _, _ = setup
    context = chromium.new_context(service_workers="block")
    context.set_default_timeout(5000)
    blocked = []

    def same_origin_only(route):
        if route.request.url.startswith(f"{origin}/"):
            route.continue_()
        else:
            blocked.append(route.request.url)
            route.abort()

    context.route("**/*", same_origin_only)
    page = context.new_page()
    try:
        assert page.goto(f"{origin}{PAGE}").status == 200, (
            "P02 page must be served by control plane"
        )
        yield page
    finally:
        context.close()
        assert not blocked, "browser attempted to contact an origin outside the control plane"


def mock_verification(admin):
    response = admin.get("/__admin/verification", params={"namespace": NAMESPACE})
    response.raise_for_status()
    return response.json()


@pytest.mark.parametrize(("method", "expected"), [("GET", 200), ("POST", 201)])
def test_import_and_one_status_assertion(browser_page, setup, method, expected):
    from playwright.sync_api import expect

    origin, mock_origin, admin = setup
    target = mock_origin + TARGET_PATH
    body = None
    headers = {}
    source = target
    if method == "POST":
        source = f"""curl '{target}' --json '{{"z":"{SYNTHETIC}","a":1}}'"""
        body = f'{{"a":1,"z":"{SYNTHETIC}"}}'
        headers = {"content-type": "application/json"}
    digest = fixture_wire_digest(
        {"method": method, "url": target, "headers": headers, "body": body}
    )
    admin.post(
        f"/__admin/expect?namespace={NAMESPACE}", json={"digests": [digest]}
    ).raise_for_status()

    page = browser_page
    page.get_by_label("项目 ID").fill(PROJECT)
    token = page.get_by_label("项目访问令牌")
    expect(token).to_have_attribute("type", "password")
    token.fill(EDITOR)
    source_field = page.get_by_label("URL 或 cURL")
    source_field.fill(source)
    with page.expect_response(
        f"{origin}/api/v1/projects/{PROJECT}/http-request-drafts"
    ) as imported:
        page.get_by_role("button", name="导入").click()
    assert imported.value.status == 200
    expect(page.get_by_role("status")).to_have_text(f"已导入 {method} 请求")
    expect(source_field).to_have_value("")
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}

    status_field = page.get_by_label("预期状态码")
    send = page.get_by_role("button", name="发送一次")
    status_field.fill("600")
    send.click()
    assert mock_verification(admin)["received"] == 0
    status_field.fill(str(expected))
    with page.expect_response(f"{origin}/api/v1/projects/{PROJECT}/http-request-debug") as debugged:
        send.click()
    result = debugged.value.json()
    assert debugged.value.status == 200
    assert set(result) == {"method", "status_code", "elapsed_ms", "assertion_passed"}
    assert result["assertion_passed"] is (expected == 200)
    expect(page.get_by_role("status")).to_have_text(
        f"{'断言通过' if expected == 200 else '断言不匹配'} · {method} · HTTP 200 · "
        f"{result['elapsed_ms']} ms"
    )
    assert SYNTHETIC not in page.locator("body").inner_text()
    assert mock_verification(admin) == {"received": 1, "matched": 1, "mismatched": 0}

    status_field.fill("202")
    expect(page.get_by_role("status")).to_have_text(f"已导入 {method} 请求")
    page.get_by_label("项目 ID").fill("other")
    expect(send).to_be_disabled()
    assert mock_verification(admin)["received"] == 1


def test_denials_are_redacted_and_do_not_send(browser_page, setup):
    from playwright.sync_api import expect

    origin, mock_origin, admin = setup
    page = browser_page
    project = page.get_by_label("项目 ID")
    token = page.get_by_label("项目访问令牌")
    source = page.get_by_label("URL 或 cURL")
    result = page.get_by_role("status")
    target = mock_origin + TARGET_PATH

    def import_draft(project_id, credential, value, status, message):
        project.fill(project_id)
        token.fill(credential)
        source.fill(value)
        with page.expect_response(
            f"{origin}/api/v1/projects/{project_id}/http-request-drafts"
        ) as response:
            page.get_by_role("button", name="导入").click()
        assert response.value.status == status
        expect(result).to_have_text(message)
        expect(source).to_have_value("")

    import_draft(PROJECT, "", target, 401, "需要有效的项目访问令牌。")
    import_draft(PROJECT, VIEWER, target, 403, "当前凭据没有此项目的编辑权限。")
    import_draft("other", EDITOR, target, 403, "当前凭据没有此项目的编辑权限。")
    import_draft(
        PROJECT,
        EDITOR,
        f"curl '{target}' -H 'Authorization: Bearer {SYNTHETIC}'",
        422,
        "请求配置无效。",
    )
    import_draft(PROJECT, EDITOR, f"{target}&token={SYNTHETIC}", 200, "已导入 GET 请求")
    page.get_by_label("预期状态码").fill("200")
    with page.expect_response(f"{origin}/api/v1/projects/{PROJECT}/http-request-debug") as denied:
        page.get_by_role("button", name="发送一次").click()
    assert denied.value.status == 403
    expect(result).to_have_text("目标与服务端为该项目配置的 Mock 不匹配。")
    assert SYNTHETIC not in page.locator("body").inner_text()
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}


def test_save_retry_conflict_and_read_original_version_after_refresh(browser_page, setup):
    from playwright.sync_api import expect

    origin, mock_origin, admin = setup
    page = browser_page
    request_id = "fixed-request"
    first_version = "9007199254740993"
    next_version = "9007199254740994"
    target = mock_origin + TARGET_PATH
    result = page.get_by_role("status")
    assert page.get_by_role("button", name="保存草稿").count() == 1

    def version_url(version):
        return f"{origin}/api/v1/projects/{PROJECT}/apis/{request_id}/versions/{version}"

    def fill_context():
        page.get_by_label("项目 ID").fill(PROJECT)
        page.get_by_label("项目访问令牌").fill(EDITOR)
        page.get_by_label("请求 ID").fill(request_id)

    def import_source(value):
        page.get_by_label("URL 或 cURL").fill(value)
        with page.expect_response(
            f"{origin}/api/v1/projects/{PROJECT}/http-request-drafts"
        ) as response:
            page.get_by_role("button", name="导入").click()
        assert response.value.status == 200
        return response.value.json()

    def save(version, status):
        page.get_by_label("固定版本").fill(version)
        with page.expect_response(version_url(version)) as response:
            page.get_by_role("button", name="保存草稿").click()
        assert response.value.request.method == "PUT"
        assert response.value.status == status
        return response.value.json()

    fill_context()
    original = import_source(target)
    first = save(first_version, 200)
    assert first["version"] == int(first_version)
    assert first["status"] == "draft"
    assert first["draft"] == original
    assert first["draft"]["spec"]["request_id"] == request_id
    digest = first["content_sha256"]
    expect(result).to_have_text(f"已保存草稿 · 版本 {first_version} · GET · {digest}")
    assert save(first_version, 200) == first
    assert mock_verification(admin)["received"] == 0

    updated = import_source(f"""curl '{target}' --json '{{"value":"{SYNTHETIC}"}}'""")
    save(first_version, 409)
    expect(result).to_contain_text("草稿版本冲突")
    second = save(next_version, 200)
    assert second["version"] == int(next_version)
    expect(result).to_contain_text(f"已保存草稿 · 版本 {next_version} · POST")
    assert second["draft"] == updated
    assert second["content_sha256"] != first["content_sha256"]
    assert mock_verification(admin)["received"] == 0

    assert page.reload().status == 200
    fill_context()
    expect(page.get_by_role("button", name="保存草稿")).to_be_disabled()
    expect(page.get_by_role("button", name="发送一次")).to_be_disabled()
    page.get_by_label("固定版本").fill(first_version)
    with page.expect_response(version_url(first_version)) as response:
        page.get_by_role("button", name="读取固定版本").click()
    assert response.value.request.method == "GET"
    assert response.value.status == 200
    assert response.value.json() == first
    expect(result).to_have_text(f"已读取草稿 · 版本 {first_version} · GET · {digest}")
    assert target not in page.locator("body").inner_text()
    assert SYNTHETIC not in page.locator("body").inner_text()
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}


def test_draft_controls_preserve_authorization_and_redact_denials(browser_page, setup):
    from playwright.sync_api import expect

    origin, mock_origin, admin = setup
    page = browser_page
    project = page.get_by_label("项目 ID")
    credential = page.get_by_label("项目访问令牌")
    request_id = page.get_by_label("请求 ID")
    version = page.get_by_label("固定版本")
    read = page.get_by_role("button", name="读取固定版本")
    save = page.get_by_role("button", name="保存草稿")
    result = page.get_by_role("status")
    target = mock_origin + TARGET_PATH
    assert read.count() == 1

    project.fill(PROJECT)
    request_id.fill("denials")
    version.fill("01")
    read.click()
    expect(result).to_contain_text("请输入有效的固定版本")
    version.fill("1")

    def read_version(project_id, token, status, message):
        project.fill(project_id)
        credential.fill(token)
        with page.expect_response(
            f"{origin}/api/v1/projects/{project_id}/apis/denials/versions/1"
        ) as response:
            read.click()
        assert response.value.status == status
        expect(result).to_have_text(message)

    read_version(PROJECT, "", 401, "需要有效的项目访问令牌。")
    read_version(PROJECT, VIEWER, 403, "当前凭据没有此项目的编辑权限。")
    read_version("other", EDITOR, 403, "当前凭据没有此项目的编辑权限。")
    read_version(PROJECT, EDITOR, 404, "未找到该固定草稿版本。")

    source = page.get_by_label("URL 或 cURL")
    source.fill(target)
    page.get_by_role("button", name="导入").click()
    expect(save).to_be_enabled()
    request_id.fill("other-id")
    expect(save).to_be_disabled()

    source.fill(f"curl '{target}' -H 'Authorization: Bearer {SYNTHETIC}'")
    with page.expect_response(
        f"{origin}/api/v1/projects/{PROJECT}/http-request-drafts"
    ) as rejected:
        page.get_by_role("button", name="导入").click()
    assert rejected.value.status == 422
    assert SYNTHETIC not in rejected.value.text()
    expect(result).to_have_text("请求配置无效。")
    expect(source).to_have_value("")
    expect(save).to_be_disabled()
    assert SYNTHETIC not in page.locator("body").inner_text()
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}


def test_publish_selected_saved_version_only_after_confirmation(browser_page, setup, tmp_path):
    from playwright.sync_api import expect

    origin, mock_origin, admin = setup
    page = browser_page
    publish = page.get_by_role("button", name="发布固定版本")
    confirm = page.get_by_label("已核对内容摘要")
    assert publish.count() == 1

    page.get_by_label("项目 ID").fill(PROJECT)
    page.get_by_label("项目访问令牌").fill(EDITOR)
    page.get_by_label("请求 ID").fill("selected")
    version = page.get_by_label("固定版本")
    source = page.get_by_label("URL 或 cURL")
    read = page.get_by_role("button", name="读取固定版本")
    save = page.get_by_role("button", name="保存草稿")
    expect(publish).to_be_disabled()
    first, second = "9007199254740993", "9007199254740994"
    base = f"{origin}/api/v1/projects/{PROJECT}/apis/selected/versions"
    path = f"{base}/{first}/publication"
    target = f"{mock_origin}{TARGET_PATH}&token={SYNTHETIC}"

    def save_version(number):
        version.fill(number)
        with page.expect_response(f"{base}/{number}") as saved:
            save.click()
        assert saved.value.status == 200
        return saved.value.json()["content_sha256"]

    def read_first():
        version.fill(first)
        with page.expect_response(f"{base}/{first}") as loaded:
            read.click()
        assert loaded.value.status == 200
        assert loaded.value.json()["content_sha256"] == digest
        expect(confirm).not_to_be_checked()
        expect(publish).to_be_disabled()

    source.fill(target)
    page.get_by_role("button", name="导入").click()
    digest = save_version(first)
    expect(confirm).to_be_enabled()
    expect(publish).to_be_disabled()
    source.fill(mock_origin + TARGET_PATH)
    page.get_by_role("button", name="导入").click()
    next_digest = save_version(second)
    assert next_digest != digest
    read_first()
    expect(page.locator("#publication-selection")).to_have_text(
        f"所选草稿 · 项目 {PROJECT} · 请求 selected · 版本 {first} · {digest}"
    )
    confirm.check()
    expect(publish).to_be_enabled()

    for field, original, changed in [
        (version, first, second),
        (page.get_by_label("请求 ID"), "selected", "different"),
        (page.get_by_label("项目 ID"), PROJECT, "other"),
        (page.get_by_label("项目访问令牌"), EDITOR, VIEWER),
        (source, "", f"{mock_origin}{TARGET_PATH}"),
    ]:
        field.fill(changed)
        expect(publish).to_be_disabled()
        field.fill(original)
        expect(publish).to_be_disabled()
        read_first()
        confirm.check()

    source.fill(f"{mock_origin}{TARGET_PATH}")
    read_first()
    confirm.check()
    with page.expect_response(
        f"{origin}/api/v1/projects/{PROJECT}/http-request-drafts"
    ) as imported:
        page.get_by_role("button", name="导入").click()
    assert imported.value.status == 200
    expect(publish).to_be_disabled()
    read_first()

    params = {"content_sha256": digest}
    headers = {"Authorization": f"Bearer {EDITOR}"}
    assert page.request.get(path, params=params, headers=headers).status == 404

    confirm.check()
    reference = dict(
        project_id=PROJECT,
        request_id="selected",
        version=int(first),
        content_sha256=digest,
        status="published",
    )
    for _ in range(2):
        with page.expect_response(path) as published:
            publish.click()
        response = published.value
        assert response.request.method == "PUT"
        assert response.request.post_data_json == params
        assert response.status == 200
        assert response.json() == reference
        expect(page.get_by_role("status")).to_have_text(
            f"已发布 · 项目 {PROJECT} · 请求 selected · 版本 {first} · {digest}"
        )

    assert page.request.get(path, params=params, headers=headers).json() == reference
    assert (
        page.request.get(
            f"{base}/{second}/publication",
            params={"content_sha256": next_digest},
            headers=headers,
        ).status
        == 404
    )
    with sqlite3.connect(tmp_path / "datasets.sqlite") as database:
        assert database.execute(
            "SELECT project_id, request_id, version, content_sha256, content "
            "FROM http_api_publications"
        ).fetchall() == [(PROJECT, "selected", first, digest, b"")]
    assert target not in page.locator("body").inner_text()
    assert SYNTHETIC not in page.locator("body").inner_text()
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}


def test_publication_denials_require_rechecking_the_saved_digest(browser_page, setup, tmp_path):
    from playwright.sync_api import expect

    origin, mock_origin, admin = setup
    page = browser_page
    publish = page.get_by_role("button", name="发布固定版本")
    confirm = page.get_by_label("已核对内容摘要")
    assert publish.count() == 1

    page.get_by_label("项目 ID").fill(PROJECT)
    page.get_by_label("项目访问令牌").fill(EDITOR)
    page.get_by_label("请求 ID").fill("publish-denials")
    page.get_by_label("URL 或 cURL").fill(mock_origin + TARGET_PATH)
    page.get_by_role("button", name="导入").click()
    base = f"{origin}/api/v1/projects/{PROJECT}/apis/publish-denials/versions/1"
    path = f"{base}/publication"
    with page.expect_response(base) as saved:
        page.get_by_role("button", name="保存草稿").click()
    assert saved.value.status == 200
    digest = saved.value.json()["content_sha256"]

    wrong_digest = "0" * 64 if digest != "0" * 64 else "1" * 64
    for overrides, status, code, message in [
        (
            {"post_data": json.dumps({"content_sha256": wrong_digest})},
            409,
            "HTTP_REQUEST_DRAFT_REF_MISMATCH",
            "草稿摘要不匹配。请重新读取固定版本并核对摘要。",
        ),
        (
            {"headers": {"authorization": f"Bearer {VIEWER}", "content-type": "application/json"}},
            403,
            "PERMISSION_DENIED",
            "当前凭据没有此项目的编辑权限。",
        ),
        (
            {"url": path.replace(f"/projects/{PROJECT}/", "/projects/other/")},
            403,
            "PERMISSION_DENIED",
            "当前凭据没有此项目的编辑权限。",
        ),
    ]:
        # Forward to the real control plane with the rejected digest, role or project.
        def send_rejected_publication(route, *, overrides=overrides):
            response = route.fetch(**overrides)
            route.fulfill(response=response)

        page.route(path, send_rejected_publication, times=1)
        confirm.check()
        with page.expect_response(path) as rejected:
            publish.click()
        assert rejected.value.status == status
        assert rejected.value.json()["detail"]["code"] == code
        expect(page.get_by_role("status")).to_have_text(message)
        expect(publish).to_be_disabled()
        expect(confirm).not_to_be_checked()
        with page.expect_response(base) as loaded:
            page.get_by_role("button", name="读取固定版本").click()
        assert loaded.value.status == 200

    assert (
        page.request.get(
            path, params={"content_sha256": digest}, headers={"Authorization": f"Bearer {EDITOR}"}
        ).status
        == 404
    )
    with sqlite3.connect(tmp_path / "datasets.sqlite") as database:
        assert database.execute("SELECT COUNT(*) FROM http_api_publications").fetchone() == (0,)
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}


@pytest.fixture
def published_readback(browser_page, setup, tmp_path):
    origin, mock_origin, admin = setup
    database = tmp_path / "datasets.sqlite"
    drafts = SQLiteVersionRows(database, VersionTable.HTTP_DRAFT)
    publications = SQLiteVersionRows(database, VersionTable.HTTP_PUBLICATION)
    store = HttpDraftVersionStore(drafts, publications)
    request_id = "readback"
    first, second = "9007199254740993", "9007199254740994"
    source = f"{mock_origin}{TARGET_PATH}&token={SYNTHETIC}"
    draft = parse_http_request_draft(PROJECT, request_id, source)
    data = draft.model_dump(mode="json")
    secret_id = "synthetic-browser-secret-ref"
    data["config"]["headers"] = [
        {"name": "authorization", "value": {"secret_id": secret_id, "version": 2}},
    ]
    draft = HttpRequestDraft.model_validate(data)
    first_saved = store.save(PROJECT, request_id, int(first), draft)
    reference = store.publish(PROJECT, request_id, int(first), first_saved.content_sha256)
    second_saved = store.save(
        PROJECT,
        request_id,
        int(second),
        parse_http_request_draft(PROJECT, request_id, mock_origin + TARGET_PATH),
    )

    def stored_rows():
        with sqlite3.connect(database) as db:
            return (
                db.execute("SELECT * FROM http_api_publications ORDER BY version").fetchall(),
                db.execute("SELECT * FROM http_draft_versions ORDER BY version").fetchall(),
            )

    before = stored_rows()
    requests = []
    browser_page.on(
        "request",
        lambda request: requests.append(request) if "/api/v1/" in request.url else None,
    )
    yield origin, reference, second_saved, requests
    assert stored_rows() == before
    assert all(request.method == "GET" and request.post_data is None for request in requests)
    assert mock_verification(admin) == {"received": 0, "matched": 0, "mismatched": 0}
    assert SYNTHETIC not in browser_page.locator("body").inner_text()
    assert secret_id not in browser_page.locator("body").inner_text()


def test_read_published_reference_after_refresh(browser_page, published_readback):
    from playwright.sync_api import expect

    origin, reference, _, requests = published_readback
    page = browser_page
    page.reload()
    read = page.get_by_role("button", name="查询已发布引用")
    assert read.count() == 1
    page.get_by_label("项目 ID").fill(PROJECT)
    page.get_by_label("项目访问令牌").fill(EDITOR)
    page.get_by_label("请求 ID").fill(reference.request_id)
    page.get_by_label("固定版本").fill(str(reference.version))
    page.get_by_label("发布内容摘要").fill(reference.content_sha256)
    expect(page.get_by_role("status")).to_have_text("")
    assert not requests

    path = f"{origin}/api/v1/projects/{PROJECT}/apis/{reference.request_id}/versions"
    query = f"{path}/{reference.version}/publication?content_sha256={reference.content_sha256}"
    with page.expect_response(query) as loaded:
        read.click()
    assert loaded.value.status == 200
    assert loaded.value.json() == reference.model_dump()
    assert loaded.value.headers["cache-control"] == "no-store"
    status = page.get_by_role("status")
    expect(status).to_have_text(
        f"已读取发布引用 · 项目 {PROJECT} · 请求 {reference.request_id} · "
        f"版本 {reference.version} · {reference.content_sha256}"
    )
    expect(page.get_by_label("已核对内容摘要")).to_be_disabled()
    expect(page.get_by_role("button", name="发布固定版本")).to_be_disabled()
    page.get_by_label("发布内容摘要").fill("a" * 64)
    expect(status).to_have_text("")
    assert [request.url for request in requests] == [query]


def test_read_published_reference_denials(browser_page, published_readback):
    from playwright.sync_api import expect

    origin, reference, second, requests = published_readback
    page = browser_page
    read = page.get_by_role("button", name="查询已发布引用")
    assert read.count() == 1
    page.get_by_label("请求 ID").fill(reference.request_id)
    status = page.get_by_role("status")
    wrong_digest = "0" * 64 if reference.content_sha256 != "0" * 64 else "1" * 64
    for project, token, version, digest, http_status, code, message in [
        (
            PROJECT,
            EDITOR,
            second.version,
            second.content_sha256,
            404,
            "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND",
            "未找到该固定版本的发布引用。",
        ),
        (
            PROJECT,
            EDITOR,
            reference.version,
            wrong_digest,
            409,
            "HTTP_REQUEST_DRAFT_REF_MISMATCH",
            "发布内容摘要不匹配。请核对后重试。",
        ),
        (
            PROJECT,
            VIEWER,
            reference.version,
            reference.content_sha256,
            403,
            "PERMISSION_DENIED",
            "当前凭据没有此项目的编辑权限。",
        ),
        (
            "other",
            EDITOR,
            reference.version,
            reference.content_sha256,
            403,
            "PERMISSION_DENIED",
            "当前凭据没有此项目的编辑权限。",
        ),
        (
            PROJECT,
            "",
            reference.version,
            reference.content_sha256,
            401,
            "AUTHENTICATION_REQUIRED",
            "需要有效的项目访问令牌。",
        ),
    ]:
        page.get_by_label("项目 ID").fill(project)
        page.get_by_label("项目访问令牌").fill(token)
        page.get_by_label("固定版本").fill(str(version))
        page.get_by_label("发布内容摘要").fill(digest)
        path = f"{origin}/api/v1/projects/{project}/apis/{reference.request_id}/versions"
        with page.expect_response(
            f"{path}/{version}/publication?content_sha256={digest}"
        ) as denied:
            read.click()
        assert denied.value.status == http_status
        assert denied.value.json()["detail"]["code"] == code
        expect(status).to_have_text(message)

    page.get_by_label("项目访问令牌").fill(EDITOR)
    page.get_by_label("发布内容摘要").fill("invalid")
    read.click()
    expect(status).to_have_text("请输入 64 位小写十六进制内容摘要。")
    assert len(requests) == 5
