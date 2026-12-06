# -*- coding: utf-8 -*-
# 作用：演示前一条命令自检云端实例（健康、四个页面、数据是否齐全、未确认告警），任何硬项失败就退出码 1
"""演示前自检：一条命令把「能不能演」查清楚。

查什么：
  1. /api/v1/health      服务活着、版本、调度器开关
  2. 四个页面            首页 / 看板 / 老人端 / 大屏都返回 200
  3. 数据                计划 ≥1、今日实例 ≥1、记录 ≥1、陪伴设备 ≥1
  4. 未确认告警          只提示不判失败（演示前希望是 0）

为什么单独写：`docs/演示脚本.md` 里那几条 curl 手工敲容易漏，且 PowerShell 下
`ConvertFrom-Json` 对 `{items:[…]}` 和数组两种形状处理不一致；这脚本统一解析。

用法：
  python tools/demo_preflight.py
  python tools/demo_preflight.py --base http://127.0.0.1:8000
  python tools/demo_preflight.py --proxy http://127.0.0.1:7890   # 默认直连

令牌优先取环境变量，其次 `server/.env`，最后回落演示默认值。
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(ROOT, "server", ".env")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def read_env(path):
    """从 .env 里读 KEY=VALUE，忽略注释与空行。"""
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def token_of(env, key, fallback):
    return os.environ.get(key) or env.get(key) or fallback


def make_opener(proxy):
    """默认绕过系统代理：Windows 上常见「系统代理开着但代理软件没跑」，urllib 会 10061。"""
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {})
    return urllib.request.build_opener(handler)


def get(opener, url, token=None, timeout=10):
    req = urllib.request.Request(url, headers={"X-Token": token} if token else {})
    with opener.open(req, timeout=timeout) as r:
        return r.status, r.read()


def as_items(payload):
    """接口有两种形状：裸数组，或 {items:[…]}。统一成列表。"""
    if isinstance(payload, dict):
        for k in ("items", "occurrences", "records", "plans"):
            if isinstance(payload.get(k), list):
                return payload[k]
        return []
    return payload if isinstance(payload, list) else []


def main():
    ap = argparse.ArgumentParser(description="演示前自检云端实例")
    ap.add_argument("--base", default=os.environ.get("CAREMATE_API", "http://101.245.109.50:8000"))
    ap.add_argument("--env", default=ENV_FILE)
    ap.add_argument("--proxy", default="", help="需要代理时填 http://127.0.0.1:7890，默认直连")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    env = read_env(args.env)
    fam = token_of(env, "CAREMATE_FAMILY_TOKEN", "fam-demo-2026")
    opener = make_opener(args.proxy)

    rows = []   # (项目, 结果, 说明, 是否硬项)

    # 1. 健康
    version = mode = "?"
    try:
        st, body = get(opener, base + "/api/v1/health")
        info = json.loads(body.decode("utf-8"))
        version = info.get("version", "?")
        mode = info.get("mode", "?")
        ok = st == 200 and info.get("ok") is True
        rows.append(("服务健康", ok, "version %s · mode %s · scheduler %s"
                     % (version, mode, info.get("scheduler")), True))
    except Exception as exc:
        rows.append(("服务健康", False, "%s: %s" % (type(exc).__name__, exc), True))

    # 2. 四个页面
    for path, name in (("", "首页"), ("/dashboard", "看板"), ("/app", "老人端"), ("/kiosk", "大屏")):
        try:
            st, body = get(opener, base + path, timeout=15)
            rows.append((name + "页面", st == 200 and len(body) > 1000,
                         "HTTP %d · %d 字节" % (st, len(body)), True))
        except Exception as exc:
            rows.append((name + "页面", False, "%s: %s" % (type(exc).__name__, exc), True))

    # 3. 数据齐不齐
    def count(path, label, critical=True):
        try:
            st, body = get(opener, base + path, token=fam)
            items = as_items(json.loads(body.decode("utf-8")))
            rows.append((label, st == 200 and len(items) > 0,
                         "HTTP %d · %d 条" % (st, len(items)), critical))
            return items
        except Exception as exc:
            rows.append((label, False, "%s: %s" % (type(exc).__name__, exc), critical))
            return []

    # 硬项：没有计划和今日实例，看板演不了
    count("/api/v1/plans?user_id=u-elder", "计划")
    count("/api/v1/occurrences?days=1", "今日实例")
    # 软项：记录和陪伴是演示素材，本地演示时现场造，缺了只提示
    count("/api/v1/records?days=1", "记录", critical=False)
    count("/v1/companion/snapshot?user_id=u-elder", "陪伴设备", critical=False)

    # 4. 未确认告警：只提示
    alarms = count("/api/v1/alarms?limit=50", "告警列表", critical=False)
    unacked = [a for a in alarms if not a.get("acked_at")]
    rows.append(("未确认告警", len(unacked) == 0,
                 "0 条" if not unacked else "%d 条（演示前建议确认）" % len(unacked), False))

    # 输出
    width = max(len(r[0]) for r in rows) * 2
    print("=" * (width + 44))
    print("CareMate 演示前自检  %s" % base)
    print("=" * (width + 44))
    failed = 0
    for name, ok, detail, critical in rows:
        mark = "PASS" if ok else ("FAIL" if critical else "WARN")
        if not ok and critical:
            failed += 1
        print("%-18s %-4s  %s" % (name, mark, detail))
    print("-" * (width + 44))
    if failed:
        print("结论：%d 项硬项失败，先修再演。看 docs/演示脚本.md 第四节的兜底表。" % failed)
        return 1
    print("结论：可以演。硬项全过；WARN 项自己决定要不要处理。")
    print("提示：浏览器打不开但这里全 PASS，多半是本机系统代理开着而代理软件没跑。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
