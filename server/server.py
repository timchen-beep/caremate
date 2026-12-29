# -*- coding: utf-8 -*-
# 作用：CareMate 云端唯一服务：规则展开、实例物化、状态迁移、升级链调度（到点 notified→2 分钟 escalated→5 分钟再提醒家属→15 分钟 missed）、统计、备份、页面路由、端云同步三接口（零第三方依赖）
# 演示默认令牌：只在"库里还没有用户"时用来建账号。
# 注意：不要拿它去覆盖已有库的令牌——丢了 .env 就会把线上令牌悄悄退回公开默认值，
# 这是真实风险（演练时踩到过：恢复出来的库一连就被改成 app-elder-001）。
TOKEN_DEFAULTS = {
    "elder_token": "app-elder-001",
    "family_token": "fam-demo-2026",
    "community_token": "comm-demo-2026",
}

"""CareMate 云端 v0.5 —— 按《Opening Report 4.2》对齐的实现。

对齐的六条（文档 4.2.3–4.2.6）：
1) occurrence 落表，状态持久化（pending / notified / snoozed / confirmed / missed / escalated）
2) 调度器放两处：手机端 30 s tick 保证离线也到点提醒；服务端 30 s tick 兜底升级（到点 notified，迟到 THRESHOLD_1 置 escalated，迟到 THRESHOLD_2 再提醒家属一次，迟到 THRESHOLD_3 置 missed），不依赖任何页面
3) 唯一状态入口 transition(occ, action, actor, now)；任何接口都不直接写 state 列
4) 幂等：occurrence.id = uuid5(plan_id + due_at)；event_id = uuid5(occurrence_id, action, client_ts)，唯一索引
5) 时间统一 UTC 存储（带 Z），另有 tz 字段用于本地展示
6) event 记 actor；记录更正是追加式（superseded_by），永不覆盖

保留：plans / records / alarms / outbox（MQTT 出口）/ 三角色 / CSV 导出 / App bundle 兼容接口。

运行： python server.py --port 8000
"""

import argparse
import csv
import hashlib
import io
import json
import v1_adapter
import os
import re
import secrets
import signal
import shutil
import ssl
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from datetime import tzinfo as _TzBase  # 本文件里 tzinfo() 是"当前时区"函数，基类别名避开重名
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
from urllib.parse import parse_qs, urlparse

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

VERSION = "1.46.2"          # 2026-12-29 陪伴页：顶部摘要改成「最近一次聊天是几号，当天聊了多少句」
PATCHES = [
    "2026-11-25 record-at-accepts-iso",
    "2026-11-25 plan-delete-uses-paired-elder",
    "2026-11-25 server-allow-reuse-address",
    "2026-11-25 outbox-cap-2000",
    "2026-11-29 plan-pause-end-to-end",
    "2026-12-05 empty-token-guard",
    "2026-12-05 tls-serving",
    "2026-12-07 sync-log-api",
    "2026-12-07 device-sessions",
    "2026-12-07 routine-local-tz",
    "2026-12-07 alarms-ack-all",
    "2026-12-07 outbox-queue-metrics",
    "2026-12-08 routine-alarms",
    "2026-12-08 session-sid-revoke",
    "2026-12-08 session-prune",
    "2026-12-10 companion-days",
    "2026-12-10 companion-export",
    "2026-12-10 companion-write-elder-only",
    "2026-12-12 companion-dialog-source",
    "2026-12-22 session-sliding-auto",
    "2026-12-22 session-renew-cli",
    "2026-12-22 plan-delete-cleanup",
    "2026-12-22 prune-inactive-orphans",
    "2026-12-22 alarm-ack-feedback",
    "2026-12-22 companion-csv-bom",
    "2026-12-28 dashboard-redesign",
    "2026-12-29 dashboard-desktop-motion",
    "2026-12-29 root-redirect-dashboard",
    "2026-12-29 overview-cards-clickable",
    "2026-12-29 changelog-model-attribution-fix",
    "2026-12-29 midnight-test-wrap-fix",
    "2026-12-29 deterministic-clock-tests",
    "2026-12-29 publish-push-ahead",
    "2026-12-29 companion-profile-labels",
    "2026-12-29 companion-summary-source",
    "2026-12-29 dashboard-copy-cleanup",
    "2026-12-29 dashboard-select-skin",
    "2026-12-29 companion-summary-count-display",
    "2026-12-29 companion-latest-day-summary",
]


def _build_tag(path):
    """返回 "内容哈希@文件时间"，用来判断线上跑的到底是哪一份文件。

    以前只能靠"版本号 + 手动记"判断部署新旧，出过一次"页面新、后端旧"的乌龙；
    这个值直接说明进程加载的那份 server.py 是哪一个。
    """
    try:
        with open(path, "rb") as fh:
            digest = hashlib.sha1(fh.read()).hexdigest()[:8]
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.path.getmtime(path)))
        return "%s@%s" % (digest, stamp)
    except Exception:  # pragma: no cover - 文件不可读时不影响服务
        return "unknown"


BUILD = _build_tag(os.path.abspath(__file__)) if "__file__" in globals() else "unknown"
TICK = 30  # 调度器扫描间隔（秒），文档 4.2.3

BASE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if not os.path.isdir(os.path.join(BASE, "web")) and os.path.isdir(os.path.join(os.getcwd(), "web")):
    BASE = os.getcwd()
WEB = os.path.join(BASE, "web")

# 函数 load_dotenv：读 server/.env（不存在就跳过）。
# 为什么放在服务端而不是 bat：bat 解析 .env 太脆（延迟展开、特殊字符都会踩坑），
# Python 读一遍最稳。测试可以用 CAREMATE_SKIP_ENV=1 跳过，保证用演示令牌。
def load_dotenv():
    path = os.path.join(BASE, ".env")
    if os.environ.get("CAREMATE_SKIP_ENV") or not os.path.isfile(path):
        return
    try:
        with io.open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())
    except OSError:
        pass


load_dotenv()

CONFIG = {
    # 账号令牌与配对码：默认是演示值；上公网必须用环境变量覆盖（tools/rotate_tokens.py 生成）
    # 注意 `or` 而不是 get(..., 默认值)：docker-compose 里写成 ${CAREMATE_ELDER_TOKEN:-}
    # 时，变量没设会传进来一个空字符串，get 的默认值就不生效了 —— 三个用户的 token
    # 全是 "" 会撞 users.token 的 UNIQUE 约束，容器起来就崩（实测过一次）。
    "elder_token": os.environ.get("CAREMATE_ELDER_TOKEN") or TOKEN_DEFAULTS["elder_token"],
    "family_token": os.environ.get("CAREMATE_FAMILY_TOKEN") or TOKEN_DEFAULTS["family_token"],
    "community_token": os.environ.get("CAREMATE_COMMUNITY_TOKEN") or TOKEN_DEFAULTS["community_token"],
    "pair_code": os.environ.get("CAREMATE_PAIR_CODE") or "8823",
    "db": os.environ.get("CAREMATE_DB", os.path.join(BASE, "caremate.db")),
    "tz": os.environ.get("CAREMATE_TZ", "Asia/Shanghai"),
    "mode": os.environ.get("CAREMATE_MODE", "local"),
    "jwt_secret": os.environ.get("CAREMATE_JWT_SECRET", ""),
    "mqtt_url": os.environ.get("CAREMATE_MQTT_URL", ""),
    "webhook_url": os.environ.get("CAREMATE_WEBHOOK_URL", ""),
    "th1": int(os.environ.get("CAREMATE_THRESHOLD_1", "2")),
    "th2": int(os.environ.get("CAREMATE_THRESHOLD_2", "5")),
    "th3": int(os.environ.get("CAREMATE_THRESHOLD_3", "15")),
    "snooze_max": 3,
    # 待发队列上限：断网久了 outbox 会一直涨，涨到磁盘满是更坏的结果。
    # 超过就丢最旧的（丢的是提醒/告警的推送副本，库里事件与记录不受影响），并计数。
    "outbox_max": int(os.environ.get("CAREMATE_OUTBOX_MAX", "2000")),
    # 第 5 步：确认后 5 秒内允许撤销（演示要求「要紧的操作后面跟一个 5 秒撤销条」）
    "undo_seconds": int(os.environ.get("CAREMATE_UNDO_SECONDS", "5")),
    # 第 4 步：记录撤销窗口 30 分钟
    "record_undo_minutes": int(os.environ.get("CAREMATE_RECORD_UNDO_MINUTES", "30")),
    # 第 6 步：多久没动静算异常（小时）
    "inactivity_hours": float(os.environ.get("CAREMATE_INACTIVITY_HOURS", "2")),
    # 文档第 2 步：点「等会儿」→ 五分钟后再说一遍
    "snooze_gap": int(os.environ.get("CAREMATE_SNOOZE_GAP", "5")),
    "scheduler": os.environ.get("CAREMATE_SCHEDULER", "1") != "0",
    # 磁盘水位：剩余空间低于此值就拒绝写入（文档 4.2.6）
    "disk_min_mb": int(os.environ.get("CAREMATE_DISK_MIN_MB", "200")),
    # 配对码限速：每地址每分钟最多 5 次（文档 4.2.7）
    "pair_per_min": int(os.environ.get("CAREMATE_PAIR_PER_MIN", "5")),
    # 事件上报限速：每令牌每分钟多少条（手机端一轮最多 200 条，正常打不到）
    "event_rate": int(os.environ.get("CAREMATE_EVENT_RATE", "300")),
}
DB_PATH = CONFIG["db"]
_lock = threading.RLock()

STATES = ("pending", "notified", "snoozed", "confirmed", "missed", "escalated")


# ================================================================ 时间（UTC 存、tz 显示）
# 为什么要自己带一份时区规则：Windows 上的 Python 不带 tz 数据库，
# `ZoneInfo("Asia/Shanghai")` 会抛 ZoneInfoNotFoundError。旧代码 except 之后固定回退 +08:00，
# 于是 CAREMATE_TZ 写什么都等于上海——`test_align` 的「换时区重算」用例一直是假通过。
# 现在顺序是：系统 tz 库 → 内置规则（文档里出现的时区都覆盖，含夏令时）→ 最后才退回 +08:00，
# 并且把实际用的是哪一种如实写进 /api/v1/health 的 tz_source，页面和测试都能一眼看出退化。
_TZ_CACHE = {}
_TZ_STATE = {"tz": "", "source": "unknown", "note": ""}


def _nth_weekday(year, month, weekday, n):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year, month, weekday):
    last = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _us_dst(year):  # 美国：3 月第二个周日 02:00 → 11 月第一个周日 02:00
    return (3, _nth_weekday(year, 3, 6, 2).day), (11, _nth_weekday(year, 11, 6, 1).day)


def _eu_dst(year):  # 欧盟：3 月最后一个周日 → 10 月最后一个周日
    return (3, _last_weekday(year, 3, 6).day), (10, _last_weekday(year, 10, 6).day)


def _au_dst(year):  # 南半球：10 月第一个周日 → 次年 4 月第一个周日
    return (10, _nth_weekday(year, 10, 6, 1).day), (4, _nth_weekday(year, 4, 6, 1).day)


class _RuleTZ(_TzBase):
    """没有系统时区库时的兜底：标准/夏令时两挡 + 起止规则。"""

    def __init__(self, name, std_hours, dst_hours, rule=None):
        self._name = name
        self._std = timedelta(hours=std_hours)
        self._dst = timedelta(hours=dst_hours)
        self._rule = rule

    def _summer(self, naive):
        if self._rule is None or self._dst == self._std:
            return False
        (sm, sd), (em, ed) = self._rule(naive.year)
        start = datetime(naive.year, sm, sd, 2)
        end = datetime(naive.year, em, ed, 2)
        if end < start:  # 南半球跨年
            return naive >= start or naive < end
        return start <= naive < end

    def utcoffset(self, dt):
        if dt is None:
            return self._std
        return self._dst if self._summer(dt.replace(tzinfo=None)) else self._std

    def dst(self, dt):
        return (self._dst - self._std) if self.utcoffset(dt) == self._dst else timedelta(0)

    def tzname(self, dt):
        return self._name

    def fromutc(self, dt):
        naive = dt.replace(tzinfo=None) + self._std
        if self._summer(naive):
            naive = dt.replace(tzinfo=None) + self._dst
        return naive.replace(tzinfo=self)


# 无夏令时的时区：名字 → 小时偏移
_TZ_FIXED = {
    "asia/shanghai": 8, "asia/chongqing": 8, "asia/chungking": 8, "asia/harbin": 8,
    "asia/beijing": 8, "prc": 8, "asia/hong_kong": 8, "asia/macau": 8, "asia/taipei": 8,
    "asia/singapore": 8, "asia/manila": 8, "asia/kuala_lumpur": 8, "asia/brunei": 8,
    "asia/tokyo": 9, "asia/seoul": 9, "asia/pyongyang": 9,
    "asia/bangkok": 7, "asia/jakarta": 7, "asia/hanoi": 7, "asia/ho_chi_minh": 7,
    "asia/kolkata": 5.5, "asia/calcutta": 5.5, "asia/colombo": 5.5, "asia/kathmandu": 5.75,
    "asia/karachi": 5, "asia/dhaka": 6, "asia/dubai": 4, "asia/muscat": 4,
    "asia/riyadh": 3, "asia/baghdad": 3, "asia/kuwait": 3, "asia/qatar": 3,
    "asia/tehran": 3.5, "asia/kabul": 4.5, "asia/ulaanbaatar": 8,
    "europe/moscow": 3, "europe/istanbul": 3, "africa/cairo": 2,
    "africa/johannesburg": 2, "africa/nairobi": 3, "africa/lagos": 1,
    "america/phoenix": -7, "america/bogota": -5, "america/lima": -5,
    "america/sao_paulo": -3, "america/buenos_aires": -3, "america/halifax": -4,
}

# 有夏令时的时区：名字 → (标准时, 夏令时, 规则)
_TZ_DST = {
    "america/new_york": (-5, -4, _us_dst), "america/toronto": (-5, -4, _us_dst),
    "america/detroit": (-5, -4, _us_dst), "america/montreal": (-5, -4, _us_dst),
    "america/chicago": (-6, -5, _us_dst), "america/denver": (-7, -6, _us_dst),
    "america/los_angeles": (-8, -7, _us_dst), "america/vancouver": (-8, -7, _us_dst),
    "america/anchorage": (-9, -8, _us_dst),
    "europe/london": (0, 1, _eu_dst), "europe/dublin": (0, 1, _eu_dst),
    "europe/lisbon": (0, 1, _eu_dst), "europe/berlin": (1, 2, _eu_dst),
    "europe/paris": (1, 2, _eu_dst), "europe/madrid": (1, 2, _eu_dst),
    "europe/rome": (1, 2, _eu_dst), "europe/amsterdam": (1, 2, _eu_dst),
    "europe/brussels": (1, 2, _eu_dst), "europe/vienna": (1, 2, _eu_dst),
    "europe/stockholm": (1, 2, _eu_dst), "europe/warsaw": (1, 2, _eu_dst),
    "europe/zurich": (1, 2, _eu_dst), "europe/prague": (1, 2, _eu_dst),
    "europe/athens": (2, 3, _eu_dst), "europe/helsinki": (2, 3, _eu_dst),
    "australia/sydney": (10, 11, _au_dst), "australia/melbourne": (10, 11, _au_dst),
    "pacific/auckland": (12, 13, _au_dst),
}


def _offset_tz(text):
    """支持 '+08:00' / 'UTC+8' / 'GMT-05:00' 这类直接给偏移的写法。"""
    match = re.fullmatch(r"(?:utc|gmt)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", (text or "").strip().lower())
    if not match:
        return None
    hours = int(match.group(2)) + int(match.group(3) or 0) / 60.0
    if hours > 14:
        return None
    if hours == 0:
        return timezone.utc
    return timezone(timedelta(hours=hours if match.group(1) == "+" else -hours))


def _builtin_tz(name):
    key = (name or "").strip().lower().replace(" ", "_")
    if key in ("", "utc", "gmt", "z", "etc/utc", "etc/gmt", "utc+0", "universal"):
        return timezone.utc
    if key in _TZ_FIXED:
        return timezone(timedelta(hours=_TZ_FIXED[key]))
    if key in _TZ_DST:
        std, dst, rule = _TZ_DST[key]
        return _RuleTZ(name, std, dst, rule)
    return _offset_tz(key) or _offset_tz(name)


# 函数 tzinfo：当前时区。顺序：系统 tz 库 → 内置规则 → 固定 +08:00
def tzinfo():
    name = CONFIG["tz"]
    cached = _TZ_CACHE.get(name)
    if cached is not None:
        return cached
    reason = ""
    if ZoneInfo is not None:
        try:
            zone = ZoneInfo(name)
            _TZ_STATE.update(tz=name, source="zoneinfo", note="")
            _TZ_CACHE[name] = zone
            return zone
        except Exception as exc:
            reason = "系统没有时区数据（%s）" % type(exc).__name__
    else:
        reason = "当前 Python 没有 zoneinfo 模块"
    zone = _builtin_tz(name)
    if zone is not None:
        _TZ_STATE.update(tz=name, source="builtin", note=reason + "，已用内置规则近似")
        _TZ_CACHE[name] = zone
        return zone
    _TZ_STATE.update(tz=name, source="fallback+08:00",
                     note=reason + "，内置表也没有这个时区，退回 +08:00")
    _TZ_CACHE[name] = timezone(timedelta(hours=8))
    return _TZ_CACHE[name]


# 函数 utc_now：当前 UTC 时间（带时区），全库时间基准
def utc_now():
    return datetime.now(timezone.utc)


# 函数 iso：datetime → ISO 字符串（UTC，秒级）
def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 函数 parse_iso：宽松解析客户端传来的 ISO 时间串，失败返回 None
def parse_iso(s):
    if not s:
        return None
    s = str(s).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# 函数 local_dt：UTC ISO → 本地时区 datetime（读展示用）
def local_dt(iso_s):
    dt = parse_iso(iso_s)
    return dt.astimezone(tzinfo()) if dt else None


# 函数 local_str：UTC ISO → 本地 'YYYY-MM-DD HH:MM'（页面与日志用）
def local_str(iso_s, fmt="%Y-%m-%d %H:%M"):
    dt = local_dt(iso_s)
    return dt.strftime(fmt) if dt else ""


# 函数 minutes_since：距某个 UTC 时刻过了多少分钟（判断升级/超时）
def minutes_since(iso_s, now=None):
    dt = parse_iso(iso_s)
    if not dt:
        return 0
    return ((now or utc_now()) - dt).total_seconds() / 60.0


# ================================================================ 输入格式化（容错）
def normalize_times(raw):
    """接受 "08:00"、"8点"、"0800"，也接受契约里的 ISO 时间 "2026-11-05T08:00:00+08:00"。"""
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").replace("，", ",").split(",")
    out = []
    for item in items:
        t = str(item).strip()
        if not t:
            continue
        if "T" in t:                      # ISO 8601：取本地墙钟部分
            t = t.split("T", 1)[1][:5]
        m = re.match(r"^(\d{1,2})\s*[:：.点]\s*(\d{1,2})$", t) or re.match(r"^(\d{1,2})(\d{2})$", t)
        if not m:
            continue
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            continue
        v = "%02d:%02d" % (h, mi)
        if v not in out:
            out.append(v)
    return sorted(out)


# 函数 normalize_weekdays：星期写法归一：Mon/mon/1 → 1..7 列表
def normalize_weekdays(raw):
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").replace("，", ",").split(",")
    days = set()
    for d in items:
        try:
            n = int(str(d).strip())
        except (TypeError, ValueError):
            continue
        if 1 <= n <= 7:
            days.add(n)
    return sorted(days) or [1, 2, 3, 4, 5, 6, 7]


