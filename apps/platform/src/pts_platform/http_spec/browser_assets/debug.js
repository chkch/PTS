"use strict";

const importForm = document.getElementById("import-form");
const draftForm = document.getElementById("draft-form");
const publicationQueryForm = document.getElementById("publication-query-form");
const debugForm = document.getElementById("debug-form");
const importFields = document.getElementById("import-fields");
const draftFields = document.getElementById("draft-fields");
const publicationQueryFields = document.getElementById("publication-query-fields");
const debugFields = document.getElementById("debug-fields");
const project = document.getElementById("project");
const credential = document.getElementById("credential");
const requestId = document.getElementById("request-id");
const source = document.getElementById("source");
const version = document.getElementById("version");
const saveDraft = document.getElementById("save-draft");
const publicationSelection = document.getElementById("publication-selection");
const confirmPublication = document.getElementById("confirm-publication");
const publishVersion = document.getElementById("publish-version");
const publicationDigest = document.getElementById("publication-digest");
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
  ["HTTP_REQUEST_DRAFT_PUBLICATION_INVALID", "发布请求无效。请重新读取固定版本并核对摘要。"],
  ["HTTP_REQUEST_DRAFT_REF_MISMATCH", "草稿摘要不匹配。请重新读取固定版本并核对摘要。"],
  ["HTTP_DEBUG_TARGET_DENIED", "目标与服务端为该项目配置的 Mock 不匹配。"],
  ["HTTP_DEBUG_TIMEOUT", "等待 Mock 响应超时。"],
  ["HTTP_DEBUG_TRANSPORT_FAILED", "无法从 Mock 收到响应。"],
]);

const publicationQueryMessages = new Map([
  ["HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND", "未找到该固定版本的发布引用。"],
  ["HTTP_REQUEST_DRAFT_REF_MISMATCH", "发布内容摘要不匹配。请核对后重试。"],
  ["HTTP_REQUEST_DRAFT_PUBLICATION_INVALID", "发布引用查询无效。请核对版本和摘要。"],
]);

let imported = null;
let selectedPublication = null;
let pending = null;

function show(message, outcome = "") {
  result.textContent = message;
  result.dataset.outcome = outcome;
}

function updateControls() {
  importFields.disabled = pending !== null;
  draftFields.disabled = pending !== null;
  publicationQueryFields.disabled = pending !== null;
  saveDraft.disabled = imported === null;
  confirmPublication.disabled = selectedPublication === null;
  publishVersion.disabled = selectedPublication === null || !confirmPublication.checked;
  debugFields.disabled = pending !== null || !canDebug();
}

function describeReference({projectId, requestId, pinnedVersion, digest}) {
  return `项目 ${projectId} · 请求 ${requestId} · 版本 ${pinnedVersion} · ${digest}`;
}

function selectPublication(selection, confirmed = false) {
  selectedPublication = selection;
  confirmPublication.checked = confirmed;
  publicationSelection.hidden = selection === null;
  publicationSelection.textContent = selection ? `所选草稿 · ${describeReference(selection)}` : "";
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

function draftEndpoint(id, pinnedVersion) {
  return `apis/${encodeURIComponent(id)}/versions/${pinnedVersion}`;
}

function validPinnedVersion(pinnedVersion) {
  if (!/^[1-9][0-9]{0,127}$/.test(pinnedVersion)) {
    show("请输入有效的固定版本（无前导零的正整数）。", "failed");
    return false;
  }
  return true;
}

function matchesPublishedReference(data, {projectId, requestId, pinnedVersion, digest}) {
  // JSON numbers can round. The exact version used for the lookup and display is the path text.
  return data.status === "published" && data.project_id === projectId
      && data.request_id === requestId && data.version === Number(pinnedVersion)
      && data.content_sha256 === digest;
}

async function submit({endpoint, method = "POST", payload, errorMessages, onSuccess}) {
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
      const code = data.detail?.code;
      show(errorMessages?.get(code) ?? messages.get(code) ?? "控制面拒绝了请求。", "failed");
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
  selectPublication(null);
  updateControls();
  showImport();
});

