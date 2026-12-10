/* sparsemap-07 三页 DOM 渲染冒烟（jsdom + 真实 uvicorn）。
 *
 * 用法：node /workspace/scripts/dom_smoke_07.js [baseUrl]
 * 依赖：jsdom 安装在 /tmp/sm-jsdom/node_modules（隔离目录）。
 *
 * 覆盖任务书的「页面对账」：
 *   弱分态：promotes / scrubs / snaps 三页都渲染唯一 score_locked 面板、
 *           单一不可升徽章、分数红条、升正/回写按钮 disabled，且无绿灯徽章；
 *   过关态：三页都只渲染 ready 绿灯 + 分数绿条，按钮启用；
 *   点击：  在 promotes 页真实点击「执行升正」，经 jsdom fetch → 真实 HTTP →
 *           服务端串行落边，页面刷新为「已升正 · 正式边已落」，对账 formal=1/edge=1。
 */
"use strict";
const { JSDOM } = require("/tmp/sm-jsdom/node_modules/jsdom");

const BASE = process.argv[2] || process.env.SM_BASE || "http://127.0.0.1:15107";
let TOKEN = "";
let failures = 0;
let passes = 0;

function assert(name, cond, detail) {
  if (cond) { passes += 1; console.log("[PASS] " + name + (detail ? " — " + detail : "")); }
  else { failures += 1; console.log("[FAIL] " + name + (detail ? " — " + detail : "")); }
}

async function api(method, path, body) {
  const opt = { method, headers: {} };
  if (TOKEN) opt.headers["X-Sparsemap-Token"] = TOKEN;
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(BASE + path, opt);
  const data = await r.json().catch(() => ({}));
  return { status: r.status, data };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitFor(doc, selector, timeout = 15000) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    const el = doc.querySelector(selector);
    if (el) return el;
    last = selector;
    await sleep(120);
  }
  throw new Error("等待元素超时: " + last);
}

async function waitForCondition(fn, timeout = 15000, label) {
  const deadline = Date.now() + timeout;
  let err = "";
  while (Date.now() < deadline) {
    try { const v = fn(); if (v) return v; } catch (e) { err = e.message; }
    await sleep(150);
  }
  throw new Error("等待条件超时: " + (label || "") + " " + err);
}

// 让 jsdom 页面里的 fetch 走 Node 全局 fetch，并自动带上登录 token。
function pageFetch() {
  return function (input, init) {
    const url = typeof input === "string" ? new URL(input, BASE) : new URL(input.url, BASE);
    const opts = Object.assign({}, init || {});
    const headers = new Headers((opts.headers && opts.headers) || {});
    if (TOKEN && !headers.has("X-Sparsemap-Token")) headers.set("X-Sparsemap-Token", TOKEN);
    opts.headers = headers;
    return globalThis.fetch(url.toString(), opts);
  };
}

async function loadPage(pagePathWithQuery) {
  const pathOnly = pagePathWithQuery.split("?")[0];
  const htmlResp = await fetch(BASE + pagePathWithQuery, {
    headers: TOKEN ? { "X-Sparsemap-Token": TOKEN } : {}
  });
  const html = await htmlResp.text();
  const dom = new JSDOM(html, {
    url: BASE + pagePathWithQuery,
    runScripts: "dangerously",
    resources: "usable",
    pretendToBeVisual: true,
    beforeParse(window) { window.fetch = pageFetch(); }
  });
  return dom;
}

function panelState(doc, containerSel) {
  const panel = doc.querySelector(containerSel + " .release-panel") || doc.querySelector(".release-panel");
  if (!panel) return null;
  const badge = panel.querySelector("[data-gate-badge='single']");
  const scoreBar = panel.querySelector(".score-bar");
  return {
    state: panel.getAttribute("data-gate-state"),
    badgeText: badge ? badge.textContent.trim() : "",
    badgeClass: badge ? badge.className : "",
    singleBadgeCount: panel.querySelectorAll("[data-gate-badge='single']").length,
    lockChipsInPanel: panel.querySelectorAll(".chip.lock").length,
    okChipsInScoreBar: scoreBar ? scoreBar.querySelectorAll(".chip.ok").length : -1,
    scoreBarClass: scoreBar ? scoreBar.className : "",
    text: panel.textContent
  };
}

