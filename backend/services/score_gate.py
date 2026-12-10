# -*- coding: utf-8 -*-
"""稀疏映射台 · 裁定分数刻度 / 低分禁令 / 升正串行账。

sparsemap-07 的主链补强：

* 校验扫描裁定附页携带「分数刻度」（典型弱刻度 ``RPT-WEAK``），
  每条裁定有分数与门槛，``score >= threshold`` 才算过门槛；
* 分数未过门槛时，升正请求在服务端全盘驳回——无论六项链门是否齐套，
  也无论请求来自升正放行详情、校验扫描裁定附页还是快照钉回看卡片；
* 裁定摘要支持整段回放与分块灌入，两边的确定性摘要必须逐字节一致；
* 同一一致性册（快照）的正式升正边在 ``release_ledger`` 上唯一，
  配合 ``BEGIN IMMEDIATE`` 与进程内串行锁，双岗同戳抢升正只允许一次成功。

本模块不依赖 FastAPI，可直接被 pytest / 压测脚本调用。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from typing import Any

from db import audit, connect, data_dir, now_iso
from services.map_core import promote_gate

DEFAULT_THRESHOLD = 60.0

#: 分数刻度目录。RPT-WEAK 是题目点名的低分刻度；门槛仍以裁定记录里的
#: 显式 threshold 为准，目录值只在记录未带门槛时兜底。
SCALE_CATALOG: dict[str, dict[str, Any]] = {
    "RPT-WEAK": {
        "code": "RPT-WEAK",
        "label": "RPT-WEAK 低分刻度",
        "threshold": 60.0,
        "weak": True,
        "chain_allowed": True,
        "hint": "低分刻度：分数趴在门槛下时，弱分映射包不得进入升正链",
    },
    "RPT-MID": {
        "code": "RPT-MID",
        "label": "RPT-MID 中分刻度",
        "threshold": 75.0,
        "weak": False,
        "chain_allowed": True,
        "hint": "中分刻度：达到门槛方可推进",
    },
    "RPT-OK": {
        "code": "RPT-OK",
        "label": "RPT-OK 达标刻度",
        "threshold": 80.0,
        "weak": False,
        "chain_allowed": True,
        "hint": "达标刻度：分数过门槛后只挂可推进绿灯",
    },
    "RPT-STRONG": {
        "code": "RPT-STRONG",
        "label": "RPT-STRONG 高分刻度",
        "threshold": 90.0,
        "weak": False,
        "chain_allowed": True,
        "hint": "高分刻度",
    },
}

#: 同一进程内把「读数判定 + 落边」压成临界区；跨进程/跨连接由
#: SQLite ``BEGIN IMMEDIATE`` 与 release_ledger 唯一键兜底。
_PROMOTE_LOCK = threading.RLock()

SCORE_BAN_ACTION = "升正低分驳回"
PROMOTE_REJECT_ACTION = "升正驳回"


# ---------------------------------------------------------------------------
# 纯函数：刻度判定与确定性摘要
# ---------------------------------------------------------------------------

def canonical_json(value: Any) -> str:
    """所有摘要共用的规范化 JSON：键排序、无空白、中文不转义。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def scale_info(scale_code: str) -> dict[str, Any]:
    code = str(scale_code or "").strip()
    info = dict(SCALE_CATALOG.get(code) or {
        "code": code,
        "label": code or "未命名刻度",
        "threshold": DEFAULT_THRESHOLD,
        "weak": False,
        "chain_allowed": True,
        "hint": "",
    })
    return info


def _as_float(value: Any, name: str) -> tuple[float | None, str]:
    if value is None:
        return None, name + "不能为空"
    if isinstance(value, bool):
        return None, name + "不是数值"
    if isinstance(value, (int, float)):
        return float(value), ""
    text = str(value).strip()
    if text == "":
        return None, name + "不能为空"
    try:
        return float(text), ""
    except (TypeError, ValueError):
        return None, name + "无法解析为数值"


def evaluate_score(scale_code: str, score: Any, threshold: Any = None, *,
                   package_threshold: Any = None) -> dict[str, Any]:
    """按刻度门槛判定一条裁定。返回单一、互斥的结论。"""
    info = scale_info(scale_code)
    score_f, err = _as_float(score, "分数")
    if err or score_f is None:
        raise ValueError(err or "分数无效")
    thr_raw = threshold if threshold not in (None, "") else package_threshold
    if thr_raw in (None, ""):
        thr_f = float(info["threshold"])
    else:
        thr_f, err_t = _as_float(thr_raw, "门槛")
        if err_t or thr_f is None:
            raise ValueError(err_t or "门槛无效")
    passed = score_f + 1e-9 >= thr_f
    if passed:
        reason = "分数 " + _fmt_num(score_f) + " 已过 " + str(info["code"]) + " 门槛 " + _fmt_num(thr_f)
    else:
        reason = ("低分禁令：" + str(info["code"]) + " 刻度分数 " + _fmt_num(score_f)
                  + " 低于门槛 " + _fmt_num(thr_f) + "，弱分映射包不得进入升正链")
    return {
        "scale_code": str(info["code"]),
        "scale_label": str(info["label"]),
        "scale_weak": bool(info.get("weak")),
        "score": score_f,
        "threshold": thr_f,
        "passed": passed,
        "state": "passed" if passed else "blocked",
        "reason": reason,
    }


