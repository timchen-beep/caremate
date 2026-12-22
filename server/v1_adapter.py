# -*- coding: utf-8 -*-
# 作用：颐伴手机端（Qt/QML，fspro7967/yiban_android_app）对接层：把 /v1/* 的冻结契约翻译到本服务的领域模型
"""颐伴手机端 v1.1 契约适配层。

背景
----
手机端仓库 `fspro7967/yiban_android_app`（Qt 6/QML + C++）冻结了 6 个 facade 和一套
HTTP 契约（`docs/端上接口规范_v1.1.md` §8，形状见 `docs/fixtures/*.json`）：

    POST /v1/pair            配对（6 位码）→ {token, device_id, cursor}
    POST /v1/events          上报事件（单条或批量）→ {accepted/…, server_seq}
    GET  /v1/plans?since=    增量拉计划 → {plans:[…], next_seq}
    GET  /v1/state?since=    增量拉状态 → {occurrences:[…], next_seq, server_time}
    POST /v1/alarm           呼救/告警（occurrence_id 可空）→ {sent, channel}
    POST/PATCH/DELETE /v1/plans/{id}   计划写
    POST/PATCH /v1/records             记录写

本模块只做**翻译**，不复制业务：状态迁移一律走 `transition()`，计划写入走 `save_plan()`，
记录走 `add_record()`。因此两套接口共用同一个真相来源，不会出现"端上看得到、看板看不到"。

映射规则（与手机端文档逐条对应）
------------------------------
1. ID：端上要 int64，本服务内部是字符串。用 `v1_map` 表做双向映射；plan 自增，
   occurrence 按端上冻结公式生成（planId*1e9 + julianDay%1e7*100 + 当天序号），
   这样端上自己算出的 occurrenceId 与我们下发的一致，冲突时可当幂等键。
2. 时间：端上全是毫秒 int64，本服务内部是 UTC ISO 字符串，这里双向转换。
3. 游标：端上要单调整数 `server_seq`。用 `v1_seq` 计数器 + `v1_rowseq` 记录每行最后写入的序号。
4. 状态名六态完全一致（pending/notified/snoozed/confirmed/missed/escalated），直接透传。
5. 动作名端上是 confirm/snooze/miss/escalate/undo，本服务是 confirmed/snoozed/missed/
   escalated/reopen，这里做词表转换。
6. 窗口与升级：端上 `window_min` / `escalate_after_min` 对应本服务的"多久判 missed"和
   "多久通知家属"，分别取 CONFIG 的 th3 / th1，保证两边结论一致。

契约版本对账：本模块按 app 组仓库的 `docs/端上接口规范_v1.1.md`（2026-11-06 冻结）实现，
形状以 `docs/fixtures/*.json` 为准；`server/test_v1.py` 用同四份 fixtures 的字段做断言。
"""

import hashlib
import time
import urllib.parse
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import server as S

# 端上动作名 → 本服务动作名
ACTION_MAP = {
    "confirm": "confirmed",
    "snooze": "snoozed",
    "miss": "missed",
    "missed": "missed",
    "notify": "notified",
    "notified": "notified",
    "escalate": "escalated",
    "escalated": "escalated",
    "undo": "undo",
    "reopen": "reopen",
}
# 端上 action 里由计划接口负责的，不在 /v1/events 里处理
PLAN_ACTIONS = ("create", "edit")


# ================================================================ 基础设施：序号与 ID 映射
# 函数 ensure_tables：建适配层自己的三张表（不动业务表）
def ensure_tables(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS v1_seq(k TEXT PRIMARY KEY, v INTEGER NOT NULL DEFAULT 0)")
    conn.execute("CREATE TABLE IF NOT EXISTS v1_map(kind TEXT NOT NULL, local_id TEXT NOT NULL,"
                 " int_id INTEGER NOT NULL, PRIMARY KEY(kind, local_id), UNIQUE(kind, int_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS v1_rowseq(kind TEXT NOT NULL, local_id TEXT NOT NULL,"
                 " seq INTEGER NOT NULL, PRIMARY KEY(kind, local_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS v1_version(kind TEXT NOT NULL, local_id TEXT NOT NULL,"
                 " version INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(kind, local_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS v1_events(event_id TEXT PRIMARY KEY, seq INTEGER NOT NULL)")
    conn.execute("INSERT OR IGNORE INTO v1_seq(k, v) VALUES ('seq', 0)")


# 函数 next_seq：取下一个单调序号（写操作调用一次）
def next_seq(conn):
    ensure_tables(conn)
    conn.execute("UPDATE v1_seq SET v = v + 1 WHERE k = 'seq'")
    return conn.execute("SELECT v FROM v1_seq WHERE k='seq'").fetchone()["v"]


# 函数 current_seq：当前序号（不递增）
def current_seq(conn):
    ensure_tables(conn)
    row = conn.execute("SELECT v FROM v1_seq WHERE k='seq'").fetchone()
    return int(row["v"]) if row else 0


# 函数 row_seq：某行的写入序号；没有就现分配一个（读路径也能做增量）
def row_seq(conn, kind, local_id, bump=False):
    ensure_tables(conn)
    row = conn.execute("SELECT seq FROM v1_rowseq WHERE kind=? AND local_id=?",
                       (kind, local_id)).fetchone()
    if row and not bump:
        return int(row["seq"])
    seq = next_seq(conn)
    conn.execute("INSERT INTO v1_rowseq(kind, local_id, seq) VALUES (?,?,?)"
                 " ON CONFLICT(kind, local_id) DO UPDATE SET seq=excluded.seq",
                 (kind, local_id, seq))
    return seq


# 函数 int_id：本地字符串 id → 端上 int64（不存在则分配）
def int_id(conn, kind, local_id):
    ensure_tables(conn)
    row = conn.execute("SELECT int_id FROM v1_map WHERE kind=? AND local_id=?",
                       (kind, local_id)).fetchone()
    if row:
        return int(row["int_id"])
    if kind == "plan":
        # plan 用自增，保证 occurrenceId 公式里的 planId 稳定且可读
        cur = conn.execute("SELECT COALESCE(MAX(int_id),0)+1 AS n FROM v1_map WHERE kind='plan'").fetchone()
        value = int(cur["n"])
        conn.execute("INSERT INTO v1_map(kind, local_id, int_id) VALUES ('plan',?,?)", (local_id, value))
        return value
    if kind == "record":
        cur = conn.execute("SELECT COALESCE(MAX(int_id),0)+1 AS n FROM v1_map WHERE kind='record'").fetchone()
        value = int(cur["n"])
        conn.execute("INSERT INTO v1_map(kind, local_id, int_id) VALUES ('record',?,?)", (local_id, value))
        return value
    raise ValueError("未知 id 类型：%s" % kind)


# 函数 local_id：端上 int64 → 本地字符串 id（plan/record 用；occurrence 另有公式）
def local_id(conn, kind, value):
    ensure_tables(conn)
    row = conn.execute("SELECT local_id FROM v1_map WHERE kind=? AND int_id=?",
                       (kind, int(value))).fetchone()
    return row["local_id"] if row else None


# 函数 occurrence_int_id：按端上冻结公式生成 occurrenceId
def occurrence_int_id(conn, plan_int, slot_local, seq_in_day):
    """occurrenceId = planId*1e9 + (julianDay%1e7)*100 + 当天第几个（0 起）。"""
    day = datetime.strptime(slot_local[:10], "%Y-%m-%d").date()
    julian = day.toordinal() + 1721425          # 与 QDate::toJulianDay 同口径
    return plan_int * 1000000000 + (julian % 10000000) * 100 + int(seq_in_day)


# ================================================================ 时间换算
# 函数 ms_of：ISO/墙钟字符串 → 毫秒时间戳
def ms_of(value):
    if value in (None, "", 0):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    dt = S.parse_iso(str(value))
    if dt is None:
        try:
            dt = datetime.strptime(str(value), "%Y-%m-%d %H:%M").replace(tzinfo=S.tzinfo())
        except ValueError:
            return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=S.tzinfo())
    return int(dt.timestamp() * 1000)