# ================================================================ 数据库
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE, bind_code TEXT, tz TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS links (
    family_id TEXT NOT NULL, elder_id TEXT NOT NULL,
    can_edit INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
    PRIMARY KEY (family_id, elder_id)
);
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'medication', times TEXT NOT NULL DEFAULT '',
    weekdays TEXT NOT NULL DEFAULT '1,2,3,4,5,6,7', rule TEXT NOT NULL DEFAULT '',
    dose TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
    paused_until TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS occurrences (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL, plan_id TEXT NOT NULL,
    slot_local TEXT NOT NULL DEFAULT '',      -- 本地墙钟 YYYY-MM-DD HH:MM，实例的稳定身份
    due_at TEXT NOT NULL,                     -- 该墙钟在写入时时区下的 UTC 时刻
    title_snap TEXT NOT NULL DEFAULT '',      -- 物化时的计划快照：改计划不改历史
    dose_snap TEXT NOT NULL DEFAULT '',
    kind_snap TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    level INTEGER NOT NULL DEFAULT 0,
    snooze_count INTEGER NOT NULL DEFAULT 0,
    notified_at TEXT NOT NULL DEFAULT '',
    confirmed_at TEXT NOT NULL DEFAULT '',
    missed_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE (plan_id, due_at)
);
CREATE INDEX IF NOT EXISTS idx_occ_due ON occurrences (user_id, due_at);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    occurrence_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'app',
    payload TEXT NOT NULL DEFAULT '{}',
    at_utc TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ev_occ ON events (occurrence_id);
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, type TEXT NOT NULL,
    value REAL, unit TEXT NOT NULL DEFAULT '', occurred_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
    superseded_by TEXT NOT NULL DEFAULT '', deleted INTEGER NOT NULL DEFAULT 0,
    client_id TEXT NOT NULL DEFAULT '',       -- 端上生成的幂等键：重发只落一条
    created_at TEXT NOT NULL
);
-- 注：同一老人同一 client_id 的唯一索引不写在这里——老库的 records 表还没有 client_id 列，
-- executescript 会在建索引那行直接报 no such column。索引统一放在 migrate() 里建（每次启动都跑）。
CREATE TABLE IF NOT EXISTS companion_snapshots (
    device_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    snapshot_at INTEGER NOT NULL DEFAULT 0,
    profile TEXT NOT NULL DEFAULT ('{}'),
    summary TEXT NOT NULL DEFAULT '',
    dialogs TEXT NOT NULL DEFAULT ('[]'),
    stored_at TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    bytes INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_companion_user ON companion_snapshots (user_id);
-- 按天归档：companion_snapshots 每台设备只留最新一份，今天传三次就只剩最后一版，
-- 家属想问"上周三聊了什么"答不上来。所以每份上传额外按（设备, 本地日期）存一版，
-- 同一天多次上传取最后一次（PK 冲突覆盖），历史日期不再被冲掉。保留期见 purge_companion()。
CREATE TABLE IF NOT EXISTS companion_days (
    device_id TEXT NOT NULL, day TEXT NOT NULL, user_id TEXT NOT NULL,
    snapshot_at INTEGER NOT NULL DEFAULT 0, profile TEXT NOT NULL DEFAULT ('{}'),
    summary TEXT NOT NULL DEFAULT '', dialogs TEXT NOT NULL DEFAULT ('[]'),
    stored_at TEXT NOT NULL, content_hash TEXT NOT NULL DEFAULT '', bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (device_id, day)
);
CREATE INDEX IF NOT EXISTS idx_companion_day ON companion_days (user_id, day);
CREATE TABLE IF NOT EXISTS alarms (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 1, occurrence TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    acked_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL,
    payload TEXT NOT NULL, created_at TEXT NOT NULL, delivered_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, user_id TEXT NOT NULL, elder_id TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    refreshed_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL DEFAULT '', path TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT '', status INTEGER NOT NULL DEFAULT 0,
    count INTEGER NOT NULL DEFAULT 0, cursor TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sync_log_time ON sync_log (created_at);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


# 函数 connect：打开 SQLite 连接：WAL、忙等超时、行工厂
def connect():
    # 容器里 CAREMATE_DB=/data/caremate.db，卷没挂上或换了目录时 sqlite 只会报
    # "unable to open database file"，看不出是目录不存在，所以这里先补目录
    _dir = os.path.dirname(os.path.abspath(DB_PATH))
    if _dir and not os.path.isdir(_dir):
        os.makedirs(_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def migrate(conn):
    """老库补列/补表；历史时间字段一次性转 UTC。"""
    # 函数 cols：取表的列名集合，用于加列式迁移
    def cols(table):
        return {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}

    pcols = cols("plans")
    for name, ddl in (("rule", "TEXT NOT NULL DEFAULT ''"), ("dose", "TEXT NOT NULL DEFAULT ''"),
                      ("note", "TEXT NOT NULL DEFAULT ''"), ("paused_until", "TEXT NOT NULL DEFAULT ''"),
                      ("created_at", "TEXT NOT NULL DEFAULT ''")):
        if name not in pcols:
            conn.execute("ALTER TABLE plans ADD COLUMN %s %s" % (name, ddl))
    conn.execute("UPDATE plans SET created_at=updated_at WHERE created_at=''")

    if "tz" not in cols("users"):
        conn.execute("ALTER TABLE users ADD COLUMN tz TEXT NOT NULL DEFAULT 'Asia/Shanghai'")
    if "superseded_by" not in cols("records"):
        conn.execute("ALTER TABLE records ADD COLUMN superseded_by TEXT NOT NULL DEFAULT ''")
    if "client_id" not in cols("records"):
        conn.execute("ALTER TABLE records ADD COLUMN client_id TEXT NOT NULL DEFAULT ''")
    # 会话的"最近一次续期"：purge_sessions 按它判僵尸，老库补列后先按 created_at 兜底
    if "refreshed_at" not in cols("sessions"):
        conn.execute("ALTER TABLE sessions ADD COLUMN refreshed_at TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_rec_client ON records (user_id, client_id)"
                 " WHERE client_id <> ''")
    if "created_at" not in cols("occurrences"):
        conn.execute("ALTER TABLE occurrences ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE occurrences SET created_at=updated_at WHERE created_at=''")
    ocols = cols("occurrences")
    for name, ddl in (("slot_local", "TEXT NOT NULL DEFAULT ''"),
                      ("title_snap", "TEXT NOT NULL DEFAULT ''"),
                      ("dose_snap", "TEXT NOT NULL DEFAULT ''"),
                      ("kind_snap", "TEXT NOT NULL DEFAULT ''")):
        if name not in ocols:
            conn.execute("ALTER TABLE occurrences ADD COLUMN %s %s" % (name, ddl))
    # 回填 slot_local（老行按 due_at 还原成本地墙钟），并把快照补上
    for r in conn.execute("SELECT * FROM occurrences WHERE slot_local=''").fetchall():
        slot = local_str(r["due_at"], "%Y-%m-%d %H:%M")
        plan = conn.execute("SELECT title,dose,kind FROM plans WHERE id=?", (r["plan_id"],)).fetchone()
        conn.execute("UPDATE occurrences SET slot_local=?,title_snap=?,dose_snap=?,kind_snap=? WHERE id=?",
                     (slot, (plan["title"] if plan else ""), (plan["dose"] if plan else ""),
                      (plan["kind"] if plan else ""), r["id"]))
    # 同一 (plan_id, slot_local) 可能有历史重复（换时区跑过），保留状态最靠后的那条
    dups = conn.execute(
        "SELECT plan_id, slot_local, COUNT(*) c FROM occurrences GROUP BY plan_id, slot_local"
        " HAVING c > 1").fetchall()
    for d in dups:
        rows = conn.execute(
            "SELECT id FROM occurrences WHERE plan_id=? AND slot_local=?"
            " ORDER BY CASE state WHEN 'confirmed' THEN 0 WHEN 'missed' THEN 1 ELSE 2 END, updated_at",
            (d["plan_id"], d["slot_local"])).fetchall()
        for extra in rows[1:]:
            conn.execute("DELETE FROM occurrences WHERE id=?", (extra["id"],))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_occ_slot ON occurrences (plan_id, slot_local)")

    done = conn.execute("SELECT v FROM meta WHERE k='utc_migrated'").fetchone()
    if not done:
        for r in conn.execute("SELECT id, created_at FROM events WHERE created_at NOT LIKE '%Z%'").fetchall():
            dt = None
            for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    dt = datetime.strptime(r["created_at"], fmt).replace(tzinfo=tzinfo())
                    break
                except ValueError:
                    continue
            if dt:
                conn.execute("UPDATE events SET created_at=?, at_utc=? WHERE id=?",
                             (iso(dt), iso(dt), r["id"]))
        conn.execute("INSERT OR REPLACE INTO meta (k,v) VALUES ('utc_migrated', ?)", (iso(utc_now()),))

    for row in conn.execute("SELECT id,times,weekdays FROM plans").fetchall():
        nt = ",".join(normalize_times(row["times"]))
        nw = ",".join(str(x) for x in normalize_weekdays(row["weekdays"]))
        if nt != row["times"] or nw != row["weekdays"]:
            conn.execute("UPDATE plans SET times=?,weekdays=?,active=? WHERE id=?",
                         (nt, nw, 1 if nt else 0, row["id"]))


# 函数 init_db：建表 + 迁移 + 首次写入演示账号与示例计划
# 函数 apply_token_overrides：已存在的库也跟随环境变量换令牌（换令牌不用删库）
def apply_token_overrides(conn):
    pairs = (("u-elder", "elder_token", "pair_code"),
             ("u-family", "family_token", None),
             ("u-community", "community_token", None))
    for user_id, token_key, code_key in pairs:
        row = conn.execute("SELECT token, bind_code FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            continue
        token = CONFIG[token_key]
        # 值为演示默认值 = 调用方没给覆盖值（.env 丢了、或演练时 SKIP_ENV）：
        # 这时绝不能改库里的令牌，否则一个配置文件缺失就把线上令牌降级成公共默认值。
        if token == TOKEN_DEFAULTS[token_key]:
            continue
        code = CONFIG[code_key] if code_key else row["bind_code"]
        if row["token"] != token or (code_key and row["bind_code"] != code):
            conn.execute("UPDATE users SET token=?, bind_code=? WHERE id=?", (token, code, user_id))


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        migrate(conn)
        if conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]:
            apply_token_overrides(conn)      # 已有库：按环境变量对齐令牌
            return
        t = iso(utc_now())
        conn.executemany(
            "INSERT INTO users (id,name,role,token,bind_code,tz,created_at) VALUES (?,?,?,?,?,?,?)",
            [("u-elder", "张阿姨", "elder", CONFIG["elder_token"], CONFIG["pair_code"],
              CONFIG["tz"], t),
             ("u-family", "家属（女儿）", "family", CONFIG["family_token"], None,
              CONFIG["tz"], t),
             ("u-community", "社区网格员", "community", CONFIG["community_token"], None,
              CONFIG["tz"], t)],
        )
        conn.execute("INSERT INTO links (family_id,elder_id,can_edit,created_at) VALUES (?,?,?,?)",
                     ("u-family", "u-elder", 1, t))
        conn.execute("INSERT INTO links (family_id,elder_id,can_edit,created_at) VALUES (?,?,?,?)",
                     ("u-community", "u-elder", 0, t))
        seed_demo_plans(conn, t)


# 函数 seed_demo_plans：写入三条演示计划（首次建库与 --reset-data --seed 共用）
def seed_demo_plans(conn, t=None):
    t = t or iso(utc_now())
    conn.executemany(
        "INSERT INTO plans (id,user_id,title,kind,times,weekdays,rule,dose,note,active,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [("p-amlodipine", "u-elder", "苯磺酸氨氯地平 5mg", "medication", "08:00,20:00",
          "1,2,3,4,5,6,7", json.dumps({"kind": "daily"}), "1 片", "餐后", 1, t, t),
         ("p-metformin", "u-elder", "二甲双胍 0.5g", "medication", "12:30",
          "1,2,3,4,5,6,7", json.dumps({"kind": "mealOffset", "anchor": "lunch", "offset": 30}),
          "1 片", "随餐", 1, t, t),
         ("p-water", "u-elder", "喝水 200ml", "water", "10:00,15:30",
          "1,2,3,4,5,6,7", json.dumps({"kind": "daily"}), "200 ml", "", 1, t, t)],
    )


# 函数 reset_data：清空业务数据（账号、绑定、令牌保留），演示库重来不用删文件
def reset_data(reseed=False):
    """删除计划/实例/事件/记录/告警/待发队列，保留 users 与 links。

    用途：演示库跑几天后看板上全是 missed/inactivity（那是数据不是 bug），
    答辩或换场景前一条命令回到干净状态：`python server.py --reset-data --yes`。
    清完会给每位老人补一条 data_reset 事件，让「久未活动」从此刻重新计时
    （否则下一次 tick 立刻报「已经 500 多小时没有动静」，那是假警）。
    """
    biz = ("outbox", "alarms", "records", "events", "occurrences", "plans")
    v1 = ("v1_map", "v1_seq", "v1_rowseq", "v1_events")
    counts = {}
    with connect() as conn:
        for table in biz:
            counts[table] = conn.execute("SELECT COUNT(*) c FROM %s" % table).fetchone()["c"]
            conn.execute("DELETE FROM %s" % table)
        for table in v1:                     # 增量同步的游标表由 v1_adapter 建，可能还没建
            try:
                counts[table] = conn.execute("SELECT COUNT(*) c FROM %s" % table).fetchone()["c"]
                conn.execute("DELETE FROM %s" % table)
            except sqlite3.OperationalError:
                pass
        # 清完必须把「久未活动」的计时器一起归零：事件表空了以后 inactivity_check
        # 会退回用 users.created_at 当基准，一清完就报「已经 527.7 小时没有确认」。
        # 做法是给每位老人补一条 system 事件（action=data_reset），它只当计时起点，
        # 不计入统计、不改任何实例状态。
        stamp = iso(utc_now())
        for u in conn.execute("SELECT id FROM users WHERE role='elder'").fetchall():
            conn.execute(
                "INSERT OR IGNORE INTO events (event_id, occurrence_id, user_id, action, actor,"
                " source, payload, at_utc, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                ("reset:%s:%s" % (u["id"], stamp), "", u["id"], "data_reset", "system",
                 "admin", "{}", stamp, stamp))
        if reseed:
            seed_demo_plans(conn)
        conn.commit()
        left = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    print("已清空业务数据：%s" % "，".join("%s %d 条" % (k, v) for k, v in counts.items() if v))
    print("保留账号 %d 个（%s）" % (left, "并重建三条演示计划" if reseed else "计划表为空"))


# ================================================================ 账号与权限
def user_by_token(token):
    """先认演示账号的固定令牌，再认配对码换来的会话令牌（文档：token 是唯一凭据）。"""
    if not token:
        return None
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE token=?", (token,)).fetchone()
        if row:
            return dict(row)
        ses = conn.execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()
        if not ses:
            return None
        if parse_iso(ses["expires_at"]) and parse_iso(ses["expires_at"]) < utc_now():
            return None
        # 会话在用就自动顺延：手机端从来不调 /v1/pair/refresh，30 天一到直接 401
        # （2026-12-22 线上 11-22 配对的三条「家属-女儿」会话就这样过期了）。
        # 只续还有效的会话、且距上次续期（或创建）满 1 天才写一次；已过期的不复活，
        # 只能用配对码重新配对。固定令牌走上面的 users 分支，不经过这里。
        now = utc_now()
        last = parse_iso(ses["refreshed_at"] or "") or parse_iso(ses["created_at"] or "")
        if not last or now - last >= timedelta(days=1):
            conn.execute("UPDATE sessions SET expires_at=?, refreshed_at=? WHERE token=?",
                         (iso(now + timedelta(days=30)), iso(now), token))
            conn.commit()
        owner = conn.execute("SELECT * FROM users WHERE id=?", (ses["user_id"],)).fetchone()
    user = dict(owner) if owner else {"id": ses["user_id"], "name": "照护者", "role": "family",
                                      "bind_code": None, "tz": CONFIG["tz"]}
    user["token"] = token
    user["paired_elder"] = ses["elder_id"]
    user["session"] = True
    return user


# 函数 link_of：查家属与老人的绑定关系（越权判断的基础）
def link_of(viewer_id, elder_id):
    if viewer_id == elder_id:
        return {"can_edit": 1, "self": True}
    with connect() as conn:
        row = conn.execute("SELECT * FROM links WHERE family_id=? AND elder_id=?",
                           (viewer_id, elder_id)).fetchone()
    return dict(row) if row else None


# 函数 can_view：越权判断：能否查看目标老人的数据
def can_view(user, target):
    """会话令牌只能看自己配对的老人；演示账号按 links 表判定。"""
    if user.get("paired_elder"):
        return {"can_edit": 1, "from_session": True} if user["paired_elder"] == target else None
    return link_of(user["id"], target)


# ================================================================ 运维（同步日志 / 会话）
# 为什么要有 sync_log：真机联调时，"看板怎么没变" 和 "这条数据到底是不是手机报的"
# 是两件最容易扯皮的事。只记设备、路径、条数、游标、状态码，不记任何内容。
def sync_log_note(device, path, user_id, status, count=0, cursor="", ip="", note=""):
    """写一条同步日志；失败不影响业务（日志永远不该让请求失败）。"""
    try:
        with connect() as conn:
            conn.execute(
                "INSERT INTO sync_log (device,path,user_id,status,count,cursor,ip,note,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                ((device or "")[:64], (path or "")[:80], user_id or "", int(status or 0),
                 int(count or 0), str(cursor or "")[:64], (ip or "")[:64], (note or "")[:120],
                 iso(utc_now())))
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - 日志失败不能冒泡
        print("写同步日志失败：%s" % exc)


# 函数 sync_log_recent：取最近的同步日志（按可见老人的范围过滤）
def sync_log_recent(user_ids, limit=30):
    limit = max(1, min(int(limit), 200))
    users = [u for u in (user_ids or []) if u]
    with connect() as conn:
        if users:
            marks = ",".join("?" * len(users))
            rows = conn.execute(
                "SELECT * FROM sync_log WHERE user_id='' OR user_id IN (%s)"
                " ORDER BY id DESC LIMIT %d" % (marks, limit), tuple(users)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sync_log ORDER BY id DESC LIMIT %d" % limit).fetchall()
    out = []
    for r in rows:
        out.append({"device": r["device"], "path": r["path"], "user_id": r["user_id"],
                    "status": r["status"], "count": r["count"], "cursor": r["cursor"],
                    "ip": r["ip"], "note": r["note"],
                    "at": r["created_at"], "at_local": local_str(r["created_at"], "%m-%d %H:%M:%S")})
    return out


# 函数 prune_sync_log：只留最近 N 条，避免联调几天把库写大
def prune_sync_log(keep=2000):
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM sync_log").fetchone()["c"]
        if total <= keep:
            return 0
        conn.execute("DELETE FROM sync_log WHERE id <= (SELECT MAX(id) FROM sync_log) - ?", (keep,))
        conn.commit()
    return total - keep


def _mask_token(token):
    token = token or ""
    if len(token) <= 6:
        return token[:1] + "…"
    return token[:3] + "…" + token[-2:]


# 函数 list_sessions：列出某人当前有效的会话令牌（默认脱敏，只有自己当次用的那条标 current）
def list_sessions(user_id, current_token=""):
    with connect() as conn:
        rows = conn.execute(
            "SELECT token,elder_id,label,created_at,expires_at FROM sessions"
            " WHERE user_id=? ORDER BY created_at DESC", (user_id,)).fetchall()
    out = []
    for r in rows:
        # sid 是令牌的 sha1 前 12 位：页面上要能"下线这一台"，但绝不能把完整令牌发给前端。
        # 只露 sid，服务端收到 sid 后自己重算比对，前端拿不到任何可用的令牌。
        sid = hashlib.sha1((r["token"] or "").encode("utf-8")).hexdigest()[:12]
        out.append({"sid": sid, "token": _mask_token(r["token"]), "elder_id": r["elder_id"],
                    "label": r["label"], "created_at": r["created_at"],
                    "expires_at": r["expires_at"],
                    "created_local": local_str(r["created_at"], "%m-%d %H:%M"),
                    "expires_local": local_str(r["expires_at"], "%Y-%m-%d %H:%M"),
                    "current": bool(current_token) and r["token"] == current_token,
                    "expired": bool(parse_iso(r["expires_at"])) and parse_iso(r["expires_at"]) < utc_now()})
    return out


# 函数 revoke_sessions：下线会话——all=True 时清掉除当前这条以外的全部（令牌泄露时用）
def revoke_sessions(user_id, token="", keep_current="", sid=""):
    with connect() as conn:
        if sid:
            # 按 sid 下线单台：只在自己名下的会话里找，找不到就如实回 0
            rows = conn.execute("SELECT token FROM sessions WHERE user_id=?", (user_id,)).fetchall()
            hits = [r["token"] for r in rows
                    if hashlib.sha1((r["token"] or "").encode("utf-8")).hexdigest()[:12] == sid]
            if not hits:
                return {"revoked": 0, "scope": "sid"}
            marks = ",".join("?" * len(hits))
            cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND token IN (%s)" % marks,
                               tuple([user_id] + hits))
            conn.commit()
            return {"revoked": cur.rowcount, "scope": "sid"}
        if token:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND token=?", (user_id, token))
            conn.commit()
            return {"revoked": cur.rowcount, "scope": "one"}
        if keep_current:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=? AND token<>?",
                               (user_id, keep_current))
        else:
            cur = conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()
    return {"revoked": cur.rowcount, "scope": "others" if keep_current else "all"}