debugForm.addEventListener("input", showImport);
publicationDigest.addEventListener("input", showImport);
version.addEventListener("input", () => {
  selectPublication(null);
  updateControls();
  showImport();
});
confirmPublication.addEventListener("change", updateControls);

importForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (pending) {
    return;
  }

  imported = null;
  selectPublication(null);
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
  const pinnedVersion = version.value;
  if (pending || (method === "PUT" && !imported) || !validContext()
      || !validPinnedVersion(pinnedVersion)) {
    return;
  }
  const projectId = project.value.trim();
  const id = requestId.value;
  selectPublication(null);
  submit({
    endpoint: draftEndpoint(id, pinnedVersion),
    method,
    payload: method === "PUT" ? imported.draft : undefined,
    onSuccess(data) {
      const spec = data.draft?.spec;
      const digest = data.content_sha256;
      if (data.status !== "draft" || spec?.project_id !== projectId || spec.request_id !== id
          || data.version !== Number(pinnedVersion)
          || typeof digest !== "string" || !/^[a-f0-9]{64}$/.test(digest)) {
        show("控制面返回的草稿引用无效。", "failed");
        return;
      }
      // Use the exact path version for the reference, even when JSON rounds the response number.
      selectPublication({projectId, requestId: id, pinnedVersion, digest});
      const action = method === "PUT" ? "已保存草稿" : "已读取草稿";
      show(`${action} · 版本 ${pinnedVersion} · ${spec.method} · ${digest}`);
    },
  });
}

publishVersion.addEventListener("click", () => {
  const selection = selectedPublication;
  if (pending || !selection || !confirmPublication.checked) {
    return;
  }
  selectPublication(null);
  if (selection.projectId !== project.value.trim() || selection.requestId !== requestId.value
      || selection.pinnedVersion !== version.value) {
    updateControls();
    show("请重新读取固定版本并核对摘要。", "failed");
    return;
  }
  submit({
    endpoint: `${draftEndpoint(selection.requestId, selection.pinnedVersion)}/publication`,
    method: "PUT",
    payload: {content_sha256: selection.digest},
    onSuccess(data) {
      if (!matchesPublishedReference(data, selection)) {
        show("控制面返回的发布引用与所选草稿不一致。", "failed");
        return;
      }
      selectPublication(selection, true);
      show(`已发布 · ${describeReference(selection)}`, "passed");
    },
  });
});

saveDraft.addEventListener("click", () => useDraftVersion("PUT"));
draftForm.addEventListener("submit", (event) => {
  event.preventDefault();
  useDraftVersion("GET");
});

publicationQueryForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const pinnedVersion = version.value;
  if (pending || !validContext() || !validPinnedVersion(pinnedVersion)) {
    return;
  }
  const digest = publicationDigest.value;
  if (!/^[a-f0-9]{64}$/.test(digest)) {
    show("请输入 64 位小写十六进制内容摘要。", "failed");
    return;
  }

  const reference = {
    projectId: project.value.trim(),
    requestId: requestId.value,
    pinnedVersion,
    digest,
  };
  const path = draftEndpoint(reference.requestId, reference.pinnedVersion);
  submit({
    endpoint: `${path}/publication?content_sha256=${reference.digest}`,
    method: "GET",
    errorMessages: publicationQueryMessages,
    onSuccess(data) {
      if (!matchesPublishedReference(data, reference)) {
        show("控制面返回的发布引用与查询条件不一致。", "failed");
        return;
      }
      show(`已读取发布引用 · ${describeReference(reference)}`, "passed");
    },
  });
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
  selectPublication(null);
  importForm.reset();
  draftForm.reset();
  publicationQueryForm.reset();
  debugForm.reset();
  updateControls();
  showImport();
});
