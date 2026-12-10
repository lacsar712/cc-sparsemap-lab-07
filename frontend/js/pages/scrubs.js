(function () {
  const api = "/api/scrubs";
  const title = "校验扫描";
  let linkedPromoId = null;

  async function refreshTable() {
    const rows = await SM.get(api);
    SM.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "scrub_code"]);
    const sum = await SM.get(api + "/summary");
    const bundle = await SM.get(api + "/bundle");
    const page = await SM.get(api + "/page");
    document.getElementById("summary-box").textContent = JSON.stringify({
      summary: sum,
      page: page,
      bundle_head: (bundle.lines || []).slice(0, 2)
    }, null, 2);
  }

  // 从裁定附页的同一份 snapshot 判定里挑关联升正主行：
  // 优先 out.snap_ref 命中的快照，优先尚未正式的主行。
  function pickLinkedPromo(out) {
    const rows = out.promotes || [];
    const snapRef = out.snap_ref || "";
    let cand = snapRef ? rows.filter((r) => String(r.snap_code || "") === snapRef) : [];
    if (!cand.length) cand = rows.slice();
    if (!cand.length) return null;
    return cand.find((r) => String(r.status || "") !== "已升正") || cand[0];
  }

  // 附页升正按钮与升正向导共用 release 裁决与同一个 status 写口，
  // 低分锁定时这里同样 disabled —— 不存在「只挡按钮、回看仍假绿」。
  function renderVerdictAction(out) {
    const btn = document.getElementById("btn-scrub-promote");
    const hint = document.getElementById("scrub-promote-hint");
    const row = pickLinkedPromo(out);
    if (!row) {
      linkedPromoId = null;
      btn.dataset.promoId = "";
      btn.disabled = true;
      btn.classList.remove("ready");
      btn.textContent = "对关联升正主行执行升正";
      hint.textContent = "该卷册/快照下没有升正主行，请先到升正放行页写入。";
      return;
    }
    linkedPromoId = String(row.id);
    btn.dataset.promoId = linkedPromoId;
    const rel = out.release || { state: "chain_locked", ready: false, checks: [], block_reasons: [] };
    const alreadyFormal = String(row.status || "") === "已升正";
    if (alreadyFormal) {
      btn.disabled = true;
      btn.classList.remove("ready");
      btn.textContent = "关联主行已升正 · 正式边已落";
      hint.textContent = SM.esc(row.promo_code) + "（" + SM.esc(row.snap_code)
        + "）已是正式升正；双岗重复抢点会被服务端串行锁驳回。";
      return;
    }
    if (rel.ready && SM.writable()) {
      btn.disabled = false;
      btn.classList.add("ready");
      btn.textContent = "执行升正 · " + row.promo_code;
      hint.textContent = "分数过门槛且六项链齐；点击走与升正向导同一后端裁决，双岗同戳只成一次。";
      return;
    }
    btn.disabled = true;
    btn.classList.remove("ready");
    btn.textContent = "升正已锁定 · 不可点";
    if (rel.state === "score_locked") {
      hint.textContent = "低分禁令未解除：" + ((rel.score_gate || {}).reason || "分数未过门槛");
    } else {
      hint.textContent = (rel.block_reasons || []).join("；") || "链上条件未齐，升正请求会被全盘驳回。";
    }
  }

  async function loadVerdict() {
    const input = document.getElementById("verdict-ref");
    const ref = (input.value || "VOL-A").trim() || "VOL-A";
    const panel = document.getElementById("verdict-panel");
    panel.textContent = "读取中…";
    const out = await SM.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
    SM.renderRelease(panel, out.release);
    panel.setAttribute("data-snap-ref", out.snap_ref || "");
    renderVerdictAction(out);
    return out;
  }

  function renderReplayResult(res, head) {
    const box = document.getElementById("verdict-out");
    const lines = [];
    lines.push(head);
    lines.push("对照结论：" + (res.consistent ? "一致 ✓ 分块摘要与整段回放对齐" : "不一致 ✗ " + (res.mismatch || "")));
    lines.push("记录数=" + res.record_count + " · 块大小=" + res.chunk_size + " · 块数=" + res.chunk_count);
    lines.push("整段 digest=" + res.whole_digest);
    lines.push("分块 digest=" + res.chunk_digest);
    lines.push("整段摘要=" + (res.whole_summary && res.whole_summary.summary_text || ""));
    lines.push("分块摘要=" + (res.chunk_summary && res.chunk_summary.summary_text || ""));
    box.textContent = lines.join("\n");
  }

  function bind() {
    SM.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refreshTable().catch((e) => SM.flash(e, true));
    document.getElementById("btn-verdict-load").onclick = () => loadVerdict().catch((e) => SM.flash(e, true));

    document.getElementById("btn-scrub-promote").onclick = async () => {
      const btn = document.getElementById("btn-scrub-promote");
      const id = btn.dataset.promoId || linkedPromoId;
      if (!id) { SM.flash("没有可升正的关联主行", true); return; }
      btn.disabled = true;
      try {
        await SM.post("/api/promotes/" + id + "/status", { status: "已升正" });
        SM.flash("升正成功：关联主行已落正式升正边", false);
        await refreshTable().catch(() => {});
        await loadVerdict();
      } catch (ex) {
        SM.flash(ex, true);
        await loadVerdict().catch(() => {});
      }
    };

    document.getElementById("btn-verdict-whole").onclick = async () => {
      const text = document.getElementById("verdict-text").value;
      if (!text.trim()) { SM.flash("请先粘贴裁定文本（每行：刻度 范围 分数 门槛）", true); return; }
      try {
        const out = await SM.post("/api/score/ingest", { text: text });
        const b = out.batch || {};
        document.getElementById("verdict-out").textContent =
          "整段灌入完成 batch=" + b.batch_id + " · status=" + b.status
          + " · records=" + (b.record_count == null ? "" : b.record_count) + "\n"
          + JSON.stringify(b.summary || b, null, 2);
        SM.flash("整段裁定摘要已落库，分数条已刷新", false);
        await loadVerdict();
      } catch (ex) { SM.flash(ex, true); }
    };

    document.getElementById("btn-verdict-chunk").onclick = async () => {
      const text = document.getElementById("verdict-text").value;
      if (!text.trim()) { SM.flash("请先粘贴裁定文本（每行：刻度 范围 分数 门槛）", true); return; }
      const size = Number(document.getElementById("verdict-chunk-size").value) || 2;
      try {
        const res = await SM.post("/api/score/replay", { text: text, chunk_size: size });
        renderReplayResult(res, "分块灌入 vs 整段回放（块大小 " + size + "）");
        SM.flash(res.consistent ? "分块摘要与整段回放一致" : "分块摘要与整段回放不一致", !res.consistent);
        await loadVerdict();
      } catch (ex) { SM.flash(ex, true); }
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
        await refreshTable();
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

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const out = await SM.post("/api/map/scrub", {
          start: document.getElementById("scrub-start").value,
          length: document.getElementById("scrub-len").value,
          expect: document.getElementById("scrub-expect").value
        });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { SM.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try {
        await SM.boot(title);
        await refreshTable();
        await loadVerdict();
      } catch (e) { SM.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