# 函数 purge_sessions：清掉过期会话与僵尸会话
def purge_sessions(keep_days=90, now=None):
    """会话表只增不减的话，换一次手机就多一条，云端实测两个月攒了 21 条，
    看板「设备会话」一屏全是测试残留。两条规则：
    - 已经过期（expires_at 早于现在）的：本来就用不了，直接删；
    - 超过 keep_days 天没续期过的：判据是 refreshed_at（老库没有这列时为 created_at）。
      不能只看 created_at —— 滑动续期只改 expires_at，一台续了一年、天天在用的设备
      created_at 依然很旧，按 created_at 判会把它当僵尸删掉（本轮自查发现的 bug）。
    固定令牌（users.token）不在 sessions 表里，不受影响。
    """
    now = now or utc_now()
    keep_days = max(1, int(keep_days))
    horizon = iso(now - timedelta(days=keep_days))
    with connect() as conn:
        expired = conn.execute("DELETE FROM sessions WHERE expires_at<>'' AND expires_at<?",
                               (iso(now),)).rowcount
        stale = conn.execute(
            "DELETE FROM sessions WHERE expires_at>=? AND COALESCE(NULLIF(refreshed_at,''), created_at)<?",
            (iso(now), horizon)).rowcount
        conn.commit()
        left = conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
    return {"expired": expired, "stale": stale, "left": left}


# 函数 renew_sessions：管理员一键把全部配对会话顺延 N 天（含已过期的）
def renew_sessions(days=30, now=None):
    """把 sessions 表里所有配对会话的有效期推到 now+days 天，并写 refreshed_at。

    背景：手机端从不调 /v1/pair/refresh，2026-12-22 11-22 配对的 5 条会话过期。
    1.4.1 起有效会话每用一次自动顺延（过期的不复活）；这个命令是给管理员救回
    端上还存着令牌的旧会话用的，一次性把全部会话（含已过期）续上。固定令牌
    （users.token）本来就不在 sessions 表里、不会过期，不受影响。
    """
    now = now or utc_now()
    days = max(1, int(days))
    exp = iso(now + timedelta(days=days))
    now_s = iso(now)
    with connect() as conn:
        was_expired = conn.execute("SELECT COUNT(*) c FROM sessions WHERE expires_at<>'' AND expires_at<?",
                                   (now_s,)).fetchone()["c"]
        renewed = conn.execute("UPDATE sessions SET expires_at=?, refreshed_at=?", (exp, now_s)).rowcount
        conn.commit()
        left = conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
    return {"renewed": renewed, "was_expired": was_expired, "days": days, "expires_at": exp, "left": left}


# 函数 purge_companion：按天归档超过保留期就删（隐私上"不无限留"）
def purge_companion(keep_days=90, now=None):
    """companion_days 一天一行，长期不清理等于把老人每天说过的话无限攒着。
    保留 keep_days 个自然日（含今天）：--keep-days 1 只留今天，90 就留最近 90 天。
    最新快照表 companion_snapshots 不动 —— 它只有一份，删了看板上就什么都没有了。
    """
    keep_days = max(1, int(keep_days))
    horizon_day = ((now or utc_now()) - timedelta(days=keep_days - 1)).astimezone(tzinfo()).strftime("%Y-%m-%d")
    with connect() as conn:
        # 升级途中可能还没建表，别让清理把启动带崩
        if not conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='companion_days'").fetchone():
            return {"deleted": 0, "left": 0, "keep_days": keep_days, "horizon": horizon_day}
        deleted = conn.execute("DELETE FROM companion_days WHERE day < ?", (horizon_day,)).rowcount
        conn.commit()
        left = conn.execute("SELECT COUNT(*) c FROM companion_days").fetchone()["c"]
    return {"deleted": deleted, "left": left, "keep_days": keep_days, "horizon": horizon_day}


# ================================================================ 规则展开（七种）
def rule_of(plan):
    raw = plan["rule"] if isinstance(plan, dict) else plan["rule"]
    if raw:
        try:
            return json.loads(raw)
        except ValueError:
            pass
    wd = plan["weekdays"] if isinstance(plan, dict) else plan["weekdays"]
    return {"kind": "weekly" if wd != "1,2,3,4,5,6,7" else "daily"}


# 函数 plan_times：取计划的提醒时刻列表（已归一成 HH:MM）
def plan_times(plan):
    return normalize_times(plan["times"])


# 函数 slots_on：某天某计划应产生的全部提醒时刻（含餐前偏移、间隔/每周/一次性规则）
# 函数 paused_dt：plans.paused_until → 本地时区 datetime
# 支持 'YYYY-MM-DD HH:MM'（精确到分钟）和 'YYYY-MM-DD'（老数据，按当天 23:59 算）
def paused_dt(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        try:
            dt = datetime.strptime(raw[:10], "%Y-%m-%d").replace(hour=23, minute=59)
        except ValueError:
            return None
    return dt.replace(tzinfo=tzinfo())


def slots_on(plan, day):
    # 分钟级暂停：只保留严格晚于 paused_until 的槽位（更早的当天槽位不再生成）
    slots = _slots_on_raw(plan, day)
    paused = paused_dt(plan["paused_until"])
    if not paused:
        return slots
    keep = []
    for hm in slots:
        try:
            hh, mm = str(hm).split(":")[:2]
            slot = datetime(day.year, day.month, day.day, int(hh), int(mm), tzinfo=tzinfo())
        except (TypeError, ValueError):
            keep.append(hm)
            continue
        if slot > paused:
            keep.append(hm)
    return keep


def _slots_on_raw(plan, day):
    rule = rule_of(plan)
    kind = rule.get("kind", "daily")
    times = plan_times(plan)
    if kind == "weekly":
        return times if day.isoweekday() in normalize_weekdays(plan["weekdays"]) else []
    if kind == "interval":
        start = (rule.get("start") or "")[:10]
        n = max(1, int(rule.get("n", 2)))
        if not start:
            return times
        try:
            s = datetime.strptime(start, "%Y-%m-%d").date()
        except ValueError:
            return times
        return times if (day - s).days % n == 0 else []
    if kind == "monthly":
        return times if day.day == int(rule.get("day", 1)) else []
    if kind == "course":
        start = (rule.get("start") or "")[:10]
        days = int(rule.get("days", 7))
        try:
            s = datetime.strptime(start, "%Y-%m-%d").date()
        except ValueError:
            return times
        return times if 0 <= (day - s).days < days else []
    if kind == "once":
        return times if day.isoformat() == (rule.get("date") or "")[:10] else []
    if kind == "mealOffset":
        return []
    return times


# 函数 meal_slots：就餐相关提醒（餐前 30 分钟等）的时刻计算
def meal_slots(plan, day):
    """餐前/餐后：按当天第一条饮食记录推算（文档的“相对一餐的偏移”）"""
    rule = rule_of(plan)
    if rule.get("kind") != "mealOffset":
        return []
    offset = int(rule.get("offset", 30))
    with connect() as conn:
        row = conn.execute(
            "SELECT occurred_at FROM records WHERE user_id=? AND type='diet' AND deleted=0"
            " AND superseded_by='' AND occurred_at LIKE ? ORDER BY occurred_at LIMIT 1",
            (plan["user_id"], day.isoformat() + "%")).fetchone()
    if not row:
        return plan_times(plan) if offset <= 0 else []
    base = datetime.strptime(row["occurred_at"][:16], "%Y-%m-%d %H:%M")
    return [(base + timedelta(minutes=offset)).strftime("%H:%M")]


# ================================================================ 实例物化
def occ_id(plan_id, slot_local):
    """实例身份 = 计划 + 本地墙钟（不是 UTC 时刻）。

    这样换时区时同一条提醒还是同一行（只重算 due_at），不会凭空多出一条。
    """
    ns = uuid.UUID("0a2f7d59-5c3e-4f0a-9a6e-3d1c8b2e4f61")
    return str(uuid.uuid5(ns, "%s|%s" % (plan_id, slot_local)))


def ensure_occurrences(user_id, day_from, day_to, conn=None):
    """把 [day_from, day_to] 的实例落表；幂等由 UNIQUE(plan_id, due_at) 保证。"""
    own = conn is None
    conn = conn or connect()
    created = 0
    try:
        plans = conn.execute("SELECT * FROM plans WHERE user_id=? AND active=1", (user_id,)).fetchall()
        d = day_from
        while d <= day_to:
            for raw in plans:
                plan = dict(raw)
                plan_created = (plan["created_at"] or "")[:10]
                if plan_created and d.isoformat() < plan_created:
                    continue
                for hhmm in slots_on(plan, d) + meal_slots(plan, d):
                    hh, mm = [int(x) for x in hhmm.split(":")]
                    slot_local = "%s %02d:%02d" % (d.isoformat(), hh, mm)
                    local_due = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tzinfo())
                    due_utc = iso(local_due)
                    oid = occ_id(plan["id"], slot_local)
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO occurrences (id,user_id,plan_id,slot_local,due_at,"
                        "title_snap,dose_snap,kind_snap,state,created_at,updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?, 'pending', ?, ?)",
                        (oid, user_id, plan["id"], slot_local, due_utc,
                         plan["title"], plan["dose"], plan["kind"], iso(utc_now()), iso(utc_now())))
                    created += cur.rowcount
                    if cur.rowcount == 0:
                        # 已存在：时区/规则改了（比如 DST）就重算到期时刻，身份不变
                        conn.execute(
                            "UPDATE occurrences SET due_at=? WHERE plan_id=? AND slot_local=?"
                            " AND due_at<>? AND state='pending'",
                            (due_utc, plan["id"], slot_local, due_utc))
            d += timedelta(days=1)
    finally:
        if own:
            conn.commit()   # 自开连接必须显式提交，否则 close() 会回滚
            conn.close()
    return created


class DiskFull(RuntimeError):
    """磁盘剩余空间低于水位时抛出，接口层转 507。"""


# 函数 ensure_disk：磁盘剩余空间检查：低于阈值返回 507，避免写坏数据库
def ensure_disk():
    try:
        free_mb = shutil.disk_usage(os.path.dirname(DB_PATH) or ".").free / (1024 * 1024)
    except OSError:
        return
    if free_mb < CONFIG["disk_min_mb"]:
        raise DiskFull("磁盘剩余 %.0f MB，低于水位 %d MB，已停止写入" % (free_mb, CONFIG["disk_min_mb"]))


_pair_hits = {}


# 函数 pair_rate_limited：配对接口限速（按 IP，每分钟若干次）
def pair_rate_limited(ip):
    """每地址每分钟最多 CONFIG["pair_per_min"] 次配对尝试。"""
    now = time.time()
    with _lock:
        hits = [t for t in _pair_hits.get(ip, []) if now - t < 60]
        if len(hits) >= CONFIG["pair_per_min"]:
            _pair_hits[ip] = hits
            return True
        hits.append(now)
        _pair_hits[ip] = hits
        return False


# 函数 occ_row：按实例 id 取一行，不存在返回 None
def occ_row(conn, oid):
    row = conn.execute("SELECT * FROM occurrences WHERE id=?", (oid,)).fetchone()
    return dict(row) if row else None


# ================================================================ 唯一状态入口
# 函数 transition：唯一允许改 occurrences.state 的函数（文档 4.2.5）。
# 合法动作白名单：不在表里的动作一律 422，避免随便一个字符串就写进事件流。
ACTIONS = {"confirmed", "missed", "snoozed", "notified", "escalated", "reopen", "undo"}


def transition(oid, action, actor="", source="app", client_ts="", payload=None, conn=None,
               silent=False):
    """唯一允许改 occurrences.state 的函数（文档 4.2.5）。"""
    own = conn is None
    conn = conn or connect()
    try:
        ensure_disk()
        with _lock:
            occ = occ_row(conn, oid)
            if not occ:
                raise LookupError("实例不存在")
            # 契约 409：终态不能被"降级"改回去。
            # 之前只拦 confirmed + {missed,snoozed}，于是调度器读到"确认前的快照"也能把已确认的实例
            # 改回 notified/escalated，最后判 missed——用户按了确认却收到"未确认"告警。
            # 例外：missed → confirmed 是允许的（老人事后补按"我吃了"，属于纠正而不是降级）。
            if occ["state"] == "confirmed" and action not in ("confirmed", "reopen", "undo"):
                raise ChildProcessError("该实例已确认，不能再记为 %s" % action)
            if occ["state"] == "missed" and action in ("notified", "escalated"):
                raise ChildProcessError("该实例已记未确认，不能再改回 %s" % action)
            if action not in ACTIONS:
                raise ValueError("未知动作：%s" % action)
            now = utc_now()
            payload = payload or {}
            event_id = (payload.get("event_id") if isinstance(payload, dict) else "") or str(
                uuid.uuid5(uuid.UUID("7c1e5b93-2f47-4d18-8a63-59f0c2b7e14d"),
                           "%s|%s|%s" % (oid, action, client_ts or iso(now))))

            # 先算迁移结果再写事件：payload 里要带上迁移前后状态（文档 4.2.5「单查询可解释」）
            prev_state = occ["state"]
            state, level = prev_state, occ["level"]
            snooze_count = occ["snooze_count"]
            notified_at, confirmed_at, missed_at = occ["notified_at"], occ["confirmed_at"], occ["missed_at"]
            reason = action

            if action == "confirmed":
                state, confirmed_at = "confirmed", iso(now)
            elif action == "missed":
                state, missed_at, level = "missed", iso(now), 3
            elif action == "snoozed":
                if snooze_count >= CONFIG["snooze_max"]:
                    state, missed_at, level = "missed", iso(now), 3
                    reason = "snooze_limit"
                else:
                    snooze_count += 1
                    state = "snoozed"
            elif action == "notified":
                state = "notified"
                notified_at = notified_at or iso(now)
                level = max(level, 1)
            elif action == "escalated":
                state, level = "escalated", max(level, 2)
            elif action in ("reopen", "undo"):
                # 第 5 步：只允许撤销「刚刚」的确认，过窗口就是 409
                last = conn.execute(
                    "SELECT at_utc FROM events WHERE occurrence_id=? AND action='confirmed'"
                    " ORDER BY id DESC LIMIT 1", (oid,)).fetchone()
                if not last:
                    raise ValueError("这条没有可撤销的确认")
                if minutes_since(last["at_utc"], now) * 60 > CONFIG["undo_seconds"]:
                    raise TimeoutError("撤销窗口已过（%d 秒）" % CONFIG["undo_seconds"])
                state, level = "pending", 0
                confirmed_at = ""

            merge = dict(payload)
            merge.update({"client_ts": client_ts, "prev_state": prev_state, "new_state": state,
                          "level": level, "reason": reason})

            cur = conn.execute(
                "INSERT OR IGNORE INTO events (event_id,occurrence_id,user_id,action,actor,source,"
                "payload,at_utc,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (event_id, oid, occ["user_id"], action, actor or "", source,
                 json.dumps(merge, ensure_ascii=False), iso(now), iso(now)))
            if cur.rowcount == 0:
                return {"event": {"event_id": event_id, "occurrence_id": oid, "action": action,
                                  "actor": actor or "", "source": source, "at": iso(now),
                                  "duplicate": True},
                        "event_id": event_id, "duplicate": True, "state": prev_state,
                        "snooze_count": occ["snooze_count"]}

            conn.execute(
                "UPDATE occurrences SET state=?,level=?,snooze_count=?,notified_at=?,confirmed_at=?,"
                "missed_at=?,updated_at=? WHERE id=?",
                (state, level, snooze_count, notified_at, confirmed_at, missed_at, iso(now), oid))
            # 手机增量同步靠 v1_rowseq 的序号：状态一变就给这行新序号。
            # 不 bump 的话，家属在网页确认、调度器升级/missed 这些"服务端发起"的变化，
            # 手机带 ?since= 永远拉不到，老人端一直显示旧状态。
            try:
                v1_adapter.row_seq(conn, "occurrence", oid, bump=True)
            except Exception:
                pass

            publish("home/reminder/%s/state" % occ["user_id"],
                    {"user_id": occ["user_id"], "occurrence": oid, "plan_id": occ["plan_id"],
                     "due_at": occ["due_at"], "action": action, "state": state,
                     "actor": actor, "event_id": event_id}, conn)

            if action == "confirmed":
                _ack_open_alarms(conn, oid)
            # silent=True 用于"补建"的实例：计划是 15:47 建的，档位是当天 08:00，
            # 用户从没收到过这条提醒，再给他家属打一条 level 3「未确认」只会刷屏。
            if state in ("missed", "escalated") and not silent:
                row = conn.execute("SELECT title FROM plans WHERE id=?", (occ["plan_id"],)).fetchone()
                title = row["title"] if row else occ["plan_id"]
                msg = ("未确认：" if state == "missed" else "仍未确认，已升级：") + \
                      "%s %s" % (title, local_str(occ["due_at"], "%H:%M"))
                _alarm_once(conn, occ["user_id"], "missed" if state == "missed" else "escalated",
                            level, oid, msg)

            result = {"event": {"event_id": event_id, "occurrence_id": oid, "action": action,
                                 "actor": actor or "", "source": source, "at": iso(now),
                                 "prev_state": prev_state, "new_state": state, "level": level},
                      "event_id": event_id, "duplicate": False, "state": state,
                      "level": level, "snooze_count": snooze_count}
            # 提交放在锁内：放锁外时调度器线程可能读到未提交的旧状态，再把用户的确认覆盖成 missed
            if own:
                conn.commit()
        return result
    except Exception:
        if own:
            conn.rollback()
        raise
    finally:
        if own:
            conn.close()


# 函数 _alarm_once：同一实例的同级告警只发一次，避免刷屏
def _alarm_once(conn, user_id, kind, level, oid, message):
    if oid:
        dup = conn.execute("SELECT 1 FROM alarms WHERE occurrence=? AND kind=? AND level=? LIMIT 1",
                           (oid, kind, level)).fetchone()
        if dup:
            return None
    aid = "a-" + uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO alarms (id,user_id,kind,level,occurrence,message,created_at)"
                 " VALUES (?,?,?,?,?,?,?)",
                 (aid, user_id, kind, level, oid, message, iso(utc_now())))
    publish("home/alarm/%s" % user_id,
            {"user_id": user_id, "id": aid, "kind": kind, "level": level,
             "occurrence": oid, "message": message}, conn)
    try:
        notify(kind, message, {"user_id": user_id, "alarm": aid, "level": level})
    except Exception:
        pass
    return aid


# 函数 _ack_open_alarms：把该实例所有未处理告警标记为已处理
def _ack_open_alarms(conn, oid):
    conn.execute("UPDATE alarms SET acked_at=? WHERE occurrence=? AND acked_at=''",
                 (iso(utc_now()), oid))


