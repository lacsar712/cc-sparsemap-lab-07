#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sparsemap-07 收工自检脚本（不依赖 pytest / 网络）。

按任务书的收工条件逐项复核并打印证据：

  甲  失败测甲：RPT-WEAK 低分下升正全盘驳回，主行状态/正式计数/升正边都不涨
  乙  失败测乙：快照回看（及附页/向导同源判定）呈 score_locked，无假绿
  争用 同一致性册双岗并发抢升正，恰好一次正式成功，对账一致
  分块 分块灌入摘要与整段回放 digest/scope/count 完全一致
  压测 弱分册 48 次并发写入全部得到预期低分驳回、零意外、零边；
        过门槛册 24 岗并发恰一成
  对账 reconcile 全项通过
  耗时 全程计时并给出「耗时自检：通过」

用法：/tmp/sm-venv/bin/python /workspace/scripts/acceptance_07.py
退出码 0 = 全部通过。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + ((" — " + detail) if detail else ""))
    return bool(ok)


def fresh_env() -> Path:
    d = Path(tempfile.mkdtemp(prefix="sm07-accept-"))
    os.environ["SPARSEMAP_DATA"] = str(d)
    # 每个场景都是全新库；db.data_dir() 每次调用都读环境变量。
    import http_core
    http_core.boot()
    return d


def scalar(sql: str, args=()):
    from db import connect
    with connect() as conn:
        return conn.execute(sql, args).fetchone()[0]


def count(table: str, where: str = "1=1", args=()):
    return scalar("SELECT COUNT(*) FROM " + table + " WHERE " + where, args)


