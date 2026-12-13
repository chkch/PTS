"use strict";

const importForm = document.getElementById("import-form");
const draftForm = document.getElementById("draft-form");
const debugForm = document.getElementById("debug-form");
const importFields = document.getElementById("import-fields");
const draftFields = document.getElementById("draft-fields");
const debugFields = document.getElementById("debug-fields");
const project = document.getElementById("project");
const credential = document.getElementById("credential");
const requestId = document.getElementById("request-id");
const source = document.getElementById("source");
const version = document.getElementById("version");
const saveDraft = document.getElementById("save-draft");
const expected = document.getElementById("expected");
const result = document.getElementById("result");

const messages = new Map([
  ["AUTHENTICATION_REQUIRED", "需要有效的项目访问令牌。"],
  ["PERMISSION_DENIED", "当前凭据没有此项目的编辑权限。"],
  ["HTTP_REQUEST_DRAFT_INVALID", "请求配置无效。"],
  ["HTTP_REQUEST_DRAFT_VERSION_NOT_FOUND", "未找到该固定草稿版本。"],
  ["HTTP_REQUEST_DRAFT_VERSION_CONFLICT", "草稿版本冲突。请使用新版本保存。"],
  ["HTTP_REQUEST_DRAFT_VERSION_CORRUPT", "草稿版本完整性校验失败。"],
  ["HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE", "草稿存储暂不可用。"],
  ["HTTP_DEBUG_TARGET_DENIED", "目标与服务端为该项目配置的 Mock 不匹配。"],
  ["HTTP_DEBUG_TIMEOUT", "等待 Mock 响应超时。"],
  ["HTTP_DEBUG_TRANSPORT_FAILED", "无法从 Mock 收到响应。"],
]);

let imported = null;
let pending = null;

function show(message, outcome = "") {
  result.textContent = message;
  result.dataset.outcome = outcome;
}

function updateControls() {
  importFields.disabled = pending !== null;
  draftFields.disabled = pending !== null;
  saveDraft.disabled = imported === null;
  debugFields.disabled = pending !== null || !canDebug();
}

function canDebug() {
  const method = imported?.draft.spec.method;
  return method === "GET" || method === "POST";
}

function showImport() {
  show(imported ? `已导入 ${imported.draft.spec.method} 请求` : "");
}

function validPathSegment(value) {
  return value && value.length <= 128 && !/[/\\\s\u0000]/.test(value)
      && value !== "." && value !== "..";
}

function validContext() {
  if (!validPathSegment(project.value.trim())) {
    show("请输入有效的项目 ID。", "failed");
    return false;
  }
  if (!validPathSegment(requestId.value)) {
    show("请输入有效的请求 ID。", "failed");
    return false;
  }
  return true;
}

async function submit({endpoint, method = "POST", payload, onSuccess}) {
  const operation = new AbortController();
  pending = operation;
  updateControls();
  show("正在处理…");
  try {
    const projectId = encodeURIComponent(project.value.trim());
    const token = credential.value;
    const headers = {};
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    const response = await fetch(`/api/v1/projects/${projectId}/${endpoint}`, {
      method,
      mode: "same-origin",
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      headers,
      body: JSON.stringify(payload),
      signal: operation.signal,
    });
    const data = await response.json();
    if (pending !== operation) {
      return;
    }
    if (response.ok) {
      onSuccess(data);
    } else {
      show(messages.get(data.detail?.code) ?? "控制面拒绝了请求。", "failed");
    }
  } catch {
    if (pending === operation) {
      show("未能读取控制面的响应。", "failed");
    }
  } finally {
    if (pending === operation) {
      pending = null;
      updateControls();
    }
  }
}

importForm.addEventListener("input", () => {
  imported = null;
  updateControls();
  showImport();
});

debugForm.addEventListener("input", showImport);
draftForm.addEventListener("input", showImport);

importForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (pending) {
    return;
  }

  imported = null;
  if (!validContext()) {
    updateControls();
    return;
  }
  const submission = {request_id: requestId.value, source: source.value};
  source.value = "";
  submit({
    endpoint: "http-request-drafts",
    payload: submission,
    onSuccess(draft) {
      imported = {draft, submission};
      showImport();
    },
  });
});

function useDraftVersion(method) {
  if (pending || (method === "PUT" && !imported) || !validContext()) {
    return;
  }
  const pinnedVersion = version.value;
  if (!/^[1-9][0-9]{0,127}$/.test(pinnedVersion)) {
    show("请输入有效的固定版本（无前导零的正整数）。", "failed");
    return;
  }
  submit({
    endpoint: `apis/${encodeURIComponent(requestId.value)}/versions/${pinnedVersion}`,
    method,
    payload: method === "PUT" ? imported.draft : undefined,
    onSuccess(data) {
      const action = method === "PUT" ? "已保存草稿" : "已读取草稿";
      show(`${action} · 版本 ${pinnedVersion} · ${data.draft.spec.method} · ${data.content_sha256}`);
    },
  });
}

saveDraft.addEventListener("click", () => useDraftVersion("PUT"));
draftForm.addEventListener("submit", (event) => {
  event.preventDefault();
  useDraftVersion("GET");
});

debugForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (pending || !canDebug() || !/^[1-5][0-9]{2}$/.test(expected.value)) {
    return;
  }

  submit({
    endpoint: "http-request-debug",
    payload: {...imported.submission, expected_status: Number(expected.value)},
    onSuccess(data) {
      const passed = data.assertion_passed === true;
      const verdict = passed ? "断言通过" : "断言不匹配";
      show(`${verdict} · ${data.method} · HTTP ${data.status_code} · ${data.elapsed_ms} ms`,
           passed ? "passed" : "failed");
    },
  });
});

window.addEventListener("pagehide", () => {
  pending?.abort();
  pending = null;
  imported = null;
  importForm.reset();
  draftForm.reset();
  debugForm.reset();
  updateControls();
  showImport();
});
