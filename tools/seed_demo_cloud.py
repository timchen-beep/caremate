# -*- coding: utf-8 -*-
# 作用：演示前把云端实例的数据补到能看的状态（确认旧告警、补一条喝水计划、补三条记录），可重复执行
"""把云端实例的演示数据补齐：关掉未确认告警 + 补一条喝水计划 + 补三条记录。

为什么单独做一个脚本：中期与期末演示前都要把数据恢复到“能看”的状态，
手工点看板容易漏；用接口做可以重复执行（记录靠 client_id 幂等，
计划按标题判重），跑两遍不会多出数据。

用法：
    python tools/seed_demo_cloud.py                      # 默认打云端实例
    python tools/seed_demo_cloud.py --base http://127.0.0.1:8000
    python tools/seed_demo_cloud.py --dry-run            # 只打印要做什么

令牌来源：server/.env 的 CAREMATE_FAMILY_TOKEN / CAREMATE_ELDER_TOKEN；
没有 .env 时回落到代码里的演示默认值（app-elder-001 / fam-demo-2026）。
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = "http://101.245.109.50:8000"
ELDER_ID = "u-elder"


def load_env(path):
    env = {}
    if not os.path.isfile(path):
        return env
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            env[key.strip()] = val.strip().strip('"').strip("'")
    return env


def call(base, method, path, token, body=None, timeout=15):
    data = None
    headers = {"X-Token": token}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        return 0, "连不上服务端：%s" % exc.reason


def main():
    ap = argparse.ArgumentParser(description="补齐云端演示数据（可重复执行）")
    ap.add_argument("--base", default=os.environ.get("CAREMATE_API", DEFAULT_BASE))
    ap.add_argument("--env", default=os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "server", ".env"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--proxy", default=os.environ.get("CAREMATE_PROXY", ""),
                    help="显式代理地址，如 http://127.0.0.1:7890；默认直连")
    args = ap.parse_args()

    # 默认绕开系统代理：Windows 上“系统代理开着但代理软件没跑”时，
    # urllib 会读注册表里的 127.0.0.1:7890 并直接报 10061。
    if args.proxy:
        handler = urllib.request.ProxyHandler({"http": args.proxy, "https": args.proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    urllib.request.install_opener(urllib.request.build_opener(handler))

    base = args.base.rstrip("/")
    env = load_env(args.env)
    family = env.get("CAREMATE_FAMILY_TOKEN") or "fam-demo-2026"
    elder = env.get("CAREMATE_ELDER_TOKEN") or "app-elder-001"

    sys.stdout.reconfigure(encoding="utf-8")
    print("目标：%s（令牌 %s…）" % (base, family[:4]))

    st, health = call(base, "GET", "/api/v1/health", family)
    if st != 200:
        print("健康检查失败：%s %s" % (st, health))
        return 2
    print("health: version=%s mode=%s scheduler=%s" % (
        health.get("version"), health.get("mode"), health.get("scheduler")))

    # 1) 关掉未确认告警
    st, alarms = call(base, "GET", "/api/v1/alarms?limit=200", family)
    items = (alarms or {}).get("items") or []
    open_ids = [a["id"] for a in items if not a.get("acked_at")]
    print("未确认告警 %d 条" % len(open_ids))
    if args.dry_run:
        for aid in open_ids:
            print("  会确认", aid)
    else:
        for aid in open_ids:
            st, resp = call(base, "POST", "/api/v1/alarms/ack", family, {"id": aid})
            if st != 200:
                print("  确认失败 %s -> %s %s" % (aid, st, resp))
        print("  已确认 %d 条" % len(open_ids))

    # 2) 补一条喝水计划
    st, plans = call(base, "GET", "/api/v1/plans?user_id=%s" % ELDER_ID, family)
    have = {p.get("title") for p in (plans or {}).get("items", [])}
    if "喝水 200ml" in have:
        print("喝水计划已存在，跳过")
    else:
        body = {
            "user_id": ELDER_ID,
            "title": "喝水 200ml",
            "kind": "water",
            "times": "10:00,15:30",
            "weekdays": "1,2,3,4,5,6,7",
            "rule": {"kind": "daily"},
            "dose": "200 ml",
            "note": "上下午各一次",
        }
        if args.dry_run:
            print("会创建计划：喝水 200ml 10:00,15:30")
        else:
            st, resp = call(base, "POST", "/api/v1/plans", family, body)
            print("建喝水计划 -> %s %s" % (st, resp if st >= 400 else (resp or {}).get("id")))

    # 3) 补三条记录（client_id 固定，重复执行不会多）
    records = [
        ("water", 200, "ml", "早饭后一杯", "demo-water-1"),
        ("activity", 25, "min", "楼下走了一圈", "demo-walk-1"),
        ("mood", None, "", "今天心情不错", "demo-mood-1"),
    ]
    for rtype, value, unit, note, cid in records:
        body = {"type": rtype, "value": value, "unit": unit, "note": note, "client_id": cid}
        if args.dry_run:
            print("会创建记录：%s %s" % (rtype, note))
            continue
        st, resp = call(base, "POST", "/api/v1/records", elder, body)
        tag = ""
        if isinstance(resp, dict):
            tag = "duplicate" if resp.get("duplicate") else resp.get("id", "")
        print("记录 %-8s -> %s %s" % (rtype, st, tag))

    # 4) 汇总
    st, ov = call(base, "GET", "/api/v1/occurrences?days=1", family)
    occ = ov if isinstance(ov, list) else []
    states = {}
    for one in occ:
        states[one.get("state")] = states.get(one.get("state"), 0) + 1
    print("今天实例 %d 条，状态 %s" % (len(occ), states))
    st, al = call(base, "GET", "/api/v1/alarms?limit=200", family)
    al_items = (al or {}).get("items") or []
    print("告警共 %d 条，未确认 %d 条" % (
        len(al_items), len([a for a in al_items if not a.get("acked_at")])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