async function main() {
  console.log("=".repeat(78));
  console.log("DOM 冒烟 base=" + BASE);
  console.log("=".repeat(78));

  // 登录 admin（mapper）。
  const login = await api("POST", "/api/login", { username: "admin", password: "admin123" });
  assert("admin 登录拿 token", login.status === 200 && login.data.token, "status=" + login.status);
  TOKEN = login.data.token;

  // ------------------------------------------------------------ 弱分态
  let ing = await api("POST", "/api/score/ingest", { text: "RPT-WEAK VOL-A 42 60\n" });
  assert("预置弱分裁定 RPT-WEAK 42/60", ing.status === 200 && ing.data.batch.status === "complete");

  // ---- 升正放行页（?snap=SNP-A 应默认选中 PRM-A）
  {
    const dom = await loadPage("/promotes.html?snap=SNP-A");
    const doc = dom.window.document;
    await waitFor(doc, "#wizard-detail .release-panel[data-gate-state='score_locked']");
    const p = panelState(doc, "#wizard-detail");
    assert("promotes 面板唯一态 score_locked", p && p.state === "score_locked", p && p.state);
    assert("promotes 单一裁决徽章且为不可升锁徽",
      p && p.singleBadgeCount === 1 && /不可升/.test(p.badgeText) && /lock/.test(p.badgeClass),
      p && p.badgeText);
    assert("promotes 面板含低分禁令拒因", p && /低分禁令/.test(p.text) && /42/.test(p.text));
    assert("promotes 分数条为红条且无绿色过关徽",
      p && /score-bar low/.test(p.scoreBarClass) && p.okChipsInScoreBar === 0, p && p.scoreBarClass);
    const btn = doc.getElementById("btn-wizard-promote");
    assert("promotes 升正按钮 disabled（弱分不可点）", btn.disabled === true, "disabled=" + btn.disabled + " text=" + btn.textContent);
    assert("promotes 按钮文案为锁定态", /锁定|不可点/.test(btn.textContent), btn.textContent);
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  // ---- 校验扫描裁定附页
  {
    const dom = await loadPage("/scrubs.html");
    const doc = dom.window.document;
    await waitFor(doc, "#verdict-panel .release-panel[data-gate-state='score_locked']");
    const p = panelState(doc, "#verdict-panel");
    assert("scrubs 附页面板 score_locked", p && p.state === "score_locked");
    assert("scrubs 单一不可升徽章", p && p.singleBadgeCount === 1 && /不可升/.test(p.badgeText), p && p.badgeText);
    assert("scrubs 红分数条 + 低分禁令文案",
      p && /score-bar low/.test(p.scoreBarClass) && /低分禁令/.test(p.text));
    const btn = doc.getElementById("btn-scrub-promote");
    await waitForCondition(() => btn.dataset.promoId && btn.disabled === true, 10000, "scrub button locked");
    assert("scrubs 关联升正按钮 disabled 且绑定 PRM-A 主行",
      btn.disabled === true && btn.dataset.promoId === "1",
      "disabled=" + btn.disabled + " promoId=" + btn.dataset.promoId + " text=" + btn.textContent);
    const hint = doc.getElementById("scrub-promote-hint").textContent;
    assert("scrubs 按钮旁拒因含低分门槛", /低分禁令|低于门槛/.test(hint), hint.slice(0, 100));
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  // ---- 快照钉回看卡（失败测乙核心面）
  {
    const dom = await loadPage("/snaps.html?snap=SNP-A");
    const doc = dom.window.document;
    const card = await waitFor(doc, ".review-card[data-snap='SNP-A'].is-locked .release-panel[data-gate-state='score_locked']");
    const p = panelState(doc, ".review-card[data-snap='SNP-A']");
    assert("snaps SNP-A 回看卡 is-locked + score_locked", !!card && p.state === "score_locked");
    assert("snaps 回看卡单一不可升徽章（无假绿）",
      p.singleBadgeCount === 1 && /不可升/.test(p.badgeText) && p.lockChipsInPanel >= 1, p.badgeText);
    assert("snaps 回看卡文案含低分禁令", /低分禁令/.test(p.text));
    const btn = doc.querySelector(".review-card[data-snap='SNP-A'] .review-promote");
    assert("snaps 回写升正按钮 disabled 且文案=门槛锁·不可回写",
      btn.disabled === true && /不可回写/.test(btn.textContent), "text=" + btn.textContent + " disabled=" + btn.disabled);
    const readyCard = doc.querySelector(".review-card[data-snap='SNP-A'].is-ready");
    assert("snaps 不存在 SNP-A 齐套/可回写绿卡", readyCard === null);
    // 另一张异常快照 SNP-C 也应是非 ready 卡（链未齐），不得整体涂绿。
    const cardC = doc.querySelector(".review-card[data-snap='SNP-C']");
    assert("snaps 聚焦模式只渲染 SNP-A 一张卡（URL 聚焦）",
      doc.querySelectorAll(".review-card").length === 1 && !cardC);
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  // ------------------------------------------------------------ 过关态
  ing = await api("POST", "/api/score/ingest", { text: "RPT-OK VOL-A 92 80\n" });
  assert("预置过关裁定 RPT-OK 92/80", ing.status === 200);

  {
    const dom = await loadPage("/promotes.html?snap=SNP-A");
    const doc = dom.window.document;
    await waitFor(doc, "#wizard-detail .release-panel[data-gate-state='ready']");
    const p = panelState(doc, "#wizard-detail");
    assert("promotes 过关态唯一 ready 绿灯徽章",
      p.state === "ready" && p.singleBadgeCount === 1 && /可升正\s*·\s*绿灯/.test(p.badgeText) && /ok/.test(p.badgeClass),
      p.badgeText);
    assert("promotes 绿分数条且面板无 lock 徽",
      /score-bar pass/.test(p.scoreBarClass) && p.lockChipsInPanel === 0, p.scoreBarClass);
    const btn = doc.getElementById("btn-wizard-promote");
    await waitForCondition(() => !btn.disabled, 10000, "wizard button enabled");
    assert("promotes 升正按钮启用且带 ready 样式", btn.disabled === false && btn.classList.contains("ready"), btn.textContent);
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  {
    const dom = await loadPage("/scrubs.html");
    const doc = dom.window.document;
    await waitFor(doc, "#verdict-panel .release-panel[data-gate-state='ready']");
    const p = panelState(doc, "#verdict-panel");
    assert("scrubs 过关态 ready 绿灯 + 绿条",
      p.state === "ready" && /可推进/.test(p.text) && /score-bar pass/.test(p.scoreBarClass) && p.lockChipsInPanel === 0);
    const btn = doc.getElementById("btn-scrub-promote");
    await waitForCondition(() => !btn.disabled, 10000, "scrub button enabled");
    assert("scrubs 关联升正按钮启用", btn.disabled === false && btn.classList.contains("ready"), btn.textContent);
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  {
    const dom = await loadPage("/snaps.html?snap=SNP-A");
    const doc = dom.window.document;
    await waitFor(doc, ".review-card[data-snap='SNP-A'].is-ready .release-panel[data-gate-state='ready']");
    const p = panelState(doc, ".review-card[data-snap='SNP-A']");
    assert("snaps SNP-A 回看卡 is-ready + 绿灯（两面只挂绿灯）",
      p.state === "ready" && p.singleBadgeCount === 1 && /可升正\s*·\s*绿灯/.test(p.badgeText));
    const btn = doc.querySelector(".review-card[data-snap='SNP-A'] .review-promote");
    await waitForCondition(() => !btn.disabled, 10000, "review button enabled");
    assert("snaps 回写按钮启用为绿色可回写",
      btn.disabled === false && btn.classList.contains("ready") && /回写升正/.test(btn.textContent), btn.textContent);
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  // --------------------------------------------- 真实点击：promotes 页执行升正
  {
    const dom = await loadPage("/promotes.html?snap=SNP-A");
    const doc = dom.window.document;
    const btn = doc.getElementById("btn-wizard-promote");
    await waitForCondition(() => !btn.disabled, 10000, "click target enabled");
    btn.click();
    // 必须等点击处理器完整跑完：成功 flash 先出现，随后 await refresh() 才会把
    // 按钮原地改成「已升正 · 正式边已落」、对账卡渲染 formal=1。只等 flash 就关窗，
    // 会让 refresh 的异步尾巴撞上 jsdom 关窗拆境（document 失效），产生假崩溃。
    await waitForCondition(() => /已升正\s*·\s*正式边已落/.test(btn.textContent), 20000, "promote formal button");
    await waitForCondition(() => {
      const box = doc.getElementById("reconcile-box");
      const chip = box && box.querySelector("[data-reconcile-ok='1']");
      return !!(chip && /正式主行 <b>1<\/b>/.test(box.innerHTML));
    }, 10000, "reconcile card formal=1");
    const flashText = doc.getElementById("flash-bar").textContent;
    assert("点击升正后页面提示成功并刷新为正式边已落",
      /升正成功/.test(flashText) || /正式边已落/.test(btn.textContent),
      "flash=" + flashText.slice(0, 80) + " | btn=" + btn.textContent);
    // 不调用 dom.window.close()：关窗会拆除全局 document，与页面仍在收尾的
    // async 刷新链竞争；所有 JSDOM 在进程末尾 process.exit 时统一回收。
  }

  const rec = await api("GET", "/api/consistency/reconcile");
  assert("点击后服务端对账 ok：formal=1 edge=1",
    rec.status === 200 && rec.data.ok && rec.data.counts.formal_main === 1
    && rec.data.counts.ledger_edge === 1,
    JSON.stringify(rec.data && rec.data.counts));

  // 升正后再开回看卡：应显示已升正/正式边已落，而不是再次给可点绿灯。
  {
    const dom = await loadPage("/snaps.html?snap=SNP-A");
    const doc = dom.window.document;
    const btn = await waitFor(doc, ".review-card[data-snap='SNP-A'] .review-promote");
    await waitForCondition(() => /已升正\s*·\s*正式边已落/.test(btn.textContent), 15000, "review formal state");
    assert("升正后回看卡按钮变为「已升正·正式边已落」且禁用",
      btn.disabled === true && /正式边已落/.test(btn.textContent), btn.textContent);
    // 不主动 window.close()，避免关窗拆境与页面异步刷新尾巴竞争（见点击块说明）。
  }

  console.log("=".repeat(78));
  console.log("DOM 冒烟合计 " + passes + "/" + (passes + failures) + " 通过");
  if (failures > 0) { console.log("DOM 冒烟存在失败项"); process.exit(1); }
  console.log("DOM 冒烟：通过");
  process.exit(0);
}

main().catch((e) => { console.error("DOM 冒烟脚本异常:", e && e.stack || e); process.exit(2); });