# 函数 iso_of_ms：毫秒时间戳 → UTC ISO（本服务内部存储格式）
def iso_of_ms(ms):
    if not ms:
        return ""
    # 契约 §6 说 at 是 ISO 8601；老客户端发 epoch 毫秒。两种都收——
    # 以前只认 int()，手机按契约发 "2026-11-25T20:00:00+08:00" 会 500，
    # 一整条记录都写不进去。
    if isinstance(ms, str) and "T" in ms:
        return ms
    try:
        return S.iso(datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc))
    except (TypeError, ValueError, OSError):
        return ""


# ================================================================ 视图：本服务行 → 端上形状
# 函数 plan_payload：plans 表行 → 端上 plan（§3.2 + plans_since.json）
def plan_payload(conn, row):
    row = dict(row)
    try:
        rule = json.loads(row.get("rule") or "{}")
    except ValueError:
        rule = {}
    if not isinstance(rule, dict) or not rule:
        rule = {"kind": "daily"}
    kind = rule.get("kind") or "daily"
    if kind not in ("daily", "weekly", "monthly", "once"):
        # 本服务支持的复杂规则（interval/course/meal_offset）降级成 daily + times，
        # 端上只认四种；具体时刻已由 times 表达，行为不丢。
        rule = {"kind": "daily", "times": list(rule.get("times") or [])}
    times = rule.get("times") or [t for t in (row.get("times") or "").split(",") if t]
    if kind != "once" and times:
        rule["times"] = times
    ver = conn.execute("SELECT version FROM v1_version WHERE kind='plan' AND local_id=?",
                       (row["id"],)).fetchone()
    return {
        "plan_id": int_id(conn, "plan", row["id"]),
        "title": row.get("title", ""),
        "dose": row.get("dose", ""),
        "note": row.get("note", ""),
        "rule": rule,
        "window_min": int(S.CONFIG["th3"]),
        "escalate_after_min": int(S.CONFIG["th1"]),
        "version": int(ver["version"]) if ver else 1,
        # 暂停：端上要能看到"云端认为我暂停到什么时候"，否则两边各说各话
        "paused_until": row.get("paused_until", "") or "",
        "deleted": not bool(row.get("active", 1)),
        "updated_seq": row_seq(conn, "plan", row["id"]),
    }


# 函数 occurrence_payload：occurrences 行 → 端上 occurrence（§3.1 + state_since.json）
def occurrence_payload(conn, row, plan_row=None):
    row = dict(row)
    plan_row = plan_row or conn.execute("SELECT * FROM plans WHERE id=?", (row["plan_id"],)).fetchone()
    plan = dict(plan_row) if plan_row else {}
    plan_int = int_id(conn, "plan", row["plan_id"])
    slot = row.get("slot_local") or S.local_str(row["due_at"])
    # 当天第几个提醒：按 slot_local 的"本地日"数同日同计划里更早的实例，序号=下标。
    # 不能拿 due_at 的日期前缀数：本地 07:00 的实例 due_at 是前一天 23:00Z，会数成 0，
    # 与端上按本地日算出来的序号对不上（同一天两条会算出同一个 occurrenceId）。
    early = conn.execute(
        "SELECT COUNT(*) AS c FROM occurrences WHERE plan_id=? AND user_id=?"
        " AND substr(COALESCE(NULLIF(slot_local,''), due_at),1,10)=?"
        " AND COALESCE(NULLIF(slot_local,''), due_at)<?",
        (row["plan_id"], row.get("user_id", ""), slot[:10], slot)).fetchone()
    seq_in_day = int(early["c"]) if early else 0
    oid = occurrence_int_id(conn, plan_int, slot, seq_in_day)
    snooze_until = 0
    if row.get("state") == "snoozed":
        snooze_until = ms_of(row.get("updated_at")) + int(S.CONFIG["snooze_gap"]) * 60 * 1000
    last = conn.execute("SELECT seq FROM v1_rowseq WHERE kind='occurrence' AND local_id=?",
                        (row["id"],)).fetchone()
    return {
        "occurrence_id": oid,
        "plan_id": plan_int,
        "title": row.get("title_snap") or plan.get("title", row.get("plan_id", "")),
        "dose": row.get("dose_snap") or plan.get("dose", ""),
        "note": plan.get("note", ""),
        "due_ts": ms_of(row["due_at"]),
        "state": row["state"],
        "snooze_count": int(row.get("snooze_count") or 0),
        "snooze_until_ts": snooze_until,
        "window_min": int(S.CONFIG["th3"]),
        "escalate_after_min": int(S.CONFIG["th1"]),
        "updated_seq": int(last["seq"]) if last else row_seq(conn, "occurrence", row["id"]),
        "last_event_id": _last_event_id(conn, row["id"]),
    }


# 函数 _last_event_id：该实例最后一条事件的 id（端上用来判重放）
def _last_event_id(conn, oid):
    row = conn.execute("SELECT event_id FROM events WHERE occurrence_id=? ORDER BY created_at DESC LIMIT 1",
                       (oid,)).fetchone()
    return (row["event_id"] if row else "") or ""


# 函数 _ensure_row_seq：取某行序号；没有则分配一个（保证 since=0 时能拿到全量）
def _ensure_row_seq(conn, kind, local_id):
    ensure_tables(conn)
    row = conn.execute("SELECT seq FROM v1_rowseq WHERE kind=? AND local_id=?",
                       (kind, local_id)).fetchone()
    if row:
        return int(row["seq"])
    return row_seq(conn, kind, local_id, bump=True)