# 函数 publish：把事件写进 outbox（MQTT 桥和长轮询从这里取）
# 待发队列的进程内计数：重启归零，metrics 里给运维看"一共丢了多少条"
OUTBOX_STATS = {"dropped": 0}


def publish(topic, payload, conn=None):
    """所有对外事件的唯一出口：本地写 outbox，云模式换成 MQTT/Webhook 即可。"""
    own = conn is None
    conn = conn or connect()
    try:
        conn.execute("INSERT INTO outbox (topic,payload,created_at) VALUES (?,?,?)",
                     (topic, json.dumps(payload, ensure_ascii=False), iso(utc_now())))
        cap = int(CONFIG.get("outbox_max") or 0)
        if cap > 0:
            n = conn.execute("SELECT COUNT(*) FROM outbox WHERE delivered_at=''").fetchone()[0]
            if n > cap:
                over = n - cap
                conn.execute("DELETE FROM outbox WHERE id IN ("
                             "SELECT id FROM outbox WHERE delivered_at='' ORDER BY id LIMIT ?)", (over,))
                with _lock:
                    OUTBOX_STATS["dropped"] += over
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()


# 函数 sos：呼救：建告警 + 立即推给家属端（<1 秒到达）
def sos(user_id, actor, note="", device=""):
    """第 6 步：老人长按呼救 → level 3 告警 + 推给家属/社区（走同一个 outbox）。"""
    msg = "呼救：%s" % (note or "老人按下了呼救键")
    if device:
        msg += "（设备 %s）" % device
    with connect() as conn:
        aid = _alarm_once(conn, user_id, "sos", 3, "", msg)
        family = [r["family_id"] for r in conn.execute(
            "SELECT family_id FROM links WHERE elder_id=? ORDER BY created_at", (user_id,)).fetchall()]
        if aid is None:
            row = conn.execute("SELECT id FROM alarms WHERE user_id=? AND kind='sos'"
                               " ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
            aid = row["id"] if row else ""
    return {"id": aid, "kind": "sos", "level": 3, "notified": family,
            "at": iso(utc_now()), "message": msg}


# 函数 ingest_presence：传感器上报有人/无人，写事件并影响久未活动判断
def ingest_presence(user_id, present=True, source="sensor"):
    """第 8 步接口层：屋里有没有人。presence 事件会自动压制「没动静」告警。"""
    stamp = iso(utc_now())
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO events (event_id,occurrence_id,user_id,action,actor,source,"
            "payload,at_utc,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            # event_id 里带上 present 与 source：iso() 只到秒，若只用「用户+时间」，
            # 同一秒内先报「有人」再报「无人」会被当重复丢掉，久未活动判断就用了错的状态。
            ("presence:%s:%s:%s:%s" % (user_id, "1" if present else "0", source, stamp),
             "", user_id, "presence", source, "sensor",
             json.dumps({"present": bool(present)}, ensure_ascii=False), stamp, stamp))
    # 回显必须用 /seen 这个子 topic：bridge 订阅的是 home/sensor/presence，
    # 如果回显也发到同一个 topic，桥会把服务端刚写进去的 presence 再 POST 一遍，形成无限回环。
    publish("home/sensor/presence/seen",
            {"user_id": user_id, "present": bool(present), "source": source})
    return {"user_id": user_id, "present": bool(present), "source": source, "at": iso(utc_now())}


# 函数 inactivity_check：长时间无互动且无传感器活动 → 通知家属
def inactivity_check(now=None):
    """第 6 步：太久没动静也报警（多久算久可配）。"""
    now = now or utc_now()
    hours = CONFIG["inactivity_hours"]
    if hours <= 0:
        return 0
    fired = 0
    with connect() as conn:
        elders = [dict(r) for r in conn.execute(
            "SELECT id, created_at FROM users WHERE role='elder'").fetchall()]
        for u in elders:
            uid = u["id"]
            # 只算「人做的动作」：调度器自己写的 notified/escalated/missed 事件不是老人有动静，
            # 否则每响一次提醒就把计时器清零，老人整天不按也会显示「刚有活动」，告警永远不发。
            # presence 也要分两种：雷达报「有人」算动静，报「无人」不能算——人都走了还清零计时器，
            # 恰恰会和「独居老人半天没动静要报警」的立意相反。
            last_ev = None
            for row in conn.execute(
                    "SELECT at_utc, action, payload FROM events WHERE user_id=?"
                    " AND actor<>'' AND actor<>'scheduler' ORDER BY id DESC LIMIT 200", (uid,)):
                if row["action"] == "presence" and '"present": true' not in (row["payload"] or ""):
                    continue
                last_ev = (row["at_utc"],)
                break
            last_rec = conn.execute("SELECT created_at FROM records WHERE user_id=?"
                                   " ORDER BY created_at DESC LIMIT 1", (uid,)).fetchone()
            stamps = [r[0] for r in (last_ev, last_rec) if r and r[0]]
            # 从没动过的账号：从开户时间算起，而不是当成「刚有活动」直接跳过
            last = max(stamps) if stamps else (u["created_at"] or None)
            if last is None:
                continue
            if minutes_since(last, now) < hours * 60:
                continue
            dup = conn.execute("SELECT 1 FROM alarms WHERE user_id=? AND kind='inactivity'"
                               " AND created_at>=? LIMIT 1",
                               (uid, iso(now - timedelta(hours=hours)))).fetchone()
            if dup:
                continue
            _alarm_once(conn, uid, "inactivity", 2, "",
                        "已经 %.1f 小时没有确认或记录，请确认老人情况" % (minutes_since(last, now) / 60))
            fired += 1
    return fired


# 函数 notify：外部通知通道（Webhook），未配置时如实报 409
def notify(kind, message, meta=None):
    """第 6 步：告警发出去。配了 CAREMATE_WEBHOOK_URL 就真发一次 HTTP POST（短信网关/钉钉/自建都行）。"""
    url = CONFIG["webhook_url"]
    if not url:
        return {"sent": False, "reason": "未配置 CAREMATE_WEBHOOK_URL（演示可指向任意收件端点）"}
    body = json.dumps({"kind": kind, "message": message, **(meta or {})}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return {"sent": True, "status": resp.status, "url": url}
    except Exception as exc:  # noqa: BLE001
        return {"sent": False, "reason": str(exc), "url": url}


# 函数 raise_alarm：生成一条告警：写库 + 入 outbox + 触发通知
def raise_alarm(user_id, kind, level, occurrence, message):
    with connect() as conn:
        return _alarm_once(conn, user_id, kind, level, occurrence, message)


# ================================================================ 调度器（文档 4.2.3）
# 函数 scheduler_tick：每 30 秒扫一次到期实例——到点置 notified，迟到 THRESHOLD_1 置 escalated（通知家属），迟到 THRESHOLD_2 再发一条 level 3 告警，迟到 THRESHOLD_3 置 missed；只有它能在无人操作时改状态
OUTBOX_KEEP = 2000
# 小时级巡检（作息告警、过期会话清理）上次执行的时间戳，monotonic 秒
_OPS_LAST = [0.0]


def _prune_outbox(conn):
    """outbox 只有接了 MQTT 订阅者才有人消费。没接的时候它只涨不清——实测两周
    516 行、316 行永远发不出去，/api/v1/outbox 也跟着越回越大。这里只保留最近
    OUTBOX_KEEP 行给终端回放，更早的按时间删掉。"""
    total = conn.execute("SELECT COUNT(*) c FROM outbox").fetchone()["c"]
    if total > OUTBOX_KEEP:
        conn.execute(
            "DELETE FROM outbox WHERE id NOT IN "
            "(SELECT id FROM outbox ORDER BY id DESC LIMIT ?)", (OUTBOX_KEEP,))
        return total - OUTBOX_KEEP
    return 0


def scheduler_tick(now=None):
    now = now or utc_now()
    stats = {"scanned": 0, "notified": 0, "escalated": 0, "missed": 0}
    with connect() as conn:
        pruned = _prune_outbox(conn)
        if pruned:
            stats["outbox_pruned"] = pruned
        users = [r["id"] for r in conn.execute("SELECT id FROM users WHERE role='elder'").fetchall()]
        local_today = now.astimezone(tzinfo()).date()
        for uid in users:
            # 单个老人/单条坏计划出错不能拖垮整个调度器：以前没有 try，
            # 一条 rule 写坏的记录会让每个 tick 都在同一处抛异常，所有人的提醒全部停摆。
            try:
                ensure_occurrences(uid, local_today - timedelta(days=1), local_today + timedelta(days=1), conn)
            except Exception as exc:  # noqa: BLE001
                print("[scheduler] 老人 %s 物化实例出错，跳过：%s" % (uid, exc))
        # 暂停/停用的计划不该再提醒：已物化的 pending 实例也要跟着停
        # 暂停判断放到 Python 里做：paused_until 可能是日期也可能精确到分钟，
        # 用 substr(...,1,10) 比会把"暂停到今天下午 3 点"误判成"暂停整天"。
        rows = conn.execute(
            "SELECT o.*, p.paused_until AS plan_paused FROM occurrences o"
            " JOIN plans p ON p.id=o.plan_id"
            " WHERE o.state IN ('pending','notified','escalated','snoozed') AND p.active=1").fetchall()
    local_now = now.astimezone(tzinfo())
    for row in rows:
        paused = paused_dt(row["plan_paused"] if "plan_paused" in row.keys() else "")
        if paused and paused >= local_now:
            stats["paused_skipped"] = stats.get("paused_skipped", 0) + 1
            continue
        stats["scanned"] += 1
        try:
            late = minutes_since(row["due_at"], now)
            if late < 0:
                continue
            if row["state"] == "snoozed":
                if minutes_since(row["updated_at"], now) >= CONFIG["snooze_gap"]:
                    transition(row["id"], "notified", actor="scheduler", source="scheduler")
                    stats["notified"] += 1
                continue
            # 升级链（三档，阈值为 2/5/15 分钟，可用环境变量覆盖）：
            #   到点            → notified（本机提醒）
            #   迟到 th1 分钟   → escalated（通知家属，告警 level 2）
            #   迟到 th2 分钟   → 再提醒家属一次（告警 level 3，状态仍是 escalated）
            #   迟到 th3 分钟   → missed（记未确认）
            # 补建实例（backfill）：计划建好之前就过去很长一段时间的时间点。
            # 判据：这条实例从没被通知过（notified_at 为空）+ 建得比到点还晚 +
            # 已经迟到超过两倍升级窗口（th3*2 = 30 分钟，且不超过 30 分钟下限）。
            # 命中就直接静默记「未确认」：不 notify、不 escalate、不打告警。
            # 以前这里走完整升级链，老人下午新加一条早上 8 点的药，家属立刻收到一串
            # level 3「未确认」；而"刚过点十几分钟"的积压仍按正常升级链走，
            # 这样验收里的 1/6/16 分钟三条档位行为不变。
            backfill_gap = max(CONFIG["th3"] * 2, 30)
            if (not row["notified_at"] and row["created_at"] > row["due_at"]
                    and late >= backfill_gap):
                if row["state"] != "missed":
                    transition(row["id"], "missed", actor="scheduler", source="scheduler", silent=True)
                    stats["missed"] += 1
                continue
            if not row["notified_at"]:
                transition(row["id"], "notified", actor="scheduler", source="scheduler")
                stats["notified"] += 1
                row = dict(row)
                row["notified_at"] = iso(now)
            if late >= CONFIG["th3"]:
                if row["state"] != "missed":
                    transition(row["id"], "missed", actor="scheduler", source="scheduler")
                    stats["missed"] += 1
            else:
                if late >= CONFIG["th1"] and row["state"] not in ("escalated", "missed", "confirmed"):
                    transition(row["id"], "escalated", actor="scheduler", source="scheduler")
                    stats["escalated"] += 1
                    row = dict(row)
                    row["state"] = "escalated"
                # th2：第二次提醒家属（只发告警，不改状态；_alarm_once 按 kind+occurrence+level 去重）
                if late >= CONFIG["th2"] and row["state"] == "escalated":
                    aid = raise_alarm(row["user_id"], "escalated", 3, row["id"],
                                      "仍未确认：%s（已过 %d 分钟）" % (row["title_snap"] or "", int(late)))
                    if aid:
                        stats["escalated"] += 1
        except Exception as exc:  # noqa: BLE001
            print("[scheduler] 实例 %s 处理出错，跳过：%s" % (row["id"], exc))
    try:
        stats["inactivity"] = inactivity_check(now)
    except Exception as exc:  # noqa: BLE001
        print("[scheduler] 无动静检查出错：%s" % exc)
    # 小时级巡检：作息异常按「整天」判，每 30 秒算一遍纯属浪费（每个老人都要扫一遍记录表）；
    # 过期会话清理同样只需要小时级精度。第一次 tick 就会跑一次（_OPS_LAST 从 0 开始）。
    if time.monotonic() - _OPS_LAST[0] >= 3600:
        _OPS_LAST[0] = time.monotonic()
        try:
            stats["routine"] = routine_check(now)
        except Exception as exc:  # noqa: BLE001
            print("[scheduler] 作息检查出错：%s" % exc)
        try:
            stats["sessions_purged"] = purge_sessions()
        except Exception as exc:  # noqa: BLE001
            print("[scheduler] 过期会话清理出错：%s" % exc)
    return stats


# 函数 scheduler_loop：后台调度线程，按 TICK 周期跑 scheduler_tick
def scheduler_loop(stop_evt):
    print("[scheduler] 每 %d 秒扫描一次到期实例（阈值 %d/%d/%d 分钟）"
          % (TICK, CONFIG["th1"], CONFIG["th2"], CONFIG["th3"]))
    while not stop_evt.is_set():
        try:
            s = scheduler_tick()
            try:
                with connect() as conn:
                    conn.execute("INSERT OR REPLACE INTO meta (k,v) VALUES ('last_tick', ?)",
                                 (json.dumps({"at": iso(utc_now()), **s}, ensure_ascii=False),))
                    conn.execute("INSERT OR REPLACE INTO meta (k,v) VALUES ('tick_interval', ?)",
                                 (str(TICK),))
            except Exception:
                pass
            if any(s[k] for k in ("notified", "escalated", "missed")):
                print("[scheduler] 扫描 %d 条 → 通知 %d / 升级 %d / 未确认 %d"
                      % (s["scanned"], s["notified"], s["escalated"], s["missed"]))
        except Exception as exc:  # noqa: BLE001
            print("[scheduler] 出错：%s" % exc)
        stop_evt.wait(TICK)


# ================================================================ 查询
def occ_view(row, conn=None):
    row = dict(row) if not isinstance(row, dict) else row
    plan = None
    if conn is not None:
        # 连计划一起查：一是老实例没快照时补标题等字段，二是看板要知道计划是不是已经删了/停用了
        p = conn.execute("SELECT title,kind,dose,note,active FROM plans WHERE id=?", (row["plan_id"],)).fetchone()
        plan = dict(p) if p else None
    due_local = local_dt(row["due_at"])
    return {
        "id": row["id"], "occurrence": row["id"], "plan_id": row["plan_id"],
        "title": row.get("title_snap") or (plan or {}).get("title", row["plan_id"]),
        "kind": row.get("kind_snap") or (plan or {}).get("kind", ""),
        "dose": row.get("dose_snap") or (plan or {}).get("dose", ""),
        "slot_local": row.get("slot_local") or local_str(row["due_at"]),
        "due_at_utc": row["due_at"],
        "due_at_local": local_str(row["due_at"]),
        "slot": local_str(row["due_at"]),          # 兼容旧前端
        "time_local": due_local.strftime("%H:%M") if due_local else "",
        "date_local": due_local.strftime("%Y-%m-%d") if due_local else "",
        "state": row["state"], "level": row["level"],
        "plan_deleted": bool(plan is not None and not plan.get("active", 1)),
        "snooze_count": row["snooze_count"],
        "snoozes": row["snooze_count"],            # 兼容旧前端
        "snooze_left": max(0, CONFIG["snooze_max"] - row["snooze_count"]),
        "late_min": int(max(0, minutes_since(row["due_at"]))),
        "notified_at": row["notified_at"],
        "notified_local": local_str(row["notified_at"], "%H:%M"),
        "confirmed_at": row["confirmed_at"],
        "missed_at": row["missed_at"],
    }


# 函数 occurrences：按区间查实例（老人端/家属端共用）
def occurrences(user_id, day=None, horizon=1, conn=None):
    own = conn is None
    conn = conn or connect()
    try:
        day = day or utc_now().astimezone(tzinfo()).date()
        ensure_occurrences(user_id, day - timedelta(days=1), day + timedelta(days=horizon), conn)
        start = datetime(day.year, day.month, day.day, tzinfo=tzinfo())
        end = start + timedelta(days=horizon)
        rows = conn.execute(
            "SELECT * FROM occurrences WHERE user_id=? AND due_at>=? AND due_at<? ORDER BY due_at",
            (user_id, iso(start), iso(end))).fetchall()
        return [occ_view(r, conn) for r in rows]
    finally:
        if own:
            conn.commit()   # 读之前顺带物化了实例，同样要提交
            conn.close()


# 函数 today_occurrences：今天到未来的实例（老人端首页）
def today_occurrences(user_id):
    return occurrences(user_id, utc_now().astimezone(tzinfo()).date(), 1)


# ================================================================ 记录（追加式更正）
RECORD_TYPES = ("sleep_start", "sleep_end", "water", "activity", "diet", "mood")
RECORD_UNITS = {"water": "ml", "activity": "min", "diet": "kcal"}


# 函数 add_record：新增一条记录并写事件审计
def add_record(user_id, body, creator):
    rtype = body.get("type")
    if rtype not in RECORD_TYPES:
        raise ValueError("type 必须是 %s" % "、".join(RECORD_TYPES))
    occurred = body.get("occurred_at") or body.get("at") or utc_now().astimezone(tzinfo()).strftime("%Y-%m-%d %H:%M")
    if "T" in str(occurred):              # 契约：ISO 8601 带时区
        dt = parse_iso(str(occurred))
        if dt:
            occurred = dt.astimezone(tzinfo()).strftime("%Y-%m-%d %H:%M")
    try:
        datetime.strptime(occurred, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("occurred_at 格式应为 YYYY-MM-DD HH:MM")
    ensure_disk()
    # 端上重发同一条记录（信号差、回执丢）只能落一条：client_id 是端上生成的幂等键。
    # 以前云端不读它，同一条"喝了 200ml"在手机上传三次就变成记录 3 条，看板显示"喝了 3 次"。
    client_id = str(body.get("client_id") or "").strip()[:80]
    if client_id:
        with _lock, connect() as conn:
            dup = conn.execute("SELECT id,revision FROM records WHERE user_id=? AND client_id=?",
                               (user_id, client_id)).fetchone()
        if dup:
            return {"id": dup["id"], "revision": dup["revision"], "duplicate": True}
    rid = "r-" + uuid.uuid4().hex[:12]
    with _lock, connect() as conn:
        try:
            conn.execute(
                "INSERT INTO records (id,user_id,type,value,unit,occurred_at,note,created_by,created_at,"
                "client_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rid, user_id, rtype, body.get("value"), body.get("unit") or RECORD_UNITS.get(rtype, ""),
                 occurred, body.get("note", ""), creator, iso(utc_now()), client_id))
        except sqlite3.IntegrityError:
            # 并发重发：唯一索引挡住了第二条，按已存在的那条回执
            dup = conn.execute("SELECT id,revision FROM records WHERE user_id=? AND client_id=?",
                               (user_id, client_id)).fetchone()
            if dup:
                return {"id": dup["id"], "revision": dup["revision"], "duplicate": True}
            raise
    publish("home/record/%s" % user_id, {"id": rid, "type": rtype, "occurred_at": occurred})
    return {"id": rid, "revision": 1}


# 函数 correct_record：纠正记录：追加新版本，旧版本标记 superseded_by
def correct_record(rid, body, actor):
    """更正 = 新写一条 revision+1 的记录；旧记录 superseded_by 指向新记录（append-only，永不覆盖）"""
    with _lock, connect() as conn:
        row = conn.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ValueError("记录不存在")
        if row["superseded_by"]:
            raise ValueError("该记录已被更正过，请在最新版本上修改")
        new_id = "r-" + uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO records (id,user_id,type,value,unit,occurred_at,note,created_by,updated_by,"
            "revision,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (new_id, row["user_id"], row["type"],
             body.get("value", row["value"]), body.get("unit", row["unit"]),
             body.get("occurred_at", row["occurred_at"]), body.get("note", row["note"]),
             row["created_by"], actor, (row["revision"] or 1) + 1, iso(utc_now())))
        conn.execute("UPDATE records SET superseded_by=? WHERE id=?", (new_id, rid))
    publish("home/record/%s" % row["user_id"], {"id": new_id, "supersedes": rid, "by": actor})
    return {"id": new_id, "supersedes": rid, "revision": (row["revision"] or 1) + 1}


# 函数 delete_record：撤销记录：30 分钟窗口内可撤，留下撤销痕迹
def delete_record(rid, actor):
    with _lock, connect() as conn:
        row = conn.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ValueError("记录不存在")
        if row["deleted"]:
            raise ValueError("这条已经撤销过了")
        # 第 4 步：记完 30 分钟内能撤，超时要家属在更正通道处理
        age_min = minutes_since(row["created_at"])
        if age_min > CONFIG["record_undo_minutes"]:
            raise TimeoutError("超过 %d 分钟，不能再撤销；请用更正" % CONFIG["record_undo_minutes"])
        conn.execute("UPDATE records SET deleted=1,updated_by=?,revision=revision+1 WHERE id=?",
                     (actor, rid))
        # 留痕：谁、什么时候、撤的哪条（写进事件表，跟着导出一起来）
        conn.execute(
            "INSERT OR IGNORE INTO events (event_id,occurrence_id,user_id,action,actor,source,"
            "payload,at_utc,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("rec-undo:" + rid + ":" + iso(utc_now()), rid, row["user_id"], "record_deleted",
             actor, "web", json.dumps({"record": rid, "type": row["type"],
                                       "value": row["value"], "aged_minutes": round(age_min, 1)},
                                      ensure_ascii=False), iso(utc_now()), iso(utc_now())))
    publish("home/record/%s" % row["user_id"], {"id": rid, "deleted": True, "by": actor})
    return {"id": rid, "deleted": True}