def _fmt_num(n: float) -> str:
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return ("%.2f" % n).rstrip("0").rstrip(".")


def parse_verdict_text(text: str) -> list[dict[str, Any]]:
    """解析裁定文本。

    每行一条：``刻度 范围 分数 [门槛]``，例如 ``RPT-WEAK VOL-A 42 60``。
    整段是 JSON 数组/对象时按 JSON 解析；``#`` 开头为注释。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    if raw[0] in "[{":
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("裁定 JSON 无法解析: " + str(exc)) from exc
        if isinstance(parsed, dict):
            for key in ("records", "items", "verdicts"):
                if isinstance(parsed.get(key), list):
                    return [dict(x) for x in parsed[key] if isinstance(x, dict)]
            return [parsed]
        if isinstance(parsed, list):
            return [dict(x) for x in parsed if isinstance(x, dict)]
        raise ValueError("裁定 JSON 必须是记录数组")
    records: list[dict[str, Any]] = []
    for line_no, line in enumerate(raw.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = [p for p in line.replace(",", " ").split() if p]
        if len(parts) < 3:
            raise ValueError("裁定文本第 " + str(line_no) + " 行字段不足，应为：刻度 范围 分数 [门槛]")
        record: dict[str, Any] = {"scale_code": parts[0], "scope_code": parts[1], "score": parts[2]}
        if len(parts) >= 4:
            record["threshold"] = parts[3]
        records.append(record)
    return records


def prepare_records(raw_records: list[dict[str, Any]] | None,
                    text: str = "", *,
                    package_code: str = "",
                    package_threshold: Any = None) -> list[dict[str, Any]]:
    """把外部记录规范化成可落库/可摘要的确定性记录（需要查库推断范围类型）。"""
    raws = list(raw_records or [])
    if text and str(text).strip():
        raws = raws + parse_verdict_text(text)
    if not raws:
        raise ValueError("没有可灌入的裁定记录")
    out: list[dict[str, Any]] = []
    with connect() as conn:
        for idx, raw in enumerate(raws):
            if not isinstance(raw, dict):
                raise ValueError("第 " + str(idx + 1) + " 条裁定不是对象")
            scale = str(raw.get("scale_code") or raw.get("scale") or raw.get("grade")
                        or raw.get("tick") or raw.get("scale_name") or "").strip()
            if not scale:
                raise ValueError("第 " + str(idx + 1) + " 条缺少刻度代码（如 RPT-WEAK）")
            code = str(raw.get("scope_code") or raw.get("scope") or raw.get("ref")
                       or raw.get("target") or raw.get("code")
                       or raw.get("vol_code") or raw.get("snap_code") or "").strip()
            if not code:
                raise ValueError("第 " + str(idx + 1) + " 条缺少范围编号（卷册或快照）")
            scope_type = str(raw.get("scope_type") or "").strip().lower()
            vol_code = str(raw.get("vol_code") or "").strip() or None
            if scope_type not in ("volume", "snap"):
                snap = conn.execute(
                    "SELECT vol_code FROM snap_pin WHERE snap_code=?", (code,)).fetchone()
                if snap:
                    scope_type = "snap"
                    vol_code = vol_code or str(snap["vol_code"])
                else:
                    scope_type = "volume"
                    vol = conn.execute(
                        "SELECT vol_code FROM volume_book WHERE vol_code=?", (code,)).fetchone()
                    if vol:
                        vol_code = str(vol["vol_code"])
            if scope_type == "snap" and not vol_code:
                snap = conn.execute(
                    "SELECT vol_code FROM snap_pin WHERE snap_code=?", (code,)).fetchone()
                if snap:
                    vol_code = str(snap["vol_code"])
            pkg = str(raw.get("package_code") or raw.get("package") or raw.get("pkg")
                      or raw.get("mapping_pack") or package_code or "").strip()
            ev = evaluate_score(
                scale,
                raw.get("score") if raw.get("score") is not None else raw.get("points")
                if raw.get("points") is not None else raw.get("value"),
                raw.get("threshold") if raw.get("threshold") is not None
                else raw.get("pass_score") if raw.get("pass_score") is not None
                else raw.get("pass_line") if raw.get("pass_line") is not None
                else raw.get("gate") if raw.get("gate") is not None else raw.get("line"),
                package_threshold=package_threshold,
            )
            item = {
                "scope_type": scope_type,
                "scope_code": code,
                "vol_code": vol_code or "",
                "package_code": pkg,
                "scale_code": ev["scale_code"],
                "scale_label": ev["scale_label"],
                "score": ev["score"],
                "threshold": ev["threshold"],
                "passed": int(ev["passed"]),
                "reason": ev["reason"],
                "item_index": idx,
            }
            item["digest"] = sha_digest(canonical_json({k: item[k] for k in (
                "scope_type", "scope_code", "vol_code", "scale_code", "score", "threshold")}))
            out.append(item)
    return out


def summary_from_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """整段回放与分块灌入共用的确定性摘要。

    记录按 (chunk_index, item_index, id 顺序由调用方保证) 排序；同一范围
    出现多条时，规范顺序里最后一条作为该范围的绑定裁定（后灌入覆盖先灌入）。
    """
    norm: list[dict[str, Any]] = []
    for r in records:
        norm.append({
            "chunk_index": int(r.get("chunk_index") or 0),
            "item_index": int(r.get("item_index") or 0),
            "scope_type": str(r.get("scope_type") or ""),
            "scope_code": str(r.get("scope_code") or ""),
            "vol_code": str(r.get("vol_code") or ""),
            "package_code": str(r.get("package_code") or ""),
            "scale_code": str(r.get("scale_code") or ""),
            "score": float(r.get("score") or 0.0),
            "threshold": float(r.get("threshold") or 0.0),
            "passed": bool(int(r.get("passed") or 0)),
        })
    norm.sort(key=lambda r: (r["chunk_index"], r["item_index"], r["scope_type"], r["scope_code"]))
    scopes: dict[str, dict[str, Any]] = {}
    pass_count = 0
    for r in norm:
        key = r["scope_type"] + "|" + r["scope_code"]
        if r["passed"]:
            pass_count += 1
        scopes[key] = {
            "scope_type": r["scope_type"],
            "scope_code": r["scope_code"],
            "vol_code": r["vol_code"],
            "package_code": r["package_code"],
            "scale_code": r["scale_code"],
            "score": r["score"],
            "threshold": r["threshold"],
            "passed": r["passed"],
        }
    summary = {
        "record_count": len(norm),
        "pass_count": pass_count,
        "fail_count": len(norm) - pass_count,
        "scopes": scopes,
    }
    summary["digest"] = sha_digest(canonical_json(summary))[:16]
    summary["summary_text"] = (
        "裁定摘要|records=" + str(summary["record_count"])
        + "|pass=" + str(pass_count) + "|fail=" + str(summary["fail_count"])
        + "|digest=" + summary["digest"])
    return summary


# ---------------------------------------------------------------------------
# 刻度目录与裁定批次落库
# ---------------------------------------------------------------------------

def ensure_catalog() -> None:
    with connect() as conn:
        ts = now_iso()
        for code, info in SCALE_CATALOG.items():
            conn.execute(
                "INSERT OR IGNORE INTO score_scale(code,label,threshold,weak,chain_allowed,hint,updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (code, info["label"], float(info["threshold"]), 1 if info["weak"] else 0,
                 1 if info["chain_allowed"] else 0, info["hint"], ts),
            )


def _batch_dict(conn: sqlite3.Connection, batch_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM verdict_batch WHERE batch_id=?", (batch_id,)).fetchone()
    return dict(row) if row else None


def _finish_batch(conn: sqlite3.Connection, batch_id: str, chunk_total: int,
                  final: bool) -> dict[str, Any] | None:
    batch = _batch_dict(conn, batch_id)
    if not batch:
        return None
    seen_rows = conn.execute(
        "SELECT DISTINCT chunk_index FROM verdict_record WHERE batch_id=?", (batch_id,)).fetchall()
    seen = {int(r["chunk_index"]) for r in seen_rows}
    total = int(chunk_total or batch.get("chunk_total") or 1)
    complete = bool(final) or int(batch.get("mode") == "whole") or (total > 0 and len(seen) >= total)
    if not complete:
        return None
    rows = conn.execute(
        "SELECT * FROM verdict_record WHERE batch_id=? ORDER BY chunk_index, item_index, id",
        (batch_id,)).fetchall()
    summary = summary_from_records([dict(r) for r in rows])
    ts = now_iso()
    conn.execute(
        "UPDATE verdict_batch SET status='complete', record_count=?, summary_json=?, "
        "summary_digest=?, chunk_total=?, updated_at=? WHERE batch_id=?",
        (summary["record_count"], canonical_json(summary), summary["digest"], total, ts, batch_id),
    )
    batch = _batch_dict(conn, batch_id)
    out = dict(batch) if batch else {"batch_id": batch_id}
    out["summary"] = summary
    out["chunks_received"] = sorted(seen)
    return out


def _store_chunk(batch_id: str, mode: str, records: list[dict[str, Any]], *,
                 chunk_index: int, chunk_total: int, final: bool,
                 package_code: str, actor: str) -> dict[str, Any]:
    ensure_catalog()
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO verdict_batch(batch_id,mode,package_code,chunk_total,status,"
            "record_count,summary_json,summary_digest,actor,created_at,updated_at)"
            " VALUES (?,?,?,?, 'open',0,'{}','',?,?,?)",
            (batch_id, mode, package_code or None, int(chunk_total or 1), actor or "system", ts, ts),
        )
        if package_code:
            conn.execute("UPDATE verdict_batch SET package_code=COALESCE(package_code,?), updated_at=? WHERE batch_id=?",
                         (package_code, ts, batch_id))
        if chunk_total:
            conn.execute("UPDATE verdict_batch SET chunk_total=? WHERE batch_id=?",
                         (int(chunk_total), batch_id))
        stored = 0
        for local_idx, item in enumerate(records):
            key_src = canonical_json({
                "c": int(chunk_index), "i": int(item.get("item_index", local_idx)),
                "s": item["scope_type"], "k": item["scope_code"],
                "scale": item["scale_code"], "score": item["score"], "thr": item["threshold"],
            })
            item_key = sha_digest(key_src)[:24]
            cur = conn.execute(
                "INSERT OR IGNORE INTO verdict_record(batch_id,package_code,scope_type,scope_code,"
                "vol_code,scale_code,score,threshold,passed,chunk_index,item_index,item_key,digest,"
                "raw_json,actor,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (batch_id, item.get("package_code") or package_code or None,
                 item["scope_type"], item["scope_code"], item.get("vol_code") or None,
                 item["scale_code"], item["score"], item["threshold"], item["passed"],
                 int(chunk_index), int(item.get("item_index", local_idx)), item_key, item["digest"],
                 canonical_json(item), actor or "system", ts, ts),
            )
            stored += int(cur.rowcount or 0)
        finished = _finish_batch(conn, batch_id, int(chunk_total or 1), bool(final))
        batch = _batch_dict(conn, batch_id)
        out: dict[str, Any] = {
            "batch_id": batch_id,
            "mode": mode,
            "chunk_index": int(chunk_index),
            "chunk_total": int(chunk_total or (batch["chunk_total"] if batch else 1)),
            "stored_new": stored,
            "status": (finished or batch)["status"] if finished else (batch["status"] if batch else "open"),
            "complete": bool(finished),
        }
        if finished:
            out["summary"] = finished["summary"]
            out["record_count"] = finished["record_count"]
        else:
            out["record_count"] = conn.execute(
                "SELECT COUNT(*) AS c FROM verdict_record WHERE batch_id=?", (batch_id,)).fetchone()["c"]
        return out


def ingest_whole(records: list[dict[str, Any]] | None = None, text: str = "", *,
                 batch_id: str = "", package_code: str = "", actor: str = "system") -> dict[str, Any]:
    """整段灌入：一次写齐并立即产出摘要。"""
    prepared = prepare_records(records, text, package_code=package_code)
    bid = batch_id or ("VB-WHOLE-" + uuid.uuid4().hex[:12])
    return _store_chunk(bid, "whole", prepared, chunk_index=0, chunk_total=1, final=True,
                        package_code=package_code or (prepared[0].get("package_code") if prepared else ""),
                        actor=actor)


def ingest_chunk(batch_id: str, chunk_index: int, records: list[dict[str, Any]] | None = None,
                 text: str = "", *, chunk_total: int | None = None, final: bool = False,
                 package_code: str = "", actor: str = "system") -> dict[str, Any]:
    """分块灌入：同一 batch_id 反复推送各块；重试同块幂等。"""
    bid = str(batch_id or "").strip() or ("VB-CHUNK-" + uuid.uuid4().hex[:12])
    prepared = prepare_records(records, text, package_code=package_code)
    return _store_chunk(bid, "chunk", prepared, chunk_index=int(chunk_index or 0),
                        chunk_total=int(chunk_total or 0), final=bool(final),
                        package_code=package_code, actor=actor)


def get_batch(batch_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        batch = _batch_dict(conn, batch_id)
        if not batch:
            return None
        rows = conn.execute(
            "SELECT * FROM verdict_record WHERE batch_id=? ORDER BY chunk_index,item_index,id",
            (batch_id,)).fetchall()
        out = dict(batch)
        out["records"] = [dict(r) for r in rows]
        if batch.get("summary_json"):
            try:
                out["summary"] = json.loads(batch["summary_json"])
            except json.JSONDecodeError:
                out["summary"] = None
        return out


def replay_compare(records: list[dict[str, Any]] | None = None, text: str = "", *,
                   chunk_size: int | None = None, actor: str = "system") -> dict[str, Any]:
    """同一批裁定分别走「整段回放」与「分块灌入」，对照摘要是否一致。"""
    raws = list(records or [])
    if text and str(text).strip():
        raws = raws + parse_verdict_text(text)
    if not raws:
        raise ValueError("没有可回放的裁定记录")
    n = len(raws)
    size = max(1, int(chunk_size or max(1, (n + 3) // 4)))
    chunks = [raws[i:i + size] for i in range(0, n, size)]
    whole_bid = "VR-W-" + uuid.uuid4().hex[:10]
    chunk_bid = "VR-C-" + uuid.uuid4().hex[:10]
    whole = ingest_whole(raws, batch_id=whole_bid, actor=actor)
    chunk_outs = []
    for idx, piece in enumerate(chunks):
        is_last = idx == len(chunks) - 1
        res = ingest_chunk(chunk_bid, idx, piece, chunk_total=len(chunks), final=is_last, actor=actor)
        chunk_outs.append({"chunk_index": idx, "count": len(piece), "complete": res.get("complete")})
    chunk_batch = get_batch(chunk_bid) or {}
    whole_summary = whole.get("summary") or {}
    chunk_summary = chunk_batch.get("summary") or {}
    consistent = bool(whole_summary and chunk_summary
                      and whole_summary.get("digest") == chunk_summary.get("digest")
                      and canonical_json(whole_summary.get("scopes"))
                      == canonical_json(chunk_summary.get("scopes"))
                      and whole_summary.get("record_count") == chunk_summary.get("record_count"))
    return {
        "consistent": consistent,
        "record_count": n,
        "chunk_size": size,
        "chunk_count": len(chunks),
        "chunks": chunk_outs,
        "whole_batch_id": whole_bid,
        "chunk_batch_id": chunk_bid,
        "whole_digest": whole_summary.get("digest", ""),
        "chunk_digest": chunk_summary.get("digest", ""),
        "whole_summary": whole_summary,
        "chunk_summary": chunk_summary,
        "mismatch": "" if consistent else "分块摘要与整段回放不一致",
    }


# ---------------------------------------------------------------------------
# 面向三个页面的当前分数视图（同一判定，同一副页态）
# ---------------------------------------------------------------------------

_ABSENT_REASON = "尚未灌入裁定分数刻度，沿用卷册六项链门；一旦灌入 RPT-WEAK 等刻度即按门槛裁决"


def _absent_view(scope_code: str = "", vol_code: str | None = None) -> dict[str, Any]:
    return {
        "found": False,
        "state": "absent",
        "ban": False,
        "scale_code": "",
        "scale_label": "",
        "scale_weak": False,
        "score": None,
        "threshold": None,
        "passed": False,
        "reason": _ABSENT_REASON,
        "pass_detail": _ABSENT_REASON,
        "scope_code": scope_code,
        "vol_code": vol_code or "",
        "batch_id": "",
        "digest": "",
    }


def _view_from_summary(summary: dict[str, Any], key: str, batch_id: str,
                       digest: str, package_code: str = "") -> dict[str, Any] | None:
    entry = (summary.get("scopes") or {}).get(key)
    if not entry:
        return None
    ev = evaluate_score(entry.get("scale_code"), entry.get("score"), entry.get("threshold"))
    passed = bool(entry.get("passed")) and ev["passed"]
    return {
        "found": True,
        "state": "passed" if passed else "blocked",
        "ban": not passed,
        "scale_code": ev["scale_code"],
        "scale_label": ev["scale_label"],
        "scale_weak": ev["scale_weak"],
        "score": ev["score"],
        "threshold": ev["threshold"],
        "passed": passed,
        "reason": ev["reason"] if not passed else ev["reason"],
        "pass_detail": ev["reason"],
        "scope_type": entry.get("scope_type"),
        "scope_code": entry.get("scope_code"),
        "vol_code": entry.get("vol_code") or "",
        "package_code": entry.get("package_code") or package_code or "",
        "batch_id": batch_id,
        "digest": digest or summary.get("digest", ""),
    }


def _latest_view(conn: sqlite3.Connection, candidates: list[tuple[str, str]]) -> dict[str, Any] | None:
    """在最近的完整批次里找覆盖候选范围的最新一条绑定裁定。"""
    rows = conn.execute(
        "SELECT batch_id, summary_json, summary_digest, package_code FROM verdict_batch "
        "WHERE status='complete' ORDER BY rowid DESC").fetchall()
    keys = [st + "|" + code for st, code in candidates if code]
    for row in rows:
        try:
            summary = json.loads(row["summary_json"] or "{}")
        except json.JSONDecodeError:
            continue
        scopes = summary.get("scopes") or {}
        for key in keys:  # 候选按优先级（快照本身优先于其卷）
            if key in scopes:
                view = _view_from_summary(summary, key, row["batch_id"],
                                          row["summary_digest"] or summary.get("digest", ""),
                                          row["package_code"] or "")
                if view:
                    return view
    return None


def score_view_for_volume(vol_code: str) -> dict[str, Any]:
    code = str(vol_code or "").strip()
    if not code:
        return _absent_view("")
    with connect() as conn:
        view = _latest_view(conn, [("volume", code)])
    return view or _absent_view(code, code)


def score_view_for_snap(snap_code: str) -> dict[str, Any]:
    code = str(snap_code or "").strip()
    if not code:
        return _absent_view("")
    with connect() as conn:
        snap = conn.execute(
            "SELECT vol_code, status FROM snap_pin WHERE snap_code=?", (code,)).fetchone()
        vol_code = str(snap["vol_code"]) if snap else ""
        candidates: list[tuple[str, str]] = [("snap", code)]
        if vol_code:
            candidates.append(("volume", vol_code))
        view = _latest_view(conn, candidates)
        if view:
            view["snap_code"] = code
            view["snap_status"] = str(snap["status"]) if snap else ""
            return view
    absent = _absent_view(code, vol_code or None)
    absent["snap_code"] = code
    absent["snap_status"] = ""
    return absent


def board(ref: str = "", snap: str = "") -> dict[str, Any]:
    ensure_catalog()
    scales = [dict(v) for v in SCALE_CATALOG.values()]
    target = str(snap or ref or "").strip()
    view = None
    if target:
        with connect() as conn:
            is_snap = conn.execute("SELECT 1 FROM snap_pin WHERE snap_code=?", (target,)).fetchone()
        view = score_view_for_snap(target) if is_snap else score_view_for_volume(target)
    scopes: list[dict[str, Any]] = []
    with connect() as conn:
        distinct = conn.execute(
            "SELECT DISTINCT scope_type, scope_code FROM verdict_record "
            "ORDER BY scope_type, scope_code").fetchall()
        for row in distinct:
            if row["scope_type"] == "snap":
                scopes.append(score_view_for_snap(row["scope_code"]))
            else:
                scopes.append(score_view_for_volume(row["scope_code"]))
        batches = [dict(r) for r in conn.execute(
            "SELECT batch_id, mode, package_code, chunk_total, status, record_count, "
            "summary_digest, actor, created_at FROM verdict_batch ORDER BY rowid DESC LIMIT 20").fetchall()]
    return {"scales": scales, "view": view, "scopes": scopes, "batches": batches}


def combined_release(flags: dict[str, Any] | None, score_view: dict[str, Any] | None) -> dict[str, Any]:
    """把卷册六项链门与分数刻度合成唯一的升正判定（页态只留一副）。"""
    base = promote_gate(flags or {})
    view = score_view or _absent_view()
    score_state = str(view.get("state") or "absent")
    score_blocked = score_state == "blocked"
    score_check = {
        "title": "分数刻度门槛",
        "ok": not score_blocked,
        "key": "score_scale",
        "detail": (view.get("reason") if score_blocked
                   else (view.get("pass_detail") or _ABSENT_REASON)),
        "scale_code": view.get("scale_code") or "",
        "score": view.get("score"),
        "threshold": view.get("threshold"),
    }
    checks = list(base.get("checks") or []) + [score_check]
    chain_ready = bool(base.get("ready"))
    ready = chain_ready and not score_blocked
    if ready:
        state = "ready"
        summary_zh = "六项齐套且分数过门槛，可以升正"
    elif score_blocked and chain_ready:
        state = "score_locked"
        summary_zh = "升正被低分门槛锁定：" + str(view.get("reason") or "分数未过门槛")
    else:
        state = "chain_locked"
        summary_zh = "升正被链上条件挡住"
    reasons = [str(c.get("detail") or "") for c in checks if not c.get("ok")]
    return {
        "ready": ready,
        "state": state,
        "chain_ready": chain_ready,
        "score_state": score_state,
        "checks": checks,
        "block_reasons": reasons,
        "summary_zh": summary_zh,
        "score_gate": view,
    }


def decision_for_snap(snap_code: str) -> dict[str, Any]:
    from services.map_gate import flags_for_snap
    flags = flags_for_snap(str(snap_code or ""))
    return combined_release(flags, score_view_for_snap(snap_code))


def block_error(decision: dict[str, Any]) -> str:
    """统一的驳回文案：低分禁令必须带刻度/门槛/拒因关键词。"""
    if decision.get("state") == "score_locked":
        view = decision.get("score_gate") or {}
        return ("升正被低分门槛全盘驳回（" + str(view.get("scale_code") or "低分刻度")
                + "）：" + str(view.get("reason") or "分数未过门槛"))
    reasons = decision.get("block_reasons") or []
    return "升正被挡住：" + ("；".join(reasons) if reasons else "跨页条件未齐")


# ---------------------------------------------------------------------------
# 串行升正：一致性册主行 + 升正边
# ---------------------------------------------------------------------------

def ledger_key_for_snap(snap_code: str) -> str:
    return "SNAP:" + str(snap_code or "")


def _reject_audit(item_id: int, reason: str, actor: str) -> None:
    try:
        audit("promote_sign", item_id or 0, PROMOTE_REJECT_ACTION, reason, actor or "system")
    except Exception:
        # 审计失败不应改变驳回结论本身
        pass


def _gate_or_raise(snap_code: str) -> dict[str, Any]:
    decision = decision_for_snap(snap_code)
    if not decision.get("ready"):
        raise ValueError(block_error(decision))
    return decision


def _insert_ledger(conn: sqlite3.Connection, *, snap_code: str, vol_code: str,
                   promo_code: str, signer: str, actor: str, stamp: str,
                   decision: dict[str, Any]) -> None:
    view = decision.get("score_gate") or {}
    ts = now_iso()
    conn.execute(
        "INSERT INTO release_ledger(ledger_key,scope_type,scope_code,vol_code,promo_code,"
        "signer,actor,stamp,scale_code,score,threshold,score_digest,edge_kind,status,"
        "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ledger_key_for_snap(snap_code), "snap", snap_code, vol_code or None, promo_code,
         signer or actor or "system", actor or "system", stamp,
         view.get("scale_code") or None, view.get("score"), view.get("threshold"),
         view.get("digest") or "", "formal", "正式升正", ts, ts),
    )


def formalize_existing(item_id: int, actor: str, *, signer: str = "") -> dict[str, Any]:
    """把已存在的升正主行（待放行/草稿）串行推进为「已升正」。

    任何低分或链上缺口都在落边前全盘驳回；同一快照的正式升正边唯一，
    双岗同戳并发（甚至同一主行的重复点击）只有一个请求成功，其余收到
    串行冲突驳回——正式计数不会偏走。
    """
    with _PROMOTE_LOCK:
        with connect() as conn:
            row = conn.execute("SELECT * FROM promote_sign WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise ValueError("记录不存在")
        old = dict(row)
        snap_code = str(old.get("snap_code") or "")
        if not snap_code:
            raise ValueError("升正主行缺少快照编号")

        if str(old.get("status") or "") == "已升正":
            with connect() as conn:
                edge = conn.execute(
                    "SELECT id FROM release_ledger WHERE ledger_key=?",
                    (ledger_key_for_snap(snap_code),)).fetchone()
            if edge:
                reason = "同一一致性册已完成正式升正，双岗串行锁拒绝重复升正"
                _reject_audit(item_id, reason, actor)
                raise ValueError(reason)

        # 读数判定在临界区外先做一次：低分请求绝不触碰主行状态与升正边。
        try:
            decision = _gate_or_raise(snap_code)
        except ValueError as exc:
            _reject_audit(item_id, str(exc), actor)
            raise

        ts = now_iso()
        try:
            with connect() as conn:
                # 显式立即拿写锁，跨线程/跨进程的第二个执行者在此排队。
                conn.execute("BEGIN IMMEDIATE")
                fresh = conn.execute("SELECT * FROM promote_sign WHERE id=?", (item_id,)).fetchone()
                if not fresh:
                    raise ValueError("记录不存在")
                fresh_row = dict(fresh)
                if str(fresh_row.get("status") or "") == "已升正":
                    raise ValueError("同一一致性册已完成正式升正，串行后重复请求被驳回")
                edge = conn.execute(
                    "SELECT id FROM release_ledger WHERE ledger_key=?",
                    (ledger_key_for_snap(snap_code),)).fetchone()
                if edge:
                    raise ValueError("同一一致性册已有正式升正边，串行后重复请求被驳回")

                snap = conn.execute(
                    "SELECT vol_code FROM snap_pin WHERE snap_code=?", (snap_code,)).fetchone()
                vol_code = str(snap["vol_code"]) if snap else ""
                conn.execute(
                    "UPDATE promote_sign SET status='已升正', updated_at=? WHERE id=?",
                    (ts, item_id),
                )
                _insert_ledger(
                    conn, snap_code=snap_code, vol_code=vol_code,
                    promo_code=str(old.get("promo_code") or ""),
                    signer=signer or str(old.get("signer") or ""), actor=actor,
                    stamp=ts, decision=decision)
                conn.execute(
                    "INSERT INTO audit_log(table_name,row_id,action,detail,actor,created_at)"
                    " VALUES ('promote_sign',?,?,?,?,?)",
                    (item_id, "status " + str(old.get("status") or "") + " -> 已升正",
                     "升正串行落边 " + ledger_key_for_snap(snap_code), actor or "system", ts),
                )
        except sqlite3.IntegrityError as exc:
            reason = "同一一致性册双岗抢升正，唯一升正边冲突，本次请求被串行驳回"
            _reject_audit(item_id, reason, actor)
            raise ValueError(reason) from exc

        item = None
        with connect() as conn:
            got = conn.execute("SELECT * FROM promote_sign WHERE id=?", (item_id,)).fetchone()
            item = dict(got) if got else None
        if not item:
            raise ValueError("写入后读取失败")
        return item


def create_formal(data: dict[str, Any], actor: str) -> dict[str, Any]:
    """新建一条直接请求「已升正」的主行，并在同一串行事务里落升正边。"""
    with _PROMOTE_LOCK:
        snap_code = str(data.get("snap_code") or "")
        try:
            decision = _gate_or_raise(snap_code)
        except ValueError as exc:
            _reject_audit(0, str(exc), actor)
            raise
        ts = now_iso()
        cols = ['promo_code', 'snap_code', 'signer', 'gate_note', 'status', 'note',
                'actor', 'created_at', 'updated_at']
        values = [data.get(c) for c in cols]
        try:
            with connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                edge = conn.execute(
                    "SELECT id FROM release_ledger WHERE ledger_key=?",
                    (ledger_key_for_snap(snap_code),)).fetchone()
                if edge:
                    raise ValueError("同一一致性册已有正式升正边，串行后重复请求被驳回")
                try:
                    cur = conn.execute(
                        "INSERT INTO promote_sign (" + ", ".join(cols) + ") VALUES ("
                        + ", ".join("?" for _ in cols) + ")", values)
                    item_id = int(cur.lastrowid)
                except sqlite3.IntegrityError as exc:
                    raise ValueError("编号已存在") from exc
                snap = conn.execute(
                    "SELECT vol_code FROM snap_pin WHERE snap_code=?", (snap_code,)).fetchone()
                vol_code = str(snap["vol_code"]) if snap else ""
                _insert_ledger(
                    conn, snap_code=snap_code, vol_code=vol_code,
                    promo_code=str(data.get("promo_code") or ""),
                    signer=str(data.get("signer") or ""), actor=actor, stamp=ts,
                    decision=decision)
                conn.execute(
                    "INSERT INTO audit_log(table_name,row_id,action,detail,actor,created_at)"
                    " VALUES ('promote_sign',?,?,?,?,?)",
                    (item_id, "create 升正放行写入并串行落边", "升正放行写入", actor or "system", ts),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("编号已存在") from exc
        with connect() as conn:
            got = conn.execute("SELECT * FROM promote_sign WHERE promo_code=?",
                               (str(data.get("promo_code") or ""),)).fetchone()
            item = dict(got) if got else None
        if not item:
            raise ValueError("写入后读取失败")
        return item


def reject_attempt(item_id: int, snap_code: str, actor: str, decision: dict[str, Any]) -> None:
    """供调用方在把驳回返回给页面之前留痕（不改变驳回结论）。"""
    _reject_audit(item_id, block_error(decision), actor)


# ---------------------------------------------------------------------------
# 账实对账：一致性主行 / 升正边 / 快照边
# ---------------------------------------------------------------------------

def reconcile() -> dict[str, Any]:
    with connect() as conn:
        formal = [dict(r) for r in conn.execute(
            "SELECT * FROM promote_sign WHERE status='已升正' ORDER BY id").fetchall()]
        pending = [dict(r) for r in conn.execute(
            "SELECT * FROM promote_sign WHERE status!='已升正' ORDER BY id").fetchall()]
        edges = [dict(r) for r in conn.execute(
            "SELECT * FROM release_ledger ORDER BY id").fetchall()]
        snaps = {str(r["snap_code"]): dict(r) for r in conn.execute("SELECT * FROM snap_pin")}
        reject_rows = conn.execute(
            "SELECT COUNT(*) AS c FROM audit_log WHERE action IN (?,?)",
            (SCORE_BAN_ACTION, PROMOTE_REJECT_ACTION)).fetchone()["c"]

    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    edge_by_snap: dict[str, dict[str, Any]] = {}
    duplicate_keys: list[str] = []
    for e in edges:
        key = str(e.get("ledger_key") or ledger_key_for_snap(e.get("scope_code") or ""))
        if key in edge_by_snap:
            duplicate_keys.append(key)
        edge_by_snap[key] = e
    add("升正边唯一", not duplicate_keys,
        "每条一致性册至多一条正式升正边" + ("；重复:" + ",".join(duplicate_keys) if duplicate_keys else ""))

    formal_by_snap: dict[str, dict[str, Any]] = {}
    for p in formal:
        formal_by_snap.setdefault(str(p.get("snap_code") or ""), p)

    missing_edge = [p["promo_code"] for p in formal
                    if ledger_key_for_snap(str(p.get("snap_code") or "")) not in edge_by_snap]
    add("正式主行都有升正边", not missing_edge,
        "已升正主行 " + str(len(formal)) + " 条，升正边 " + str(len(edges)) + " 条"
        + ("；缺边:" + ",".join(missing_edge) if missing_edge else "；一一对应"))

    orphan_edges = []
    mismatch_promo = []
    for e in edges:
        p = formal_by_snap.get(str(e.get("scope_code") or ""))
        if not p:
            orphan_edges.append(str(e.get("promo_code")))
        elif str(p.get("promo_code")) != str(e.get("promo_code")):
            mismatch_promo.append(str(e.get("promo_code")) + "!=" + str(p.get("promo_code")))
    add("升正边都指向正式主行", not orphan_edges and not mismatch_promo,
        "孤边:" + ",".join(orphan_edges) + ("；" if orphan_edges else "")
        + "编号不符:" + ",".join(mismatch_promo) if (orphan_edges or mismatch_promo)
        else "升正边与正式主行编号一致")

    snap_bad = []
    for e in edges:
        snap = snaps.get(str(e.get("scope_code") or ""))
        if not snap:
            snap_bad.append(str(e.get("scope_code")) + ":快照不存在")
        elif str(snap.get("status") or "") != "已钉住":
            snap_bad.append(str(e.get("scope_code")) + ":" + str(snap.get("status")))
        elif e.get("vol_code") and str(snap.get("vol_code") or "") != str(e.get("vol_code")):
            snap_bad.append(str(e.get("scope_code")) + ":卷册不一致")
    add("升正边挂靠快照边且已钉住", not snap_bad,
        "；".join(snap_bad) if snap_bad else "每条升正边都挂在已钉住的快照上")

    count_ok = len(formal) == len(edges) and len(edge_by_snap) == len(edges)
    add("正式计数账实一致", count_ok,
        "正式升正计数=" + str(len(formal)) + "，升正边计数=" + str(len(edges))
        + "，待办/影子主行=" + str(len(pending)) + "（不计入正式），驳回留痕=" + str(reject_rows))

    mismatches = [c["detail"] for c in checks if not c["ok"]]
    return {
        "ok": not mismatches,
        "counts": {
            "formal_main": len(formal),
            "ledger_edge": len(edges),
            "pending_main": len(pending),
            "pinned_snap": sum(1 for s in snaps.values() if str(s.get("status") or "") == "已钉住"),
            "rejected_attempts": int(reject_rows),
        },
        "checks": checks,
        "mismatches": mismatches,
        "shadow_rows": [{"promo_code": p.get("promo_code"), "snap_code": p.get("snap_code"),
                         "status": p.get("status")} for p in pending],
        "summary_zh": "账实一致" if not mismatches else "页面对账失败：" + "；".join(mismatches),
    }