# ================================================================ 入口：GET
# 函数 handle_get：处理 /v1/* 的 GET（返回 True 表示已处理）
def handle_get(handler, path, query):
    if not path.startswith("/v1/"):
        return False
    user = handler.me()
    if not user:
        # 统一错误体：老端读 error 字符串，新端看 code/retryable，两个都在
        return _err(handler, 401, "auth", "令牌无效或已过期", retryable=False)
    elder = user.get("paired_elder") or user["id"]
    try:
        since = int(query.get("since") or 0)
    except (TypeError, ValueError):
        handler.json(400, {"error": "bad_request", "detail": "since 必须是整数（游标）"})
        return True
    if since < 0:
        since = 0

    if path == "/v1/hello":
        # 能力协商：端上先问一句再决定怎么同步，比"发一个请求看会不会 400"稳。
        handler.json(200, {
            "ok": True,
            "service": "caremate",
            "version": S.VERSION,
            "patches": getattr(S, "PATCHES", []),
            "tz": S.CONFIG["tz"],
            "utc_offset_min": int(S.tzinfo().utcoffset(S.utc_now()).total_seconds() // 60),
            "window_min": S.CONFIG["th3"],
            "escalate_after_min": S.CONFIG["th1"],
            "actions": sorted(ACTION_MAP.keys()),
            "features": {
                "batch_events": True,
                "rejected_retryable": True,
                "plans_incremental": True,
                "plans_soft_delete": True,
                "records_idempotent": True,
                "records_revoke": True,
                "companion_snapshot": True,
                "companion_days": True,
                "companion_export": True,
                "companion_retention": True,
                "fire_action": True,
                "sos_without_occurrence": True,
                "occurrence_nearest_fallback": True,
            },
            "limits": {
                "events_per_batch": 200,
                "state_page": 500,
                "companion_dialogs": COMPANION_MAX_DIALOGS,
                "companion_bytes": COMPANION_MAX_BYTES,
            },
        })
        return True

    if path == "/v1/state":
        today = S.utc_now().astimezone(S.tzinfo()).date()
        with S.connect() as conn:
            ensure_tables(conn)
            # 实例是按需物化的：不先物化，端上永远拉不到今天的提醒
            S.ensure_occurrences(elder, today - timedelta(days=1), today + timedelta(days=1), conn)
            # 先给还没有序号的行补一个（只在真有新行时才扫，正常增量是空转）
            fresh = conn.execute(
                "SELECT o.id FROM occurrences o LEFT JOIN v1_rowseq w"
                " ON w.kind='occurrence' AND w.local_id=o.id"
                " WHERE o.user_id=? AND w.seq IS NULL", (elder,)).fetchall()
            for row in fresh:
                _ensure_row_seq(conn, "occurrence", row["id"])
            # 游标下推到 SQL 再分页：以前是先 LIMIT 800 再按键过滤，第 801 条以后的新提醒永远拉不到
            page = conn.execute(
                "SELECT o.*, w.seq AS row_seq FROM occurrences o"
                " JOIN v1_rowseq w ON w.kind='occurrence' AND w.local_id=o.id"
                " WHERE o.user_id=? AND w.seq > ? ORDER BY w.seq LIMIT 500",
                (elder, since)).fetchall()
            payload = [occurrence_payload(conn, r) for r in page]
            seq = current_seq(conn)
            has_more = len(page) >= 500
            if has_more:
                seq = int(page[-1]["row_seq"])  # 还有下一页：游标停在最后一条，客户端接着拉
            conn.commit()
        handler.json(200, {"occurrences": payload, "next_seq": seq, "has_more": has_more,
                           "server_time": int(S.utc_now().timestamp() * 1000)})
        _note(handler, "/v1/state", 200, len(payload), cursor=seq,
              device=query.get("device_id") or "")
        return True

    if path == "/v1/plans":
        with S.connect() as conn:
            ensure_tables(conn)
            rows = conn.execute("SELECT * FROM plans WHERE user_id=? ORDER BY id", (elder,)).fetchall()
            picked = [(seq, r) for seq, r in
                      ((_ensure_row_seq(conn, "plan", r["id"]), r) for r in rows) if seq > since]
            payload = [plan_payload(conn, r) for _, r in picked]
            conn.commit()
            seq = current_seq(conn)
        handler.json(200, {"plans": payload, "next_seq": seq})
        _note(handler, "/v1/plans", 200, len(payload), cursor=seq,
              device=query.get("device_id") or "")
        return True

    if path in ("/v1/health", "/v1/ping"):
        handler.json(200, {"ok": True, "version": S.VERSION,
                           "server_time": int(S.utc_now().timestamp() * 1000)})
        return True

    if path == "/v1/companion/days":
        return _companion_days(handler, query, user, elder)

    if path == "/v1/companion/export":
        return _companion_export(handler, query, user, elder)

    if path == "/v1/companion/snapshot":
        return _companion_read(handler, query, user, elder)

    return _err(handler, 404, "bad_request", "没有这个接口：%s" % path, retryable=False)


# ================================================================ 入口：POST / PATCH / DELETE
# 函数 handle_body：处理 /v1/* 的写请求（body 由调用方解析好传入，避免二次读 rfile）
def handle_body(handler, path, body, method):
    if not path.startswith("/v1/"):
        return False
    body = body or {}
    # 配对必须在鉴权之前：新设备/换机时正是"还没有令牌"才来配对（契约 §2）。
    if path == "/v1/pair" and method == "POST":
        return _pair(handler, body)
    user = handler.me()
    if not user:
        # 统一错误体：老端读 error 字符串，新端看 code/retryable，两个都在
        return _err(handler, 401, "auth", "令牌无效或已过期", retryable=False)
    elder = user.get("paired_elder") or user["id"]

    if path == "/v1/pair/refresh" and method == "POST":
        return _pair_refresh(handler, body)

    if path == "/v1/events" and method == "POST":
        limit = int(S.CONFIG.get("event_rate") or 300)
        allowed, wait = _events_allowed(handler, limit)
        if not allowed:
            return _err(handler, 429, "too_many_events",
                        "每分钟最多 %d 条，%d 秒后再试（端上应退避，不要立刻重发）" % (limit, wait),
                        retryable=True)
        sent = len(body.get("events") or [])
        res = _events(handler, body, elder)
        dev = body.get("device_id") or next(
            (e.get("device_id") for e in (body.get("events") or []) if isinstance(e, dict)), "")
        _note(handler, "/v1/events", 201, sent, device=dev)
        return res

    if path == "/v1/alarm" and method == "POST":
        return _alarm(handler, body, elder)

    if path == "/v1/plans" and method == "POST":
        return _plan_write(handler, body, elder, None, "POST")

    if path.startswith("/v1/plans/"):
        return _plan_write(handler, body, elder, path.rsplit("/", 1)[-1], method)

    if path == "/v1/records" and method == "POST":
        return _record_write(handler, body, elder, None, "POST")

    if path.startswith("/v1/records/"):
        return _record_write(handler, body, elder, path.rsplit("/", 1)[-1], method)

    if path == "/v1/companion/snapshot":
        # 写的权限比读严：家属、社区都是只读观察者，能上传的只有老人这台手机。
        # 配对会话（ses-…）也算"老人端"：它绑定了 elder_id，是换机后手机用的凭据。
        if method in ("PUT", "DELETE") and not user.get("session") and (user.get("role") or "") != "elder":
            return _err(handler, 403, "forbidden", "只有老人端能上传或撤回陪伴记录（家属与社区令牌只读）",
                        retryable=False)
        res = _companion_write(handler, body, elder, method)
        _note(handler, "/v1/companion/snapshot", 200, len(body.get("dialogs") or []),
              device=body.get("device_id") or "")
        return res

    return _err(handler, 404, "bad_request", "没有这个接口：%s" % path, retryable=False)


# 函数 _note：写一条同步日志（真机联调时用它证明"这条数据是手机报的"）。
# 只记设备、路径、条数、游标；不记内容，坏掉也不影响请求。
def _note(handler, path, status, count=0, cursor="", device="", note=""):
    try:
        user = handler.me() or {}
    except Exception:  # noqa: BLE001
        user = {}
    try:
        S.sync_log_note(device or handler.headers.get("X-Device-Id") or "unknown",
                        path, user.get("paired_elder") or user.get("id") or "",
                        status, count=count, cursor=cursor,
                        ip=(handler.client_address[0] if handler.client_address else ""),
                        note=note)
    except Exception as exc:  # noqa: BLE001
        print("同步日志失败：%s" % exc)


# 函数 _err：统一的 /v1 错误体——保留原来的 error 字符串（老端按字符串判），
# 同时补 code / retryable，让新端能只看这两个字段决定"删掉还是重试"。
def _err(handler, status, code, detail="", retryable=False):
    handler.json(status, {"error": code, "code": code,
                          "detail": detail or code, "retryable": bool(retryable)})
    return True


# 函数 _token_of：从请求里取出原样令牌（刷新有效期时要拿它去改 sessions 表）
def _token_of(handler):
    auth = handler.headers.get("Authorization") or ""
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        token = handler.headers.get("X-Token") or ""
    if not token:
        token = (urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query).get("token") or [""])[0]
    return token


# 事件上报限速：同一个令牌每分钟最多 CAREMATE_EVENT_RATE 条（默认 300）。
# 手机端一轮最多发 200 条，正常永远打不到；打到了说明它在死循环重发同一批。
_EVENT_HITS = {}


def _events_allowed(handler, limit):
    """返回 (allowed, retry_after)。用单调时钟，避免系统改时间后窗口乱掉。"""
    token = _token_of(handler) or "anonymous"
    now = time.monotonic()
    hits = [t for t in _EVENT_HITS.get(token, []) if now - t < 60]
    if len(hits) >= limit:
        _EVENT_HITS[token] = hits
        return False, max(1, int(60 - (now - hits[0])))
    hits.append(now)
    _EVENT_HITS[token] = hits
    return True, 0


# 配对尝试限速：同一个来源 IP 10 分钟内最多 10 次，防止 4 位/6 位码被暴力枚举。
# 故意用 TCP 来源地址而不是 X-Forwarded-For——那个头客户端想写什么都行，拿来限速等于没限。
_PAIR_TRIES = {}


def _pair_allowed(handler):
    import time as _time
    peer = (handler.client_address or ("",))[0]
    now = _time.time()
    hits = [t for t in _PAIR_TRIES.get(peer, []) if now - t < 600]
    if len(hits) >= 10:
        _PAIR_TRIES[peer] = hits
        return False
    hits.append(now)
    _PAIR_TRIES[peer] = hits
    return True


