/* 发布门禁回放页面逻辑（原生 JS，无依赖） */
"use strict";

const $ = (sel) => document.querySelector(sel);
const api = async (path, opts = {}) => {
  const resp = await fetch(path, {
    method: opts.method || "GET",
    headers: { "Content-Type": "application/json" },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await resp.json().catch(() => ({}));
  return { ok: resp.ok, data };
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let currentEvidence = [];

// ---------- 全局状态 ----------
async function loadState() {
  const { data } = await api("/api/state");
  const badge = $("#routeBadge");
  badge.textContent = `路由：${data.route_state}`;
  badge.className = `route-badge ${data.route_state}`;
  document.querySelectorAll(".seg-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.scenario === data.scenario));
  $("#faultPush").checked = !!data.faults.push_failure;
  $("#faultReadback").checked = !!data.faults.readback_mismatch;
  await loadDecision();
  await loadRollouts();
  await loadRuns();
  await loadEvidence();
}

async function loadDecision() {
  const { data } = await api("/api/decisions/latest");
  const v = $("#verdictBadge");
  const tbody = $("#checkTable tbody");
  tbody.innerHTML = "";
  if (!data) {
    v.textContent = "未评估";
    v.className = "verdict-badge";
    $("#gateSummary").textContent = "";
    return;
  }
  v.textContent = data.verdict === "approved" ? "✅ 门禁通过" : "⛔ 门禁拒绝";
  v.className = `verdict-badge ${data.verdict}`;
  $("#gateSummary").textContent = data.summary;
  $("#gateSummary").className = `msg ${data.verdict === "approved" ? "ok" : "err"}`;

  for (const c of data.checks) {
    const tr = document.createElement("tr");
    if (!c.passed && c.blocking) tr.className = "blocking";
    tr.innerHTML = `
      <td>${esc(c.name)}<div class="hint">${esc(c.check_id)}</div></td>
      <td><span class="pill ${c.passed ? "pass" : "fail"}">${c.passed ? "通过" : "未通过"}</span></td>
      <td class="evidence-cell">${esc(JSON.stringify(c.evidence, null, 0))}</td>`;
    tbody.appendChild(tr);
  }
}

async function loadRollouts() {
  const { data } = await api("/api/rollouts");
  const box = $("#rolloutList");
  box.innerHTML = data.length ? "" : '<div class="hint">暂无路由变更</div>';
  for (const e of data) {
    const div = document.createElement("div");
    div.className = `run-item ${e.result}`;
    div.innerHTML = `
      <div>
        <b>${esc(e.from_state)} → ${esc(e.to_state)}</b>
        <span class="pill ${e.result === "success" ? "pass" : "fail"}">${esc(e.result)}</span>
        <div class="hint">${esc(e.reason || "")}</div>
      </div>
      <span class="tag">${new Date(e.created_at * 1000).toLocaleTimeString()}</span>`;
    box.appendChild(div);
  }
}

async function loadRuns() {
  const { data } = await api("/api/replay/runs");
  const box = $("#runList");
  box.innerHTML = data.length ? "" : '<div class="hint">暂无回放任务</div>';
  for (const r of data) {
    const div = document.createElement("div");
    div.className = `run-item ${r.status === "done" ? "success" : "failed"}`;
    div.innerHTML = `
      <div><span class="tag">${esc(r.run_id)}</span> ${esc(r.mode)} · ${r.done}/${r.total} 条
        <span class="pill ${r.status === "done" ? "pass" : "fail"}">${esc(r.status)}</span></div>`;
    box.appendChild(div);
  }
}

// ---------- 证据浏览器 ----------
async function loadEvidence() {
  const { data } = await api("/api/evidence/shadow");
  currentEvidence = data.rows || [];
  renderEvidence();
}

function renderEvidence() {
  const group = $("#filterGroup").value;
  const onlyBias = $("#filterBias").checked;
  const onlySlow = $("#filterSlow").checked;
  const tbody = $("#evidenceTable tbody");
  tbody.innerHTML = "";
  let shown = 0;
  for (const r of currentEvidence) {
    const isBias = r.candidate_correct === 0;
    const isSlow = (r.candidate_latency_ms || 0) > 300;
    if (group && r.grp !== group) continue;
    if (onlyBias && !isBias) continue;
    if (onlySlow && !isSlow) continue;
    shown++;
    const tr = document.createElement("tr");
    tr.className = `${isBias ? "row-bias" : ""} ${isSlow ? "row-slow" : ""}`.trim();
    const tags = [
      isBias ? '<span class="tag-mini bias">偏差</span>' : "",
      isSlow ? '<span class="tag-mini slow">慢流</span>' : "",
      !isBias && !isSlow ? '<span class="tag-mini ok">正常</span>' : "",
    ].join("");
    tr.innerHTML = `
      <td>${esc(r.req_id)}</td>
      <td class="group-${esc(r.grp)}">${esc(r.grp)}</td>
      <td><span class="${r.primary_correct ? "right" : "wrong"}">${r.primary_correct ? "✓" : "✗"}</span>
          ${r.primary_latency_ms?.toFixed(1)}ms${r.primary_error ? ` <span class="wrong">${esc(r.primary_error)}</span>` : ""}</td>
      <td><span class="${r.candidate_correct ? "right" : "wrong"}">${r.candidate_correct ? "✓" : "✗"}</span>
          <span class="${isSlow ? "lat-hot" : ""}">${r.candidate_latency_ms?.toFixed(1)}ms</span>
          ${r.candidate_error ? ` <span class="wrong">${esc(r.candidate_error)}</span>` : ""}</td>
      <td>${tags}</td>`;
    tr.addEventListener("click", () => showDetail(r, isBias, isSlow));
    tbody.appendChild(tr);
  }
  $("#evidenceCount").textContent = `共 ${currentEvidence.length} 条证据，当前展示 ${shown} 条`;
}

function showDetail(r, isBias, isSlow) {
  const d = $("#detail");
  d.classList.remove("hidden");
  const reasons = [];
  if (isBias) reasons.push("候选答案缺少期望关键词（质量证据：分组偏差）");
  if (isSlow) reasons.push(`候选延迟 ${r.candidate_latency_ms?.toFixed(1)}ms 超过 300ms 阈值（延迟证据：慢流）`);
  d.innerHTML = `
    <h3>${esc(r.req_id)} · 分组 ${esc(r.grp)} · 回放任务 ${esc(r.run_id)}</h3>
    <div class="hint">Prompt</div><pre>${esc(r.prompt)}</pre>
    <div class="hint">基线模型 ${esc(r.primary_model)} 输出（${r.primary_latency_ms?.toFixed(1)}ms，${r.primary_correct ? "正确" : "错误"}）</div>
    <pre>${esc(r.primary_text || r.primary_error)}</pre>
    <div class="hint">候选模型 ${esc(r.candidate_model)} 输出（${r.candidate_latency_ms?.toFixed(1)}ms，${r.candidate_correct ? "正确" : "错误"}）</div>
    <pre>${esc(r.candidate_text || r.candidate_error)}</pre>
    ${reasons.length ? `<div class="msg err">⚠ 阻止发布的证据：${reasons.join("；")}</div>`
      : '<div class="msg ok">该请求未触发拦截证据</div>'}`;
}

// ---------- 操作 ----------
async function flash(el, text, ok = true) {
  el.textContent = text;
  el.className = `msg ${ok ? "ok" : "err"}`;
  setTimeout(() => { el.textContent = ""; }, 6000);
}

document.querySelectorAll(".seg-btn").forEach((b) =>
  b.addEventListener("click", async () => {
    const { ok, data } = await api("/api/scenario", { method: "POST", body: { scenario: b.dataset.scenario } });
    if (!ok) return alert(data.error || "场景切换失败");
    await loadState();
  }));

$("#btnApplyFault").addEventListener("click", async () => {
  await api("/api/faults", { method: "POST", body: {
    push_failure: $("#faultPush").checked,
    readback_mismatch: $("#faultReadback").checked,
  }});
  await loadState();
});

$("#btnReplay").addEventListener("click", async () => {
  const btn = $("#btnReplay");
  btn.disabled = true;
  $("#replayMsg").textContent = "回放执行中（slow 场景约需 10 秒）…";
  $("#replayMsg").className = "msg";
  try {
    const rounds = Number($("#rounds").value) || 1;
    const { ok, data } = await api("/api/replay", { method: "POST", body: { rounds } });
    await flash($("#replayMsg"), ok ? `回放完成：${data.run_id}，共 ${data.total} 条影子证据`
      : `回放失败：${data.error || data.reason}`, ok);
    await loadState();
  } finally {
    btn.disabled = false;
  }
});

$("#btnEvaluate").addEventListener("click", async () => {
  const { ok, data } = await api("/api/gate/evaluate", { method: "POST", body: {} });
  if (!ok) return alert(data.error || "评估失败");
  await loadDecision();
  await flash($("#gateSummary"), data.summary, data.verdict === "approved");
});

$("#btnAdvance").addEventListener("click", async () => {
  const { ok, data } = await api("/api/rollout/advance", { method: "POST", body: {} });
  await flash($("#rolloutMsg"), data.reason || (ok ? "变更成功" : "变更失败"), ok);
  await loadState();
});

$("#btnRollback").addEventListener("click", async () => {
  const { ok, data } = await api("/api/rollout/rollback", { method: "POST", body: {} });
  await flash($("#rolloutMsg"), data.reason, ok);
  await loadState();
});

$("#btnReset").addEventListener("click", async () => {
  if (!confirm("确认清空全部影子证据、门禁判定与路由审计，并退回 shadow？")) return;
  await api("/api/reset", { method: "POST", body: {} });
  await loadState();
  $("#detail").classList.add("hidden");
});

["#filterGroup", "#filterBias", "#filterSlow"].forEach((s) =>
  $(s).addEventListener("change", renderEvidence));
$("#btnRefresh").addEventListener("click", loadState);

loadState();
