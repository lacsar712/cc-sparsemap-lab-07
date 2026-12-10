(function () {
  const api = "/api/promotes";
  const title = "升正放行";
  let wizardRows = [];
  let selectedId = null;

  async function refreshTable() {
    const rows = await SM.get(api);
    SM.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "promo_code", "snap_code"]);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: page,
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }

  function renderReconcile(data) {
    const box = document.getElementById("reconcile-box");
    if (!box) return;
    const c = data.counts || {};
    const checks = (data.checks || []).map((ch) =>
      "<li>" + (ch.ok ? "<span class='rec-ok'>通过</span>" : "<span class='rec-bad'>不符</span>")
      + " " + SM.esc(ch.name) + "：" + SM.esc(ch.detail) + "</li>").join("");
    box.innerHTML =
      "<p>" + (data.ok ? "<span class='chip ok' data-reconcile-ok='1'>账实一致</span>"
                        : "<span class='chip warn' data-reconcile-ok='0'>页面对账失败</span>")
      + " <strong>" + SM.esc(data.summary_zh || "") + "</strong></p>"
      + "<p class='kv-line'>正式主行 <b>" + c.formal_main + "</b> · 升正边 <b>" + c.ledger_edge
      + "</b> · 待办/影子主行 <b>" + c.pending_main + "</b>（不计正式） · 已钉快照 <b>" + c.pinned_snap
      + "</b> · 驳回留痕 <b>" + c.rejected_attempts + "</b></p>"
      + "<ul>" + checks + "</ul>";
    box.dataset.reconcileOk = data.ok ? "1" : "0";
  }

  async function loadReconcile() {
    try { renderReconcile(await SM.get("/api/consistency/reconcile")); }
    catch (e) { const box = document.getElementById("reconcile-box"); if (box) box.textContent = e.message || String(e); }
  }

  function currentRow() {
    return wizardRows.find((r) => String(r.id) === String(selectedId)) || null;
  }

  function renderWizard() {
    const sel = document.getElementById("wizard-target");
    const detail = document.getElementById("wizard-detail");
    const meta = document.getElementById("wizard-meta");
    const btn = document.getElementById("btn-wizard-promote");
    const hint = document.getElementById("wizard-action-hint");
    const row = currentRow();
    if (!row) {
      detail.innerHTML = "<p class='muted'>没有升正主行，请先在下方写入。</p>";
      btn.disabled = true;
      btn.textContent = "执行升正（双岗串行）";
      hint.textContent = "无主行可升。";
      return;
    }
    const rel = row.release || { state: "chain_locked", ready: false, checks: [], summary_zh: "暂无判定" };
    meta.innerHTML = "主行 <b>" + SM.esc(row.promo_code) + "</b> · 快照 <b>" + SM.esc(row.snap_code)
      + "</b>" + (row.vol_code ? " · 卷册 <b>" + SM.esc(row.vol_code) + "</b>" : "")
      + " · 主行状态 " + SM.chipForStatus(row.status)
      + (row.snap && row.snap.status ? " · 快照状态 " + SM.chipForStatus(row.snap.status) : "")
      + (row.ledger ? " · 升正边 " + SM.esc(row.ledger.ledger_key) : " · 尚无正式升正边");
    SM.renderRelease(detail, rel);
    detail.setAttribute("data-gate-state", rel.state || "");

    const alreadyFormal = String(row.status || "") === "已升正" || !!row.ledger;
    const canRole = SM.writable();
    if (alreadyFormal) {
      btn.disabled = true;
      btn.classList.remove("ready");
      btn.textContent = "已升正 · 正式边已落";
      hint.textContent = "同一一致性册已有正式升正边，重复抢点会被串行驳回。";
    } else if (rel.ready && canRole) {
      btn.disabled = false;
      btn.classList.add("ready");
      btn.textContent = "执行升正 · 落正式边";
      hint.textContent = "分数过门槛且六项链齐；双岗同戳也只成一次。";
    } else {
      btn.disabled = true;
      btn.classList.remove("ready");
      btn.textContent = "升正已锁定 · 不可点";
      hint.textContent = rel.state === "score_locked"
        ? "低分禁令未解除：" + ((rel.score_gate || {}).reason || "分数未过门槛")
        : (rel.block_reasons || []).join("；") || "链上条件未齐。";
    }
  }

  async function loadWizard(preferId) {
    const data = await SM.get("/api/promotes/wizard");
    wizardRows = data.items || [];
    const sel = document.getElementById("wizard-target");
    const q = new URLSearchParams(location.search);
    const wantPromo = q.get("promo") || "";
    const wantSnap = q.get("snap") || "";
    sel.innerHTML = wizardRows.map((r) => {
      const state = (r.release || {}).state || "";
      const tag = state === "ready" ? "可升" : state === "score_locked" ? "低分锁定" : "链未齐";
      return "<option value='" + r.id + "'>" + SM.esc(r.promo_code) + " · " + SM.esc(r.snap_code)
        + " · " + SM.esc(r.status) + " · " + tag + "</option>";
    }).join("");
    let pick = preferId || selectedId;
    if (!pick) {
      const byPromo = wizardRows.find((r) => wantPromo && r.promo_code === wantPromo);
      const bySnap = wizardRows.find((r) => wantSnap && r.snap_code === wantSnap);
      const pendingLocked = wizardRows.find((r) => r.status !== "已升正" && (r.release || {}).state === "score_locked");
      const pending = wizardRows.find((r) => r.status !== "已升正");
      const chosen = byPromo || bySnap || pendingLocked || pending || wizardRows[0];
      pick = chosen ? chosen.id : null;
    }
    selectedId = pick ? String(pick) : null;
    if (selectedId) sel.value = selectedId;
    renderWizard();
  }

  async function refresh() {
    await refreshTable();
    await loadWizard();
    await loadReconcile();
  }

  function bind() {
    SM.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => SM.flash(e, true));
    document.getElementById("btn-wizard-reload").onclick = () => loadWizard().then(loadReconcile).catch((e) => SM.flash(e, true));
    document.getElementById("btn-reconcile").onclick = () => loadReconcile().catch((e) => SM.flash(e, true));
    document.getElementById("wizard-target").onchange = (e) => { selectedId = e.target.value; renderWizard(); };

    document.getElementById("btn-wizard-promote").onclick = async () => {
      const row = currentRow();
      if (!row) return;
      const btn = document.getElementById("btn-wizard-promote");
      btn.disabled = true;
      try {
        await SM.post(api + "/" + row.id + "/status", { status: "已升正" });
        SM.flash("升正成功：" + row.promo_code + " 已落正式升正边", false);
        await refresh();
      } catch (ex) {
        SM.flash(ex, true);
        await loadWizard(row.id).catch(() => {});
        await loadReconcile().catch(() => {});
      }
    };

    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await SM.post(api, body);
        SM.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { SM.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await SM.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        SM.renderRelease(document.getElementById("readiness-box"), out.release);
      } catch (ex) { SM.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await SM.boot(title); await refresh(); }
      catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