# 函数 _pair：6 位配对码 → 令牌（复用 users.bind_code 与 sessions 表）
def _pair(handler, body):
    import secrets as _secrets
    if not _pair_allowed(handler):
        handler.json(429, {"error": "too_many_requests", "detail": "配对尝试太频繁，请 10 分钟后再试"})
        return True
    # 三种写法都认：pair_code（契约）、pairing_code（看板）、code（早期客户端）
    code = str(body.get("pair_code") or body.get("pairing_code") or body.get("code") or "").strip()
    device = str(body.get("device_id") or "android-unknown")[:64]
    with S.connect() as conn:
        ensure_tables(conn)
        row = conn.execute("SELECT * FROM users WHERE bind_code=? AND role='elder'",
                           (code,)).fetchone()
        if not row:
            handler.json(404, {"error": "pair_code_not_found", "detail": "配对码不存在"})
            return True
        token = "ses-" + _secrets.token_urlsafe(24)
        expires = S.iso(S.utc_now() + timedelta(days=30))
        conn.execute("INSERT INTO sessions (token,user_id,elder_id,label,created_at,expires_at)"
                     " VALUES (?,?,?,?,?,?)",
                     (token, "u-family", row["id"], device, S.iso(S.utc_now()), expires))
        conn.commit()
        cursor = current_seq(conn)
    handler.json(200, {"token": token, "device_id": device, "cursor": cursor,
                       "elder_id": row["id"], "elder_name": row["name"]})
    return True


# 函数 _pair_refresh：会话滑动续期——旧令牌不变，只把 expires_at 往后推。
# 没有它的话 30 天一到手机端静默 401，老人不会重新配对，只能人工上门。
def _pair_refresh(handler, body):
    token = _token_of(handler)
    if not token:
        return _err(handler, 401, "auth", "缺少令牌", retryable=False)
    try:
        days = int(body.get("days") or 30)
    except (TypeError, ValueError):
        return _err(handler, 400, "bad_request", "days 必须是整数", retryable=False)
    days = max(1, min(365, days))
    with S.connect() as conn:
        ensure_tables(conn)
        row = conn.execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()
        if not row:
            # 固定令牌（老人/家属/社区）没有会话记录，续期只对配对令牌有意义
            return _err(handler, 400, "not_a_session",
                        "这是固定令牌，不会过期；续期只对配对换来的会话令牌有效",
                        retryable=False)
        expires = S.iso(S.utc_now() + timedelta(days=days))
        # refreshed_at 是"最近一次续期"：purge_sessions 按它判僵尸会话，
        # 只改 expires_at 的话，一台续了一年的设备仍会被当成 90 天没用过删掉。
        conn.execute("UPDATE sessions SET expires_at=?, refreshed_at=? WHERE token=?",
                     (expires, S.iso(S.utc_now()), token))
        conn.commit()
    handler.json(200, {"token": token, "expires_at": expires, "days": days})
    return True


# 函数 _events：上报事件（单条或批量），去重 + 走 transition()
def _events(handler, body, elder):
    items = body.get("events") if isinstance(body, dict) and isinstance(body.get("events"), list) else [body]
    batch = isinstance(body.get("events"), list)
    accepted, rejected = [], []
    for idx, item in enumerate(items):
        item = item or {}
        event_id = str(item.get("event_id") or item.get("eventId") or "")
        if not event_id:
            # 端上漏传 event_id 时给一个确定性兜底：同一条重复上报仍然幂等，
            # 也避免空串当去重键——那会让第二条之后的每条事件都被判成"已处理"。
            seed = "%s|%s|%s|%s" % (elder,
                                    item.get("occurrence_id") or item.get("occurrenceId") or "",
                                    item.get("action") or "", item.get("ts") or "")
            event_id = "auto-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:24]
        action = ACTION_MAP.get(str(item.get("action") or "").lower())
        # 两种写法都认：occurrence_id（本仓文档）与 occurrenceId（契约与端上代码）
        oid_int = item.get("occurrence_id")
        if oid_int in (None, ""):
            oid_int = item.get("occurrenceId")
        # ts 三种写法都认：ts（契约）、client_ts / clientTs（早期客户端）
        ts_ms = item.get("ts") or item.get("client_ts") or item.get("clientTs")
        with S.connect() as conn:
            ensure_tables(conn)
            dup = conn.execute("SELECT seq FROM v1_events WHERE event_id=?", (event_id,)).fetchone()
            if dup:
                conn.commit()
                accepted.append({"event_id": event_id, "server_seq": int(dup["seq"]), "applied": False})
                continue
            oid = _resolve_occurrence(conn, oid_int, elder, near_ms=ts_ms)
        # 手机端到点弹提醒发 action="fire"（app_core.cpp 的 appendEvent(occurrenceId,"fire","")）。
        # 语义只是"我把这条显出来了"，**不改服务端状态**：服务端自己按 th1/th3 判 notified/missed。
        # 旧版词表没有 fire → 每条都 bad_request 终态拒收，队列越堆越多；
        # 若把 fire 当 notified 去 transition，实例已被判 missed 或已确认时又会 409，手机每 15 秒重发同一批。
        if str(item.get("action") or "").lower() == "fire" and oid:
            stamp = S.iso(S.utc_now())
            with S.connect() as conn:
                ensure_tables(conn)
                conn.execute(
                    "INSERT OR IGNORE INTO events (event_id,occurrence_id,user_id,action,actor,source,"
                    "payload,at_utc,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (event_id, oid, elder, "fire", elder, "app-sync",
                     json.dumps({"device_id": item.get("device_id") or "",
                                 "client_ts": item.get("ts")}, ensure_ascii=False), stamp, stamp))
                seq = next_seq(conn)
                conn.execute("INSERT OR IGNORE INTO v1_events(event_id, seq) VALUES (?,?)", (event_id, seq))
                conn.commit()
            accepted.append({"event_id": event_id, "server_seq": seq, "applied": True})
            continue
        if not action:
            rejected.append({"index": idx, "event_id": event_id,
                             "code": "bad_request", "detail": "action 不在契约内",
                             "retryable": False})
            continue
        if str(item.get("action") or "").lower() in PLAN_ACTIONS:
            rejected.append({"index": idx, "event_id": event_id,
                             "code": "bad_request", "detail": "create/edit 走 /v1/plans",
                             "retryable": False})
            continue
        # 手机端呼救发的是 escalate + occurrence_id=0（app_core.cpp 的 appendEvent(0,"escalate","sos")）。
        # 旧版落到下面 occurrence_not_found 终态拒收：老人按了呼救，手机永远重发、家属端永远收不到。
        # 没有实例的 escalate 只可能是手动呼救，直接走 sos()。
        if not oid and action == "escalated":
            reason = str(item.get("reason") or "").strip()
            with S.connect() as conn:
                ensure_tables(conn)
                dup_sos = _sos_recent(conn, elder)
            if not dup_sos:
                S.sos(elder, actor=elder, note="" if reason in ("", "sos") else reason,
                      device=str(item.get("device_id") or ""))
            with S.connect() as conn:
                ensure_tables(conn)
                seq = next_seq(conn)
                conn.execute("INSERT OR IGNORE INTO v1_events(event_id, seq) VALUES (?,?)", (event_id, seq))
                conn.commit()
            accepted.append({"event_id": event_id, "server_seq": seq, "applied": True})
            continue
        if not oid:
            rejected.append({"index": idx, "event_id": event_id,
                             "code": "occurrence_not_found", "detail": "找不到该提醒",
                             "retryable": False})
            continue
        try:
            S.transition(oid, action, actor=elder, source="app-sync",
                         client_ts=iso_of_ms(ts_ms) or S.iso(S.utc_now()),
                         payload={"event_id": event_id, "note": item.get("reason", "")})
        except ChildProcessError as exc:
            # 状态冲突（比如对已确认的实例再 confirm）：**这一条**永远不会成功，重发也没用。
            # 批量上报时必须只拒这一条：整批 409 会让后面的事件跟着卡死，手机端永远在重试。
            with S.connect() as conn:
                ensure_tables(conn)
                st = conn.execute("SELECT state FROM occurrences WHERE id=?", (oid,)).fetchone()
                seq = current_seq(conn)
            rejected.append({"index": idx, "event_id": event_id, "code": "state_conflict",
                             "detail": str(exc), "retryable": False,
                             "server_state": st["state"] if st else "", "server_seq": seq})
            if batch:
                continue
            handler.json(409, {"error": {"code": "state_conflict", "message": str(exc),
                                         "occurrence_id": int(oid_int or 0),
                                         "server_state": st["state"] if st else "",
                                         "server_seq": seq, "retryable": False}})
            return True
        except TimeoutError as exc:
            # 锁等待超时：服务端在忙，不是这条事件的问题，重发有意义（别标成终态）
            if batch:
                rejected.append({"index": idx, "event_id": event_id, "code": "busy",
                                 "detail": str(exc), "retryable": True})
                continue
            handler.json(503, {"error": {"code": "busy", "message": str(exc), "retryable": True}})
            return True
        except ValueError as exc:
            # 参数/状态机不认（例如动作名拼错）：也是终态，重发一样失败
            if batch:
                rejected.append({"index": idx, "event_id": event_id, "code": "bad_request",
                                 "detail": str(exc), "retryable": False})
                continue
            handler.json(400, {"error": {"code": "bad_request", "message": str(exc), "retryable": False}})
            return True
        except LookupError as exc:
            rejected.append({"index": idx, "event_id": event_id,
                             "code": "occurrence_not_found", "detail": str(exc),
                             "retryable": False})
            continue
        except Exception as exc:  # noqa: BLE001
            # 兜底：任何没预料到的问题都只影响这一条，不能让整批 500 ——
            # 手机端遇到 5xx 会把整批原样重发，一条坏事件就能堵死整个队列。
            # retryable=True 是因为这类问题多半是服务端临时状况（磁盘忙、锁、未知状态），值得再试一次。
            if batch:
                rejected.append({"index": idx, "event_id": event_id, "code": "internal_error",
                                 "detail": "%s: %s" % (type(exc).__name__, exc),
                                 "retryable": True})
                continue
            handler.json(500, {"error": {"code": "internal_error",
                                         "message": "%s: %s" % (type(exc).__name__, exc),
                                         "retryable": True}})
            return True
        with S.connect() as conn:
            ensure_tables(conn)
            seq = next_seq(conn)
            conn.execute("INSERT OR IGNORE INTO v1_events(event_id, seq) VALUES (?,?)", (event_id, seq))
            conn.execute("INSERT INTO v1_rowseq(kind, local_id, seq) VALUES ('occurrence',?,?)"
                         " ON CONFLICT(kind, local_id) DO UPDATE SET seq=excluded.seq", (oid, seq))
            conn.commit()
        accepted.append({"event_id": event_id, "server_seq": seq, "applied": True})

    if batch:
        handler.json(200, {"accepted": accepted, "rejected": rejected,
                           "next_seq": accepted[-1]["server_seq"] if accepted else 0})
    else:
        first = accepted[0] if accepted else None
        if first and first["applied"]:
            handler.json(201, {"accepted": True, "server_seq": first["server_seq"]})
        elif first:
            handler.json(200, {"accepted": False, "dedup": True, "server_seq": first["server_seq"]})
        else:
            handler.json(400, {"error": rejected[0]["code"] if rejected else "bad_request",
                               "detail": rejected[0]["detail"] if rejected else ""})
    return True