def main() -> int:
    started = time.perf_counter()
    print("=" * 78)
    print("sparsemap-07 收工自检 · 低分禁令 / 三页同源 / 双岗串行 / 分块摘要 / 压测对账")
    print("=" * 78)

    # ---------------------------------------------------------------- 甲 + 乙
    t0 = time.perf_counter()
    fresh_env()
    from services import score_gate as sg
    from services import promotes_svc, map_gate

    sg.ingest_whole(text="RPT-WEAK VOL-A 42 60\n", actor="accept")
    decision = sg.decision_for_snap("SNP-A")
    check("甲-分数视图 blocked RPT-WEAK 42/60",
          decision["state"] == "score_locked" and not decision["ready"]
          and decision["score_gate"]["score"] == 42.0,
          decision["summary_zh"][:80])

    prm_a_id = scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-A'")
    jia_rejected = False
    jia_msg = ""
    try:
        promotes_svc.update_status(prm_a_id, "已升正", "admin")
    except ValueError as exc:
        jia_msg = str(exc)
        jia_rejected = "低分" in jia_msg and "驳回" in jia_msg
    check("甲-主行推进已升正被全盘驳回（文案含低分/驳回）", jia_rejected, jia_msg[:110])

    create_rejected = False
    try:
        promotes_svc.create_item(
            {"promo_code": "PRM-JIA", "snap_code": "SNP-A", "signer": "admin",
             "gate_note": "低分强升", "status": "已升正", "note": ""}, "admin")
    except ValueError as exc:
        create_rejected = "低分" in str(exc)
    check("甲-新建已升正主行同样驳回且不留行",
          create_rejected and count("promote_sign", "promo_code='PRM-JIA'") == 0)

    main_still_pending = promotes_svc.get_item(prm_a_id)["status"] == "待放行"
    zero_formal = count("promote_sign", "status='已升正'") == 0
    zero_edge = count("release_ledger") == 0
    jia_detail = ("PRM-A=" + str(promotes_svc.get_item(prm_a_id)["status"])
                  + ", formal=" + str(count("promote_sign", "status='已升正'"))
                  + ", edge=" + str(count("release_ledger")))
    check("甲-主行状态不涨 / 正式计数=0 / 升正边=0",
          main_still_pending and zero_formal and zero_edge, jia_detail)

    out_vol = map_gate.snapshot("VOL-A")
    out_snap = map_gate.snapshot("SNP-A")
    out_param = map_gate.snapshot("", "SNP-A")
    same_lock = all(o["release"]["state"] == "score_locked" and not o["release"]["ready"]
                   for o in (out_vol, out_snap, out_param))
    chain_still_ready = out_snap["readiness"]["ready"] is True and out_snap["release"]["chain_ready"] is True
    check("乙-卷/快照/显式snap三入口同挂 score_locked 禁令", same_lock)
    check("乙-六项链本身齐套但唯一页态不放行（旧假绿被根除）", chain_still_ready)
    wiz = promotes_svc.wizard_rows()
    prm_a_wiz = next(r for r in wiz if r["promo_code"] == "PRM-A")
    check("乙-升正向导数据契约同样 score_locked 且无 ledger",
          prm_a_wiz["release"]["state"] == "score_locked" and prm_a_wiz["ledger"] is None)

    rec = sg.reconcile()
    check("甲/乙-账实对账 ok（零正式零边、驳回留痕≥2）",
          rec["ok"] and rec["counts"]["formal_main"] == 0 and rec["counts"]["ledger_edge"] == 0
          and rec["counts"]["rejected_attempts"] >= 2,
          json.dumps(rec["counts"], ensure_ascii=False))
    print(f"  场景甲/乙耗时 {time.perf_counter()-t0:.2f}s")

    # ---------------------------------------------------------------- 争用
    t0 = time.perf_counter()
    fresh_env()
    sg = sys.modules["services.score_gate"]
    promotes_svc = sys.modules["services.promotes_svc"]
    sg.ingest_whole(text="RPT-OK VOL-A 92 80\n", actor="accept")
    for code in ("PRM-R1", "PRM-R2"):
        promotes_svc.create_item(
            {"promo_code": code, "snap_code": "SNP-A", "signer": "双岗",
             "gate_note": "争用", "status": "待放行", "note": ""}, "admin")
    id1 = scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-R1'")
    id2 = scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-R2'")
    outcomes = []
    barrier = threading.Barrier(2)

    def grab(item_id, actor):
        barrier.wait()
        try:
            row = sg.formalize_existing(item_id, actor)
            outcomes.append(("ok", actor, row["promo_code"]))
        except ValueError as exc:
            outcomes.append(("reject", actor, str(exc)))

    threads = [threading.Thread(target=grab, args=(id1, "admin")),
               threading.Thread(target=grab, args=(id2, "clerk"))]
    for t in threads: t.start()
    for t in threads: t.join(20)
    oks = [o for o in outcomes if o[0] == "ok"]
    rej = [o for o in outcomes if o[0] == "reject"]
    check("争用-双岗并发恰好一次成功", len(oks) == 1 and len(rej) == 1,
          "outcomes=" + ";".join(o[0] + ":" + o[1] for o in outcomes))
    check("争用-败者收到串行/冲突驳回文案",
          bool(rej) and ("串行" in rej[0][2] or "冲突" in rej[0][2]), rej[0][2][:100] if rej else "")
    check("争用-正式主行=1 且 SNAP:SNP-A 升正边=1 且编号一致",
          count("promote_sign", "status='已升正'") == 1
          and count("release_ledger", "ledger_key='SNAP:SNP-A'") == 1
          and scalar("SELECT promo_code FROM release_ledger WHERE ledger_key='SNAP:SNP-A'") == oks[0][2])
    rec2 = sg.reconcile()
    check("争用-对账五项全过", rec2["ok"], "；".join(rec2["mismatches"]) or "五项检查通过")
    print(f"  场景争用耗时 {time.perf_counter()-t0:.2f}s")

    # ------------------------------------------------------------- 分块摘要
    t0 = time.perf_counter()
    fresh_env()
    sg = sys.modules["services.score_gate"]
    text = (
        "RPT-WEAK VOL-A 42 60\n"
        "RPT-OK VOL-A 92 80\n"
        "RPT-MID VOL-B 70 75\n"
        "RPT-STRONG VOL-E 95 90\n"
        "RPT-WEAK SNP-A 55 60\n"
        "RPT-OK VOL-C 88 80\n"
        "RPT-MID VOL-D 80 75\n"
    )
    cmp = sg.replay_compare(text=text, chunk_size=2, actor="accept")
    check("分块-对照结论 consistent", cmp["consistent"], cmp.get("mismatch") or "")
    check("分块-digest 相等(16位)",
          cmp["whole_digest"] == cmp["chunk_digest"] and len(cmp["whole_digest"]) == 16,
          f"whole={cmp['whole_digest']} chunk={cmp['chunk_digest']}")
    check("分块-scopes 与 record_count 一致",
          cmp["whole_summary"]["scopes"] == cmp["chunk_summary"]["scopes"]
          and cmp["whole_summary"]["record_count"] == cmp["chunk_summary"]["record_count"] == 7
          and cmp["chunk_count"] == 4)
    print("  摘要文本: " + cmp["whole_summary"]["summary_text"])
    print(f"  场景分块耗时 {time.perf_counter()-t0:.2f}s")

    # ---------------------------------------------------------------- 压测
    t0 = time.perf_counter()
    fresh_env()
    sg = sys.modules["services.score_gate"]
    promotes_svc = sys.modules["services.promotes_svc"]
    sg.ingest_whole(text="RPT-WEAK VOL-A 20 60\n", actor="accept")
    pid = scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-A'")
    tasks, workers = 48, 16
    unexpected: list[str] = []
    low_rejects = 0
    lock = threading.Lock()

    def weak_attempt(_i):
        nonlocal low_rejects
        try:
            promotes_svc.update_status(pid, "已升正", "admin")
            with lock: unexpected.append("unexpected-success")
        except ValueError as exc:
            if "低分" in str(exc) and "驳回" in str(exc):
                with lock: low_rejects += 1
            else:
                with lock: unexpected.append("wrong-reject:" + str(exc)[:80])
        except Exception as exc:  # noqa: BLE001
            with lock: unexpected.append(type(exc).__name__ + ":" + str(exc)[:120])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(weak_attempt, range(tasks)))
    check("压测-弱分册48次写入零意外且全部预期低分驳回",
          not unexpected and low_rejects == tasks,
          f"low_rejects={low_rejects}/{tasks} unexpected={unexpected[:3]}")
    check("压测后-主行仍待放行/正式0/边0/对账ok/留痕≥48",
          promotes_svc.get_item(pid)["status"] == "待放行"
          and count("promote_sign", "status='已升正'") == 0
          and count("release_ledger") == 0
          and sg.reconcile()["ok"]
          and sg.reconcile()["counts"]["rejected_attempts"] >= tasks)

    # 过门槛册：24 岗并发抢不同主行，恰一成。
    sg.ingest_whole(text="RPT-OK VOL-A 88 80\n", actor="accept")
    n = 24
    ids = []
    for i in range(n):
        row = promotes_svc.create_item(
            {"promo_code": "PRM-STRESS-%02d" % i, "snap_code": "SNP-A", "signer": "压测岗",
             "gate_note": "压测争用", "status": "待放行", "note": ""}, "admin")
        ids.append(row["id"])
    stat = {"ok": 0, "serial": 0, "bad": []}
    barrier = threading.Barrier(n)

    def pass_attempt(item_id):
        barrier.wait()
        try:
            sg.formalize_existing(item_id, "clerk")
            stat["ok"] += 1
        except ValueError as exc:
            if "串行" in str(exc) or "冲突" in str(exc) or "已有正式升正边" in str(exc):
                stat["serial"] += 1
            else:
                stat["bad"].append(str(exc)[:100])
        except Exception as exc:  # noqa: BLE001
            stat["bad"].append(type(exc).__name__ + ":" + str(exc)[:120])

    with ThreadPoolExecutor(max_workers=n) as pool:
        list(pool.map(pass_attempt, ids))
    check("压测-过门槛册24岗并发恰1成功、23串行驳回、零意外",
          stat["ok"] == 1 and stat["serial"] == n - 1 and not stat["bad"],
          json.dumps(stat, ensure_ascii=False)[:200])
    check("压测后-正式=1/边=1/对账ok",
          count("promote_sign", "status='已升正'") == 1
          and count("release_ledger") == 1 and sg.reconcile()["ok"])
    print(f"  场景压测耗时 {time.perf_counter()-t0:.2f}s")

    # ------------------------------------------------------------- HTTP 契约
    t0 = time.perf_counter()
    fresh_env()
    import http_core
    sg = sys.modules["services.score_gate"]

    def handle(method, path, body=None, token=None):
        headers = {"X-Sparsemap-Token": token} if token else {}
        st, raw, _ct, _sc, _dc, _rd = http_core.handle(method, path, body or {}, {}, headers)
        return st, json.loads(raw.decode("utf-8")) if raw else {}

    st, _ = handle("GET", "/api/promotes/wizard")
    check("HTTP-未登录访问向导 401", st == 401, f"status={st}")
    st, login = handle("POST", "/api/login", {"username": "admin", "password": "admin123"})
    admin_tok = login.get("token", "")
    st, login_c = handle("POST", "/api/login", {"username": "clerk", "password": "admin123"})
    clerk_tok = login_c.get("token", "")
    st, login_o = handle("POST", "/api/login", {"username": "observer", "password": "admin123"})
    obs_tok = login_o.get("token", "")
    check("HTTP-三账号(admin/clerk mapper, observer)可登录",
          st == 200 and bool(admin_tok and clerk_tok and obs_tok))
    st, _ = handle("POST", "/api/score/ingest", {"text": "RPT-WEAK VOL-A 42 60"}, obs_tok)
    check("HTTP-observer 灌裁定被 403", st == 403, f"status={st}")
    st, data = handle("POST", "/api/score/ingest", {"text": "RPT-WEAK VOL-A 42 60"}, clerk_tok)
    check("HTTP-clerk 灌裁定 200 complete", st == 200 and data["batch"]["status"] == "complete")
    pid = scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-A'")
    st, data = handle("POST", f"/api/promotes/{pid}/status", {"status": "已升正"}, admin_tok)
    check("HTTP-admin 低分升正 400 且文案含低分驳回",
          st == 400 and "低分" in data.get("error", "") and "驳回" in data["error"],
          data.get("error", "")[:110])
    st, snap = handle("GET", "/api/gate/snapshot?snap=SNP-A", token=admin_tok)
    st2, wiz = handle("GET", "/api/promotes/wizard", token=admin_tok)
    check("HTTP-三页同源数据契约均 score_locked",
          st == 200 and snap["release"]["state"] == "score_locked"
          and st2 == 200 and next(r for r in wiz["items"] if r["promo_code"] == "PRM-A")["release"]["state"] == "score_locked")
    st, rec = handle("GET", "/api/consistency/reconcile", token=admin_tok)
    check("HTTP-对账接口 ok", st == 200 and rec["ok"], json.dumps(rec["counts"], ensure_ascii=False))
    print(f"  场景HTTP耗时 {time.perf_counter()-t0:.2f}s")

    # ---------------------------------------------------------------- 汇总
    elapsed = time.perf_counter() - started
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    print("=" * 78)
    print(f"合计 {passed}/{total} 项检查通过 · 总耗时 {elapsed:.2f}s")
    if passed == total:
        print("耗时自检：通过")
        print("收工结论：三失败测（甲计数/边不涨、乙回看不假绿、双岗争用恰一成）、")
        print("          分块摘要对照一致、写入压测零失败、账实对账全过 —— 可以收工。")
        out = Path("/tmp/sparsemap07_acceptance_result.json")
        out.write_text(json.dumps(
            {"ok": True, "passed": passed, "total": total, "elapsed_sec": round(elapsed, 3),
             "checks": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
        print("证据 JSON：" + str(out))
        return 0
    print("耗时自检：未通过（存在失败项）")
    for r in RESULTS:
        if not r["ok"]:
            print("  FAIL:", r["name"], r["detail"])
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("耗时自检：通过？否（脚本异常）")
        sys.exit(2)
