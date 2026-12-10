window.SM = {
  tokenKey: "sparsemap_token",
  user: null,
  sectorKeys: { capacity_lba: 1, start_lba: 1, length_sec: 1, hole_lba: 1, hole_len: 1, pin_lba: 1 },
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (e) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (e) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Sparsemap-Token"] = token;
    return h;
  },
  esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  },
  writable() { return !!(this.user && this.user.role === "mapper"); },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (e) {}
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("nav.sm-rail a").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (location.pathname.endsWith(href)) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    const bad = ["未对齐", "越界", "重叠", "校验不符", "阻断", "失败"];
    const good = ["已登记", "已分配", "已打洞", "已提交", "校验通过", "已钉住", "已升正"];
    if (bad.some((x) => s.indexOf(x) >= 0)) return "<span class='chip warn'>" + this.esc(s) + "</span>";
    if (good.some((x) => s.indexOf(x) >= 0)) return "<span class='chip ok'>" + this.esc(s) + "</span>";
    return "<span class='chip'>" + this.esc(s) + "</span>";
  },
  cell(key, value) {
    if (key === "status") return this.chipForStatus(value);
    if (this.sectorKeys[key] && value !== "" && value !== null && value !== undefined && !isNaN(Number(value))) {
      const n = Number(value);
      return n + " 扇区（" + (n * 512) + " 字节）";
    }
    if (value === null || value === undefined) return "";
    return this.esc(String(value));
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (e) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    this.user = me.user;
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "mapper") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = "0.55";
        el.querySelectorAll("input,button,select,textarea").forEach((node) => { node.disabled = true; });
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = "<span class='chip ok'>当前没有阻断</span>";
        return;
      }
      box.innerHTML = "<p class='muted'>共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map((item) => "<li>" + this.chipForStatus(item.kind) + " " + this.esc(item.ref) + " · " + this.esc(item.text) + "</li>").join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    const checks = readiness.checks || [];
    el.innerHTML = "<p>" + this.esc(readiness.summary_zh || "") + "</p>" + checks.map((c) =>
      "<div class='chip " + (c.ok ? "ok" : "warn") + "'>" + this.esc(c.title) + "：" + (c.ok ? "可继续" : "挡住") + "</div> <span class='muted'>" + this.esc(c.detail) + "</span><br/>"
    ).join("");
  },

  // ---- sparsemap-07：分数刻度条（只表达真实分数 vs 门槛，不产假绿） ----
  scoreGeometry(view) {
    const score = Number(view && view.score);
    const thr = Number(view && view.threshold);
    if (!isFinite(score) || !isFinite(thr) || thr <= 0) return null;
    const domain = Math.max(100, Math.ceil(Math.max(score, thr) / 10) * 10);
    return {
      scorePct: Math.max(0, Math.min(100, (score / domain) * 100)),
      thrPct: Math.max(0, Math.min(100, (thr / domain) * 100)),
      domain: domain, score: score, thr: thr
    };
  },
  scoreBarHtml(view, withBadge) {
    if (!view || view.state === "absent" || view.score == null) {
      return "<div class='score-bar absent' data-score-state='absent'>"
        + "<span class='chip'>未灌裁定分数</span>"
        + "<span class='muted'>尚无分数刻度裁定，沿用卷册六项链门；灌入 RPT-WEAK 等刻度后按门槛裁决</span></div>";
    }
    const g = this.scoreGeometry(view);
    const cls = view.state === "blocked" ? "low" : "pass";
    const badge = withBadge === false ? "" : (view.state === "blocked"
      ? "<span class='chip lock' data-gate-state='score_locked'>低分禁令 · 门槛未过</span>"
      : "<span class='chip ok' data-gate-state='ready'>分数过关 · 可推进</span>");
    return "<div class='score-bar " + cls + "' data-score-state='" + this.esc(view.state) + "'>"
      + "<div class='score-bar-head'>"
      + "<span class='scale-code'>" + this.esc(view.scale_code || "") + "</span>"
      + "<span class='score-num'>分数 " + this.esc(String(view.score)) + " / 门槛 " + this.esc(String(view.threshold)) + "</span>"
      + badge
      + "</div>"
      + "<div class='score-track' role='img' aria-label='分数刻度条'>"
      + "<div class='score-fill' style='width:" + (g ? g.scorePct.toFixed(1) : 0) + "%'></div>"
      + "<div class='score-tick' style='left:" + (g ? g.thrPct.toFixed(1) : 0) + "%' title='门槛 " + this.esc(String(view.threshold)) + "'></div>"
      + "</div>"
      + "<p class='score-reason'>" + this.esc(view.reason || "") + "</p>"
      + "</div>";
  },
  // 唯一页态面板：ready / score_locked / chain_locked 三选一，
  // 门槛徽与可升徽永远不会同时出现。
  releaseHtml(release, opts) {
    opts = opts || {};
    if (!release) return "<p class='muted'>暂无放行判定</p>";
    const state = release.state || "chain_locked";
    const badgeMap = {
      ready: ["ok", "可升正 · 绿灯"],
      score_locked: ["lock", "门槛锁 · 低分禁令 · 不可升"],
      chain_locked: ["warn", "链门未齐 · 不可升"]
    };
    const pair = badgeMap[state] || ["warn", state];
    const checks = (release.checks || []).map((c) =>
      "<div class='gate-check " + (c.ok ? "ok" : "bad") + "'>"
      + "<span class='chip " + (c.ok ? "ok" : "warn") + "'>" + this.esc(c.title) + "：" + (c.ok ? "通过" : "挡住") + "</span>"
      + " <span class='muted'>" + this.esc(c.detail || "") + "</span></div>").join("");
    return "<div class='release-panel state-" + this.esc(state) + "' data-gate-state='" + this.esc(state) + "'>"
      + "<div class='release-badge'>"
      + "<span class='chip " + pair[0] + "' data-gate-badge='single'>" + pair[1] + "</span>"
      + "<span class='release-summary'>" + this.esc(release.summary_zh || "") + "</span>"
      + "</div>"
      + this.scoreBarHtml(release.score_gate, opts.scoreBadge !== false)
      + "<div class='gate-checks'>" + checks + "</div>"
      + "</div>";
  },
  renderRelease(el, release, opts) {
    if (el) el.innerHTML = this.releaseHtml(release, opts);
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? Array.from(new Set(prefer.concat(Object.keys(rows[0])))) : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map((k) => "<th>" + k + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map((row) => "<tr>" + keys.map((k) => "<td>" + SM.cell(k, row[k]) + "</td>").join("") + "</tr>").join("") +
      "</tbody></table>";
  },
  flash(msg, isErr) {
    const bar = document.getElementById("flash-bar");
    const text = String(msg && msg.message ? msg.message : msg);
    if (!bar) { alert(text); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!isErr);
    bar.textContent = text;
  }
};
SM.wireChrome();
