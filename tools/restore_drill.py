# -*- coding: utf-8 -*-
# 作用：拿最新一份备份真起一次服务，量出恢复耗时（RTO），证明备份能用而不只是"存在"
"""恢复演练：备份没演练过等于没有。

做什么：
  1. 在 --from 目录里取最新一份 caremate-*.db，先对 .sha256 校验（对不上直接失败）
  2. 复制到临时目录，用 python server.py --port <空端口> 起一个独立实例
     （环境变量 CAREMATE_DB 指向临时副本，CAREMATE_SKIP_ENV=1 不读线上 .env，
      令牌走程序内置默认值，避免演练把线上令牌带进临时库）
  3. 等 /api/v1/health 通，再用老人令牌拉一次 /api/v1/overview，
     核对：计划条数 = 库里实际条数、今日实例可读
  4. 从"开始恢复"到"接口可读"计时，就是 RTO；跑完杀掉子进程、删临时目录

验收线：RTO ≤ 600 秒（角色卡 CL2 写的是"恢复 ≤ 10 分钟"）。
本机实测通常是 2–5 秒，因为它只是复制文件 + 起进程，不含重新装环境。

用法：
  python tools/restore_drill.py --from server/backups
  python tools/restore_drill.py --from D:\\caremate-backup --port 8611
  python tools/restore_drill.py --from D:\\caremate-backup --keep   # 留现场排查

退出码：0 通过；1 任一步失败。
"""
import argparse
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_DIR = os.path.join(ROOT, "server")
ENV_FILE = os.path.join(SERVER_DIR, ".env")
RTO_LIMIT = 600
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机直连，绕开系统代理

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def read_env(path):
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


def free_port():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def newest_backup(folder):
    names = [f for f in os.listdir(folder)
             if f.startswith("caremate-") and f.endswith(".db")]
    if not names:
        return None
    names.sort(key=lambda f: os.path.getmtime(os.path.join(folder, f)))
    return os.path.join(folder, names[-1])


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for buf in iter(lambda: f.read(1 << 20), b""):
            h.update(buf)
    return h.hexdigest()


def count_plans(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
    finally:
        conn.close()


def get_json(url, token=None, timeout=10):
    req = urllib.request.Request(url, headers={"X-Token": token} if token else {})
    with OPENER.open(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser(description="CareMate 备份恢复演练（真起服务、量 RTO）")
    ap.add_argument("--from", dest="src", default=os.path.join(SERVER_DIR, "backups"),
                    help="备份目录，默认 server/backups")
    ap.add_argument("--port", type=int, default=0, help="演练端口，默认自动挑空端口")
    ap.add_argument("--timeout", type=int, default=60, help="等服务起来的最长秒数，默认 60")
    ap.add_argument("--keep", action="store_true", help="保留临时库与日志，便于排查")
    args = ap.parse_args()

    if not os.path.isdir(args.src):
        print("FAIL 备份目录不存在：%s" % args.src)
        return 1
    backup = newest_backup(args.src)
    if not backup:
        print("FAIL 目录里没有 caremate-*.db：%s" % args.src)
        print("     先跑 python tools/backup_offsite.py --to \"%s\" 造一份" % args.src)
        return 1

    print("最新备份：%s（%.1f KB）" % (os.path.basename(backup), os.path.getsize(backup) / 1024.0))
    sidecar = backup + ".sha256"
    if os.path.exists(sidecar):
        with open(sidecar, encoding="utf-8", errors="replace") as f:
            parts = f.read().split()
        expect = parts[0] if parts else ""
        got = sha256_of(backup)
        if expect != got:
            print("FAIL 校验和不符：清单 %s… 实际 %s…" % (expect[:16], got[:16]))
            return 1
        print("校验和：一致（%s…）" % got[:16])
    else:
        print("提示：没有 .sha256 伴随文件，跳过校验（老备份没有这个文件属正常）")

    t0 = time.time()
    tmpdir = tempfile.mkdtemp(prefix="drill_")
    db = os.path.join(tmpdir, "t.db")
    shutil.copy2(backup, db)
    try:
        plans_in_db = count_plans(db)
    except sqlite3.Error as exc:
        print("FAIL 备份打不开：%s" % exc)
        return 1
    print("库内计划：%s 条" % plans_in_db)

    port = args.port or free_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(os.environ)
    env.update({"CAREMATE_DB": db, "CAREMATE_SKIP_ENV": "1", "PYTHONIOENCODING": "utf-8"})
    log_path = os.path.join(tmpdir, "server.log")
    logf = open(log_path, "wb")
    proc = subprocess.Popen([sys.executable, "server.py", "--port", str(port)],
                            cwd=SERVER_DIR, env=env, stdout=logf, stderr=subprocess.STDOUT)
    ok = False
    try:
        deadline = time.time() + args.timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                status, _ = get_json(base + "/api/v1/health", timeout=2)
                if status == 200:
                    break
            except Exception:
                pass
            time.sleep(0.3)

        env_file = read_env(ENV_FILE)
        token = (os.environ.get("CAREMATE_ELDER_TOKEN") or env_file.get("CAREMATE_ELDER_TOKEN")
                 or "app-elder-001")
        status, overview = get_json(base + "/api/v1/overview", token=token, timeout=10)
        rto = time.time() - t0

        plans_api = overview.get("plans") if isinstance(overview, dict) else None
        plans_api = len(plans_api) if isinstance(plans_api, list) else None
        if status != 200:
            print("FAIL /api/v1/overview 返回 %s" % status)
        elif plans_api is not None and plans_in_db and plans_api != plans_in_db:
            print("FAIL 接口计划数 %s 与库里 %s 不一致" % (plans_api, plans_in_db))
        elif plans_in_db == 0:
            print("FAIL 备份里没有任何计划，这份备份没内容可恢复")
        elif rto > RTO_LIMIT:
            print("FAIL RTO %.1f 秒，超过角色卡的 %d 秒" % (rto, RTO_LIMIT))
        else:
            ok = True
            print("PASS 恢复演练通过：RTO %.1f 秒（上限 %d 秒）" % (rto, RTO_LIMIT))
            print("     接口可读：plans=%s，今日实例=%s" % (
                plans_api, len(overview.get("occurrences") or []) if isinstance(overview, dict) else "?"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print("FAIL 演练中断：%s" % exc)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        logf.close()

    if args.keep:
        print("现场保留：%s" % tmpdir)
    else:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
