"use strict";

const importForm = document.getElementById("import-form");
const debugForm = document.getElementById("debug-form");
const importFields = document.getElementById("import-fields");
const debugFields = document.getElementById("debug-fields");
const project = document.getElementById("project");
const credential = document.getElementById("credential");
const source = document.getElementById("source");
const expected = document.getElementById("expected");
const result = document.getElementById("result");

const messages = new Map([
  ["AUTHENTICATION_REQUIRED", "需要有效的项目访问令牌。"],
  ["PERMISSION_DENIED", "当前凭据没有此项目的编辑权限。"],
  ["HTTP_REQUEST_DRAFT_INVALID", "请求配置无效。"],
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
  debugFields.disabled = pending !== null || imported === null;
}

function showImport() {
  show(imported ? `已导入 ${imported.method} 请求` : "");
}

async function submit(endpoint, payload, onSuccess) {
  const operation = new AbortController();
  pending = operation;
  updateControls();
  show("正在处理…");
  try {
    const projectId = encodeURIComponent(project.value.trim());
    const token = credential.value;
    const headers = {"Content-Type": "application/json"};
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    const response = await fetch(`/api/v1/projects/${projectId}/${endpoint}`, {
      method: "POST",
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

importForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (pending) {
    return;
  }

  imported = null;
  const projectId = project.value.trim();
  if (!projectId || /[\/\s]/.test(projectId) || projectId === "." || projectId === "..") {
    updateControls();
    show("请输入有效的项目 ID。", "failed");
    return;
  }
  const draft = {request_id: "browser-debug", source: source.value};
  source.value = "";
  submit("http-request-drafts", draft, (data) => {
    const method = data.spec?.method;
    if (method !== "GET" && method !== "POST") {
      show("调试支持 GET 或 POST 请求。", "failed");
      return;
    }
    imported = {draft, method};
    showImport();
  });
});

debugForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (pending || !imported || !/^[1-5][0-9]{2}$/.test(expected.value)) {
    return;
  }

  submit("http-request-debug", {...imported.draft, expected_status: Number(expected.value)}, (data) => {
    const passed = data.assertion_passed === true;
    const verdict = passed ? "断言通过" : "断言不匹配";
    show(`${verdict} · ${data.method} · HTTP ${data.status_code} · ${data.elapsed_ms} ms`,
         passed ? "passed" : "failed");
  });
});

window.addEventListener("pagehide", () => {
  pending?.abort();
  pending = null;
  imported = null;
  importForm.reset();
  debugForm.reset();
  updateControls();
  showImport();
});
