(function () {
  const api = "/api/snaps";
  const title = "快照钉";

  async function refreshTable() {
    const rows = await SM.get(api);
    SM.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "snap_code"]);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: page,
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }

  function buildCardShell(snap) {
    const card = document.createElement("div");
    card.className = "review-card";
    card.dataset.snap = String(snap.snap_code || "");
    card.dataset.gateState = "loading";
    card.innerHTML =
      "<div class='review-card-head'>"
      + "<h3>" + SM.esc(snap.snap_code)
      + " <span class='muted'>卷册 " + SM.esc(snap.vol_code) + "</span></h3>"
      + "<div class='row' style='gap:6px'>" + SM.chipForStatus(snap.status)
      + "<a class='chip' style='text-decoration:none' href='/promotes.html?snap="
      + encodeURIComponent(String(snap.snap_code || "")) + "'>升正详情 →</a>"
      + "</div></div>"
      + "<div class='review-release'><p class='muted'>门槛裁决加载中…</p></div>"
      + "<div class='row review-action' style='margin-top:10px'>"
      + "<button type='button' class='promote-btn review-promote' disabled>回写升正</button>"
      + "<span class='muted review-hint'>等待门槛裁决。</span>"
      + "</div>";
    return card;
  }

  // 每张回看卡都独立调用同一个 gate.snapshot，拿到与升正详情/裁定附页
  // 完全相同的 release 三态判定；按钮是否可回写只由 release.ready + 角色决定。
  async function fillCard(snap, card) {
    const releaseEl = card.querySelector(".review-release");
    const btn = card.querySelector(".review-promote");
    const hint = card.querySelector(".review-hint");
    let out;
    try {
      out = await SM.get("/api/gate/snapshot?snap=" + encodeURIComponent(String(snap.snap_code || "")));
    } catch (e) {
      releaseEl.innerHTML = "<p><span class='chip warn'>裁决读取失败：" + SM.esc(e.message || String(e)) + "</span></p>";
      hint.textContent = "裁决不可用，回写保持锁定。";
      btn.disabled = true;
      return;
    }
    const rel = out.release || { state: "chain_locked", ready: false, checks: [], block_reasons: [] };
    SM.renderRelease(releaseEl, rel);
    card.dataset.gateState = rel.state || "";
    card.classList.remove("is-locked", "is-ready");
    card.classList.add(rel.ready ? "is-ready" : "is-locked");

    const snapCode = String(snap.snap_code || "");
    const rows = (out.promotes || []).filter((r) => String(r.snap_code || "") === snapCode);
    const row = rows.find((r) => String(r.status || "") !== "已升正") || rows[0] || null;
    if (!row) {
      btn.dataset.promoId = "";
      btn.disabled = true;
      btn.classList.remove("ready");
      btn.textContent = "无升正主行 · 不可回写";
      hint.textContent = "该快照还没有升正主行，请先到升正放行页登记主行。";
      return;
    }
    btn.dataset.promoId = String(row.id);
    if (String(row.status || "") === "已升正") {
      btn.disabled = true;
      btn.classList.remove("ready");
      btn.textContent = "已升正 · 正式边已落";
      hint.textContent = SM.esc(row.promo_code) + " 已正式升正；回看仅作账实对照，双岗重复回写会被串行锁驳回。";
      return;
    }
    if (rel.ready && SM.writable()) {
      btn.disabled = false;
      btn.classList.add("ready");
      btn.textContent = "回写升正 · " + row.promo_code;
      hint.textContent = "分数过关且六项链齐；回写与升正向导、裁定附页走同一后端裁决与串行锁。";
      return;
    }
    btn.disabled = true;
    btn.classList.remove("ready");
    btn.textContent = "门槛锁 · 不可回写";
    hint.textContent = rel.state === "score_locked"
      ? "低分禁令未解除：" + ((rel.score_gate || {}).reason || "分数未过门槛")
      : ((rel.block_reasons || []).join("；") || "链门未齐，回写会被全盘驳回。");
  }

  async function loadReview() {
    const list = document.getElementById("review-list");
    const focusInput = (document.getElementById("review-focus").value || "").trim();
    const q = new URLSearchParams(location.search).get("snap") || "";
    const focus = focusInput || q;
    const resp = await SM.get(api);
    const snaps = resp.items || [];
    let targets = snaps;
    if (focus) {
      const hit = snaps.filter((r) => String(r.snap_code || "") === focus || String(r.vol_code || "") === focus);
      if (hit.length) targets = hit;
    }
    if (!targets.length) {
      list.innerHTML = "<p class='muted'>暂无快照钉记录。</p>";
      return;
    }
    list.innerHTML = "";
    const cards = targets.map((snap) => {
      const card = buildCardShell(snap);
      list.appendChild(card);
      return { snap: snap, card: card };
    });
    await Promise.all(cards.map((c) => fillCard(c.snap, c.card)));
    if (focus) {
      const target = cards.find((c) => String(c.snap.snap_code) === focus) || cards[0];
      if (target && target.card.scrollIntoView) target.card.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  function bind() {
    SM.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refreshTable().catch((e) => SM.flash(e, true));
    document.getElementById("btn-review-refresh").onclick = () => loadReview().catch((e) => SM.flash(e, true));
    document.getElementById("review-focus").addEventListener("keydown", (e) => {
      if (e.key === "Enter") loadReview().catch((err) => SM.flash(err, true));
    });

    // 事件委托：回看卡是动态渲染的，回写按钮统一走升正状态写口，
    // 与 promotes.js / scrubs.js 完全同一条服务端裁决链。
    document.getElementById("review-list").addEventListener("click", async (e) => {
      const btn = e.target.closest ? e.target.closest(".review-promote") : null;
      if (!btn) return;
      const id = btn.dataset.promoId;
      if (!id) { SM.flash("该回看卡没有可回写的升正主行", true); return; }
      btn.disabled = true;
      try {
        await SM.post("/api/promotes/" + id + "/status", { status: "已升正" });
        SM.flash("回看卡回写升正成功：正式升正边已落", false);
        await refreshTable().catch(() => {});
        await loadReview();
      } catch (ex) {
        SM.flash(ex, true);
        await loadReview().catch(() => {});
      }
    });

    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await SM.post(api, body);
        SM.flash(title + "已写入", false);
        e.target.reset();
        await refreshTable();
        await loadReview().catch(() => {});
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
      try {
        await SM.boot(title);
        await refreshTable();
        await loadReview();
      } catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