# 函数 list_records：记录列表，可选带修订历史
def list_records(user_id, days=7, include_history=False):
    start = (utc_now().astimezone(tzinfo()).date() - timedelta(days=days - 1)).isoformat() + " 00:00"
    sql = "SELECT * FROM records WHERE user_id=? AND occurred_at>=?"
    if not include_history:
        sql += " AND superseded_by='' AND deleted=0"
    sql += " ORDER BY occurred_at DESC"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, (user_id, start)).fetchall()]


# ================================================================ 统计
def stats(user_id, days=7):
    today = utc_now().astimezone(tzinfo()).date()
    start = today - timedelta(days=days - 1)
    with connect() as conn:
        ensure_occurrences(user_id, start, today, conn)
        rows = conn.execute(
            "SELECT * FROM occurrences WHERE user_id=? AND due_at>=? AND due_at<? ORDER BY due_at",
            (user_id, iso(datetime(start.year, start.month, start.day, tzinfo=tzinfo())),
             iso(datetime(today.year, today.month, today.day, tzinfo=tzinfo()) + timedelta(days=1))),
        ).fetchall()
        recs = conn.execute(
            "SELECT type,COUNT(*) c,COALESCE(SUM(value),0) v FROM records"
            " WHERE user_id=? AND deleted=0 AND superseded_by='' AND occurred_at>=?"
            " GROUP BY type", (user_id, start.isoformat() + " 00:00")).fetchall()
        alarm_count = conn.execute(
            "SELECT COUNT(*) c FROM alarms WHERE user_id=? AND created_at>=?",
            (user_id, iso(datetime(start.year, start.month, start.day, tzinfo=tzinfo())))).fetchone()

    now = utc_now()
    due = [r for r in rows if minutes_since(r["due_at"], now) >= 0]
    confirmed = sum(1 for r in due if r["state"] == "confirmed")
    missed = sum(1 for r in due if r["state"] == "missed")
    pending = sum(1 for r in due if r["state"] in ("pending", "notified", "escalated", "snoozed"))

    per_day = {}
    for r in rows:
        key = local_str(r["due_at"], "%Y-%m-%d")
        b = per_day.setdefault(key, {"date": key, "confirmed": 0, "missed": 0, "other": 0})
        if r["state"] == "confirmed":
            b["confirmed"] += 1
        elif r["state"] == "missed":
            b["missed"] += 1
        else:
            b["other"] += 1

    streak = 0
    for i in range(days):
        key = (today - timedelta(days=i)).isoformat()
        b = per_day.get(key)
        if not b or b["missed"]:
            break
        streak += 1

    return {
        "days": days, "total": len(due), "planned": len(rows),
        "confirmed": confirmed, "missed": missed, "pending": pending,
        "completion": round(confirmed / len(due), 3) if due else None,
        "streak_days": streak,
        "alarms": alarm_count["c"] if alarm_count else 0,
        "by_day": [per_day[k] for k in sorted(per_day)],
        "records": {r["type"]: {"count": r["c"], "sum": r["v"]} for r in recs},
        "caliber": {
            "period": "自然日 00:00–23:59（%s，库内按 UTC 存）" % CONFIG["tz"],
            "completion": "confirmed ÷ 已到期实例（未到点不计入分母）",
            "missing": "漏记按“缺失”处理，不当成 0",
            "expired": "超过 %d 分钟未确认记为 missed" % CONFIG["th3"],
        },
    }


# ================================================================ 作息（B1-1/B1-2 的服务端一半）
# 端上只负责"发生了什么"（入睡/起床/活动/饮水/情绪），作息结论在云端按天算：
# 入睡、起床、睡了多久、白天活动多久、夜里起了几次。异常只做"提示"，不当判据。
ROUTINE_TYPES = ("sleep_start", "sleep_end", "activity", "water", "diet", "mood")


def routine_summary(user_id, days=7, now=None):
    days = max(1, min(int(days), 60))
    now = now or utc_now()
    today = now.astimezone(tzinfo()).date()
    start = today - timedelta(days=days - 1)
    since_utc = iso(datetime(start.year, start.month, start.day, tzinfo=tzinfo()))
    since_prefix = start.isoformat()   # 记录存本地墙钟，用日期前缀比，兼容两种写法
    with connect() as conn:
        recs = conn.execute(
            "SELECT type,value,occurred_at FROM records"
            " WHERE user_id=? AND deleted=0 AND superseded_by='' AND occurred_at>=?"
            " ORDER BY occurred_at", (user_id, since_prefix)).fetchall()
        night_events = conn.execute(
            "SELECT at_utc,action FROM events WHERE user_id=? AND at_utc>=?",
            (user_id, since_utc)).fetchall()

    buckets = {}
    for d in range(days):
        key = (start + timedelta(days=d)).isoformat()
        buckets[key] = {"date": key, "sleep_start": None, "sleep_end": None,
                        "sleep_minutes": None, "activity_minutes": 0, "water_ml": 0, "records": 0,
                        "night_wakes": 0, "anomalies": []}

    for r in recs:
        # records 的 occurred_at 是本地墙钟（"YYYY-MM-DD HH:MM"，不带时区）：按本地时间理解。
        # 以前先用 UTC 算归属日，23:40 的入睡被算到第二天 07:40，整行错 8 小时。
        # 注意：不能用 parse_iso —— 它把无时区的字符串当 UTC，而 records 存的是本地墙钟。
        # 这里显式区分：无时区 = 本地时间；有时区 = 先换成北京时间。
        try:
            occ = datetime.fromisoformat(str(r["occurred_at"]).replace("Z", "+00:00"))
        except ValueError:
            occ = None
        if occ is None:
            local_occ = None
        elif occ.tzinfo is None:
            local_occ = occ.replace(tzinfo=tzinfo())
        else:
            local_occ = occ.astimezone(tzinfo())
        local_dt = local_occ
        key = local_dt.strftime("%Y-%m-%d") if local_dt else local_str(r["occurred_at"], "%Y-%m-%d")
        b = buckets.get(key)
        if not b:
            continue
        typ = r["type"]
        if typ in ROUTINE_TYPES:
            b["records"] += 1
        if local_dt and local_dt.hour < 6:
            b["night_wakes"] += 1
        if typ == "sleep_start" and local_dt:
            if not b["sleep_start"] or local_dt > b["sleep_start"]:
                b["sleep_start"] = local_dt
        elif typ == "sleep_end" and local_dt:
            if not b["sleep_end"] or local_dt < b["sleep_end"]:
                b["sleep_end"] = local_dt
        elif typ == "activity":
            b["activity_minutes"] += int(r["value"] or 0)
        elif typ == "water":
            b["water_ml"] += int(r["value"] or 0)

    # 睡眠窗口要跨天配对：起床那天找"上一次入睡"（可能是前一天晚上）
    ordered = sorted(buckets)
    for idx, key in enumerate(ordered):
        b = buckets[key]
        end = b["sleep_end"]
        if not end:
            continue
        prev_key = ordered[idx - 1] if idx > 0 else ""
        cands = [x for x in (buckets.get(prev_key, {}).get("sleep_start") if prev_key else None,
                             b["sleep_start"]) if x]
        start_at = max(cands) if cands else None
        if start_at and end > start_at:
            minutes = int((end - start_at).total_seconds() // 60)
            if 0 < minutes <= 24 * 60:
                b["sleep_minutes"] = minutes
                b["sleep_start_at"] = start_at.astimezone(tzinfo()).strftime("%m-%d %H:%M")

    day_objs = []
    for key in ordered:
        b = buckets[key]
        day = datetime.strptime(key, "%Y-%m-%d").date()
        anomalies = []
        end = b["sleep_end"]
        if end:
            b["wake_at"] = end.strftime("%H:%M")
            if end.hour * 60 + end.minute > 9 * 60:
                anomalies.append("起床偏晚")
        if b.get("sleep_start"):
            st = b["sleep_start"]
            early = st.hour < 5 or (st.hour == 23 and st.minute >= 30)
            b["bedtime"] = st.strftime("%H:%M")
            if early:
                anomalies.append("入睡偏晚")
        if b["night_wakes"] >= 2:
            anomalies.append("夜间多次活动")
        # 只对"当天有记录但活动为 0"的日子做判断：整天没数据是没上报，不是没活动，
        # 否则刚接入手机端时整屏都是红字，家属会当成出事。
        if day < today and b["records"] > 0 and b["activity_minutes"] <= 0:
            anomalies.append("白天无活动记录")
        b["anomalies"] = anomalies
        day_objs.append({k: v for k, v in b.items()
                         if k in ("date", "bedtime", "wake_at", "sleep_minutes",
                                  "activity_minutes", "water_ml", "records", "night_wakes",
                                  "anomalies")})
    flagged = sum(1 for d in day_objs if d["anomalies"])
    return {
        "elder_id": user_id, "days": days, "flagged_days": flagged,
        "daily": day_objs,
        "caliber": {
            "sleep": "入睡取当天最晚一条 sleep_start，起床取最早一条 sleep_end；跨天自动配对前一天",
            "activity": "activity 记录的 value 求和（分钟）；饮水按 water 的 value（毫升）",
            "night_wakes": "00:00–05:59 之间有任何记录就算一次",
            "anomalies": "起床晚于 09:00、入睡晚于 23:30 或凌晨 05:00 后、夜间活动≥2 次、已过去的整天没有活动记录",
            "note": "只用于家属看板提示，不做健康判断；数据来自手机端上报",
        },
    }


# 作息异常 → 告警的级别：起床/入睡偏晚、夜间多动是"要打个电话问问"的级别（2），
# 白天没有活动记录只是"今天可能没怎么动"（1），别拿它当紧急事件。
ROUTINE_ALARM_LEVEL = {"起床偏晚": 2, "入睡偏晚": 2, "夜间多次活动": 2, "白天无活动记录": 1}


# 函数 routine_check：把「已经过完的整天」里算出来的作息异常落成告警
def routine_check(now=None, days=2):
    """之前作息只在统计页算一遍给家属看，不进 alarms 表：看板顶部红条、长轮询、
    `/api/v1/alarms` 全都没有它，家属不点进统计页就永远不知道老人这周早起晚睡。

    两个口径写死在这里：
    1. 只看「昨天及更早」——起床偏晚的判据是 9 点之后才起，上午刚过 9 点就报警等于催人，
       等这一天过完再算，家属看到的是能核对的事实（几点睡、几点起）。
    2. `occurrence` 用 `routine:<日期>:<类型>`，同一天同一类只报一次；`_alarm_once` 按
       (occurrence, kind, level) 去重，所以每小时巡检也不会刷屏。
    """
    now = now or utc_now()
    today = now.astimezone(tzinfo()).date().isoformat()
    fired = 0
    with connect() as conn:
        elders = [r["id"] for r in conn.execute(
            "SELECT id FROM users WHERE role='elder'").fetchall()]
        for uid in elders:
            try:
                data = routine_summary(uid, days=days, now=now)
            except Exception as exc:  # noqa: BLE001 - 一个老人算不出来不能拦住别的老人
                print("[routine] 老人 %s 的作息聚合失败，跳过：%s" % (uid, exc))
                continue
            for day in data["daily"]:
                if day["date"] >= today:
                    continue
                # 每条告警只带它自己相关的那个时刻，别把入睡和起床都塞给每一条
                detail = {
                    "起床偏晚": "起床 %s" % day["wake_at"] if day.get("wake_at") else "",
                    "入睡偏晚": "入睡 %s" % day["bedtime"] if day.get("bedtime") else "",
                    "夜间多次活动": "夜间活动 %d 次" % (day.get("night_wakes") or 0),
                    "白天无活动记录": "当天没有活动记录",
                }
                for kind in day["anomalies"]:
                    occurrence = "routine:%s:%s" % (day["date"], kind)
                    extra = detail.get(kind) or ""
                    message = "%s 作息异常：%s%s" % (day["date"][5:], kind,
                                                     "（%s）" % extra if extra else "")
                    if _alarm_once(conn, uid, "routine",
                                   ROUTINE_ALARM_LEVEL.get(kind, 2), occurrence, message):
                        fired += 1
        conn.commit()
    return fired


# ================================================================ 指标
def dispatch_stats(days=7):
    """派发延迟 = notified_at - due_at，文档 4.2.6 的「≤30 s @ P95」。"""
    since = iso(utc_now() - timedelta(days=days))
    with connect() as conn:
        rows = conn.execute(
            "SELECT due_at, notified_at FROM occurrences"
            " WHERE notified_at<>'' AND due_at>=? AND created_at<>'' AND created_at<=due_at",
            (since,)).fetchall()
        backfill = conn.execute(
            "SELECT COUNT(*) c FROM occurrences WHERE notified_at<>'' AND created_at>due_at"
        ).fetchone()["c"]
        last = conn.execute("SELECT v FROM meta WHERE k='last_tick'").fetchone()
        interval = conn.execute("SELECT v FROM meta WHERE k='tick_interval'").fetchone()
        counts = {r["state"]: r["c"] for r in conn.execute(
            "SELECT state, COUNT(*) c FROM occurrences GROUP BY state").fetchall()}
    delays = []
    for r in rows:
        d0, d1 = parse_iso(r["due_at"]), parse_iso(r["notified_at"])
        if d0 and d1:
            delays.append(max(0.0, (d1 - d0).total_seconds()))
    delays.sort()

    # 函数 pct：百分比计算，除零返回 0
    def pct(p):
        return round(delays[min(len(delays) - 1, int(len(delays) * p))], 2) if delays else None

    note = ""
    if not delays:
        note = ("no_samples：还没有派发记录。跑一次 python test_v06.py，或在演示中让提醒到点，再看本接口即有数字；此时 p50/p95 为 null 表示「无样本」，不是「测不出来」。")
    return {"samples": len(delays), "backfill_excluded": backfill, "note": note,
            "p50": pct(0.50), "p95": pct(0.95),
            "max": round(delays[-1], 2) if delays else None,
            "tick_seconds": int(interval["v"]) if interval else TICK,
            "threshold_seconds": TICK,
            "states": counts,
            "last_tick": json.loads(last["v"]) if last else None}


# 函数 do_backup：用 SQLite 在线备份生成一致快照
def do_backup(dest_dir=None):
    """SQLite 在线备份，可直接放进 cron / 计划任务。"""
    dest_dir = dest_dir or os.environ.get("CAREMATE_BACKUP_DIR", os.path.join(BASE, "backups"))
    os.makedirs(dest_dir, exist_ok=True)
    name = "caremate-%s.db" % utc_now().astimezone(tzinfo()).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(dest_dir, name)
    with connect() as src, sqlite3.connect(path) as dst:
        src.backup(dst)
    size = os.path.getsize(path) / 1024
    print("备份完成：%s（%.0f KB）" % (path, size))
    return path


# ================================================================ 排程预览（第 1 步验收用）
def plan_preview(user_id, days=7, day=None):
    """不等待真实时间，直接把未来 N 天的实例算出来——文档要的「拿纸对一遍」。"""
    start = day or utc_now().astimezone(tzinfo()).date()
    out = []
    with connect() as conn:
        plans = conn.execute("SELECT * FROM plans WHERE user_id=? AND active=1", (user_id,)).fetchall()
        d = start
        for _ in range(days):
            for raw in plans:
                plan = dict(raw)
                created = (plan["created_at"] or "")[:10]
                if created and d.isoformat() < created:
                    continue
                for hhmm in sorted(set(slots_on(plan, d) + meal_slots(plan, d))):
                    hh, mm = [int(x) for x in hhmm.split(":")]
                    local_due = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tzinfo())
                    out.append({"date": d.isoformat(), "time": hhmm,
                                "due_at_utc": iso(local_due), "plan_id": plan["id"],
                                "title": plan["title"], "dose": plan["dose"],
                                "rule": rule_of(plan).get("kind", "daily")})
            d += timedelta(days=1)
    out.sort(key=lambda x: (x["date"], x["time"]))
    return out


# ================================================================ 计划写入
# 函数 _bump_plan_sync：计划一改/一删，手机端的增量拉取必须看得见
def _bump_plan_sync(conn, pid):
    """bump 写入序号 + 版本号 +1。

    以前只有 /v1 写接口 bump：家人在看板把"8:00 1 片"改成"7:00 2 片"，端上按 since 拉
    永远拉不到这条，手机上照旧 8:00、1 片提醒——这是"云端改了手机上没变"的真因。
    """
    try:
        v1_adapter.ensure_tables(conn)
        v1_adapter.row_seq(conn, "plan", pid, bump=True)
        conn.execute("INSERT INTO v1_version (kind, local_id, version) VALUES ('plan', ?, 1)"
                     " ON CONFLICT(kind, local_id) DO UPDATE SET version=version+1", (pid,))
    except Exception as exc:  # noqa: BLE001 —— 同步书签写不进去不该让"改计划"整体失败
        print("[sync] 计划增量序号没写上（不影响主流程）：%s" % exc)


# 函数 normalize_pause：端上各种暂停写法 → 本地 "YYYY-MM-DD HH:MM"；空串=取消暂停
def normalize_pause(raw):
    raw = (raw or "").strip()
    if not raw:
        return ""
    dt = parse_iso(raw) if "T" in raw else None
    if dt is None:
        dt = paused_dt(raw)
    if dt is None:
        raise ValueError("paused_until 要写成 ISO 8601 或 YYYY-MM-DD HH:MM")
    return dt.astimezone(tzinfo()).strftime("%Y-%m-%d %H:%M")


