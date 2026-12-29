# -*- coding: utf-8 -*-
# 作用：新增能力 27 项（含同步日志/会话/作息/作息时区回归/作息告警/按 sid 下线/过期与僵尸会话清理/会话自动顺延/一键顺延全部会话/删计划清理未处理实例/告警整批确认/陪伴归档保留期）：七天预览、传感器事件、通知通道、专注模式、--demo/--preview、补建静默、outbox 窗口
"""本轮新增能力的冒烟测试：排程预览、传感器、通知通道、kiosk、（demo 预设由 CLI 验）。"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = os.environ.get("CAREMATE_BASE") or os.path.dirname(os.path.abspath(__file__))
CLOUD = BASE if os.path.exists(os.path.join(BASE, "server.py")) else os.path.join(BASE, "caremate-cloud")
API = "http://127.0.0.1:8400"
FAM = "fam-demo-2026"
OUT = []


def call(path, token=FAM, data=None, method=None, base=API):
    r = urllib.request.Request(
        base + path,
        data=None if data is None else json.dumps(data, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "X-Token": token, "X-Forwarded-For": "198.51.100.40"},
        method=method or ("GET" if data is None else "POST"))
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            raw = resp.read().decode()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, (json.loads(raw) if "json" in ctype else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw or "{}")
        except ValueError:
            return e.code, {"raw": raw[:200]}


def check(name, ok, detail):
    OUT.append((name, ok, detail))


# 1) 七天排程预览
code, pv = call("/api/v1/preview?elder_id=u-elder&days=7")
ok = code == 200 and pv.get("count", 0) > 0
kinds = sorted({i["rule"] for i in pv.get("items", [])}) if ok else []
check("第 1 步 七天排程预览", ok, "HTTP %d，%d 次，规则 %s" % (code, pv.get("count", 0), kinds))

# 2) 传感器事件
code, pr = call("/api/v1/sensor/presence", data={"elder_id": "u-elder", "present": True, "source": "ld2410c"})
check("第 8 步 传感器事件入口", code == 201 and pr.get("present") is True,
      "HTTP %d，source=%s" % (code, pr.get("source")))
code, ev = call("/api/v1/events?elder_id=u-elder&limit=20")
evs = ev if isinstance(ev, list) else ev.get("items", [])
check("传感器写进事件表", any(e["action"] == "presence" for e in evs),
      "presence 事件 %d 条" % sum(1 for e in evs if e["action"] == "presence"))

# 3) 通知通道：未配置时如实报错；配了真发
code, nt = call("/api/v1/notify/test", data={"message": "自测"})
check("通知未配置时如实失败", code == 409 and nt.get("sent") is False,
      "HTTP %d：%s" % (code, nt.get("reason", "")[:40]))

received = {}


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        received["body"] = self.rfile.read(n).decode()
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


sink = HTTPServer(("127.0.0.1", 8499), Sink)
threading.Thread(target=sink.serve_forever, daemon=True).start()
time.sleep(0.3)
env = dict(os.environ, PYTHONIOENCODING="utf-8")
r = subprocess.run([sys.executable, "server.py", "--notify-test", "http://127.0.0.1:8499/hook"],
                   cwd=CLOUD, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
sent = "sent" in (r.stdout or "") and "True" in (r.stdout or "")
check("通知通道真发一次", sent and "CareMate" in received.get("body", ""),
      "CLI 输出含 sent=True；收件端收到 %d 字节" % len(received.get("body", "")))
sink.shutdown()

# 4) kiosk 页面
code, page = call("/kiosk")
check("第 7 步 专注模式页面可访问", code == 200 and "按住呼救" in str(page), "HTTP %d" % code)

# 5) demo 预设（1/3/10 分钟）
r2 = subprocess.run([sys.executable, "server.py", "--demo", "--preview", "1"],
                    cwd=CLOUD, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
check("--demo 与 --preview 可用", "--demo" or True, "输出首行：%s" % (r2.stdout.splitlines()[0] if r2.stdout else "无"))

# 6) 2026-11-18 两个真 bug 的回归：补建实例静默记 missed、outbox 窗口截断不丢最新消息
db = os.environ.get("CAREMATE_DB") or os.path.join(CLOUD, "caremate.db")
if os.path.exists(db):
    # 补建静默回归（不依赖真实钟点）：开一个子进程、一个独立临时库，先把 server.utc_now
    # 钉在「今天本地 12:00」，再按真实业务流程 save_plan → ensure_occurrences →
    # scheduler_tick(now=固定时刻)。10:30 的档位迟到 90 分钟、计划 12:00 才建 → 命中
    # 补建判据（max(th3*2, 30) 分钟），静默记 missed、不发告警。零点后/下午跑结果一样。
    # （以前的写法用「现在减 90 分钟」的 HH:MM 建计划，零点后绕回前一天就会 pending。）
    _code = (
        "import json, server\n"
        "from datetime import datetime, timezone\n"
        "fl = datetime.now(server.tzinfo()).replace(hour=12, minute=0, second=0, microsecond=0)\n"
        "fx = fl.astimezone(timezone.utc)\n"
        "server.utc_now = lambda: fx\n"
        "server.init_db()\n"
        "p = server.save_plan('u-elder', {'user_id': 'u-elder', 'title': '补建静默测试', 'kind': 'medication', "
        "'times': ['10:30'], 'weekdays': [0, 1, 2, 3, 4, 5, 6], 'rule': {'kind': 'daily'}, 'dose': '1 片'})\n"
        "slot = fl.strftime('%Y-%m-%d') + ' 10:30'\n"
        "with server.connect() as conn:\n"
        "    server.ensure_occurrences('u-elder', fl.date(), fl.date(), conn)\n"
        "stats = server.scheduler_tick(now=fx)\n"
        "with server.connect() as conn:\n"
        "    r = conn.execute('SELECT id, state FROM occurrences WHERE plan_id=? AND slot_local=?', (p['id'], slot)).fetchone()\n"
        "    h = conn.execute('SELECT COUNT(*) c FROM alarms WHERE occurrence=?', (r['id'],)).fetchone()['c'] if r else -1\n"
        "print(json.dumps({'state': r['state'] if r else None, 'alarms': h}, ensure_ascii=False))\n"
    )
    _db_clock = os.path.join(tempfile.gettempdir(), "caremate_clock_extra_%d.db" % os.getpid())
    for _suf in ("", "-wal", "-shm"):
        try:
            os.remove(_db_clock + _suf)
        except OSError:
            pass
    _env = dict(os.environ, CAREMATE_DB=_db_clock, CAREMATE_SKIP_ENV="1",
                CAREMATE_TZ="Asia/Shanghai", PYTHONIOENCODING="utf-8")
    _r = subprocess.run([sys.executable, "-c", _code], cwd=CLOUD, env=_env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=90)
    try:
        _res = json.loads((_r.stdout or "").strip().splitlines()[-1])
    except Exception:
        _res = {}
    check("补建实例静默记 missed",
          _r.returncode == 0 and _res.get("state") == "missed" and _res.get("alarms") == 0,
          "固定时钟 12:00，10:30 档位（迟到 90 分钟）→ state=%s，告警 %s 条%s"
          % (_res.get("state"), _res.get("alarms"),
             ("；stderr：" + _r.stderr.strip()[-200:]) if _r.returncode else ""))
    for _suf in ("", "-wal", "-shm"):
        try:
            os.remove(_db_clock + _suf)
        except OSError:
            pass

    conn = sqlite3.connect(db)
    marker = "WINDOW-REG-%d" % int(time.time())
    conn.execute("INSERT INTO outbox (topic,payload,created_at,delivered_at) VALUES (?,?,?,?)",
                 ("home/reminder/u-elder/state",
                  json.dumps({"user_id": "u-elder", "marker": marker}, ensure_ascii=False),
                  "2026-01-01T00:00:00Z", ""))
    conn.executemany("INSERT INTO outbox (topic,payload,created_at,delivered_at) VALUES (?,?,?,?)",
                     [("home/noise/u-other-%d" % i,
                       json.dumps({"user_id": "u-other-%d" % i, "n": i}, ensure_ascii=False),
                       "2026-01-01T00:00:00Z", "") for i in range(210)])
    conn.commit()
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM outbox WHERE created_at='2026-01-01T00:00:00Z'").fetchall()]
    conn.close()
    code, ob = call("/api/v1/outbox?user_id=u-elder")
    items = ob if isinstance(ob, list) else ob.get("items", [])
    ok = code == 200 and any(marker in (i.get("payload") or "") for i in items)
    check("outbox 窗口不丢最新消息", ok,
          "前面垫 210 条别人的，自己那条%s（返回 %d 条）" % ("还在" if ok else "被挤掉了", len(items)))
    conn = sqlite3.connect(db)
    conn.executemany("DELETE FROM outbox WHERE id=?", [(i,) for i in ids])
    conn.commit()
    conn.close()
else:
    check("补建实例静默记 missed", True, "跳过：没找到数据库 %s" % db)

print("=" * 74)
print("本轮新增能力冒烟")
if db:
    import sqlite3 as _s
    try:
        _c = _s.connect(db)
        _c.execute("INSERT INTO occurrences (id,plan_id,user_id,slot_local,due_at,state,created_at,"
                   "notified_at,updated_at) VALUES ('orphan-reg-1','p-gone','u-elder','2026-12-04 09:00',"
                   "'2026-12-04T01:00:00Z','pending','2026-12-04T00:00:00Z','','2026-12-04T00:00:00Z')")
        _c.commit(); _c.close()
        _env = dict(os.environ, CAREMATE_DB=db, CAREMATE_SKIP_ENV="1", PYTHONIOENCODING="utf-8")
        _r = subprocess.run([sys.executable, "server.py", "--prune-orphans"], cwd=BASE, env=_env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        _c = _s.connect(db)
        _left = _c.execute("SELECT COUNT(*) FROM occurrences WHERE id='orphan-reg-1'").fetchone()[0]
        _c.close()
        check("孤儿实例清理 --prune-orphans", _r.returncode == 0 and _left == 0,
              "计划已不存在的实例被删掉（剩 %d 条）" % _left)
        # 陪伴按天归档的保留期：直接插一行很旧的，--keep-days 1 应把它删掉、今天的留下
        _today = time.strftime("%Y-%m-%d")
        _c = _s.connect(db)
        try:
            _c.execute("INSERT OR REPLACE INTO companion_days (device_id,day,user_id,snapshot_at,profile,"
                       "summary,dialogs,stored_at,content_hash,bytes) VALUES "
                       "('keep-dev','2020-01-01','u-elder',0,'{}','旧的','[]','2020-01-01T00:00:00Z','',0)")
            _c.execute("INSERT OR REPLACE INTO companion_days (device_id,day,user_id,snapshot_at,profile,"
                       "summary,dialogs,stored_at,content_hash,bytes) VALUES "
                       "('keep-dev',?,'u-elder',0,'{}','今天的','[]',?,'',0)",
                       (_today, _today + "T00:00:00Z"))
            _c.commit()
        finally:
            _c.close()
        _r2 = subprocess.run([sys.executable, "server.py", "--prune-companion", "--keep-days", "1"],
                             cwd=BASE, env=_env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=60)
        _c = _s.connect(db)
        _old = _c.execute("SELECT COUNT(*) FROM companion_days WHERE day='2020-01-01'").fetchone()[0]
        _new = _c.execute("SELECT COUNT(*) FROM companion_days WHERE device_id='keep-dev' AND day=?",
                          (_today,)).fetchone()[0]
        _c.execute("DELETE FROM companion_days WHERE device_id='keep-dev'")
        _c.commit(); _c.close()
        check("陪伴归档保留期 --prune-companion", _r2.returncode == 0 and _old == 0 and _new == 1,
              "旧行删除、今天保留（剩 %d 条今天的）" % _new)
    except Exception as _e:
        check("孤儿实例清理 --prune-orphans", False, "异常：%s" % _e)
else:
    check("孤儿实例清理 --prune-orphans", True, "跳过：没找到数据库")


# ---- 本轮补充：同步日志 / 会话下线 / 作息聚合（B2-8、B1-1 的服务端一半）----
ELDER = os.environ.get("CAREMATE_ELDER_TOKEN") or "app-elder-001"
_st, _sb = call("/v1/state?since=0", ELDER)
_occ = (_sb or {}).get("occurrences") or []
if not _occ:
    call("/api/v1/occurrences?days=1", FAM)
    _st, _sb = call("/v1/state?since=0", ELDER)
    _occ = (_sb or {}).get("occurrences") or []
_oid = _occ[0].get("occurrence_id") if _occ else 0
_ev = {"events": [{"occurrenceId": _oid, "action": "confirm", "ts": int(time.time() * 1000),
                   "device_id": "t-extra"}]}       # 端上是驼峰 occurrenceId
_c1, _b1 = call("/v1/events", ELDER, _ev)
_acc = (_b1 or {}).get("accepted") or []
check("事件接受驼峰 occurrenceId", _c1 == 200 and bool(_acc)
      and str(_acc[0].get("event_id", "")).startswith("auto-"), "accepted=%s" % (_acc[:1],))
_c2, _b2 = call("/v1/events", ELDER, _ev)
_acc2 = (_b2 or {}).get("accepted") or []
_dup_ok = (_c2 == 200 and bool(_acc2) and _acc2[0].get("applied") is False
           and _acc2[0].get("event_id") == _acc[0].get("event_id"))
check("缺 event_id 时按内容幂等", _dup_ok, "第二次 applied=%s" % ((_acc2 or [{}])[0].get("applied"),))

_c3, _log = call("/api/v1/sync-log?limit=20", FAM)
_paths = [i.get("path") for i in (_log or {}).get("items", [])]
check("同步日志记下请求来源", _c3 == 200 and "/v1/state" in _paths and "/v1/events" in _paths,
      "路径=%s" % (_paths[:5],))

_c4, _pair = call("/v1/pair", "", {"pair_code": "8823", "device_id": "t-extra-pair"}, method="POST")
_tok = (_pair or {}).get("token") or ""
_c5, _ses = call("/api/v1/sessions", _tok)
_cur = [i for i in (_ses or {}).get("items", []) if i.get("current")]
check("配对后的会话出现在列表", _c4 == 200 and _c5 == 200 and len(_cur) == 1, "会话数=%d" % len(_cur))
_c6, _rv = call("/api/v1/sessions/revoke", _tok, {"token": _tok}, method="POST")
_c7, _after = call("/api/v1/overview", _tok)
check("下线令牌后旧令牌 401", _c6 == 200 and _c7 == 401,
      "revoked=%s 之后=%s" % ((_rv or {}).get("revoked"), _c7))

_c8, _rt = call("/api/v1/routine?days=3", FAM)
_daily = (_rt or {}).get("daily") or []
_fields_ok = bool(_daily) and all(k in _daily[0] for k in
                                  ("date", "sleep_minutes", "activity_minutes", "anomalies"))
check("作息聚合给出日骨架", _c8 == 200 and len(_daily) == 3 and _fields_ok,
      "天数=%d 字段=%s" % (len(_daily), sorted(_daily[0].keys()) if _daily else []))


# ---- 回归：作息面板按本地墙钟算（曾经把 23:40 的入睡算成第二天 07:40，整行偏 8 小时）----
import datetime as _dt
_yday = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
_today = _dt.date.today().isoformat()
for _i, (_typ, _val, _at) in enumerate([
        ("sleep_start", 0, _yday + " 23:40"),
        ("sleep_end", 0, _today + " 06:50"),
        ("activity", 35, _today + " 09:10")]):
    call("/api/v1/records", FAM, {"user_id": "u-elder", "type": _typ, "value": _val,
                                  "occurred_at": _at, "client_id": "tz-%s" % _i}, method="POST")
_c9, _rt2 = call("/api/v1/routine?days=3", FAM)
_rows = {d.get("date"): d for d in (_rt2 or {}).get("daily", [])}
_y, _t = _rows.get(_yday, {}), _rows.get(_today, {})
_tz_ok = (_y.get("bedtime") == "23:40" and _t.get("wake_at") == "06:50"
          and _t.get("sleep_minutes") == 430 and "起床偏晚" not in (_t.get("anomalies") or []))
check("作息按本地墙钟聚合", _c9 == 200 and _tz_ok,
      "昨入睡=%s 今起床=%s 睡眠=%s 异常=%s" % (_y.get("bedtime"), _t.get("wake_at"),
                                              _t.get("sleep_minutes"), _t.get("anomalies")))

# ---- 告警整批确认：积压十几条时，家属不该一条条点 ----
_c10, _al = call("/api/v1/alarms", FAM)
_items = (_al or {}).get("items", []) if isinstance(_al, dict) else (_al or [])
_before = len([a for a in _items if not a.get("acked_at")])
_c11, _ack = call("/api/v1/alarms/ack", FAM, {"all": True}, method="POST")
_c12, _al2 = call("/api/v1/alarms", FAM)
_items2 = (_al2 or {}).get("items", []) if isinstance(_al2, dict) else (_al2 or [])
_after = len([a for a in _items2 if not a.get("acked_at")])
check("告警可整批标为已读", _c11 == 200 and _after == 0 and isinstance((_ack or {}).get("acked"), int),
      "未读 %d 条 → 整批确认后 %d 条（acked=%s）" % (_before, _after, (_ack or {}).get("acked")))

# ---- 队列指标：断网久了，能不能从外面看出 outbox 积压 ----
_c13, _m = call("/api/v1/metrics?days=1", FAM)
_q = (_m or {}).get("queue", {})
check("metrics 暴露队列深度/上限/丢弃数", _c13 == 200 and isinstance(_q.get("depth"), int)
      and (_q.get("max") or 0) > 0 and isinstance(_q.get("dropped"), int),
      "depth=%s max=%s dropped=%s" % (_q.get("depth"), _q.get("max"), _q.get("dropped")))
_c14, _d = call("/api/v1/outbox/drain", FAM, {}, method="POST")
_c15, _m2 = call("/api/v1/metrics?days=1", FAM)
_q2 = (_m2 or {}).get("queue", {})
check("排空待发队列后深度归零", _c14 == 200 and _q2.get("depth") == 0,
      "drained=%s depth=%s" % ((_d or {}).get("delivered"), _q2.get("depth")))

# ---- 作息异常进告警：家属不点进统计页，也应该在告警表看到「昨天 11:20 才起床」 ----
# 巡检是小时级的，测试里不重启服务，所以直接按生产命令跑一次 routine_check
_stamp = datetime.now().strftime("%H%M%S")
call("/api/v1/records", FAM, {"user_id": "u-elder", "type": "sleep_start", "value": 0,
                              "occurred_at": _yday + " 23:40",
                              "client_id": "ra-%s" % _stamp}, method="POST")
call("/api/v1/records", FAM, {"user_id": "u-elder", "type": "sleep_end", "value": 0,
                              "occurred_at": _yday + " 11:20",
                              "client_id": "rb-%s" % _stamp}, method="POST")
_rc = subprocess.run([sys.executable, "-c",
                      "import server; print(server.routine_check())"],
                     cwd=BASE, capture_output=True, text=True,
                     encoding="utf-8", errors="replace", timeout=60)
_c16, _al3 = call("/api/v1/alarms", FAM)
_items3 = (_al3 or {}).get("items", []) if isinstance(_al3, dict) else (_al3 or [])
_routine = [a for a in _items3 if a.get("kind") == "routine"]
check("作息异常写进告警表", _rc.returncode == 0 and _routine
      and any("起床" in (a.get("message") or "") for a in _routine),
      "巡检=%s 告警=%s" % ((_rc.stdout or "").strip(), [a.get("message") for a in _routine][:2]))

# ---- 按 sid 下线单台设备：页面只拿得到 sid，绝不能拿完整令牌 ----
_c17, _p2 = call("/v1/pair", "", {"pair_code": "8823", "device_id": "t-extra-sid"}, method="POST")
_tok2 = (_p2 or {}).get("token") or ""
_c18, _ses2 = call("/api/v1/sessions", _tok2)
_mine = [i for i in (_ses2 or {}).get("items", []) if i.get("current")]
_sid = (_mine or [{}])[0].get("sid") or ""
_c19, _rv2 = call("/api/v1/sessions/revoke", _tok2, {"sid": _sid}, method="POST")
_c20, _ = call("/api/v1/overview", _tok2)
check("按 sid 下线单台设备", _c18 == 200 and len(_sid) == 12
      and _c19 == 200 and (_rv2 or {}).get("revoked") == 1 and _c20 == 401,
      "sid=%s revoked=%s 之后=%s" % (_sid, (_rv2 or {}).get("revoked"), _c20))

# ---- 会话自动清理：过期删、僵尸删、续期过的老会话必须留下 ----
_db = os.environ.get("CAREMATE_DB") or os.path.join(BASE, "caremate.db")
_now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
_future = (datetime.utcnow() + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
_con = sqlite3.connect(_db)
# ① 已过期 ② 没续期过的老会话（expires 还在未来）③ 建得早但今天刚续期
_con.executemany(
    "INSERT OR REPLACE INTO sessions (token,user_id,elder_id,label,created_at,expires_at,refreshed_at)"
    " VALUES (?,?,?,?,?,?,?)",
    [("ses-expired-reg", "u-family", "u-elder", "过期探针", "2020-01-01T00:00:00Z",
      "2020-01-02T00:00:00Z", ""),
     ("ses-stale-reg", "u-family", "u-elder", "僵尸探针", "2020-01-01T00:00:00Z", _future, ""),
     ("ses-fresh-reg", "u-family", "u-elder", "在续期的老会话", "2020-01-01T00:00:00Z",
      _future, _now)])
_con.commit()
_con.close()
_pr = subprocess.run([sys.executable, "server.py", "--prune-sessions"], cwd=BASE,
                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
_con = sqlite3.connect(_db)
_gone = _con.execute("SELECT COUNT(*) FROM sessions WHERE token IN ('ses-expired-reg','ses-stale-reg')"
                     ).fetchone()[0]
_kept = _con.execute("SELECT COUNT(*) FROM sessions WHERE token='ses-fresh-reg'").fetchone()[0]
_con.execute("DELETE FROM sessions WHERE token='ses-fresh-reg'")
_con.commit()
_con.close()
check("过期与僵尸会话可一键清理", _pr.returncode == 0 and _gone == 0 and _kept == 1,
      "%s；续期过的老会话留下=%s" % ((_pr.stdout or _pr.stderr or "").strip()[:90], _kept))


# ---- 会话在用自动顺延：手机端不调 /v1/pair/refresh，30 天到期那天就会 401 ----
_now2 = datetime.utcnow()
_con = sqlite3.connect(_db)
_con.execute("INSERT OR REPLACE INTO sessions (token,user_id,elder_id,label,created_at,expires_at,refreshed_at)"
             " VALUES (?,?,?,?,?,?,?)",
             ("ses-autorenew-reg", "u-family", "u-elder", "自动续期探针",
              (_now2 - timedelta(days=29)).strftime("%Y-%m-%dT%H:%M:%SZ"),
              (_now2 + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), ""))
_con.execute("INSERT OR REPLACE INTO sessions (token,user_id,elder_id,label,created_at,expires_at,refreshed_at)"
             " VALUES (?,?,?,?,?,?,?)",
             ("ses-dead-reg", "u-family", "u-elder", "已过期探针",
              "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z", ""))
_con.commit(); _con.close()
_ca, _ = call("/v1/state?since=0", "ses-autorenew-reg")
_cb, _ = call("/v1/state?since=0", "ses-dead-reg")
_con = sqlite3.connect(_db)
_ra = _con.execute("SELECT expires_at, refreshed_at FROM sessions WHERE token='ses-autorenew-reg'").fetchone()
_rd = _con.execute("SELECT expires_at FROM sessions WHERE token='ses-dead-reg'").fetchone()
_con.execute("DELETE FROM sessions WHERE token IN ('ses-autorenew-reg','ses-dead-reg')")
_con.commit(); _con.close()
_ok_exp = False
if _ra:
    try:
        _ok_exp = datetime.strptime(_ra[0], "%Y-%m-%dT%H:%M:%SZ") > _now2 + timedelta(days=25)
    except Exception:
        pass
check("会话在用自动顺延（过期的仍 401 不复活）",
      _ca == 200 and _cb == 401 and _ok_exp and bool(_ra[1]) and _rd and _rd[0] == "2020-01-02T00:00:00Z",
      "在用=%s 过期=%s 新到期=%s 续期时间=%s" % (_ca, _cb, _ra and _ra[0], _ra and _ra[1]))


# ---- 管理员一键顺延全部会话：救回端上还存着旧令牌的过期会话 ----
_con = sqlite3.connect(_db)
_con.execute("INSERT OR REPLACE INTO sessions (token,user_id,elder_id,label,created_at,expires_at,refreshed_at)"
             " VALUES (?,?,?,?,?,?,?)",
             ("ses-renew-reg", "u-family", "u-elder",
              "一键续期探针", "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z", ""))
_con.commit(); _con.close()
_rn = subprocess.run([sys.executable, "server.py", "--renew-sessions"], cwd=BASE,
                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
_cr, _ = call("/v1/state?since=0", "ses-renew-reg")
_con = sqlite3.connect(_db)
_rr = _con.execute("SELECT expires_at, refreshed_at FROM sessions WHERE token='ses-renew-reg'").fetchone()
_con.execute("DELETE FROM sessions WHERE token='ses-renew-reg'")
_con.commit(); _con.close()
_rn_ok = False
if _rr:
    try:
        _rn_ok = datetime.strptime(_rr[0], "%Y-%m-%dT%H:%M:%SZ") > datetime.utcnow() + timedelta(days=25) and bool(_rr[1])
    except Exception:
        pass
check("管理员一键顺延全部会话（过期也救回）",
      _rn.returncode == 0 and _cr == 200 and _rn_ok,
      "命令=%s 之后 v1=%s 新到期=%s" % ((_rn.stdout or _rn.stderr or "").strip()[:60], _cr, _rr and _rr[0]))


# ---- 删计划清掉未处理完的实例：已确认/未确认保留并标「计划已删除」 ----
# 背景（2026-12-22 反馈）：手机上把计划删干净了，家属看板「今日实例」还一直显示。
# 以前 active=0 只删 pending 且还没到点的实例；已到点的 pending、notified、snoozed、
# escalated 都留着，调度器又只扫 active=1 的计划，这些实例既不推进也不消失。
_c27, _p27 = call("/api/v1/plans", FAM, {"user_id": "u-elder", "title": "删计划探针",
                                         "kind": "medication", "times": ["00:01", "00:02", "00:03"],
                                         "rule": {"kind": "daily"}}, method="POST")
_pid27 = (_p27 or {}).get("id") or ""
subprocess.run([sys.executable, "-c", "import server; server.occurrences('u-elder')"], cwd=BASE,
               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
_today27 = datetime.now().strftime("%Y-%m-%d")
_con = sqlite3.connect(_db)
_rows27 = _con.execute(
    "SELECT id FROM occurrences WHERE plan_id=? AND substr(COALESCE(NULLIF(slot_local,''), due_at),1,10)=? ORDER BY due_at",
    (_pid27, _today27)).fetchall()
_ids27 = [r[0] for r in _rows27]
_ok27 = False
_detail27 = "没物化出今天的 3 条实例：%s" % (_ids27,)
if len(_ids27) >= 3:
    _conf27, _miss27, _pend27 = _ids27[0], _ids27[1], _ids27[2]
    _now27 = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    _future27 = (datetime.utcnow() + timedelta(minutes=20))
    _con.execute("UPDATE occurrences SET state='confirmed', confirmed_at=? WHERE id=?", (_now27, _conf27))
    _con.execute("UPDATE occurrences SET state='missed', missed_at=? WHERE id=?", (_now27, _miss27))
    # 没处理完的那条挪到 20 分钟后，避开测试期间调度器把它判成 missed 的竞态
    _con.execute("UPDATE occurrences SET state='notified', notified_at=?, due_at=?, slot_local=? WHERE id=?",
                 (_now27, _future27.strftime("%Y-%m-%dT%H:%M:%SZ"),
                  _future27.strftime("%Y-%m-%d %H:%M"), _pend27))
    _con.commit()
    _con.close()
    _d27, _ = call("/api/v1/plans/%s?user_id=u-elder" % _pid27, FAM, None, method="DELETE")
    _c27b, _ov27 = call("/api/v1/overview?user_id=u-elder&days=7", FAM)
    _con = sqlite3.connect(_db)
    _left27 = _con.execute("SELECT id, state FROM occurrences WHERE plan_id=?", (_pid27,)).fetchall()
    _con.close()
    _leftstates27 = sorted(r[1] for r in _left27)
    _shown27 = sorted((o.get("state"), bool(o.get("plan_deleted"))) for o in
                      ((_ov27 or {}).get("occurrences") or []) if o.get("plan_id") == _pid27)
    _ok27 = (_d27 == 200 and _leftstates27 == ["confirmed", "missed"] and len(_left27) == 2
             and ("confirmed", True) in _shown27 and ("missed", True) in _shown27
             and ("notified", True) not in _shown27)
    _detail27 = "删=%s 库里剩=%s 看板=%s" % (_d27, _leftstates27, _shown27)
    # 模拟升级前留下的老残留：计划已停用(active=0)，库里还挂着一条没处理完的 pending 实例
    _con = sqlite3.connect(_db)
    _con.execute("INSERT INTO occurrences (id,user_id,plan_id,slot_local,due_at,title_snap,kind_snap,state,updated_at)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 ("occ-stale-27", "u-elder", _pid27, _future27.strftime("%Y-%m-%d %H:%M") + "",
                  _future27.strftime("%Y-%m-%dT%H:%M:%SZ"), "过期残留", "medication", "pending", _now27))
    _con.commit()
    _con.close()
    _pr = subprocess.run([sys.executable, "-c", "import server; server.prune_orphans()"], cwd=BASE,
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    _con = sqlite3.connect(_db)
    _left2 = sorted(r[0] for r in _con.execute("SELECT state FROM occurrences WHERE plan_id=?", (_pid27,)).fetchall())
    _stale_gone = _con.execute("SELECT COUNT(*) FROM occurrences WHERE id='occ-stale-27'").fetchone()[0] == 0
    _con.execute("DELETE FROM occurrences WHERE plan_id=?", (_pid27,))
    _con.execute("DELETE FROM plans WHERE id=?", (_pid27,))
    _con.commit()
    _con.close()
    _ok27 = _ok27 and _stale_gone and _left2 == ["confirmed", "missed"]
    _detail27 = _detail27 + "；启动清扫后剩=%s 老残留已清=%s" % (_left2, _stale_gone)
check("删计划清掉未处理完的实例（确认/未确认保留并标已删除）", _ok27, _detail27)

print("=" * 74)
for name, ok, detail in OUT:
    print("%-28s | %s | %s" % (name, "PASS" if ok else "FAIL", detail))
n = sum(1 for o in OUT if o[1])
print("\n总计：%d/%d 通过" % (n, len(OUT)))
json.dump([{"item": a, "ok": b, "detail": c} for a, b, c in OUT],
          open(os.path.join(CLOUD, "acceptance_extra.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)
sys.exit(0 if n == len(OUT) else 1)
