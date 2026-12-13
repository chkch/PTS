"use strict";

const scenarioForm = document.getElementById("scenario-form");
const referenceForm = document.getElementById("reference-form");
const scenarioFields = document.getElementById("scenario-fields");
const referenceFields = document.getElementById("reference-fields");
const credential = document.getElementById("credential");
const scenarioId = document.getElementById("scenario-id");
const scenarioVersion = document.getElementById("scenario-version");
const requestId = document.getElementById("request-id");
const referenceVersion = document.getElementById("reference-version");
const referenceDigest = document.getElementById("reference-digest");
const save = document.getElementById("save");
const add = document.getElementById("add");
const list = document.getElementById("steps");
const result = document.getElementById("result");

const versionPattern = /^[1-9][0-9]{0,127}$/;
const digestPattern = /^[a-f0-9]{64}$/;
const maxSteps = 100;
const pageUrl = new URL(location.href);
const projectId = decodeURIComponent(pageUrl.pathname.split("/")[2]);
const api = `/api/v1/projects/${encodeURIComponent(projectId)}`;

const messages = new Map([
  ["AUTHENTICATION_REQUIRED", "需要有效的项目访问令牌。"],
  ["PERMISSION_DENIED", "当前凭据没有此项目的编辑权限。"],
  ["HTTP_SCENARIO_DRAFT_INVALID", "场景草稿无效。请核对版本和步骤。"],
  ["HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND", "未找到该固定场景版本。"],
  ["HTTP_SCENARIO_DRAFT_VERSION_CONFLICT", "场景版本冲突。请使用新版本保存。"],
  ["HTTP_SCENARIO_DRAFT_VERSION_CORRUPT", "场景版本完整性校验失败。"],
  ["HTTP_SCENARIO_DRAFT_STORAGE_UNAVAILABLE", "场景草稿存储暂不可用。"],
  ["HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND", "未找到该固定版本的发布引用。"],
  ["HTTP_REQUEST_DRAFT_REF_MISMATCH", "发布内容摘要不匹配。请核对后重试。"],
]);

let steps = [];
let pending = null;

function show(message, outcome = "") {
  result.textContent = message;
  result.dataset.outcome = outcome;
}

function pathSegment(value) {
  return typeof value === "string" && value.length > 0 && value.length <= 128
      && !/[/\\\s\u0000]/.test(value) && value !== "." && value !== "..";
}

function validReference(ref) {
  return ref?.status === "published" && ref.project_id === projectId
      && pathSegment(ref.request_id) && typeof ref.version === "string"
      && versionPattern.test(ref.version) && typeof ref.content_sha256 === "string"
      && digestPattern.test(ref.content_sha256);
}

function updateControls() {
  scenarioFields.disabled = referenceFields.disabled = pending !== null;
  save.disabled = steps.length === 0;
  add.disabled = steps.length >= maxSteps;
  for (const button of list.querySelectorAll("button")) {
    button.disabled = pending !== null || button.dataset.atBoundary === "true";
  }
}

function editButton(label, atBoundary, edit) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.dataset.atBoundary = atBoundary;
  button.addEventListener("click", () => {
    edit();
    show("");
    render();
  });
  return button;
}

function render() {
  list.replaceChildren(...steps.map((step, index) => {
    const row = document.createElement("li");
    const text = document.createElement("p");
    text.textContent = `项目 ${step.project_id} · 请求 ${step.request_id} · 版本 ${step.version} · ${step.content_sha256}`;
    const actions = document.createElement("div");
    actions.className = "draft-actions";
    actions.append(
      editButton("上移", index === 0, () => {
        [steps[index - 1], steps[index]] = [steps[index], steps[index - 1]];
      }),
      editButton("下移", index === steps.length - 1, () => {
        [steps[index], steps[index + 1]] = [steps[index + 1], steps[index]];
      }),
      editButton("移除", false, () => steps.splice(index, 1)),
    );
    row.append(text, actions);
    return row;
  }));
  updateControls();
}