# 函数 _resolve_occurrence：端上 int64 occurrenceId → 本地 occurrence id
# 函数 _resolve_occurrence：端上算的 int64 occurrenceId → 本地 occurrences.id
# near_ms 是端上报的时间戳：公式对不上时（两边时区不同、端上按自己本地日算 julian），
# 用「同计划 + 到点时间差 ≤ 2 分钟」兜底；再兜不到才算 occurrence_not_found。
def _resolve_occurrence(conn, oid_int, elder=None, near_ms=None):
    if oid_int in (None, "", 0):
        return None
    try:
        target = int(oid_int)
    except (TypeError, ValueError):
        return None
    # 端上公式：planId = oid // 1e9
    plan_int = target // 1000000000
    plan_local = local_id(conn, "plan", plan_int)
    if not plan_local:
        return None
    # 序号口径必须和下发时一致：同一计划同一天（本地墙钟日）按时间排序，下标就是 seq_in_day。
    # 以前是"每一行 × 序号 0..9"穷举，08:00 那行能拼出 20:00 的 id，于是 20:00 的确认被记到 08:00。
    # 同时按 elder 过滤：只认自己名下的实例，避免任何配对设备拿别人的 planInt 操作。
    sql = ("SELECT id, plan_id, slot_local, due_at FROM occurrences WHERE plan_id=?"
           + (" AND user_id=?" if elder else "") + " ORDER BY slot_local, id")
    rows = conn.execute(sql, ((plan_local, elder) if elder else (plan_local,))).fetchall()
    local_plan_int = int_id(conn, "plan", plan_local)
    seen = {}
    for row in rows:
        slot = row["slot_local"] or S.local_str(row["due_at"])
        day = slot[:10]
        seq_in_day = seen.get(day, 0)
        seen[day] = seq_in_day + 1
        if occurrence_int_id(conn, local_plan_int, slot, seq_in_day) == target:
            return row["id"]
    if not near_ms:
        return None
    stamp = S.parse_iso(iso_of_ms(near_ms))
    if stamp is None:
        return None
    best, best_gap = None, 121.0
    for row in rows:
        try:
            gap = abs((S.parse_iso(row["due_at"]) - stamp).total_seconds())
        except Exception:  # noqa: BLE001
            continue
        if gap < best_gap:
            best, best_gap = row["id"], gap
    return best


# 函数 _alarm：呼救/告警（occurrence_id 可空，source=manual）
# 函数 _sos_recent：60 秒内已经报过 sos 就不再报。
# 端上呼救有两条路（POST /v1/alarm source=manual 和 events{occurrence_id:0,action:escalate}），
# 两条都走 S.sos()，一次按键会打出两条 level 3 告警，家属手机上响两遍。
SOS_DEDUPE_SECONDS = 60


def _sos_recent(conn, elder, seconds=SOS_DEDUPE_SECONDS):
    row = conn.execute(
        "SELECT id FROM alarms WHERE user_id=? AND kind='sos' AND created_at >= ?"
        " ORDER BY created_at DESC LIMIT 1",
        (elder, S.iso(S.utc_now() - timedelta(seconds=seconds)))).fetchone()
    return row["id"] if row else None


def _alarm(handler, body, elder):
    try:
        level = int(body.get("level") or 1)
    except (TypeError, ValueError):
        handler.json(400, {"error": "bad_request", "detail": "level 必须是 1/2/3"})
        return True
    level = max(1, min(3, level))
    reason = str(body.get("reason") or "")
    device = str(body.get("device_id") or "")
    oid_int = body.get("occurrence_id")
    with S.connect() as conn:
        ensure_tables(conn)
        oid = _resolve_occurrence(conn, oid_int, elder)
        seq = next_seq(conn)
        conn.commit()
    if level >= 3 or str(body.get("source") or "") == "manual" or not oid:
        with S.connect() as conn:
            ensure_tables(conn)
            dup_sos = _sos_recent(conn, elder)
        if not dup_sos:
            S.sos(elder, elder, note=reason or "端上呼救", device=device)
        handler.json(200, {"sent": True, "channel": "webhook", "server_seq": seq,
                           **({"duplicate": True, "alarm_id": dup_sos} if dup_sos else {})})
        return True
    else:
        S.raise_alarm(elder, "escalated", level, oid, reason or "未确认")
    handler.json(200, {"sent": True, "channel": "webhook", "server_seq": seq})
    return True