def save_plan(user_id, body, plan_id=None):
    # pause_minutes / paused_until 两种写法都在这里统一换算：手机族（/v1/plans）自己算过一次，
    # 看板族（/api/v1/plans）只传 pause_minutes，过去到这儿没人认、暂停静默失效。
    if body.get("pause_minutes") is not None:
        try:
            minutes = int(body.get("pause_minutes") or 0)
        except (TypeError, ValueError):
            raise ValueError("pause_minutes 必须是整数（分钟）")
        minutes = max(0, min(60 * 24 * 30, minutes))
        body = dict(body, paused_until=(utc_now() + timedelta(minutes=minutes))
                    .astimezone(tzinfo()).strftime("%Y-%m-%d %H:%M"))
        body.pop("pause_minutes", None)
    if "paused_until" in body:
        body = dict(body, paused_until=normalize_pause(body.get("paused_until")))
    if plan_id and set(body.keys()) <= {"active", "user_id", "paused_until"}:
        with _lock, connect() as conn:
            if "paused_until" in body:
                until = body.get("paused_until") or ""
                conn.execute("UPDATE plans SET paused_until=?,updated_at=? WHERE id=? AND user_id=?",
                             (until, iso(utc_now()), plan_id, user_id))
                # 暂停期内的 pending 实例直接撤掉：否则恢复后它们一起"迟到"，
                # 会在一分钟内连发一串升级，等于没暂停。
                if until:
                    conn.execute(
                        "DELETE FROM occurrences WHERE plan_id=? AND user_id=?"
                        " AND state='pending' AND due_at <= ?",
                        (plan_id, user_id, iso((paused_dt(until) or utc_now()).astimezone(timezone.utc))))
            conn.execute("UPDATE plans SET active=?,updated_at=? WHERE id=? AND user_id=?",
                         (1 if body.get("active", 1) else 0, iso(utc_now()), plan_id, user_id))
            if not body.get("active", 1):
                # 停用/删除：该计划所有还没处理完的实例（待提醒/已通知/已推迟/已升级）一起撤掉。
                # 以前只删「pending 且还没到点」的：已到点的 pending、notified、snoozed、
                # escalated 全留着，而调度器 JOIN plans active=1 又不再处理它们——手机把
                # 计划删干净了，家属看板「今日实例」还一直挂着这些药（2026-12-22 反馈）。
                # 已确认（confirmed）与未确认（missed）保留：那是当天真实发生的服药/漏服
                # 记录，统计和历史要留；看板用 occ_view 的 plan_deleted 给它们标「计划已删除」。
                conn.execute("DELETE FROM occurrences WHERE plan_id=? AND user_id=?"
                             " AND state IN ('pending','notified','snoozed','escalated')",
                             (plan_id, user_id))
            _bump_plan_sync(conn, plan_id)
        return {"id": plan_id}

    # 部分更新：看板只想改个剂量时不该逼它把 title/times 全传一遍。
    # 以前只传 {"dose":"2 片"} 会 422「时刻格式不对」，C-2 那条"改剂量手机上没变"就卡在这。
    if plan_id:
        with connect() as conn:
            cur = conn.execute("SELECT * FROM plans WHERE id=? AND user_id=?",
                               (plan_id, user_id)).fetchone()
        if cur:
            merged = dict(body)
            if not merged.get("title"):
                merged["title"] = cur["title"]
            if not merged.get("times"):
                merged["times"] = [t for t in (cur["times"] or "").split(",") if t]
            if not merged.get("rule"):
                try:
                    keep_rule = json.loads(cur["rule"] or "{}")
                except ValueError:
                    keep_rule = {}
                merged["rule"] = keep_rule or {"kind": "daily"}
            for key in ("dose", "note", "kind", "weekdays"):
                if merged.get(key) in (None, ""):
                    merged[key] = cur[key]
            body = merged

    # 名字必填：老人端首页按名字念"该吃氨氯地平了"，空名字会变成只有时间的一条提醒
    title = str(body.get("title") or "").strip()
    if not title:
        raise ValueError("title 不能为空（老人端要按名字念出提醒内容）")
    if len(title) > 120:
        raise ValueError("title 太长，最多 120 个字")
    body = dict(body, title=title)

    times = normalize_times(body.get("times") or [])
    rule = body.get("rule") or {}
    if isinstance(rule, str):
        try:
            rule = json.loads(rule)
        except ValueError:
            rule = {}
    kind = (rule.get("kind") or "daily").strip()
    if kind == "meal_offset":             # 契约写法
        kind = "mealOffset"
        rule["kind"] = kind
    if kind == "once" and not rule.get("date"):
        # 契约：once 用 at（ISO 时间或日期）
        at = str(rule.get("at") or rule.get("time") or "")
        if at:
            rule["date"] = at.split("T")[0]
            if "T" in at:
                rule["times"] = [at.split("T")[1][:5]]
    if kind not in ("daily", "weekly", "interval", "monthly", "course", "once", "mealOffset"):
        raise ValueError("重复规则只能是 daily/interval/weekly/monthly/course/meal_offset/once")
    if not times and kind != "mealOffset":
        raise ValueError("时刻格式不对，请写成 08:00（多条用逗号分隔）")
    if kind == "once" and not rule.get("date"):
        raise ValueError("一次性提醒需要 date（YYYY-MM-DD）")
    weekdays = normalize_weekdays(body.get("weekdays") or rule.get("weekdays") or [])

    # 规则里的数值字段要在这里校验：以前 rule={"kind":"monthly","day":"x"} 能存进去，
    # 下一轮 slots_on 里 int("x") 抛异常，scheduler_tick 整个中断——所有老人的提醒全部停摆。
    def _num(key, lo, hi, default):
        try:
            value = int(rule.get(key, default))
        except (TypeError, ValueError):
            raise ValueError("规则的 %s 必须是整数" % key)
        return max(lo, min(hi, value))

    def _date_field(key):
        raw = str(rule.get(key) or "")[:10]
        if not raw:
            return
        try:
            datetime.strptime(raw, "%Y-%m-%d")
        except ValueError:
            raise ValueError("规则的 %s 要写成 YYYY-MM-DD" % key)

    if kind == "interval":
        rule["n"] = _num("n", 1, 365, 2)
        _date_field("start")
    elif kind == "monthly":
        rule["day"] = _num("day", 1, 31, 1)
    elif kind == "course":
        rule["days"] = _num("days", 1, 365, 7)
        _date_field("start")
    elif kind == "mealOffset":
        rule["offset"] = _num("offset", -180, 180, 30)
    elif kind == "once":
        _date_field("date")

    with _lock, connect() as conn:
        if plan_id:
            conn.execute(
                "UPDATE plans SET title=?,kind=?,times=?,weekdays=?,rule=?,dose=?,note=?,active=?,"
                "paused_until=COALESCE(?,paused_until),updated_at=? WHERE id=? AND user_id=?",
                (body.get("title", ""), body.get("kind", "medication"), ",".join(times),
                 ",".join(str(x) for x in weekdays), json.dumps(rule, ensure_ascii=False),
                 body.get("dose", ""), body.get("note", ""), 1 if body.get("active", 1) else 0,
                 (body.get("paused_until") if "paused_until" in body else None),
                 iso(utc_now()), plan_id, user_id))
            # 暂停期内已经物化的 pending 实例要撤掉：否则恢复那一刻它们全都"迟到"，
            # 一秒钟内连发一串升级+漏服，等于没暂停。
            pu = body.get("paused_until")
            if pu:
                until = paused_dt(pu)
                if until:
                    conn.execute(
                        "DELETE FROM occurrences WHERE plan_id=? AND user_id=?"
                        " AND state='pending' AND due_at <= ?",
                        (plan_id, user_id, iso(until.astimezone(timezone.utc))))
            _bump_plan_sync(conn, plan_id)
            return {"id": plan_id}
        # 加随机后缀：连建多条计划时 Windows 时钟只有毫秒精度，纯时间戳会撞主键
        pid = "p-" + datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:6]
        conn.execute(
            "INSERT INTO plans (id,user_id,title,kind,times,weekdays,rule,dose,note,active,"
            "paused_until,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, user_id, body.get("title", ""), body.get("kind", "medication"), ",".join(times),
             ",".join(str(x) for x in weekdays), json.dumps(rule, ensure_ascii=False),
             body.get("dose", ""), body.get("note", ""), 1 if body.get("active", 1) else 0,
             body.get("paused_until") or "", iso(utc_now()), iso(utc_now())))
        _bump_plan_sync(conn, pid)
    return {"id": pid}


# ================================================================ 端云同步（4.1 架构图第 5 层）
# 函数 sync_events_up：手机端批量上行本地事件队列；每条复用 transition()（不传连接，避免嵌套锁）
def sync_events_up(user_id, events):
    """POST /v1/events —— 断网期间攒下的事件按 client_ts 顺序补传。"""
    accepted, duplicates, rejected = 0, 0, []
    for idx, item in enumerate(events or []):
        item = item or {}
        oid = item.get("occurrence_id") or ""
        action = item.get("action") or ""
        if action not in ("confirmed", "snoozed", "missed"):
            rejected.append({"index": idx, "occurrence_id": oid,
                             "reason": "action 不受理（只接受 confirmed/snoozed/missed）"})
            continue
        if not oid:
            rejected.append({"index": idx, "occurrence_id": "", "reason": "缺少 occurrence_id"})
            continue
        with connect() as c:
            occ = occ_row(c, oid)
        if not occ:
            rejected.append({"index": idx, "occurrence_id": oid, "reason": "实例不存在"})
            continue
        if occ["user_id"] != user_id:
            rejected.append({"index": idx, "occurrence_id": oid, "reason": "越权：实例不属于该老人"})
            continue
        try:
            res = transition(oid, action, actor=user_id, source="app-sync",
                             client_ts=item.get("client_ts") or "",
                             payload={"event_id": item.get("event_id") or ""})
        except Exception as exc:  # noqa: BLE001
            rejected.append({"index": idx, "occurrence_id": oid, "reason": str(exc)})
            continue
        if isinstance(res, dict) and res.get("duplicate"):
            duplicates += 1
        else:
            accepted += 1
    return {"accepted": accepted, "duplicates": duplicates, "rejected": rejected,
            "server_ts": iso(utc_now())}


# 函数 sync_state_down：按游标回灌服务端状态（换机/重装/家属代确认后对齐）
def sync_state_down(user_id, since="", limit=500, since_id=""):
    """GET /v1/state?since=&since_id= —— since 之后变化的实例与记录，带 next_since/next_id。

    游标是 (时间, id) 复合键：updated_at 只精确到秒，一批数据在同一秒里写入时，只按
    时间戳翻页会把同一秒里剩下的行永久跳过（家属端就永远少几条）。客户端把 next_id
    原样回传即可；不带 since_id 时按老口径工作（只比较多，不跳过）。
    """
    try:
        limit = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        limit = 500
    since = since or ""
    since_id = since_id or ""
    if since_id:
        occ_where = "user_id=? AND (updated_at>? OR (updated_at=? AND id>?))"
        occ_args = (user_id, since, since, since_id)
        rec_where = "user_id=? AND (created_at>? OR (created_at=? AND id>?))"
        rec_args = (user_id, since, since, since_id)
    else:
        occ_where, occ_args = "user_id=? AND updated_at>?", (user_id, since)
        rec_where, rec_args = "user_id=? AND created_at>?", (user_id, since)
    with connect() as conn:
        occ_rows = conn.execute(
            "SELECT * FROM occurrences WHERE " + occ_where + " ORDER BY updated_at, id",
            occ_args).fetchall()
        rec_rows = conn.execute(
            "SELECT * FROM records WHERE " + rec_where + " ORDER BY created_at, id",
            rec_args).fetchall()
    # 两张表合并后按 (时间, id) 排序再截断：这样翻页边界不会漏行，也不会重复
    merged = sorted([(r["updated_at"], r["id"], "occ", r) for r in occ_rows] +
                    [(r["created_at"], r["id"], "rec", r) for r in rec_rows],
                    key=lambda x: (x[0], x[1]))
    page = merged[:limit]
    if page:
        next_since, next_id = page[-1][0], page[-1][1]
    else:
        next_since, next_id = since, since_id
    return {
        "occurrences": [occ_view(r) for (_, _, kind, r) in page if kind == "occ"],
        "records": [{"id": r["id"], "type": r["type"], "value": r["value"], "unit": r["unit"],
                     "occurred_at": r["occurred_at"], "created_at": r["created_at"],
                     "revision": r["revision"], "deleted": bool(r["deleted"])}
                    for (_, _, kind, r) in page if kind == "rec"],
        "next_since": next_since,
        "next_id": next_id,
        "has_more": len(merged) > len(page),
        "server_ts": iso(utc_now()),
    }


# 函数 sync_alarm_up：端侧直接上报告警（呼救），不等调度器
def sync_alarm_up(user_id, kind="sos", note="", device=""):
    """POST /v1/alarm —— 立即落库并推给家属端。"""
    row = sos(user_id, user_id, note=note, device=device) if kind == "sos" else raise_alarm(
        user_id, kind, 3, "", note or kind)
    return {"alarm": row, "server_ts": iso(utc_now())}