async function submit(path, method, body, onSuccess) {
  const operation = new AbortController();
  pending = operation;
  updateControls();
  show("正在处理…");
  try {
    if (!pathSegment(projectId)) {
      show("项目 ID 无效。", "failed");
      return;
    }
    const headers = {};
    if (credential.value) {
      headers.Authorization = `Bearer ${credential.value}`;
    }
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const response = await fetch(api + path, {
      method,
      body,
      headers,
      mode: "same-origin",
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      signal: operation.signal,
    });
    // Recover integer tokens from the JSON text before Number rounding can change a version.
    const data = JSON.parse(await response.text(), (key, value, context) =>
      key === "version" && typeof value === "number" ? context.source : value);
    if (operation.signal.aborted) {
      return;
    }
    if (response.ok) {
      onSuccess(data);
    } else {
      show(messages.get(data?.detail?.code) ?? "控制面拒绝了请求。", "failed");
    }
  } catch {
    if (!operation.signal.aborted) {
      show("未能处理控制面的响应。", "failed");
    }
  } finally {
    if (pending === operation) {
      pending = null;
      updateControls();
    }
  }
}

referenceForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (pending || steps.length >= maxSteps) {
    return;
  }
  const id = requestId.value;
  const version = referenceVersion.value;
  const digest = referenceDigest.value;
  if (!pathSegment(id) || !versionPattern.test(version) || !digestPattern.test(digest)) {
    show("请输入有效的请求 ID、发布版本和 64 位小写十六进制摘要。", "failed");
    return;
  }
  const path = `/apis/${encodeURIComponent(id)}/versions/${version}/publication?content_sha256=${digest}`;
  submit(path, "GET", undefined, (ref) => {
    if (!validReference(ref) || ref.request_id !== id || ref.version !== version
        || ref.content_sha256 !== digest) {
      show("控制面返回的发布引用不一致。", "failed");
      return;
    }
    steps.push(ref);
    render();
    show(`已加入步骤 ${steps.length}`, "passed");
  });
});

function useScenarioVersion(method) {
  if (pending || (method === "PUT" && steps.length === 0)) {
    return;
  }
  const id = scenarioId.value;
  const version = scenarioVersion.value;
  if (!pathSegment(id) || !versionPattern.test(version)) {
    show("请输入有效的场景 ID 和固定版本。", "failed");
    return;
  }
  const path = `/http-scenario-drafts/${encodeURIComponent(id)}/versions/${version}`;
  const body = method === "PUT" ? JSON.stringify({
    mode: "serial",
    steps: steps.map(({request_id, version, content_sha256}) => ({
      project_id: projectId,
      request_id,
      version: JSON.rawJSON(version),
      content_sha256,
      status: "published",
    })),
  }) : undefined;
  submit(path, method, body, (data) => {
    const stored = data?.draft?.steps;
    if (data?.status !== "draft" || data.project_id !== projectId || data.scenario_id !== id
        || data.version !== version || !digestPattern.test(data.content_sha256)
        || data.draft?.mode !== "serial" || !Array.isArray(stored)
        || stored.length < 1 || stored.length > maxSteps || !stored.every(validReference)) {
      show("控制面返回的场景草稿无效。", "failed");
      return;
    }
    steps = stored;
    pageUrl.search = new URLSearchParams({scenario: id, version});
    history.replaceState(null, "", pageUrl);
    render();
    const action = method === "PUT" ? "已保存草稿" : "已读取草稿";
    show(`${action} · 版本 ${version} · ${data.content_sha256}`, "passed");
  });
}

function restoreLocation() {
  const id = pageUrl.searchParams.get("scenario");
  const version = pageUrl.searchParams.get("version");
  if (pathSegment(id) && versionPattern.test(version)) {
    scenarioId.value = id;
    scenarioVersion.value = version;
  }
}

scenarioForm.addEventListener("submit", (event) => {
  event.preventDefault();
  useScenarioVersion("GET");
});
save.addEventListener("click", () => useScenarioVersion("PUT"));
scenarioForm.addEventListener("input", () => show(""));
referenceForm.addEventListener("input", () => show(""));

window.addEventListener("pagehide", () => {
  pending?.abort();
  pending = null;
  steps = [];
  scenarioForm.reset();
  referenceForm.reset();
  restoreLocation();
  render();
  show("");
});

document.getElementById("scenario-project").textContent = `项目 ${projectId}`;
restoreLocation();
render();
