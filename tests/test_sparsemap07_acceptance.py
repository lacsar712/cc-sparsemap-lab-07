# -*- coding: utf-8 -*-
"""sparsemap-07 收工验收测试。

覆盖任务书点名的全部硬要求：

* 失败测甲：RPT-WEAK 低分刻度下，升正主行即使已出现，升正请求也须全盘驳回，
  主行状态不涨、正式计数不涨、挂靠升正边不写；
* 失败测乙：快照钉回看（以及校验裁定附页、升正详情）拿到的是同一
  ``release`` 低分锁定判定，绝不出现「齐套 / 可回写」假绿；
* 争用失败测：同一一致性册（快照）双岗并发抢升正，恰好一次正式成功，
  其余被串行锁驳回，正式主行与升正边账实一致；
* 分块灌入摘要与整段回放逐字节一致；
* 写入压测：弱分册高压下所有请求都得到预期低分驳回，无 sqlite 异常/500，
  零升正边；过门槛册并发恰一成；
* HTTP 路由与角色：未登录 401、observer 写 403、mapper 全链路可用。

运行：``/tmp/sm-venv/bin/python -m pytest tests/test_sparsemap07_acceptance.py -q``
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest


# ---------------------------------------------------------------------------
# 公共夹具与小工具
# ---------------------------------------------------------------------------

@pytest.fixture()
def sm_db(tmp_path, monkeypatch):
    """每个用例一个全新 SPARSEMAP_DATA，并完成建表/种子/账号/刻度目录。"""
    monkeypatch.setenv("SPARSEMAP_DATA", str(tmp_path))
    import http_core
    http_core.boot()
    from services import score_gate
    return {"path": tmp_path, "score": score_gate}


def _scalar(sql: str, args=()):
    from db import connect
    with connect() as conn:
        return conn.execute(sql, args).fetchone()[0]


def _count(table: str, where: str = "1=1", args=()):
    return _scalar("SELECT COUNT(*) FROM " + table + " WHERE " + where, args)


def _handle(method: str, path: str, body=None, token: str | None = None):
    """直接走 framework-agnostic 的 http_core.handle（与 uvicorn 同一条路由）。"""
    import http_core
    headers = {"X-Sparsemap-Token": token} if token else {}
    st, raw, _ct, _set_c, _del_c, _redir = http_core.handle(
        method, path, body or {}, {}, headers)
    data = json.loads(raw.decode("utf-8")) if raw else {}
    return st, data


def _login(username: str, password: str = "admin123") -> str:
    st, data = _handle("POST", "/api/login", {"username": username, "password": password})
    assert st == 200, data
    return data["token"]


def _prm_a_id() -> int:
    return int(_scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-A'"))


def _ingest_weak(score_gate, score: float = 42.0, threshold: float = 60.0,
                 scope: str = "VOL-A"):
    text = "RPT-WEAK " + scope + " " + str(score) + " " + str(threshold) + "\n"
    return score_gate.ingest_whole(text=text, actor="admin")


def _ingest_pass(score_gate, score: float = 92.0, threshold: float = 80.0,
                 scope: str = "VOL-A"):
    text = "RPT-OK " + scope + " " + str(score) + " " + str(threshold) + "\n"
    return score_gate.ingest_whole(text=text, actor="admin")


def _expect_low_ban(exc_info, needle: str = "低分"):
    assert needle in str(exc_info.value), str(exc_info.value)
    assert "驳回" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 失败测甲：低分刻度下升正计数不得涨、挂靠边不得写
# ---------------------------------------------------------------------------

def test_failure_a_weak_score_rejects_all_promote_writes(sm_db):
    sg = sm_db["score"]
    from services import promotes_svc

    # 基线：种子里 VOL-A 六项链齐、PRM-A 待放行；无裁定数据时不拦截（保护既有契约）。
    base = sg.decision_for_snap("SNP-A")
    assert base["state"] == "ready" and base["ready"] is True
    assert base["score_state"] == "absent"

    _ingest_weak(sg)

    view = sg.score_view_for_snap("SNP-A")
    assert view["state"] == "blocked"
    assert view["score"] == 42.0 and view["threshold"] == 60.0
    assert view["scale_code"] == "RPT-WEAK"

    decision = sg.decision_for_snap("SNP-A")
    assert decision["ready"] is False
    assert decision["state"] == "score_locked"
    score_check = [c for c in decision["checks"] if c.get("key") == "score_scale"][0]
    assert score_check["ok"] is False
    assert len(decision["checks"]) == 7  # 六项链门 + 第七道分数刻度
    assert "RPT-WEAK" in sg.block_error(decision) and "低分" in sg.block_error(decision)

    prm_id = _prm_a_id()

    # 甲面写口 1：已存在主行推进「已升正」——必须全盘驳回。
    with pytest.raises(ValueError) as ei:
        promotes_svc.update_status(prm_id, "已升正", "admin")
    _expect_low_ban(ei)

    # 甲面写口 2：新建主行直接请求「已升正」——同样驳回，且不留主行。
    with pytest.raises(ValueError) as ei2:
        promotes_svc.create_item(
            {"promo_code": "PRM-JIA", "snap_code": "SNP-A", "signer": "admin",
             "gate_note": "低分强升", "status": "已升正", "note": ""},
            "admin")
    _expect_low_ban(ei2)
    assert _count("promote_sign", "promo_code='PRM-JIA'") == 0

    # 主行状态仍是待放行；正式计数与升正边全部为 0；影子行不得当正式。
    row = promotes_svc.get_item(prm_id)
    assert row["status"] == "待放行"
    assert _count("promote_sign", "status='已升正'") == 0
    assert _count("release_ledger") == 0
    assert _count("release_ledger", "ledger_key='SNAP:SNP-A'") == 0

    rec = sg.reconcile()
    assert rec["ok"] is True, rec["mismatches"]
    assert rec["counts"]["formal_main"] == 0
    assert rec["counts"]["ledger_edge"] == 0
    assert rec["counts"]["pending_main"] == 2  # PRM-A、PRM-C
    assert rec["counts"]["rejected_attempts"] >= 2

    # HTTP 写口同样 400，错误文案带低分禁令。
    token = _login("admin")
    st, data = _handle("POST", "/api/promotes/" + str(prm_id) + "/status",
                       {"status": "已升正"}, token=token)
    assert st == 400, data
    assert "低分" in data["error"] and "驳回" in data["error"]
    assert _count("release_ledger") == 0


# ---------------------------------------------------------------------------
# 失败测乙：快照钉回看不得把门槛下升正刷成可回写假绿
# ---------------------------------------------------------------------------

def test_failure_b_snapshot_review_shares_low_score_lock(sm_db):
    sg = sm_db["score"]
    from services import map_gate

    _ingest_weak(sg, score=38, threshold=60)

    # 三个入口（ref=卷、ref=快照、显式 snap=）必须给出同一副页态。
    out_by_vol = map_gate.snapshot("VOL-A")
    out_by_snap_ref = map_gate.snapshot("SNP-A")
    out_by_snap_param = map_gate.snapshot("", "SNP-A")
    for out in (out_by_vol, out_by_snap_ref, out_by_snap_param):
        rel = out["release"]
        assert rel["ready"] is False
        assert rel["state"] == "score_locked"
        assert rel["score_gate"]["state"] == "blocked"
        assert rel["score_gate"]["score"] == 38.0
        # 六项链门本身是齐的（这正是旧页把卡片涂齐套的假象来源）：
        assert out["readiness"]["ready"] is True
        assert rel["chain_ready"] is True
        # 但唯一页态判定不允许任何「可升/可回写」绿灯语义。
        assert not rel["ready"]

    # ref 直接传快照编号时，解析回的快照目标必须是 SNP-A 而非默认 VOL-A 的别的快照。
    assert out_by_snap_ref["snap_ref"] == "SNP-A"
    assert out_by_snap_ref["ref"] == "VOL-A"

    # HTTP 契约：回看接口与向导接口都下发 score_locked，前端按钮三态据此禁用。
    token = _login("admin")
    st, snap_data = _handle("GET", "/api/gate/snapshot?snap=SNP-A", token=token)
    assert st == 200
    assert snap_data["release"]["state"] == "score_locked"
    assert snap_data["release"]["ready"] is False
    st, wiz = _handle("GET", "/api/promotes/wizard", token=token)
    assert st == 200
    prm_a = next(r for r in wiz["items"] if r["promo_code"] == "PRM-A")
    assert prm_a["release"]["state"] == "score_locked"
    assert prm_a["ledger"] is None

    st, board = _handle("GET", "/api/score/board?snap=SNP-A", token=token)
    assert st == 200
    assert board["view"]["state"] == "blocked"

    # 对账仍然成立：没有任何影子正式边。
    assert sg.reconcile()["ok"] is True


def test_score_pass_then_single_green_state(sm_db):
    """过关后只挂可推进绿灯态：state 三态互斥，后端不存在门槛徽+可升徽并写。

    前端 ``releaseHtml`` 的单徽章契约由 Node/jsdom 冒烟脚本另行断言
    （scripts/dom_smoke_07.js），这里锁定后端状态互斥。
    """
    sg = sm_db["score"]
    _ingest_pass(sg)
    decision = sg.decision_for_snap("SNP-A")
    assert decision["ready"] is True and decision["state"] == "ready"
    assert decision["score_state"] == "passed"
    # 同一判定里第七项检查必须通过，且不存在 blocked 的分数视图。
    score_check = [c for c in decision["checks"] if c.get("key") == "score_scale"][0]
    assert score_check["ok"] is True
    assert decision["score_gate"]["state"] == "passed"
    assert "低分禁令" not in decision["summary_zh"]


# ---------------------------------------------------------------------------
# 争用失败测：同一致性册双岗抢升正，恰好一次正式成功
# ---------------------------------------------------------------------------

def test_contention_two_clerks_two_main_rows_exactly_one_formal(sm_db):
    sg = sm_db["score"]
    from services import promotes_svc

    _ingest_pass(sg)  # VOL-A / SNP-A 分数过门槛且六链齐

    for code in ("PRM-R1", "PRM-R2"):
        promotes_svc.create_item(
            {"promo_code": code, "snap_code": "SNP-A", "signer": "双岗",
             "gate_note": "争用", "status": "待放行", "note": ""},
            "admin")
    id1 = int(_scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-R1'"))
    id2 = int(_scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-R2'"))

    outcomes = []
    barrier = threading.Barrier(2)

    def grab(item_id, actor):
        barrier.wait()
        try:
            row = sg.formalize_existing(item_id, actor)
            outcomes.append(("ok", actor, row["promo_code"]))
        except ValueError as exc:
            outcomes.append(("reject", actor, str(exc)))

    t1 = threading.Thread(target=grab, args=(id1, "admin"))
    t2 = threading.Thread(target=grab, args=(id2, "clerk"))
    t1.start(); t2.start(); t1.join(15); t2.join(15)
    assert not t1.is_alive() and not t2.is_alive()

    oks = [o for o in outcomes if o[0] == "ok"]
    rejects = [o for o in outcomes if o[0] == "reject"]
    assert len(oks) == 1, outcomes
    assert len(rejects) == 1, outcomes
    assert "串行" in rejects[0][2] or "冲突" in rejects[0][2]

    assert _count("promote_sign", "status='已升正'") == 1
    assert _count("release_ledger", "ledger_key='SNAP:SNP-A'") == 1
    edge_promo = _scalar("SELECT promo_code FROM release_ledger WHERE ledger_key='SNAP:SNP-A'")
    winner_actor = oks[0][1]
    winner_code = oks[0][2]
    expected_winner_id = id1 if winner_actor == "admin" else id2
    expected_loser_id = id2 if winner_actor == "admin" else id1
    assert edge_promo == winner_code
    assert int(_scalar("SELECT id FROM promote_sign WHERE promo_code=?", (winner_code,))) == expected_winner_id
    assert _scalar("SELECT status FROM promote_sign WHERE id=?", (expected_winner_id,)) == "已升正"
    assert _scalar("SELECT status FROM promote_sign WHERE id=?", (expected_loser_id,)) == "待放行"

    rec = sg.reconcile()
    assert rec["ok"] is True, rec["mismatches"]
    assert rec["counts"]["formal_main"] == 1
    assert rec["counts"]["ledger_edge"] == 1


def test_contention_same_row_double_click_one_success(sm_db):
    sg = sm_db["score"]
    from services import promotes_svc

    _ingest_pass(sg, score=95, threshold=90)
    row = promotes_svc.create_item(
        {"promo_code": "PRM-DUP", "snap_code": "SNP-A", "signer": "双岗",
         "gate_note": "同行双戳", "status": "待放行", "note": ""},
        "admin")
    item_id = row["id"]

    results = []
    barrier = threading.Barrier(4)

    def grab(actor):
        barrier.wait()
        try:
            sg.formalize_existing(item_id, actor)
            results.append("ok")
        except ValueError as exc:
            results.append("reject:" + str(exc)[:24])

    threads = [threading.Thread(target=grab, args=(a,)) for a in ("admin", "clerk", "admin", "clerk")]
    for t in threads: t.start()
    for t in threads: t.join(20)
    assert all(not t.is_alive() for t in threads)
    assert results.count("ok") == 1, results
    assert len([r for r in results if r.startswith("reject")]) == 3

    assert promotes_svc.get_item(item_id)["status"] == "已升正"
    assert _count("release_ledger") == 1
    assert sg.reconcile()["ok"] is True


def test_contention_via_http_two_tokens_serialized(sm_db):
    """争用面也可以从裁定附页/升正详情的 HTTP 写口发生：admin 与 clerk 双 token。"""
    sg = sm_db["score"]
    from services import promotes_svc

    _ingest_pass(sg)
    promotes_svc.create_item(
        {"promo_code": "PRM-HTTP1", "snap_code": "SNP-A", "signer": "admin",
         "gate_note": "http争用", "status": "待放行", "note": ""}, "admin")
    promotes_svc.create_item(
        {"promo_code": "PRM-HTTP2", "snap_code": "SNP-A", "signer": "clerk",
         "gate_note": "http争用", "status": "待放行", "note": ""}, "clerk")
    id1 = int(_scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-HTTP1'"))
    id2 = int(_scalar("SELECT id FROM promote_sign WHERE promo_code='PRM-HTTP2'"))
    ta = _login("admin")
    tc = _login("clerk")

    outcomes = []
    barrier = threading.Barrier(2)

    def hit(token, item_id):
        barrier.wait()
        st, data = _handle("POST", "/api/promotes/" + str(item_id) + "/status",
                           {"status": "已升正"}, token=token)
        outcomes.append((st, data.get("error", "")))

    t1 = threading.Thread(target=hit, args=(ta, id1))
    t2 = threading.Thread(target=hit, args=(tc, id2))
    t1.start(); t2.start(); t1.join(20); t2.join(20)
    oks = [o for o in outcomes if o[0] == 200]
    bad = [o for o in outcomes if o[0] == 400]
    assert len(oks) == 1, outcomes
    assert len(bad) == 1 and ("串行" in bad[0][1] or "冲突" in bad[0][1]), outcomes
    assert _count("release_ledger") == 1
    assert sg.reconcile()["ok"] is True


# ---------------------------------------------------------------------------
# 分块摘要一致性
# ---------------------------------------------------------------------------

VERDICT_TEXT = """# 七条裁定，覆盖多刻度多范围，含重复范围的后条覆盖
RPT-WEAK VOL-A 42 60
RPT-OK VOL-A 92 80
RPT-MID VOL-B 70 75
RPT-STRONG VOL-E 95 90
RPT-WEAK SNP-A 55 60
RPT-OK VOL-C 88 80
RPT-MID VOL-D 80 75
"""


def test_chunk_summary_matches_whole_replay(sm_db):
    sg = sm_db["score"]
    res = sg.replay_compare(text=VERDICT_TEXT, chunk_size=2, actor="admin")
    assert res["consistent"] is True, res["mismatch"]
    assert res["record_count"] == 7
    assert res["chunk_size"] == 2
    assert res["chunk_count"] == 4  # 2+2+2+1
    assert len(res["whole_digest"]) == 16 and len(res["chunk_digest"]) == 16
    assert res["whole_digest"] == res["chunk_digest"]
    assert res["whole_summary"] == res["chunk_summary"]
    assert res["whole_summary"]["record_count"] == 7
    # VOL-A 两条以规范顺序最后一条（RPT-OK 92/80）为绑定裁定。
    assert res["whole_summary"]["scopes"]["volume|VOL-A"]["scale_code"] == "RPT-OK"
    assert "snap|SNP-A" in res["whole_summary"]["scopes"]

    # HTTP 对照口同样一致。
    token = _login("admin")
    st, data = _handle("POST", "/api/score/replay",
                       {"text": VERDICT_TEXT, "chunk_size": 3}, token=token)
    assert st == 200, data
    assert data["consistent"] is True, data["mismatch"]
    assert data["whole_digest"] == data["chunk_digest"]

    # 同块重推幂等：不产生重复记录，摘要 digest 不变。
    bid = "VB-IDEM-0001"
    r1 = sg.ingest_chunk(bid, 0, text="RPT-WEAK VOL-A 41 60", chunk_total=1, final=True, actor="admin")
    d1 = r1["summary"]["digest"]
    r2 = sg.ingest_chunk(bid, 0, text="RPT-WEAK VOL-A 41 60", chunk_total=1, final=True, actor="admin")
    assert r2["stored_new"] == 0
    assert r2["summary"]["digest"] == d1
    assert _count("verdict_record", "batch_id=?", (bid,)) == 1


# ---------------------------------------------------------------------------
# 写入压测：零意外失败
# ---------------------------------------------------------------------------

def test_stress_weak_volume_all_attempts_cleanly_rejected(sm_db):
    sg = sm_db["score"]
    from services import promotes_svc

    _ingest_weak(sg, score=20, threshold=60)
    prm_id = _prm_a_id()

    tasks = 48
    workers = 16
    unexpected = []
    rejected_low = 0
    lock = threading.Lock()

    def attempt(i):
        nonlocal rejected_low
        try:
            promotes_svc.update_status(prm_id, "已升正", "admin")
            with lock:
                unexpected.append(("unexpected-success", i))
        except ValueError as exc:
            if "低分" in str(exc) and "驳回" in str(exc):
                with lock:
                    rejected_low += 1
            else:
                with lock:
                    unexpected.append(("wrong-reject", str(exc)))
        except Exception as exc:  # noqa: BLE001 - 压测要捕获一切意外
            with lock:
                unexpected.append((type(exc).__name__, str(exc)))

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(attempt, range(tasks)))
    elapsed = time.perf_counter() - t0

    assert unexpected == [], unexpected[:5]
    assert rejected_low == tasks
    assert promotes_svc.get_item(prm_id)["status"] == "待放行"
    assert _count("promote_sign", "status='已升正'") == 0
    assert _count("release_ledger") == 0
    rec = sg.reconcile()
    assert rec["ok"] is True
    assert rec["counts"]["rejected_attempts"] >= tasks
    # 压测本身必须在合理耗时内完成（串行锁 + 本地 SQLite）。
    assert elapsed < 30, elapsed


def test_stress_passing_book_concurrent_promote_exactly_one(sm_db):
    sg = sm_db["score"]
    from services import promotes_svc

    _ingest_pass(sg, score=88, threshold=80)
    n = 24
    ids = []
    for i in range(n):
        row = promotes_svc.create_item(
            {"promo_code": "PRM-STRESS-%02d" % i, "snap_code": "SNP-A", "signer": "压测岗",
             "gate_note": "压测争用", "status": "待放行", "note": ""}, "admin")
        ids.append(row["id"])

    results = {"ok": 0, "serial_reject": 0, "unexpected": []}
    barrier = threading.Barrier(n)

    def attempt(item_id):
        barrier.wait()
        try:
            sg.formalize_existing(item_id, "clerk")
            results["ok"] += 1
        except ValueError as exc:
            if "串行" in str(exc) or "冲突" in str(exc) or "已有正式升正边" in str(exc):
                results["serial_reject"] += 1
            else:
                results["unexpected"].append(str(exc))
        except Exception as exc:  # noqa: BLE001
            results["unexpected"].append(type(exc).__name__ + ":" + str(exc))

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=n) as pool:
        list(pool.map(attempt, ids))
    elapsed = time.perf_counter() - t0

    assert results["unexpected"] == [], results["unexpected"][:5]
    assert results["ok"] == 1, results
    assert results["serial_reject"] == n - 1
    assert _count("promote_sign", "status='已升正'") == 1
    assert _count("release_ledger") == 1
    rec = sg.reconcile()
    assert rec["ok"] is True, rec["mismatches"]
    assert elapsed < 30, elapsed


# ---------------------------------------------------------------------------
# HTTP 鉴权与路由契约
# ---------------------------------------------------------------------------

def test_http_auth_roles_and_routes(sm_db):
    sg = sm_db["score"]
    # 未登录
    st, data = _handle("GET", "/api/promotes/wizard")
    assert st == 401, data
    st, data = _handle("GET", "/api/consistency/reconcile")
    assert st == 401, data

    admin = _login("admin")
    clerk = _login("clerk")
    observer = _login("observer")
    assert admin and clerk and observer

    st, me = _handle("GET", "/api/me", token=observer)
    assert st == 200 and me["user"]["role"] == "observer"

    # observer 只读：所有写口 403。
    st, data = _handle("POST", "/api/score/ingest",
                       {"text": "RPT-WEAK VOL-A 42 60"}, token=observer)
    assert st == 403, data
    st, data = _handle("POST", "/api/promotes",
                       {"promo_code": "P-X", "snap_code": "SNP-A", "signer": "o",
                        "gate_note": "x", "status": "待放行"}, token=observer)
    assert st == 403, data
    st, data = _handle("POST", "/api/promotes/" + str(_prm_a_id()) + "/status",
                       {"status": "已升正"}, token=observer)
    assert st == 403, data

    # clerk 是第二个 mapper（双岗账号），可以灌裁定。
    st, data = _handle("POST", "/api/score/ingest",
                       {"text": "RPT-WEAK VOL-A 42 60"}, token=clerk)
    assert st == 200, data
    assert data["batch"]["status"] == "complete"

    # admin 走 HTTP 升正被低分驳回 400，页面三接口数据一致。
    st, data = _handle("POST", "/api/promotes/" + str(_prm_a_id()) + "/status",
                       {"status": "已升正"}, token=admin)
    assert st == 400 and "低分" in data["error"]

    st, rec = _handle("GET", "/api/consistency/reconcile", token=admin)
    assert st == 200 and rec["ok"] is True
    assert rec["counts"]["formal_main"] == 0 and rec["counts"]["ledger_edge"] == 0

    st, scales = _handle("GET", "/api/score/scales", token=admin)
    assert st == 200 and any(s["code"] == "RPT-WEAK" and s["threshold"] == 60 for s in scales["scales"])

    # 错误密码登录失败。
    st, data = _handle("POST", "/api/login", {"username": "admin", "password": "wrong"})
    assert st == 401
