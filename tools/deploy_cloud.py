# -*- coding: utf-8 -*-
"""作用：一条命令把本机改好的服务端文件送上云（scp → 覆盖 → 语法检查 → 停服清端口 → 清孤儿 → 起服 → 健康检查）。

为什么需要它：手工上云要粘 8 条命令，顺序错了就会踩「Restart=always 抢端口 / 旧进程没退所以看到的是旧代码」
这两个坑（docs/云部署.md §9.1 有记录）。这个脚本把顺序固定下来，并停在第一个失败的地方。

用法：
    python tools/deploy_cloud.py --dry-run                 # 只打印要执行的命令，什么都不做
    python tools/deploy_cloud.py --host root@1.2.3.4       # 真部署
    python tools/deploy_cloud.py --host root@1.2.3.4 --key ~/.ssh/caremate_deploy
    python tools/deploy_cloud.py --host root@1.2.3.4 --no-prune   # 不清孤儿实例

前置：本机有 ssh/scp；服务器上装了 sshd 且公钥在 authorized_keys 里（怎么装见 docs/云部署.md §9.2）。
注意：`--host` 写的是 ssh 目标，`--public-url` 用来在本机复验，两者可以只给一个。
"""
import argparse
import os
import posixpath
import shlex
import subprocess
import sys

try:   # Windows 控制台默认代码页不是 utf-8，中文提示会花
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server")

# 服务端跑起来需要的文件：核心两个 + 桥（可选，缺了也能传）+ 四个页面
CORE_FILES = [
    "server/server.py",
    "server/v1_adapter.py",
]
WEB_FILES = [
    "server/web/dashboard.html",
    "server/web/app.html",
    "server/web/kiosk.html",
    "server/web/index.html",
]
OPTIONAL_FILES = [
    "server/bridge.py",
    "server/test_v1.py",
]


def log(msg):
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def run(cmd, env=None, check=True):
    """跑一条本地命令；返回 CompletedProcess。输出按 utf-8 解，Windows 上不会乱码。"""
    log("$ " + " ".join(cmd))
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    if proc.stdout.strip():
        log(proc.stdout.rstrip())
    if proc.stderr.strip():
        sys.stderr.write(proc.stderr.rstrip() + "\n")
    if check and proc.returncode != 0:
        raise SystemExit("命令失败（退出码 %d）：%s" % (proc.returncode, " ".join(cmd)))
    return proc


def pick_files(with_web, with_bridge):
    files = list(CORE_FILES)
    if with_bridge:
        files += [f for f in OPTIONAL_FILES if os.path.exists(os.path.join(ROOT, f))]
    if with_web:
        files += [f for f in WEB_FILES if os.path.exists(os.path.join(ROOT, f))]
    missing = [f for f in files if not os.path.exists(os.path.join(ROOT, f))]
    if missing:
        raise SystemExit("这些文件不存在，先确认路径：%s" % ", ".join(missing))
    return files