# 函数 _plan_write：计划的 POST / PATCH / DELETE（rule 四种 → 本服务 times/weekdays/rule）
def _plan_write(handler, body, elder, plan_int, method):
    with S.connect() as conn:
        ensure_tables(conn)
        local = local_id(conn, "plan", plan_int) if plan_int else None
        # 归属校验：planInt 是全局递增的，不校验 owner 就能改到别的老人的计划
        owned = bool(local) and bool(
            conn.execute("SELECT 1 FROM plans WHERE id=? AND user_id=?", (local, elder)).fetchone())
    if method == "DELETE":
        if not owned:
            handler.json(404, {"error": "plan_not_found", "detail": "计划不存在"})
            return True
        S.save_plan(elder, {"active": 0}, plan_id=local)
        with S.connect() as conn:
            ensure_tables(conn)
            # 序号与版本由 S.save_plan 里的 _bump_plan_sync 统一 bump，这里只读回执
            row = conn.execute("SELECT * FROM plans WHERE id=?", (local,)).fetchone()
            payload = plan_payload(conn, row)
            conn.commit()
        handler.json(200, payload)
        return True

    if method == "PATCH" and not owned:
        handler.json(404, {"error": "plan_not_found", "detail": "计划不存在"})
        return True

    rule = body.get("rule") or {}
    if isinstance(rule, str):
        try:
            rule = json.loads(rule)
        except ValueError:
            rule = {}
    merged = {
        "title": body.get("title"),
        "dose": body.get("dose", ""),
        "note": body.get("note", ""),
        "times": rule.get("times") or [],
        "weekdays": rule.get("weekdays") or [],
        "rule": rule,
    }
    # 暂停：pause_minutes（从现在起 N 分钟）或 paused_until（ISO 8601 / YYYY-MM-DD HH:MM），
    # 空串表示恢复。以前云端不知道手机暂停了，家属照收通知、统计全记漏服。
    if body.get("pause_minutes") is not None:
        try:
            mins = int(body.get("pause_minutes") or 0)
        except (TypeError, ValueError):
            mins = 0
        merged["paused_until"] = (
            (S.utc_now().astimezone(S.tzinfo()) + timedelta(minutes=mins))
            .strftime("%Y-%m-%d %H:%M") if mins > 0 else "")
    elif "paused_until" in body:
        merged["paused_until"] = body.get("paused_until") or ""
    if method == "PATCH" and local:
        with S.connect() as conn:
            cur = conn.execute("SELECT * FROM plans WHERE id=?", (local,)).fetchone()
        for key in ("title", "dose", "note"):
            if body.get(key) is None:
                merged[key] = cur[key]
        if not merged["times"]:
            merged["times"] = [t for t in (cur["times"] or "").split(",") if t]
        if not merged["weekdays"]:
            merged["weekdays"] = [int(d) for d in (cur["weekdays"] or "").split(",") if d]
        if not body.get("rule"):
            merged["rule"] = json.loads(cur["rule"] or "{}") or {"kind": "daily"}
    try:
        res = S.save_plan(elder, merged, plan_id=local)
    except (KeyError, ValueError) as exc:
        handler.json(422, {"error": "bad_request", "detail": "参数不合法：%s" % exc})
        return True
    pid = (res or {}).get("id") or local
    with S.connect() as conn:
        ensure_tables(conn)
        # 序号与版本由 S.save_plan 里的 _bump_plan_sync 统一 bump（这里再 bump 会一次跳两版）
        row = conn.execute("SELECT * FROM plans WHERE id=?", (pid,)).fetchone()
        payload = plan_payload(conn, row)
        conn.commit()
    handler.json(201 if method == "POST" else 200, payload)
    return True


# 函数 _record_write：记录的 POST / PATCH（at 毫秒 → occurred_at 墙钟）
def _record_write(handler, body, elder, record_int, method):
    with S.connect() as conn:
        ensure_tables(conn)
        local = local_id(conn, "record", record_int) if record_int else None
        owned = bool(local) and bool(
            conn.execute("SELECT 1 FROM records WHERE id=? AND user_id=?", (local, elder)).fetchone())
    if method == "DELETE":
        # C-4：/v1 也要能删记录（老人点错了"喝了一杯水"，端上撤销要真的撤到云端）
        if not owned:
            handler.json(404, {"error": "record_not_found", "detail": "记录不存在"})
            return True
        # 幂等：回执丢了端上会重发同一条 DELETE。已经撤销过就直接回 200 + 原来的序号，
        # 不要报错——否则端上把"其实已经成功"的一次撤销记成失败，界面上会留个说不清的错。
        with S.connect() as conn:
            ensure_tables(conn)
            done = conn.execute("SELECT deleted FROM records WHERE id=? AND user_id=?",
                                (local, elder)).fetchone()
            if done and done["deleted"]:
                seq = row_seq(conn, "record", local)
                handler.json(200, {"record_id": record_int, "deleted": True,
                                   "server_seq": seq, "already": True})
                return True
        try:
            S.delete_record(local, elder)
        except TimeoutError as exc:
            # 撤销有 30 分钟窗口，超时属于业务规则，不是客户端该重试的错误
            handler.json(409, {"error": "too_late", "detail": str(exc), "retryable": False})
            return True
        except ValueError as exc:
            handler.json(422, {"error": "bad_request", "detail": str(exc), "retryable": False})
            return True
        with S.connect() as conn:
            ensure_tables(conn)
            seq = next_seq(conn)
            rid = int_id(conn, "record", local)
            conn.execute("INSERT INTO v1_rowseq(kind, local_id, seq) VALUES ('record',?,?)"
                         " ON CONFLICT(kind, local_id) DO UPDATE SET seq=excluded.seq", (local, seq))
            conn.commit()
        handler.json(200, {"record_id": rid, "deleted": True, "server_seq": seq})
        return True

    duplicate = False
    if method == "PATCH":
        if not owned:
            handler.json(404, {"error": "record_not_found", "detail": "记录不存在"})
            return True
        try:
            # 只把 body 里真正出现的字段传下去：以前三个键总是存在，只改备注会把 value/unit 写成 NULL
            patch = {}
            for key in ("value", "unit", "note", "occurred_at"):
                if body.get(key) is not None:
                    patch[key] = body[key]
            # 更正时间也走同一口径：ISO 进来存成 "YYYY-MM-DD HH:MM"，别把 ISO 原样塞进库
            if patch.get("occurred_at"):
                dt = S.parse_iso(str(patch["occurred_at"]))
                if dt:
                    patch["occurred_at"] = dt.astimezone(S.tzinfo()).strftime("%Y-%m-%d %H:%M")
            fixed = S.correct_record(local, patch, elder)
            local = (fixed or {}).get("id") or local
        except ValueError as exc:
            handler.json(422, {"error": "bad_request", "detail": str(exc)})
            return True
    else:
        payload = {
            "type": body.get("type"),
            "value": body.get("value"),
            "unit": body.get("unit"),
            "occurred_at": iso_of_ms(body.get("at")) or None,
            "note": body.get("note", ""),
            # 幂等键：端上重发同一条（信号差、回执丢）云端只落一条
            "client_id": str(body.get("client_id") or "")[:80],
        }
        try:
            res = S.add_record(elder, payload, elder)
        except ValueError as exc:
            handler.json(422, {"error": "bad_request", "detail": str(exc)})
            return True
        local = res["id"]
        duplicate = bool(res.get("duplicate"))
    with S.connect() as conn:
        ensure_tables(conn)
        rid = int_id(conn, "record", local)
        if duplicate:
            # 命中已存在的那条：序号不 bump，回执里给同一个 record_id，端上就能把它移出队列
            seq = row_seq(conn, "record", local)
            conn.commit()
        else:
            seq = next_seq(conn)
            conn.execute("INSERT INTO v1_rowseq(kind, local_id, seq) VALUES ('record',?,?)"
                         " ON CONFLICT(kind, local_id) DO UPDATE SET seq=excluded.seq", (local, seq))
            conn.commit()
    body_out = {"record_id": rid, "corrected_from": int(record_int or 0), "server_seq": seq}
    if duplicate:
        body_out["duplicate"] = True
    handler.json(200 if duplicate else (201 if method == "POST" else 200), body_out)
    return True