# ================================================================ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "CareMateCloud/" + VERSION
    protocol_version = "HTTP/1.1"

    # 函数 log_message：访问日志：方法、路径、耗时
    def log_message(self, fmt, *args):
        # 角色卡 CL1 W3：陪伴记录属于敏感数据，不打进访问日志。
        # 这里只做一件事：把 query 里的 token / device_id 打码（路径与状态码照常记录，
        # 否则排错时看不出是哪个请求），对话原文本来就不进日志。
        if os.environ.get("CAREMATE_QUIET"):
            return
        line = fmt % args
        for key in ("token", "device_id", "pairing_code", "pair_code", "code"):
            line = re.sub(r"(?<![A-Za-z0-9_])(%s)=([^&\s\"]+)" % key,
                          lambda m: m.group(1) + "=***", line)
        print("[%s] %s" % (time.strftime("%H:%M:%S"), line))

    # 函数 send_body：统一响应输出：CORS 头、内容类型、长度
    def send_body(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Token, Content-Type, Idempotency-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("X-Api-Version", "v1")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # 函数 json：发送 JSON 响应（自动序列化，保留中文）
    def json(self, code, obj):
        self.send_body(code, obj)

    def me(self):
        """契约：Authorization: Bearer <token>；兼容 X-Token 与 ?token=。"""
        auth = self.headers.get("Authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token:
            token = self.headers.get("X-Token") or ""
        if not token:
            token = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
        return user_by_token(token)

    # 函数 _plan_view：计划对外视图
    def _plan_view(self, user_id, plan_id):
        with connect() as conn:
            row = conn.execute("SELECT * FROM plans WHERE id=? AND user_id=?",
                               (plan_id, user_id)).fetchone()
        if not row:
            return {"error": "计划不存在", "id": plan_id}
        d = dict(row)
        d["rule"] = rule_of(d)
        d["times"] = plan_times(d)
        d["weekdays"] = normalize_weekdays(d["weekdays"])
        d["elder_id"] = d["user_id"]
        return d

    # 函数 _record_view：记录对外视图
    def _record_view(self, rid):
        with connect() as conn:
            row = conn.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        if not row:
            return {"error": "记录不存在", "id": rid}
        d = dict(row)
        d["at"] = d["occurred_at"]
        d["elder_id"] = d["user_id"]
        return d

    # 函数 _fail：统一错误响应（含 code / error 字段）
    def _fail(self, exc, code_map):
        for kind, code in code_map:
            if isinstance(exc, kind):
                return self.json(code, {"error": str(exc)})
        return self.json(500, {"error": str(exc)})

    # 函数 body_json：读取请求体并解析 JSON，空体返回 {}
    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}

    # 函数 _qi：取查询参数里的整数（缺省/非法/超范围都不报错，按默认值并夹到区间内）
    # 以前直接 int(q.get("days", 7))，?days=abc 会抛 ValueError 被 _dispatch 兜成 500，
    # 响应里还带出 "invalid literal for int()..." 这样的内部异常文本。
    def _qi(self, q, key, default, lo=None, hi=None):
        raw = str(q.get(key) or "").strip()
        try:
            v = int(raw) if raw else default
        except (TypeError, ValueError):
            v = default
        if lo is not None and v < lo:
            v = lo
        if hi is not None and v > hi:
            v = hi
        return v

    # 函数 static：静态文件服务（web/ 下的页面与资源）
    def static(self, rel):
        path = os.path.normpath(os.path.join(WEB, rel))
        if not path.startswith(WEB) or not os.path.isfile(path):
            hint = ("<h3>页面文件没找到</h3><p>请求：<code>%s</code><br>应在：<code>%s</code></p>"
                    "<p>请从项目目录启动：<code>cd /d F:\\ppt\\caremate-cloud</code> 再 "
                    "<code>python server.py</code>，或双击 <b>start.bat</b>。</p>" % (rel, path))
            if self.path in ("/", "/index.html"):
                return self.send_body(500, hint, "text/html; charset=utf-8")
            return self.json(404, {"error": "not found", "expected": path})
        ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8", ".png": "image/png",
                 ".webmanifest": "application/manifest+json; charset=utf-8",
                 ".json": "application/json; charset=utf-8",
                 ".svg": "image/svg+xml"}.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
        with open(path, "rb") as fh:
            self.send_body(200, fh.read(), ctype)

    # 函数 _dispatch：路由分发：按方法 + 路径前缀匹配到具体处理
    def _dispatch(self, impl):
        try:
            impl()
        except DiskFull as exc:
            try:
                self.json(507, {"error": str(exc)})
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            try:
                self.json(500, {"error": "服务器内部错误：%s" % exc})
            except Exception:
                pass

    # 函数 do_GET：HTTP GET 入口
    def do_GET(self):
        self._dispatch(self._get)

    # 函数 do_POST：HTTP POST 入口
    def do_POST(self):
        self._dispatch(self._post)

    # 函数 do_PUT：HTTP PUT 入口
    def do_PUT(self):
        self._dispatch(self._put)

    # 函数 do_PATCH：HTTP PATCH 入口
    def do_PATCH(self):
        self._dispatch(self._patch)

    # 函数 do_DELETE：HTTP DELETE 入口
    def do_DELETE(self):
        # DELETE 的处理函数只读 query、不读 body。浏览器/脚本偶尔仍会带一个 body，
        # 不读走就会留在 keep-alive 连接里，被当成下一个请求行（实测报
        # Unsupported method '{"user_id":"u-elder"}GET'）。所以先丢弃再分发。
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            try:
                self.rfile.read(length)
            except Exception:
                pass
        self._dispatch(self._delete)

    # 函数 do_OPTIONS：CORS 预检请求
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Token, Content-Type, Idempotency-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------------- GET
    def _get(self):
        u = urlparse(self.path)
        p, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}

        # 颐伴手机端（Qt/QML）的 /v1/* 契约由适配层处理（见 v1_adapter.py）
        if v1_adapter.handle_get(self, p, q):
            return

        if p in ("/", "/index.html"):
            # 一打开就直接进家属看板：根路径不再显示落地页，原查询串（如 ?token=）原样带过去
            loc = "/dashboard" + ("?" + u.query if u.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if p in ("/app", "/app/"):
            return self.static("app.html")
        if p in ("/kiosk", "/kiosk/"):
            return self.static("kiosk.html")
        if p in ("/dashboard", "/dashboard/"):
            return self.static("dashboard.html")
        if p.startswith("/static/"):
            return self.static(p[len("/static/"):])
        if p in ("/manifest.webmanifest", "/sw.js", "/icon-192.png", "/icon-512.png",
                 "/apple-touch-icon.png"):
            return self.static(p.lstrip("/"))
        if p == "/favicon.ico":
            return self.send_body(204, b"")

        if p == "/api/v1/health":
            zone = tzinfo()  # 先解析一次，_TZ_STATE 才有值
            return self.json(200, {"ok": True, "time": iso(utc_now()), "version": VERSION,
                                    "build": BUILD,
                                    "mode": CONFIG["mode"], "scheduler": CONFIG["scheduler"],
                                    "tz": CONFIG["tz"], "tz_source": _TZ_STATE["source"],
                                    "tz_note": _TZ_STATE["note"],
                                    "utc_offset_min": int(zone.utcoffset(utc_now()).total_seconds() // 60)})
        if p == "/api/v1/version":
            return self.json(200, {
                "version": VERSION, "build": BUILD, "api": "v1", "mode": CONFIG["mode"],
                "model": ["plan", "occurrence", "event", "record"],
                "states": list(STATES),
                "thresholds": {"t1": CONFIG["th1"], "t2": CONFIG["th2"], "t3": CONFIG["th3"],
                               "snooze_max": CONFIG["snooze_max"]},
                "cloud": {"mqtt": bool(CONFIG["mqtt_url"]), "jwt": bool(CONFIG["jwt_secret"]),
                          "webhook": CONFIG["webhook_url"] or ""},
                "patches": PATCHES,
            })

        user = self.me()
        if not user:
            return self.json(401, {"error": "令牌无效（请检查当前页面的令牌设置）"})

        if p == "/api/v1/me":
            return self.json(200, {"id": user["id"], "name": user["name"], "role": user["role"],
                                   "bind_code": user["bind_code"], "tz": user["tz"],
                                   "paired_elder": user.get("paired_elder"),
                                   "session": bool(user.get("session")),
                                   "expires_at": user.get("expires_at")})

        # 默认目标：会话令牌看自己配对的那个老人；家属账号看第一个绑定的老人；否则看自己
        target = q.get("elder_id") or q.get("user_id") or user.get("paired_elder")
        if not target and user["role"] != "elder":
            with connect() as conn:
                row = conn.execute(
                    "SELECT elder_id FROM links WHERE family_id=? ORDER BY created_at LIMIT 1",
                    (user["id"],)).fetchone()
            target = row["elder_id"] if row else None
        target = target or user["id"]
        if not can_view(user, target):
            return self.json(403, {"error": "尚未与该老人账号绑定"})

        if p == "/api/v1/occurrences":
            # 报告写法：/occurrences?from=&to=（含首尾）；兼容 date= 与 horizon=
            if q.get("from") or q.get("to"):
                today = utc_now().astimezone(tzinfo()).date()
                try:
                    d_from = datetime.strptime(q.get("from") or today.isoformat(), "%Y-%m-%d").date()
                    d_to = datetime.strptime(q.get("to") or d_from.isoformat(), "%Y-%m-%d").date()
                except ValueError:
                    return self.json(400, {"error": "from/to 格式应为 YYYY-MM-DD"})
                if d_to < d_from:
                    return self.json(400, {"error": "to 不能早于 from"})
                span = (d_to - d_from).days + 1
                if span > 62:
                    return self.json(400, {"error": "一次最多查 62 天"})
                items = occurrences(target, d_from, span)
                if q.get("envelope") == "1":
                    return self.json(200, {"elder_id": target, "from": d_from.isoformat(),
                                           "to": d_to.isoformat(), "tz": CONFIG["tz"], "items": items})
                return self.json(200, items)
            day = q.get("date") or utc_now().astimezone(tzinfo()).date().isoformat()
            try:
                d = datetime.strptime(day, "%Y-%m-%d").date()
            except ValueError:
                return self.json(400, {"error": "date 格式应为 YYYY-MM-DD"})
            items = occurrences(target, d, self._qi(q, "horizon", 1, 1, 14))
            if q.get("envelope") == "1":
                return self.json(200, {"elder_id": target, "date": day, "tz": CONFIG["tz"], "items": items})
            return self.json(200, items)

        if p == "/api/v1/overview":
            day = q.get("date") or utc_now().astimezone(tzinfo()).date().isoformat()
            try:
                d = datetime.strptime(day, "%Y-%m-%d").date()
            except ValueError:
                return self.json(400, {"error": "date 格式应为 YYYY-MM-DD"})
            with connect() as conn:
                alarms = [self._alarm_view(r) for r in conn.execute(
                    "SELECT * FROM alarms WHERE user_id=? ORDER BY created_at DESC LIMIT 20",
                    (target,)).fetchall()]
                plans = [dict(r) for r in conn.execute(
                    "SELECT * FROM plans WHERE user_id=? AND active=1 ORDER BY times", (target,)).fetchall()]
            for pl in plans:
                pl["rule"] = rule_of(pl)
            return self.json(200, {"date": day, "tz": CONFIG["tz"],
                                   "occurrences": occurrences(target, d, self._qi(q, "horizon", 1, 1, 14)),
                                   "alarms": alarms, "plans": plans,
                                   "stats": stats(target, self._qi(q, "days", 7, 1, 365)),
                                   "records": list_records(target, self._qi(q, "days", 7, 1, 365))})

        if p == "/api/v1/plans":
            with connect() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM plans WHERE user_id=? AND active=1 ORDER BY times", (target,)).fetchall()]
            for r in rows:
                r["rule"] = rule_of(r)
            return self.json(200, {"items": rows})

        if p == "/api/v1/records":
            return self.json(200, {"items": list_records(target, self._qi(q, "days", 7, 1, 365),
                                                         q.get("history") == "1")})

        if p == "/api/v1/stats":
            days = self._qi(q, "days", 7, 1, 365)
            rng = (q.get("range") or "").strip()
            if rng.endswith("d") and rng[:-1].isdigit():
                days = int(rng[:-1])
            st = stats(target, days)
            daily = []
            for row in st["by_day"]:
                total = row["confirmed"] + row["missed"] + row["other"]
                daily.append({"date": row["date"], "confirmed": row["confirmed"],
                              "missed": row["missed"], "pending": row["other"], "total": total,
                              "completion": round(row["confirmed"] / total, 3) if total else None})
            weekly = {}
            for row in st["by_day"]:
                try:
                    d = datetime.strptime(row["date"], "%Y-%m-%d").date()
                except ValueError:
                    continue
                monday = (d - timedelta(days=d.weekday())).isoformat()
                w = weekly.setdefault(monday, {"week_start": monday, "confirmed": 0, "missed": 0,
                                               "pending": 0, "total": 0})
                w["confirmed"] += row["confirmed"]
                w["missed"] += row["missed"]
                w["pending"] += row["other"]
                w["total"] += row["confirmed"] + row["missed"] + row["other"]
            for w in weekly.values():
                w["completion"] = round(w["confirmed"] / w["total"], 3) if w["total"] else None
            return self.json(200, {"elder_id": target, "range": "%dd" % days,
                                   "totals": {k: st[k] for k in ("total", "planned", "confirmed",
                                                                 "missed", "pending", "completion",
                                                                 "streak_days", "alarms")},
                                   "daily": daily,
                                   "weekly": [weekly[k] for k in sorted(weekly)],
                                   "caliber": st["caliber"]})

        if p == "/api/v1/routine":
            return self.json(200, routine_summary(target, self._qi(q, "days", 7, 1, 60)))

        if p == "/api/v1/sessions":
            current = v1_adapter._token_of(self)
            return self.json(200, {"items": list_sessions(user["id"], current),
                                   "note": "只列当前账号的会话；演示账号用固定令牌时列表为空"})

        if p == "/api/v1/sync-log":
            ids = [target]
            if not user.get("paired_elder"):
                with connect() as conn:
                    ids += [r["elder_id"] for r in conn.execute(
                        "SELECT elder_id FROM links WHERE family_id=?", (user["id"],))]
            return self.json(200, {"items": sync_log_recent(ids, self._qi(q, "limit", 30, 1, 200)),
                                   "caliber": "只记设备/路径/条数/游标，不记内容；真机联调时用它证明数据来源"})

        if p == "/api/v1/alarms/wait":
            # 长轮询：有新的就马上回，没有就挂起，最长 timeout 秒
            try:
                since = self._qi(q, "since", 0, 0)
            except ValueError:
                since = 0
            try:
                timeout = float(q.get("timeout") or 20)
            except ValueError:
                timeout = 20.0
            timeout = max(1.0, min(timeout, 25.0))
            deadline = time.time() + timeout
            while True:
                with connect() as conn:
                    rows = conn.execute(
                        "SELECT rowid AS seq, * FROM alarms WHERE user_id=? AND rowid>?"
                        " ORDER BY rowid LIMIT 20", (target, since)).fetchall()
                    top = conn.execute("SELECT COALESCE(MAX(rowid),0) m FROM alarms"
                                       " WHERE user_id=?", (target,)).fetchone()["m"]
                if rows:
                    items = []
                    for r in rows:
                        d = self._alarm_view(r)
                        d["seq"] = r["seq"]
                        items.append(d)
                    return self.json(200, {"seq": items[-1]["seq"], "items": items,
                                           "server_time": iso(utc_now())})
                if time.time() >= deadline:
                    return self.json(200, {"seq": max(since, top), "items": [],
                                           "server_time": iso(utc_now())})
                time.sleep(0.2)

        if p in ("/api/v1/alerts", "/api/v1/alarms"):
            with connect() as conn:
                if p == "/api/v1/alerts":
                    rows = conn.execute(
                        "SELECT * FROM occurrences WHERE user_id=? AND state IN ('escalated','missed')"
                        " AND confirmed_at='' ORDER BY due_at DESC LIMIT 50", (target,)).fetchall()
                    items = []
                    for r in rows:
                        v = occ_view(r, conn)
                        v["elder_id"] = target
                        v["alert_level"] = v["level"]
                        v["thresholds"] = {"t1": CONFIG["th1"], "t2": CONFIG["th2"], "t3": CONFIG["th3"]}
                        items.append(v)
                    if q.get("envelope") == "1":
                        return self.json(200, {"elder_id": target, "items": items,
                                               "thresholds": {"t1": CONFIG["th1"], "t2": CONFIG["th2"],
                                                              "t3": CONFIG["th3"]}})
                    return self.json(200, items)
                rows = conn.execute("SELECT * FROM alarms WHERE user_id=? ORDER BY created_at DESC LIMIT 100",
                                    (target,)).fetchall()
            return self.json(200, {"items": [self._alarm_view(r) for r in rows]})

        if p == "/api/v1/events":
            with connect() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM events WHERE user_id=? ORDER BY id DESC LIMIT ?",
                    (target, self._qi(q, "limit", 200, 1, 500))).fetchall()]
            for r in rows:
                r["at_local"] = local_str(r["created_at"])
            return self.json(200, {"items": rows})

        if p == "/api/v1/outbox":
            # 待发队列里有提醒标题和实例 id：只能看自己能看的老人的消息，不能全局裸读。
            # 表里没有 user_id 列，归属写在 payload JSON 里；读不出来的一律不展示（宁可少给）。
            if user["role"] == "community":
                return self.json(403, {"error": "社区账号不能读取待发队列"})
            # 归属过滤必须在 SQL 里做。以前是先 `ORDER BY id LIMIT 200` 再在 Python 里筛 user_id，
            # 全局待发超过 200 条时（演示库跑几天就会到），本站最新的消息会被旧消息挤出窗口，
            # 桥上永远发不出去。payload 由 json.dumps(..., ensure_ascii=False) 生成，
            # 固定形态是 `{"user_id": "u-elder", ...}`，所以能直接 LIKE 定位。
            # 内层按 id DESC 取最新 200 条，外层再按 id 升序返回（保持原来的阅读顺序）。
            # 注意：这里不能用 % 格式化（payload 里的 % 和 " 会被当成转换符），一律用字符串拼接。
            esc_target = target.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = '%"user_id": "' + esc_target + '"%'
            with connect() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM (SELECT * FROM outbox WHERE delivered_at='' AND payload LIKE ? ESCAPE '\\'"
                    " ORDER BY id DESC LIMIT 200) ORDER BY id", (like,)).fetchall()]

            def _owner(row):
                try:
                    return (json.loads(row.get("payload") or "{}") or {}).get("user_id", "")
                except (ValueError, AttributeError):
                    return "-"

            rows = [r for r in rows if _owner(r) == target]
            return self.json(200, {"items": rows, "mqtt": CONFIG["mqtt_url"] or ""})

        if p == "/api/v1/export.csv":
            return self._export(q, target)

        if p == "/api/v1/sensor/presence":
            return self.json(201, ingest_presence(target, True, source=q.get("source", "sensor")))

        if p == "/api/v1/state":
            return self.json(200, sync_state_down(target, q.get("since", ""),
                                                   self._qi(q, "limit", 500, 1, 1000),
                                                   q.get("since_id", "")))

        if p == "/api/v1/preview":
            days = self._qi(q, "days", 7, 1, 365)
            day = None
            if q.get("date"):
                try:
                    day = datetime.strptime(q["date"], "%Y-%m-%d").date()
                except ValueError:
                    return self.json(422, {"error": "date 格式应为 YYYY-MM-DD"})
            items = plan_preview(target, days, day)
            return self.json(200, {"elder_id": target, "days": days, "tz": CONFIG["tz"],
                                   "count": len(items), "items": items})

        if p == "/api/v1/metrics":
            # 派发延迟之外再给队列深度与丢弃数：断网久了 outbox 会涨，运维要能一眼看出来
            data = dispatch_stats(self._qi(q, "days", 7, 1, 365))
            with connect() as conn:
                depth = conn.execute("SELECT COUNT(*) FROM outbox WHERE delivered_at=''").fetchone()[0]
            data["queue"] = {"depth": depth, "dropped": OUTBOX_STATS["dropped"],
                             "max": int(CONFIG.get("outbox_max") or 0)}
            return self.json(200, data)

        parts = p.strip("/").split("/")
        if len(parts) == 5 and parts[:3] == ["api", "v1", "occurrences"] and parts[4] == "events":
            with connect() as conn:
                occ = conn.execute("SELECT * FROM occurrences WHERE id=?", (parts[3],)).fetchone()
                if not occ or not can_view(user, occ["user_id"]):
                    return self.json(404, {"error": "实例不存在"})
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM events WHERE occurrence_id=? ORDER BY id", (parts[3],)).fetchall()]
            for r in rows:
                r["at_local"] = local_str(r["created_at"])
                try:
                    r["payload"] = json.loads(r["payload"])
                except ValueError:
                    pass
            return self.json(200, {"occurrence": occ_view(dict(occ)), "events": rows,
                                   "explain": "一次查询返回该实例的完整迁移链"})

        # ---- App 兼容
        if p in ("/api/v1/app/bundle", "/api/v1/app/due"):
            occ = occurrences(target, utc_now().astimezone(tzinfo()).date(), 1)
            now = utc_now()
            due = [o for o in occ if o["state"] in ("pending", "notified", "escalated", "snoozed")
                   and minutes_since(o["due_at_utc"], now) >= 0 and o["late_min"] <= 45]
            if p.endswith("/due"):
                return self.json(200, {"now": iso(now), "items": due})
            with connect() as conn:
                plans = [dict(r) for r in conn.execute(
                    "SELECT * FROM plans WHERE user_id=? AND active=1", (target,)).fetchall()]
            for pl in plans:
                pl["rule"] = rule_of(pl)
            return self.json(200, {"now": iso(now), "user_id": target, "plans": plans,
                                   "due": due, "occurrences": occ,
                                   "records": list_records(target, 1)})

        return self.json(404, {"error": "no route", "path": p})

    # 函数 _alarm_view：告警对外视图
    def _alarm_view(self, r):
        d = dict(r)
        d["created_local"] = local_str(r["created_at"])
        return d

    # 函数 _export：导出 CSV（按月/按人）
    def _export(self, q, target):
        kind = q.get("type", "records")
        days = self._qi(q, "days", 7, 1, 365)
        buf = io.StringIO()
        w = csv.writer(buf)
        if kind == "events":
            w.writerow(["实例", "计划", "到期(本地)", "状态", "级别", "通知时间", "确认时间", "未确认时间"])
            for o in occurrences(target, utc_now().astimezone(tzinfo()).date() - timedelta(days=days - 1), days):
                w.writerow([o["id"][:8], o["title"], o["due_at_local"], o["state"], o["level"],
                            local_str(o["notified_at"]), local_str(o["confirmed_at"]),
                            local_str(o["missed_at"])])
        elif kind == "alarms":
            w.writerow(["时间(本地)", "类型", "级别", "说明", "已读"])
            with connect() as conn:
                for r in conn.execute("SELECT * FROM alarms WHERE user_id=? ORDER BY created_at DESC",
                                      (target,)).fetchall():
                    w.writerow([local_str(r["created_at"]), r["kind"], r["level"], r["message"],
                                "是" if r["acked_at"] else "否"])
        else:
            w.writerow(["时间", "类型", "数值", "单位", "备注", "记录人", "版本", "已被更正为", "已删除"])
            for r in list_records(target, days, include_history=True):
                w.writerow([r["occurred_at"], r["type"], r["value"], r["unit"], r["note"],
                            r["created_by"], r["revision"], r["superseded_by"][:8],
                            "是" if r["deleted"] else "否"])
        raw = ("\ufeff" + buf.getvalue()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", "attachment; filename=caremate-%s.csv" % kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    # 函数 _need_edit：写操作权限校验：老人只能动自己的，家属/社区按角色限制
    def _need_edit(self, user, target):
        if user["role"] == "elder" and target == user["id"]:
            return True
        if user["role"] == "community":
            return False
        lnk = can_view(user, target)
        return bool(lnk and lnk.get("can_edit"))

    def _may_touch(self, user, table, rid):
        """按资源 id 反查归属：任何"按 id 直改"的接口都要先过这一关。

        不校验归属时，只要知道 id 就能改到别人家的计划/记录，甚至删掉别人的记录修订链。
        """
        with connect() as conn:
            row = conn.execute("SELECT user_id FROM %s WHERE id=?" % table, (rid,)).fetchone()
        if not row:
            return None
        return row["user_id"] if self._need_edit(user, row["user_id"]) else None

    # ---------------- POST
    def _post(self):
        p = urlparse(self.path).path
        try:
            body = self.body_json()
        except ValueError:
            return self.json(400, {"error": "请求体不是合法 JSON"})

        # 颐伴手机端 /v1/* 的写接口（body 已在上面解析，直接传下去）
        if v1_adapter.handle_body(self, p, body, "POST"):
            return

        if p in ("/api/v1/auth/pair", "/api/v1/bind"):
            # 配对码 → 会话令牌（文档 4.2.7：不发账号密码；4 位码靠限速防枚举）
            ip = (self.headers.get("X-Forwarded-For") or self.client_address[0] or "").split(",")[0].strip()
            if pair_rate_limited(ip):
                self.send_header_retry = 60
                return self.json(429, {
                    "error": "配对尝试过于频繁（每分钟最多 %d 次），请 1 分钟后再试"

                             % CONFIG["pair_per_min"],
                    "retry_after": 60})
            # 三种写法都认：pairing_code（看板表单）、pair_code（手机族 /v1/pair 的字段名）、code
            code = str(body.get("pairing_code") or body.get("pair_code")
                       or body.get("code") or "").strip()
            with connect() as conn:
                elder = conn.execute("SELECT * FROM users WHERE bind_code=? AND role='elder'",
                                     (code,)).fetchone()
            if not elder:
                return self.json(404, {"error": "配对码不存在"})
            token = "ses-" + secrets.token_urlsafe(24)
            expires = iso(utc_now() + timedelta(days=int(body.get("days", 30))))
            label = str(body.get("label", "照护者"))[:40]
            with _lock, connect() as conn:
                conn.execute("INSERT INTO sessions (token,user_id,elder_id,label,created_at,expires_at)"
                             " VALUES (?,?,?,?,?,?)",
                             (token, "u-family", elder["id"], label, iso(utc_now()), expires))
                conn.execute("INSERT OR IGNORE INTO links (family_id,elder_id,can_edit,created_at)"
                             " VALUES (?,?,?,?)", ("u-family", elder["id"], 1, iso(utc_now())))
            return self.json(201, {"token": token, "elder_id": elder["id"], "name": elder["name"],
                                   "expires_at": expires, "role": "family",
                                   "hint": "把 token 填进页面右上角，或直接留在浏览器里"})

        if p == "/api/v1/auth/logout":
            token = self.headers.get("X-Token") or ""
            with _lock, connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token=?", (token,))
            return self.json(200, {"ok": True})

        user = self.me()
        if not user:
            return self.json(401, {"error": "令牌无效"})
        # 契约用 elder_id；缺省时按「配对老人 → 家属绑定的第一个老人 → 自己」解析
        target = body.get("elder_id") or body.get("user_id") or user.get("paired_elder")
        if not target and user["role"] != "elder":
            with connect() as conn:
                row = conn.execute(
                    "SELECT elder_id FROM links WHERE family_id=? ORDER BY created_at LIMIT 1",
                    (user["id"],)).fetchone()
            target = row["elder_id"] if row else None
        target = target or user["id"]

        if p == "/api/v1/events":
            # body 已在 _post 开头解析过，必须复用；再调 body_json() 会等新字节挂住
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有权限"})
            events = body.get("events") if isinstance(body, dict) else body
            return self.json(200, sync_events_up(target, events or []))

        if p == "/api/v1/sessions/revoke":
            current = v1_adapter._token_of(self)
            want_token = (body.get("token") or "").strip() if isinstance(body, dict) else ""
            want_sid = (body.get("sid") or "").strip() if isinstance(body, dict) else ""
            if not want_token and not want_sid and not body.get("all"):
                return self.json(422, {"error": "要么给 sid（下线单台），要么给 all=true"})
            res = revoke_sessions(user["id"], token=want_token,
                                  keep_current=current if body.get("all") else "",
                                  sid=want_sid)
            return self.json(200, dict(res, note="被下线的设备下次请求会拿到 401，需要重新配对"))

        if p == "/api/v1/alarm":
            return self.json(201, sync_alarm_up(target, body.get("kind") or "sos",
                                                body.get("note", ""), body.get("device", "")))


        parts = p.strip("/").split("/")
        if len(parts) == 5 and parts[:3] == ["api", "v1", "occurrences"] and parts[4] == "events":
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有权限"})
            # 实例必须属于 target：否则家属 A 可以拿 body 里的 elder_id=A、路径里的 oid=B 去改别人家的状态
            with connect() as conn:
                occ = occ_row(conn, parts[3])
            if not occ or occ["user_id"] != target:
                return self.json(404, {"error": "实例不存在"})
            try:
                payload = dict(body)
                payload.setdefault("note", body.get("note", ""))
                return self.json(201, transition(parts[3], body.get("action", "confirmed"),
                                                 actor=body.get("actor") or user["id"],
                                                 source=body.get("source", "web"),
                                                 client_ts=body.get("client_ts", ""),
                                                 payload=payload))
            except LookupError as e:
                return self.json(404, {"error": str(e)})
            except (ChildProcessError, TimeoutError) as e:
                return self.json(409, {"error": str(e)})
            except ValueError as e:
                return self.json(422, {"error": str(e)})

        if p == "/api/v1/occurrences/action":
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有权限"})
            try:
                with connect() as conn:
                    if body.get("occurrence"):
                        oid = body["occurrence"]
                        occ = occ_row(conn, oid)
                        if not occ or occ["user_id"] != target:
                            return self.json(404, {"error": "实例不存在"})
                    else:
                        today = utc_now().astimezone(tzinfo()).date()
                        ensure_occurrences(target, today - timedelta(days=1), today + timedelta(days=1), conn)
                        # 用本地墙钟 slot_local 匹配：以前拿 due_at LIKE '<本地日>T%' 找，
                        # 本地 00:00–07:59 的提醒 due_at 落在前一天（UTC），永远找不到 → 一直是 422
                        slot = str(body["slot"])[:16]
                        row = conn.execute(
                            "SELECT id FROM occurrences WHERE plan_id=? AND user_id=? AND slot_local=?",
                            (body["plan_id"], target, slot)).fetchone()
                        if not row:
                            raise ValueError("找不到对应实例，请先刷新")
                        oid = row["id"]
                return self.json(201, transition(oid, body["action"],
                                                 actor=body.get("actor") or user["id"],
                                                 source=body.get("source", "app"),
                                                 client_ts=body.get("client_ts", "")))
            except KeyError as e:
                return self.json(422, {"error": "缺少字段 %s" % e})
            except LookupError as e:
                return self.json(404, {"error": str(e)})
            except ChildProcessError as e:
                return self.json(409, {"error": str(e)})
            except ValueError as e:
                return self.json(422, {"error": str(e)})

        if p == "/api/v1/plans":
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有编辑权限"})
            try:
                pid = save_plan(target, body)["id"]
                return self.json(201, self._plan_view(target, pid))
            except (KeyError, ValueError) as e:
                return self.json(422, {"error": "参数不合法：%s" % e})

        if p == "/api/v1/records":
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有编辑权限"})
            try:
                rid = add_record(target, body, user["id"])["id"]
                return self.json(201, self._record_view(rid))
            except (KeyError, ValueError) as e:
                return self.json(422, {"error": str(e)})

        if p == "/api/v1/alarms/ack":
            # 单条 {"id": "..."}，或整批 {"all": true}：积压十几条时家属不该一条条点，
            # 满屏红字反而看不出哪条是新的。
            with _lock, connect() as conn:
                if body.get("all"):
                    cur = conn.execute("UPDATE alarms SET acked_at=? WHERE user_id=? AND acked_at=''",
                                       (iso(utc_now()), target))
                    return self.json(200, {"acked": cur.rowcount, "all": True})
                conn.execute("UPDATE alarms SET acked_at=? WHERE id=? AND user_id=?",
                             (iso(utc_now()), body.get("id", ""), target))
            return self.json(200, {"acked": body.get("id")})

        if p == "/api/v1/sensor/presence":
            # presence 会压掉"久未活动"告警，是安全信号，必须是有编辑权的账号/设备才能写
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有权限上报该老人的传感器数据"})
            return self.json(201, ingest_presence(target, bool(body.get("present", True)),
                                                  body.get("source", "sensor")))

        if p == "/api/v1/notify/test":
            r = notify("test", body.get("message", "这是一条测试通知"),
                       {"user_id": target, "by": user["id"]})
            return self.json(200 if r.get("sent") else 409, r)

        if p in ("/api/v1/sos", "/api/v1/alerts/sos"):
            if not (user["id"] == target or self._need_edit(user, target)):
                return self.json(403, {"error": "没有权限"})
            return self.json(201, sos(target, user["id"], body.get("note", ""),
                                      body.get("device", "")))

        if p == "/api/v1/community/webhook":
            if user["role"] != "community":
                return self.json(403, {"error": "需要社区角色（comm-demo-2026）"})
            try:
                lvl = int(body.get("level", 2))
            except (TypeError, ValueError):
                lvl = 2
            lvl = max(1, min(3, lvl))
            aid = raise_alarm(target, body.get("kind", "community"), lvl, "",
                              body.get("message", "社区上报"))
            return self.json(201, {"id": aid,
                                   "webhook": CONFIG["webhook_url"] or "(未配置，已落本地告警)"})

        if p == "/api/v1/outbox/drain":
            # 只有老人/家属令牌能标记已发（bridge.py 用家属令牌跑）；社区视角只读，不能把消息吃掉
            if user["role"] == "community":
                return self.json(403, {"error": "社区账号不能消费待发队列"})
            with _lock, connect() as conn:
                rows = conn.execute("SELECT * FROM outbox WHERE delivered_at='' LIMIT 200").fetchall()
                conn.executemany("UPDATE outbox SET delivered_at=? WHERE id=?",
                                 [(iso(utc_now()), r["id"]) for r in rows])
            return self.json(200, {"delivered": len(rows)})

        if p == "/api/v1/dev/scheduler/tick":
            if user["role"] == "community":
                return self.json(403, {"error": "社区账号不能手动触发调度"})
            return self.json(200, scheduler_tick())

        return self.json(404, {"error": "no route", "path": p})

    # 函数 _put：PUT 的具体处理（改计划等）
    def _put(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        user = self.me()
        if not user:
            return self.json(401, {"error": "令牌无效"})
        if len(parts) == 4 and parts[:3] == ["api", "v1", "plans"]:
            try:
                body = self.body_json()
            except ValueError:
                return self.json(400, {"error": "请求体不是合法 JSON"})
            target = body.get("elder_id") or body.get("user_id") or user.get("paired_elder") or user["id"]
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有编辑权限"})
            try:
                save_plan(target, body, plan_id=parts[3])
                return self.json(200, self._plan_view(target, parts[3]))
            except (KeyError, ValueError) as e:
                return self.json(422, {"error": "参数不合法：%s" % e})
        # 颐伴手机端的 /v1/* 也走 PUT：陪伴记录上云（PUT /v1/companion/snapshot）
        if urlparse(self.path).path.startswith("/v1/"):
            try:
                body = self.body_json()
            except ValueError:
                return self.json(400, {"error": "请求体不是合法 JSON"})
            if v1_adapter.handle_body(self, urlparse(self.path).path, body, "PUT"):
                return
        return self.json(404, {"error": "no route"})

    # 函数 _patch：PATCH 的具体处理（改记录、暂停计划等）
    def _patch(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        user = self.me()
        if not user:
            return self.json(401, {"error": "令牌无效"})
        try:
            _body = self.body_json()
        except ValueError:
            return self.json(400, {"error": "请求体不是合法 JSON"})
        if v1_adapter.handle_body(self, "/" + "/".join(parts), _body, "PATCH"):
            return
        if len(parts) == 4 and parts[:3] == ["api", "v1", "records"]:
            if not self._may_touch(user, "records", parts[3]):
                return self.json(404, {"error": "记录不存在"})
            try:
                r = correct_record(parts[3], _body, user["id"])
                return self.json(200, self._record_view(r["id"]))
            except ValueError as e:
                return self.json(422, {"error": str(e)})
        if len(parts) == 4 and parts[:3] == ["api", "v1", "plans"]:
            try:
                body = _body
                target = body.get("elder_id") or body.get("user_id") or user.get("paired_elder") or user["id"]
                if not self._need_edit(user, target):
                    return self.json(403, {"error": "没有编辑权限"})
                if not self._may_touch(user, "plans", parts[3]):
                    return self.json(404, {"error": "计划不存在"})
                save_plan(target, body, plan_id=parts[3])
                return self.json(200, self._plan_view(target, parts[3]))
            except (KeyError, ValueError) as e:
                return self.json(422, {"error": "参数不合法：%s" % e})
        return self.json(404, {"error": "no route"})

    # 函数 _delete：DELETE 的具体处理（删记录/删计划）
    def _delete(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        user = self.me()
        if not user:
            return self.json(401, {"error": "令牌无效"})
        if v1_adapter.handle_body(self, "/" + "/".join(parts), {}, "DELETE"):
            return
        if len(parts) == 4 and parts[:3] == ["api", "v1", "records"]:
            if not self._may_touch(user, "records", parts[3]):
                return self.json(404, {"error": "记录不存在"})
            try:
                return self.json(200, delete_record(parts[3], user["id"]))
            except TimeoutError as e:
                return self.json(409, {"error": str(e)})
            except ValueError as e:
                return self.json(422, {"error": str(e)})
        if len(parts) == 4 and parts[:3] == ["api", "v1", "plans"]:
            q = parse_qs(urlparse(self.path).query)
            # 家属的会话令牌没有 user_id 这个身份，只有 paired_elder。
            # 以前默认退回 user["id"]（家属自己），删计划必然 403。
            target = (q.get("user_id") or [user.get("paired_elder") or user["id"]])[0]
            if not self._need_edit(user, target):
                return self.json(403, {"error": "没有编辑权限"})
            with _lock, connect() as conn:
                row = conn.execute("SELECT id FROM plans WHERE id=? AND user_id=?",
                                   (parts[3], target)).fetchone()
            if not row:
                return self.json(404, {"error": "计划不存在"})
            # 软删除：行留着、active=0，手机端增量拉取才收得到 deleted:true。
            # 以前是硬删——删完 tombstone 就没了，断网的手机第二天照旧提醒（医生停了
            # "每天 8:00 阿司匹林"，老人还按点吃）。
            save_plan(target, {"active": 0}, plan_id=parts[3])
            return self.json(200, {"deleted": parts[3]})
        return self.json(404, {"error": "no route"})


class Server(ThreadingHTTPServer):
    # 重启时旧连接会短暂停在 FIN-WAIT/TIME-WAIT；allow_reuse_address=False 会让
    # 新进程 bind 失败、systemd 反复重启。SO_REUSEADDR 不会让两个进程同时监听。
    allow_reuse_address = True
    daemon_threads = True


# 函数 prune_orphans：删掉孤儿实例（以及它们的同步映射）。两类孤儿：
#   1. 计划行已经不存在（早期看板硬删计划留下的；云端那 9 条 late_min=691 的重复行就是这么来的）；
#   2. 计划还在但已删/停用（active=0），实例却还是没处理完的 pending/notified/snoozed/escalated。
#      1.6.0 之前删计划不清这些，升级后它们永远挂在家属看板「今日实例」里（2026-12-22 反馈）。
#      已确认 confirmed / 未确认 missed 不动——那是真实发生过的记录。
def prune_orphans(verbose=True):
    removed = 0
    with _lock, connect() as conn:
        rows = conn.execute("SELECT o.id FROM occurrences o LEFT JOIN plans p ON p.id=o.plan_id"
                            " WHERE p.id IS NULL OR (p.active=0 AND o.state IN"
                            " ('pending','notified','snoozed','escalated'))").fetchall()
        ids = [r["id"] for r in rows]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            qs = ",".join("?" * len(chunk))
            conn.execute("DELETE FROM occurrences WHERE id IN (%s)" % qs, chunk)
            try:
                conn.execute("DELETE FROM v1_rowseq WHERE kind='occurrence' AND local_id IN (%s)" % qs, chunk)
            except sqlite3.OperationalError:
                pass
            removed += len(chunk)
        conn.commit()
    if verbose:
        print("孤儿实例清理：删掉 %d 条（计划已不存在，或计划已删/停用但实例还没处理完）" % removed)
    return removed


# 函数 main：命令行入口：参数解析、启动 HTTP 服务与调度线程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--backup", action="store_true", help="做一次在线备份后退出（给 cron 用）")
    ap.add_argument("--demo", action="store_true",
                    help="演示预设：升级阈值 1/3/10 分钟、等会儿 5 分钟")
    ap.add_argument("--notify-test", metavar="URL",
                    help="真的往这个地址 POST 一条通知，验证通道（用你自己的 webhook/短信网关）")
    ap.add_argument("--preview", type=int, metavar="DAYS",
                    help="打印未来 N 天的排程表后退出（第 1 步「拿纸对一遍」）")
    ap.add_argument("--reset-data", action="store_true",
                    help="清空业务数据（计划/实例/事件/记录/告警/待发队列），保留账号；必须同时给 --yes")
    ap.add_argument("--seed", action="store_true", help="配合 --reset-data：清完重建三条演示计划")
    ap.add_argument("--yes", action="store_true", help="确认执行破坏性操作（--reset-data 需要）")
    ap.add_argument("--prune-orphans", action="store_true",
                    help="删掉计划已不存在的实例（看板硬删计划留下的孤儿），启动时也会自动跑一次")
    ap.add_argument("--prune-sessions", action="store_true",
                    help="清掉已过期与超过 90 天没续期的配对会话（服务运行时每小时也会自动清一次）")
    ap.add_argument("--renew-sessions", action="store_true",
                    help="把全部配对会话（含已过期的）顺延 --renew-days 天，救回端上还存着的旧令牌")
    ap.add_argument("--renew-days", type=int, default=30, metavar="N",
                    help="--renew-sessions 的顺延天数，默认 30")
    ap.add_argument("--prune-companion", action="store_true",
                    help="清掉按天归档里超过保留期的陪伴记录（默认 90 天，见 --keep-days）")
    ap.add_argument("--keep-days", type=int, default=90, metavar="N",
                    help="--prune-companion 的保留天数，默认 90")
    ap.add_argument("--tls-cert", metavar="PEM",
                    help="HTTPS 证书链文件；配上 --tls-key 后服务以 https 提供")
    ap.add_argument("--tls-key", metavar="PEM", help="HTTPS 私钥文件（与 --tls-cert 配套）")
    args = ap.parse_args()

    init_db()
    if args.reset_data:
        if not args.yes:
            print("--reset-data 会删除全部业务数据（账号和绑定保留）。确认请加 --yes：")
            print("  python server.py --reset-data --yes%s" % (" --seed" if args.seed else ""))
            return 2
        reset_data(reseed=args.seed)
        return 0
    if args.prune_orphans:
        prune_orphans()
        return
    if args.prune_sessions:
        res = purge_sessions()
        print("会话清理：过期 %d 条、超过 90 天未续期 %d 条，剩余 %d 条"
              % (res["expired"], res["stale"], res["left"]))
        return
    if args.renew_sessions:
        res = renew_sessions(days=args.renew_days)
        print("会话续期：%d 条全部顺延到 %s（其中原本已过期 %d 条），剩余 %d 条"
              % (res["renewed"], res["expires_at"], res["was_expired"], res["left"]))
        return
    if args.prune_companion:
        res = purge_companion(keep_days=args.keep_days)
        print("陪伴归档清理：保留 %d 天（早于 %s 的删掉），删除 %d 条，剩余 %d 条"
              % (res["keep_days"], res["horizon"], res["deleted"], res["left"]))
        return
    if args.backup:
        do_backup()
        return
    if args.notify_test:
        CONFIG["webhook_url"] = args.notify_test
        print("往 %s 发一条测试通知……" % args.notify_test)
        print(notify("test", "CareMate 通知通道自测", {"at": iso(utc_now())}))
        return
    if args.demo:
        CONFIG.update({"th1": 1, "th2": 3, "th3": 10, "snooze_gap": 5})
        print("演示预设：升级 1/3/10 分钟，等会儿 5 分钟")
    if args.preview:
        rows = plan_preview("u-elder", args.preview)
        print("未来 %d 天共 %d 次提醒（时区 %s）" % (args.preview, len(rows), CONFIG["tz"]))
        print("%-12s %-6s %-12s %s" % ("日期", "时刻", "规则", "计划"))
        for r in rows:
            print("%-12s %-6s %-12s %s" % (r["date"], r["time"], r["rule"], r["title"]))
        return
    with connect() as conn:
        today = utc_now().astimezone(tzinfo()).date()
        for r in conn.execute("SELECT id FROM users WHERE role='elder'").fetchall():
            ensure_occurrences(r["id"], today - timedelta(days=1), today + timedelta(days=1), conn)

    # 启动时顺手清一次孤儿实例：老库升级上来、或者看板曾经硬删过计划都会有残留
    try:
        prune_orphans()
    except sqlite3.Error as e:
        print("[startup] 孤儿实例清理跳过：%s" % e)

    try:
        srv = Server((args.host, args.port), Handler)
    except OSError as e:
        print("启动失败：端口 %d 已被占用（%s）" % (args.port, e))
        print("先关掉旧窗口，或换端口： python server.py --port 8001")
        return

    scheme = "http"
    if args.tls_cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        try:
            ctx.load_cert_chain(args.tls_cert, args.tls_key or args.tls_cert)
        except (FileNotFoundError, ssl.SSLError) as e:
            print("HTTPS 证书加载失败：%s" % e)
            srv.server_close()
            return 2
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        scheme = "https"

    stop_evt = threading.Event()
    if CONFIG["scheduler"]:
        threading.Thread(target=scheduler_loop, args=(stop_evt,), daemon=True).start()

    print("项目目录：", BASE)
    print("数据库  ：", DB_PATH, "| 时区：", CONFIG["tz"], "| 模式：", CONFIG["mode"])
    print("CareMate 云端 v%s 已启动（调度器 %s）：" % (VERSION, "开" if CONFIG["scheduler"] else "关"))
    print("  总入口    %s://%s:%d/" % (scheme, args.host, args.port))
    print("  App 端    %s://%s:%d/app" % (scheme, args.host, args.port))
    print("  家属看板  %s://%s:%d/dashboard" % (scheme, args.host, args.port))
    print("令牌：老人 %s / 家属 %s / 社区 %s（配对码 %s）"
      % (CONFIG["elder_token"], CONFIG["family_token"],
         CONFIG["community_token"], CONFIG["pair_code"]))
    def _on_term(signum, frame):
        # docker stop / systemctl stop 发的是 SIGTERM；容器里我们是 PID 1，
        # PID 1 对默认信号处置免疫，不接这个信号就只能等 10 秒被 SIGKILL（退出码 137）。
        print("\n收到退出信号 %d，正在收尾…" % signum)
        stop_evt.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_sig, _on_term)
        except (ValueError, OSError):
            pass

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        stop_evt.set()
        srv.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
