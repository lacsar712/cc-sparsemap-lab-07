#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sparsemap-07 真实 HTTP 端到端冒烟（stdlib urllib，无需第三方依赖）。

对已启动的 uvicorn（默认 http://127.0.0.1:15107）执行：
  静态资源/三页 HTML 新接线标记 → 登录鉴权 → 低分灌入 → 三接口同源锁定 →
  升正 400 → 对账 → 分块对照一致 → observer 403 / clerk 可写。

用法：python /workspace/scripts/http_smoke_07.py [base_url]
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
import urllib.error
import http.cookiejar

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:15107"
PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] " + name + (" — " + detail if detail else ""))
    else:
        FAIL += 1
        print("[FAIL] " + name + (" — " + detail if detail else ""))


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def req(self, method: str, path: str, body=None, raw: bool = False):
        url = BASE + path
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(r, timeout=15) as resp:
                content = resp.read()
                return resp.status, dict(resp.headers), content
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def json(self, method, path, body=None):
        st, _h, raw = self.req(method, path, body)
        try:
            return st, json.loads(raw.decode("utf-8"))
        except Exception:
            return st, {"_raw": raw[:200].decode("utf-8", "replace")}

    def text(self, method, path):
        st, _h, raw = self.req(method, path)
        return st, raw.decode("utf-8", "replace")