# ================================================================ 陪伴记录上云（计划 §3.5）
# 契约（第二阶段计划 §3.5）：
#   PUT /v1/companion/snapshot              按 device_id 全量覆盖，重复提交幂等 → {stored_at}
#   GET /v1/companion/snapshot?device_id=…  家属看板读
# 之所以按 device_id 而不是 user_id 做键：换手机时老人可能有两台设备各传各的，
# 覆盖粒度应该是"这台设备的一份完整快照"，不是"这位老人的聊天流水"。
COMPANION_MAX_DIALOGS = 200        # 计划里是"最近 10 轮 + 滚动摘要"，这里留 200 条上限兜住全量上传
COMPANION_MAX_TEXT = 2000          # 单句上限，超了截断而不是拒收（老人说话不该因为太长丢失）
COMPANION_MAX_SUMMARY = 4000
COMPANION_MAX_PROFILE = 16 * 1024
COMPANION_MAX_BYTES = 512 * 1024


def _companion_device(value):
    """device_id 只接受可见 ASCII：它要进 URL 查询串，也要进看板展示。"""
    dev = str(value or "").strip()[:64]
    if not dev:
        return ""
    return dev if all(32 < ord(c) < 127 for c in dev) else ""


def _companion_bad(handler, message):
    handler.json(400, {"error": {"code": "bad_request", "message": message, "retryable": False}})
    return True


# 函数 _companion_day：把快照时间归到"本地日期"，作为按天归档的分区键
def _companion_day(snap_ms):
    """为什么按本地日期而不是 UTC：家属问的是"上周三"，指的是家里那面墙上的日历。
    端上 snapshot_at 是毫秒时间戳（可能为 0，老版本不发），为 0 时按服务器当前时间归档。
    """
    if snap_ms:
        try:
            return datetime.fromtimestamp(snap_ms / 1000.0, tz=S.tzinfo()).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            pass
    return S.utc_now().astimezone(S.tzinfo()).strftime("%Y-%m-%d")