def remote_script(args, uploaded):
    """生成远端要执行的那一串命令。

    顺序是固定的，每一步失败就停下（&& 串联）：
      覆盖 → 改属主 → 语法检查 → 停服 → 清掉还占着端口的旧进程 → 等端口空 → 清孤儿 → 清 systemd 计数 → 起服 → 健康检查
    """
    app = args.dir
    py = args.python or posixpath.join(app, ".venv", "bin", "python")
    copies = []
    for name in uploaded:
        base = posixpath.basename(name)
        if name.startswith("server/web/"):
            dst = posixpath.join(app, "web", base)
        else:
            dst = posixpath.join(app, base)
        copies.append("cp -f /root/%s %s" % (base, dst))

    parts = list(copies)
    parts.append("chown -R %s:%s %s" % (args.owner, args.owner, app))
    check_targets = " ".join(posixpath.join(app, posixpath.basename(n)) for n in uploaded
                             if not n.startswith("server/web/"))
    parts.append("%s -m py_compile %s && echo 语法OK" % (py, check_targets))
    # 每段都用括号包起来：里面允许有 ; 和 ||，但整段失败要让外面的 && 停住
    parts.append("(systemctl stop %s; sleep 2)" % args.service)
    parts.append("(fuser -k %d/tcp 2>/dev/null || true)" % args.port)
    parts.append("(sleep 2; ss -lntp | grep -w %d || echo 端口已空)" % args.port)
    if not args.no_prune:
        parts.append("(sudo -u %s env CAREMATE_DB=%s %s %s --prune-orphans)"
                     % (args.owner, posixpath.join(app, "caremate.db"), py,
                        posixpath.join(app, "server.py")))
    parts.append("systemctl reset-failed %s" % args.service)
    parts.append("(systemctl start %s; sleep 4)" % args.service)
    parts.append("systemctl is-active %s" % args.service)
    parts.append("(curl -s -m 5 http://127.0.0.1:%d/api/v1/health; echo)" % args.port)
    return " && ".join(parts)


def main(argv=None):
    ap = argparse.ArgumentParser(description="把 server/ 的改动一条命令送上云（固定顺序，失败即停）")
    ap.add_argument("--host", default="", help="ssh 目标，例如 root@101.245.109.50；不给就只能 --dry-run")
    ap.add_argument("--key", default="", help="私钥路径（默认用 ssh 自己的 ~/.ssh/config）")
    ap.add_argument("--dir", default="/opt/caremate", help="服务器上的应用目录")
    ap.add_argument("--owner", default="caremate", help="文件属主（systemd 里跑的用户）")
    ap.add_argument("--service", default="caremate", help="systemd 服务名")
    ap.add_argument("--port", type=int, default=8000, help="服务端口")
    ap.add_argument("--python", default="", help="服务器上的 python 解释器（默认 <dir>/.venv/bin/python）")
    ap.add_argument("--public-url", default="", help="部署后在本机复验的地址，例如 http://1.2.3.4:8000")
    ap.add_argument("--no-web", action="store_true", help="不传四个页面（只改后端时）")
    ap.add_argument("--no-bridge", action="store_true", help="不传 bridge.py")
    ap.add_argument("--no-prune", action="store_true", help="不清孤儿实例")
    ap.add_argument("--dry-run", action="store_true", help="只打印命令，不连服务器")
    args = ap.parse_args(argv)

    files = pick_files(with_web=not args.no_web, with_bridge=not args.no_bridge)
    log("要上传 %d 个文件：" % len(files))
    for f in files:
        log("  %s  (%d 字节)" % (f, os.path.getsize(os.path.join(ROOT, f))))

    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    if args.key:
        ssh_opts += ["-i", os.path.expanduser(args.key)]

    scp_cmd = ["scp"] + ssh_opts + files + ["%s:/root/" % args.host] if args.host else None
    ssh_cmd = (["ssh"] + ssh_opts + [args.host, remote_script(args, files)]) if args.host else None

    if args.dry_run or not args.host:
        log("\n--- 远端会执行的命令（dry-run）---")
        log(remote_script(args, files))
        log("\n--- 本机 scp ---")
        log(" ".join(scp_cmd) if scp_cmd else "（没给 --host，跳过）")
        if not args.host:
            log("\n没给 --host，只做了 dry-run。真部署：--host root@<服务器IP>")
        return 0

    run(scp_cmd)
    log("\n上传完成，开始远端执行：")
    run(ssh_cmd)

    if args.public_url:
        log("\n本机复验：%s/api/v1/health" % args.public_url.rstrip("/"))
        run(["curl", "-s", "-m", "8", args.public_url.rstrip("/") + "/api/v1/health"])

    log("\n完成。看三件事判断真的上了：health 里 version 变了、/v1/hello 的 patches 条数变了、"
        "刚才那条 curl 返回 200。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