def main() -> int:
    t0 = time.perf_counter()

    # 1) 静态资源与三页 HTML 的新接线
    for path, markers in {
        "/static/js/common.js": ["releaseHtml", "scoreBarHtml", "data-gate-badge"],
        "/static/js/pages/promotes.js": ["btn-wizard-promote", "/api/promotes/wizard", "renderRelease"],
        "/static/js/pages/scrubs.js": ["btn-scrub-promote", "/api/score/replay", "loadVerdict"],
        "/static/js/pages/snaps.js": ["review-list", "review-promote", "loadReview"],
        "/static/css/sparsemap.css": ["release-panel", "score-tick", "review-card", "promote-btn"],
    }.items():
        st, text = Client().text("GET", path)
        ok("静态资源 " + path, st == 200 and all(m in text for m in markers),
           f"status={st}, markers={[m for m in markers if m not in text]}")

    anon = Client()
    # 不跟随重定向，直接看未登录访问受保护页面的 302。
    import http.client
    from urllib.parse import urlparse
    u = urlparse(BASE)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
    conn.request("GET", "/promotes.html")
    resp = conn.getresponse()
    anon_status = resp.status
    anon_location = resp.getheader("Location") or ""
    resp.read()
    conn.close()
    ok("未登录访问受保护页面 302 → /login",
       anon_status in (302, 301) and "/login" in anon_location,
       f"status={anon_status} location={anon_location}")

    admin = Client()
    st, data = admin.json("POST", "/api/login", {"username": "admin", "password": "admin123"})
    ok("admin 登录", st == 200 and data.get("user", {}).get("role") == "mapper", f"status={st}")
    st, me = admin.json("GET", "/api/me")
    ok("/api/me 会话有效", st == 200 and me["user"]["username"] == "admin")

    for page, markers in {
        "/promotes.html": ['id="wizard-card"', 'id="btn-wizard-promote"', 'id="reconcile-card"'],
        "/scrubs.html": ['id="verdict-card"', 'id="btn-scrub-promote"', 'id="verdict-text"'],
        "/snaps.html": ['id="review-card"', 'id="review-list"', 'id="btn-review-refresh"'],
    }.items():
        st, html = admin.text("GET", page)
        ok("页面 " + page + " 含三面相接线标记", st == 200 and all(m in html for m in markers),
           f"status={st}, missing={[m for m in markers if m not in html]}")

    # 2) 低分裁定灌入（clerk 双岗账号也可写）
    clerk = Client()
    st, data = clerk.json("POST", "/api/login", {"username": "clerk", "password": "admin123"})
    ok("clerk 双岗账号登录 mapper", st == 200 and data["user"]["role"] == "mapper")
    st, ing = clerk.json("POST", "/api/score/ingest",
                         {"text": "RPT-WEAK VOL-A 42 60\n", "package_code": "PKG-07"})
    ok("clerk 整段灌入 RPT-WEAK 42/60", st == 200 and ing["batch"]["status"] == "complete",
       f"status={st}")

    # 3) 三个同源判定接口
    st, snap = admin.json("GET", "/api/gate/snapshot?snap=SNP-A")
    rel = snap.get("release", {})
    ok("快照接口 release=score_locked/ready=false",
       st == 200 and rel.get("state") == "score_locked" and rel.get("ready") is False
       and rel.get("score_gate", {}).get("scale_code") == "RPT-WEAK",
       rel.get("summary_zh", "")[:90])
    st, snap_ref = admin.json("GET", "/api/gate/snapshot?ref=SNP-A")
    ok("ref=SNP-A 直接解析回 SNP-A 且锁定",
       st == 200 and snap_ref.get("snap_ref") == "SNP-A"
       and snap_ref["release"]["state"] == "score_locked")
    st, wiz = admin.json("GET", "/api/promotes/wizard")
    prm_a = next((r for r in wiz.get("items", []) if r["promo_code"] == "PRM-A"), None)
    ok("向导接口 PRM-A score_locked 且无 ledger",
       st == 200 and prm_a and prm_a["release"]["state"] == "score_locked"
       and prm_a.get("ledger") is None and prm_a["status"] == "待放行")
    st, board = admin.json("GET", "/api/score/board?snap=SNP-A")
    ok("board 视图 blocked", st == 200 and board["view"]["state"] == "blocked")

    # 4) HTTP 升正必须 400 全盘驳回，且计数/边不涨
    st, rej = admin.json("POST", "/api/promotes/1/status", {"status": "已升正"})
    ok("POST 升正 PRM-A → 400 低分驳回",
       st == 400 and "低分" in rej.get("error", "") and "驳回" in rej["error"],
       rej.get("error", "")[:100])
    st, rec = admin.json("GET", "/api/consistency/reconcile")
    ok("驳回后对账 ok：formal=0 edge=0",
       st == 200 and rec["ok"] and rec["counts"]["formal_main"] == 0
       and rec["counts"]["ledger_edge"] == 0 and rec["counts"]["rejected_attempts"] >= 1,
       json.dumps(rec.get("counts", {}), ensure_ascii=False))

    # 5) 分块对照（HTTP 口）
    text = "RPT-WEAK VOL-A 42 60\nRPT-OK VOL-A 92 80\nRPT-MID VOL-B 70 75\n"
    st, cmp = admin.json("POST", "/api/score/replay", {"text": text, "chunk_size": 2})
    ok("HTTP 分块 vs 整段摘要一致",
       st == 200 and cmp.get("consistent") and cmp.get("whole_digest") == cmp.get("chunk_digest"),
       f"digest={cmp.get('whole_digest')}/{cmp.get('chunk_digest')}")

    # 6) observer 只读 403
    obs = Client()
    st, _ = obs.json("POST", "/api/login", {"username": "observer", "password": "admin123"})
    st, d1 = obs.json("POST", "/api/score/ingest", {"text": "RPT-WEAK VOL-A 42 60"})
    st2, d2 = obs.json("POST", "/api/promotes/1/status", {"status": "已升正"})
    st3, d3 = obs.json("POST", "/api/promotes",
                       {"promo_code": "X", "snap_code": "SNP-A", "signer": "o",
                        "gate_note": "x", "status": "待放行"})
    ok("observer 灌裁定/升正/建主行均 403",
       d1 is not None and st == 403 and st2 == 403 and st3 == 403,
       f"ingest={st} status={st2} create={st3}")
    st, me = obs.json("GET", "/api/me")
    ok("observer 可读 /api/me 与向导", st == 200 and me["user"]["role"] == "observer")
    st, wiz2 = obs.json("GET", "/api/promotes/wizard")
    ok("observer 可读向导（页面按钮由前端角色禁用）", st == 200 and len(wiz2.get("items", [])) >= 2)

    # 7) 错误密码 401
    bad = Client()
    st, d = bad.json("POST", "/api/login", {"username": "admin", "password": "nope"})
    ok("错误密码 401", st == 401 and "错误" in d.get("error", ""))

    print("=" * 70)
    print(f"HTTP 冒烟合计 {PASS}/{PASS + FAIL} 通过 · 耗时 {time.perf_counter()-t0:.2f}s · base={BASE}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