# 函数 _companion_write：PUT 上传 / DELETE 撤回
def _companion_write(handler, body, elder, method):
    body = body or {}
    q = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
    dev = _companion_device((q.get("device_id") or [""])[0] or body.get("device_id"))
    if not dev:
        return _companion_bad(handler, "缺少 device_id（这台设备的标识，1-64 个可见字符）")

    if method == "DELETE":
        with S.connect() as conn:
            ensure_tables(conn)
            row = conn.execute("SELECT user_id FROM companion_snapshots WHERE device_id=?", (dev,)).fetchone()
            if not row or row["user_id"] != elder:
                handler.json(404, {"error": {"code": "not_found", "message": "这台设备没有上传过陪伴记录", "retryable": False}})
                return True
            conn.execute("DELETE FROM companion_snapshots WHERE device_id=?", (dev,))
            conn.execute("DELETE FROM companion_days WHERE device_id=?", (dev,))
            conn.commit()
        handler.json(200, {"device_id": dev, "deleted": True})
        return True

    profile = body.get("profile") or {}
    if not isinstance(profile, dict):
        return _companion_bad(handler, "profile 必须是对象（称呼、慢病、忌口等）")
    dialogs = body.get("dialogs") or []
    if not isinstance(dialogs, list):
        return _companion_bad(handler, "dialogs 必须是数组")
    if len(dialogs) > COMPANION_MAX_DIALOGS:
        handler.json(413, {"error": {"code": "too_large",
                                     "message": "dialogs 超过 %d 条，请只传最近的" % COMPANION_MAX_DIALOGS,
                                     "retryable": False}})
        return True

    clean = []
    for item in dialogs:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        role = {"user": "elder", "老人": "elder", "assistant": "agent", "助手": "agent"}.get(role, role)
        if role not in ("elder", "agent"):
            role = "elder"
        try:
            ts = int(item.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        # source 是预留字段：区分这句话是端上本地模型生成的还是云端生成的。
        # 缺省 local（绝大多数情况），非法值一律按 local 归一，避免端上写错把看板标花。
        source = str(item.get("source") or "").strip().lower()
        if source not in ("local", "cloud"):
            source = "local"
        clean.append({"ts": ts, "role": role, "source": source,
                      "text": str(item.get("text") or "")[:COMPANION_MAX_TEXT]})

    summary = str(body.get("summary") or "")[:COMPANION_MAX_SUMMARY]
    try:
        snap_at = int(body.get("snapshot_at") or 0)
    except (TypeError, ValueError):
        snap_at = 0

    profile_json = json.dumps(profile, ensure_ascii=False, sort_keys=True)
    if len(profile_json.encode("utf-8")) > COMPANION_MAX_PROFILE:
        handler.json(413, {"error": {"code": "too_large", "message": "profile 超过 16 KB", "retryable": False}})
        return True
    dialogs_json = json.dumps(clean, ensure_ascii=False)
    size = len(dialogs_json.encode("utf-8"))
    if size > COMPANION_MAX_BYTES:
        handler.json(413, {"error": {"code": "too_large",
                                     "message": "dialogs 超过 512 KB，请只传最近的对话",
                                     "retryable": False}})
        return True

    # 幂等：内容没变就沿用原来的 stored_at，端上重传不会让"最后上传时间"乱跳
    digest = hashlib.sha256(
        json.dumps({"profile": profile, "summary": summary, "dialogs": clean},
                   ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    with S.connect() as conn:
        ensure_tables(conn)
        row = conn.execute("SELECT stored_at, content_hash FROM companion_snapshots WHERE device_id=?",
                           (dev,)).fetchone()
        unchanged = bool(row and row["content_hash"] == digest)
        day = _companion_day(snap_at)
        archived_at = S.iso(S.utc_now())
        if unchanged:
            stored_at = row["stored_at"]
            conn.execute("UPDATE companion_snapshots SET snapshot_at=MAX(snapshot_at, ?) WHERE device_id=?",
                         (snap_at, dev))
        else:
            stored_at = S.iso(S.utc_now())
            conn.execute(
                "INSERT INTO companion_snapshots"
                " (device_id, user_id, snapshot_at, profile, summary, dialogs, stored_at, content_hash, bytes)"
                " VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(device_id) DO UPDATE SET user_id=excluded.user_id, snapshot_at=excluded.snapshot_at,"
                " profile=excluded.profile, summary=excluded.summary, dialogs=excluded.dialogs,"
                " stored_at=excluded.stored_at, content_hash=excluded.content_hash, bytes=excluded.bytes",
                (dev, elder, snap_at, profile_json, summary, dialogs_json, stored_at, digest, size))
        # 按天归档：同一台设备同一天的多次上传取最后一次，历史日期不受影响。
        # 归档行的 stored_at 用"这次归档写入的时刻"，不是快照的 stored_at ——
        # 内容没变时快照 stored_at 会沿用旧值，直接抄过去会让今天的档案显示成前天的写入时间。
        conn.execute(
            "INSERT INTO companion_days (device_id, day, user_id, snapshot_at, profile, summary, dialogs,"
            " stored_at, content_hash, bytes) VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(device_id, day) DO UPDATE SET user_id=excluded.user_id,"
            " snapshot_at=MAX(companion_days.snapshot_at, excluded.snapshot_at),"
            " profile=excluded.profile, summary=excluded.summary, dialogs=excluded.dialogs,"
            " stored_at=excluded.stored_at, content_hash=excluded.content_hash, bytes=excluded.bytes",
            (dev, day, elder, snap_at, profile_json, summary, dialogs_json, archived_at, digest, size))
        conn.commit()

    handler.json(200, {"stored_at": stored_at, "device_id": dev, "day": day, "dialogs": len(clean),
                       "bytes": size, "unchanged": unchanged})
    return True


# 函数 _companion_read：GET 读快照（给家属看板），不带 device_id 时列设备
def _companion_read(handler, query, user, elder):
    dev = _companion_device(query.get("device_id"))
    # 家属令牌没有 paired_elder，默认 elder 会落成 "u-family"，
    # 列表就永远是空的 —— 所以允许显式 ?user_id=，并用 can_view 判权限。
    want = str(query.get("user_id") or "").strip()
    if want:
        if not S.can_view(user, want):
            handler.json(403, {"error": "没有权限查看该老人的陪伴记录"})
            return True
        elder = want
    elif not user.get("paired_elder"):
        # 演示用的家属令牌既没有 paired_elder 也没有 ?user_id=，直接查会查到"家属自己"、
        # 列表永远是空的。看板其他接口都是"退回 links 表第一条"，这里保持一致。
        with S.connect() as conn:
            link = conn.execute("SELECT elder_id FROM links WHERE family_id=? ORDER BY created_at LIMIT 1",
                                (user["id"],)).fetchone()
        if link:
            elder = link["elder_id"]
    day = str(query.get("day") or "").strip()[:10]
    with S.connect() as conn:
        ensure_tables(conn)
        if not dev:
            rows = conn.execute(
                "SELECT device_id, snapshot_at, stored_at, summary, bytes FROM companion_snapshots"
                " WHERE user_id=? ORDER BY stored_at DESC", (elder,)).fetchall()
            items = [{"device_id": r["device_id"], "snapshot_at": r["snapshot_at"],
                      "stored_at": r["stored_at"], "summary": r["summary"], "bytes": r["bytes"]}
                     for r in rows]
            handler.json(200, {"items": items, "count": len(items)})
            return True
        if day:
            row = conn.execute("SELECT * FROM companion_days WHERE device_id=? AND day=?",
                               (dev, day)).fetchone()
        else:
            row = conn.execute("SELECT * FROM companion_snapshots WHERE device_id=?", (dev,)).fetchone()
    # 别人的设备一律 404，不暴露"存在但没权限"
    if not row or not S.can_view(user, row["user_id"]):
        handler.json(404, {"error": {"code": "not_found",
                                     "message": ("这台设备 %s 没有陪伴记录" % day) if day
                                                else "这台设备还没上传过陪伴记录",
                                     "retryable": False}})
        return True
    payload = _companion_payload(row)
    if day:
        payload["day"] = day
    handler.json(200, payload)
    return True


# 函数 _companion_payload：快照/归档行 → 对外的 JSON 形状（两处共用，避免字段漂移）
def _companion_payload(row):
    keys = row.keys()
    try:
        profile = json.loads(row["profile"] or "{}")
    except ValueError:
        profile = {}
    try:
        dialogs = json.loads(row["dialogs"] or "[]")
    except ValueError:
        dialogs = []
    out = {
        "device_id": row["device_id"],
        "elder_id": row["user_id"],
        "snapshot_at": row["snapshot_at"],
        "stored_at": row["stored_at"],
        "profile": profile,
        "summary": row["summary"],
        "dialogs": dialogs,
        "count": len(dialogs),
        "bytes": row["bytes"],
    }
    if "day" in keys:
        out["day"] = row["day"]
    return out


# 函数 _companion_days：列出某台设备有哪些天有归档（看板日期下拉用）
def _companion_days(handler, query, user, elder):
    dev = _companion_device(query.get("device_id"))
    want = str(query.get("user_id") or "").strip()
    if want:
        if not S.can_view(user, want):
            handler.json(403, {"error": "没有权限查看该老人的陪伴记录"})
            return True
        elder = want
    try:
        limit = max(1, min(365, int(query.get("limit") or 60)))
    except (TypeError, ValueError):
        limit = 60
    with S.connect() as conn:
        ensure_tables(conn)
        if dev:
            row = conn.execute("SELECT user_id FROM companion_snapshots WHERE device_id=?", (dev,)).fetchone()
            if not row or not S.can_view(user, row["user_id"]):
                handler.json(404, {"error": {"code": "not_found", "message": "这台设备还没上传过陪伴记录",
                                             "retryable": False}})
                return True
            rows = conn.execute(
                "SELECT day, snapshot_at, stored_at, summary, bytes, dialogs FROM companion_days"
                " WHERE device_id=? ORDER BY day DESC LIMIT ?", (dev, limit)).fetchall()
            user_scope = dev
        else:
            rows = conn.execute(
                "SELECT device_id, day, snapshot_at, stored_at, summary, bytes, dialogs FROM companion_days"
                " WHERE user_id=? ORDER BY day DESC LIMIT ?", (elder, limit)).fetchall()
            user_scope = elder
    days = []
    for r in rows:
        try:
            count = len(json.loads(r["dialogs"] or "[]"))
        except ValueError:
            count = 0
        item = {"day": r["day"], "snapshot_at": r["snapshot_at"], "stored_at": r["stored_at"],
                "summary": r["summary"], "bytes": r["bytes"], "dialogs": count}
        if "device_id" in r.keys():
            item["device_id"] = r["device_id"]
        days.append(item)
    handler.json(200, {"days": days, "count": len(days), "scope": user_scope})
    return True


# 函数 _companion_export：把某天（或最新一份）导出成 Markdown / CSV，给家属留存或打印
def _companion_export(handler, query, user, elder):
    dev = _companion_device(query.get("device_id"))
    if not dev:
        return _companion_bad(handler, "缺少 device_id")
    day = str(query.get("day") or "").strip()[:10]
    fmt = str(query.get("format") or "md").strip().lower()
    fmt = "csv" if fmt in ("csv", "excel") else "md"
    with S.connect() as conn:
        ensure_tables(conn)
        if day:
            row = conn.execute("SELECT * FROM companion_days WHERE device_id=? AND day=?",
                               (dev, day)).fetchone()
        else:
            row = conn.execute("SELECT * FROM companion_days WHERE device_id=?"
                               " ORDER BY day DESC LIMIT 1", (dev,)).fetchone()
            if not row:
                row = conn.execute("SELECT * FROM companion_snapshots WHERE device_id=?", (dev,)).fetchone()
    if not row or not S.can_view(user, row["user_id"]):
        handler.json(404, {"error": {"code": "not_found", "message": "没有可导出的陪伴记录",
                                     "retryable": False}})
        return True
    data = _companion_payload(row)
    data.setdefault("day", day or "latest")
    who = data["profile"].get("name") or data["elder_id"]
    lines_ts = lambda ts: (datetime.fromtimestamp(ts / 1000.0, tz=S.tzinfo()).strftime("%H:%M")
                           if ts else "")
    if fmt == "csv":
        import csv as _csv
        import io as _io
        buf = _io.StringIO()
        w = _csv.writer(buf)
        w.writerow(["time", "role", "text"])
        for d in data["dialogs"]:
            w.writerow([lines_ts(int(d.get("ts") or 0)), d.get("role") or "elder", d.get("text") or ""])
        # Excel（中文 Windows 双击直接开）不认纯 UTF-8 的 CSV，会按 ANSI 解码成乱码；
        # 开头写 UTF-8 BOM 才会按 UTF-8 读。和 /api/v1/export.csv 保持一致。
        text = "\ufeff" + buf.getvalue()
        ctype = "text/csv; charset=utf-8"
        name = "caremate-%s-%s.csv" % (dev, data["day"])
    else:
        out = ["# %s · %s 的陪伴记录" % (who, data["day"]), ""]
        if data["summary"]:
            out += ["**当天摘要**：%s" % data["summary"], ""]
        if data["profile"]:
            pairs = "、".join("%s：%s" % (k, v) for k, v in data["profile"].items()
                             if not isinstance(v, (dict, list)))
            if pairs:
                out += ["**档案**：%s" % pairs, ""]
        out.append("## 对话原文")
        out.append("")
        for d in data["dialogs"]:
            role = "老人" if (d.get("role") or "elder") == "elder" else "陪伴"
            out.append("- `%s` **%s**：%s" % (lines_ts(int(d.get("ts") or 0)) or "--:--", role,
                                            d.get("text") or ""))
        out += ["", "---", "导出时间：%s（时区 %s）"
                % (S.utc_now().astimezone(S.tzinfo()).strftime("%Y-%m-%d %H:%M"), S.CONFIG.get("tz"))]
        text = "\n".join(out) + "\n"
        ctype = "text/markdown; charset=utf-8"
        name = "caremate-%s-%s.md" % (dev, data["day"])
    body = text.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("X-Api-Version", "v1")
    handler.end_headers()
    handler.wfile.write(body)
    _note(handler, "/v1/companion/export", 200, len(data["dialogs"]), note=data["day"])
    return True
