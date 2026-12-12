# 作用：一条命令发版：验证一次 → 逐文件提交并推 main → 同步 web/qt 两条分支 → 查 CI 结论；用 --no-verify 跳过验证、--skip-sync 只推 main
# -*- coding: utf-8 -*-
"""一条命令发版：验证 → 提交推送 main → 同步分支 → 查 CI。

为什么需要：以前发一轮要依次敲 verify_all、publish、sync_branches、再看 CI，
其中 verify_all 会被 publish 再跑一遍，分支同步又各跑一遍验收，同样的检查做了四五次。

用法:
    python tools/release.py                 # 全量：验证一次 + 提交推送 + 同步分支 + 查 CI
    python tools/release.py --no-verify      # 已经手动验过，跳过验证
    python tools/release.py --skip-sync      # 只发 main，不动 web/qt
    python tools/release.py --fast           # 验证用 --fast（改文档时够用，约 20 秒）

顺序固定：先验证，失败就停（不会把半套改动推上去）；再提交推送；再同步分支；最后查 CI。
退出码 0 = 全链路成功；1 = 某一步失败（后面不再继续）。
"""
import io
import json
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
BRANCHES = ["web", "qt"]

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def run(cmd, env_extra=None):
    """跑一条命令，返回 (退出码, 输出)。输出统一 UTF-8 解码，否则 Windows 下是 GBK 乱码。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def step(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


def tail(text, n=8):
    lines = [x for x in (text or "").splitlines() if x.strip()]
    return "\n".join(lines[-n:])


def verify(fast):
    step("1/4 验证" + ("（--fast）" if fast else "（全量）"))
    cmd = [PY, os.path.join("tools", "verify_all.py")]
    if fast:
        cmd.append("--fast")
    code, out = run(cmd)
    print(tail(out, 6))
    if code != 0:
        print("验证失败，已停止。要跳过验证：python tools/release.py --no-verify")
        return False
    return True


def publish():
    step("2/4 逐文件提交并推送 main")
    code, out = run([PY, os.path.join("tools", "publish.py"), "--no-verify"])
    print(tail(out, 10))
    if code != 0:
        # publish 在「已经提交过、只差推送」时会打印没有改动，这种情况补一次 push
        print("publish 未成功，尝试直接推送 main（已提交但未推送的情况）：")
        code2, out2 = run(["git", "push", "origin", "main"])
        print(tail(out2, 6))
        if code2 != 0:
            print("推送失败。多半是代理没开：确认 7890 在听，或关掉 git 的 proxy 配置。")
            return False
    return True


def sync_branches():
    step("3/4 同步分支 %s" % "、".join(BRANCHES))
    code, out = run([PY, os.path.join("tools", "sync_branches.py"),
                     "--only", ",".join(BRANCHES), "--with-tools", "--no-verify"])
    print(tail(out, 12))
    if code != 0:
        print("分支同步失败（main 已经推上去了，分支可以稍后重跑这一步）")
        return False
    return True


def ci_status():
    step("4/4 查 CI（GitHub Actions）")
    url = "https://api.github.com/repos/timchen-beep/caremate/actions/runs?per_page=5"
    req = urllib.request.Request(url, headers={"User-Agent": "caremate-release"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print("查不到 CI 状态（不影响已推送的代码）：%s" % e)
        print("手动看：https://github.com/timchen-beep/caremate/actions")
        return True
    runs = data.get("workflow_runs") or []
    if not runs:
        print("还没有 CI 记录。")
        return True
    for r in runs[:5]:
        print("  %-6s %-10s %s" % (r.get("head_branch"), r.get("status"), r.get("conclusion")))
    print("结论稍后才能出来（一次约 2 分钟），刷新页面看最新一轮。")
    return True


def main():
    args = sys.argv[1:]
    fast = "--fast" in args
    print("CareMate 发版")
    if "--no-verify" not in args and not verify(fast):
        return 1
    if "--no-verify" in args:
        print("\n1/4 验证：已跳过（--no-verify）")
    if not publish():
        return 1
    if "--skip-sync" in args:
        print("\n3/4 分支同步：已跳过（--skip-sync）")
    elif not sync_branches():
        return 1
    ci_status()
    print("\n完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
