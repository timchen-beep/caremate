# 作用：把演示快照还原成一个能跑的库，并可选地真起一次服务自检——证明"这份快照能用"，而不只是"存在"。
# 用法：
#   python tools/restore_demo.py --snapshot demo_snapshot/caremate-20261207-223000.db
#   python tools/restore_demo.py --snapshot ... --to C:\demo\caremate.db --check --port 8611
#   python tools/restore_demo.py --snapshot ... --to C:\demo\caremate.db        → 只还原不检查
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(BASE, "server", "server.py")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest_for(snapshot):
    """快照旁边有 manifest.json 就读它，用来校验 sha256；没有就跳过校验。"""
    path = os.path.join(os.path.dirname(os.path.abspath(snapshot)), "manifest.json")
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def integrity(db):
    conn = sqlite3.connect(db)
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {}
        for name in ("plans", "occurrences", "events", "records", "alarms"):
            try:
                counts[name] = conn.execute("SELECT COUNT(*) FROM %s" % name).fetchone()[0]
            except sqlite3.Error:
                counts[name] = None
        return ok, counts
    finally:
        conn.close()


def start_and_probe(db, port, timeout=40):
    """用还原出来的库起一次服务，等 /api/v1/health 与 /api/v1/overview 都 200 才算能用。"""
    env = dict(os.environ, CAREMATE_DB=db, CAREMATE_SKIP_ENV="1", PYTHONIOENCODING="utf-8")
    log = os.path.join(tempfile.gettempdir(), "restore_demo_server.log")
    fh = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, SERVER, "--port", str(port)], cwd=os.path.dirname(SERVER),
                            env=env, stdout=fh, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    health = overview = None
    try:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                health = urllib.request.urlopen(base + "/api/v1/health", timeout=3).status
                if health == 200:
                    break
            except Exception:
                time.sleep(0.4)
        token = os.environ.get("CAREMATE_FAMILY_TOKEN") or "fam-demo-2026"
        req = urllib.request.Request(base + "/api/v1/overview", headers={"X-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                overview = r.status
        except Exception as exc:
            overview = "失败：%s" % exc
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        fh.close()
    return health, overview, log


def main():
    ap = argparse.ArgumentParser(description="还原演示快照并自检")
    ap.add_argument("--snapshot", required=True, help="快照 db 路径")
    ap.add_argument("--to", default="", help="还原到哪个路径（默认临时目录，不覆盖现有库）")
    ap.add_argument("--check", action="store_true", help="还原后真起一次服务自检")
    ap.add_argument("--port", type=int, default=8611)
    args = ap.parse_args()

    if not os.path.isfile(args.snapshot):
        print("找不到快照：%s" % args.snapshot)
        return 2

    mf = manifest_for(args.snapshot)
    digest = sha256(args.snapshot)
    if mf and mf.get("sha256") and mf["sha256"] != digest:
        print("校验失败：快照被改过或拷坏了（manifest=%s… 实际=%s…）"
              % (mf["sha256"][:16], digest[:16]))
        return 3
    print("校验：%s" % ("与 manifest 一致" if mf else "无 manifest，跳过"))

    target = args.to or os.path.join(tempfile.gettempdir(), "caremate-restore-%d.db" % int(time.time()))
    if os.path.exists(target):
        if os.path.samefile(target, args.snapshot):
            print("还原目标就是快照本身，不做覆盖")
            return 2
        shutil.copy2(target, target + ".bak")
        print("原库已留档：%s.bak" % target)
    shutil.copy2(args.snapshot, target)
    for suffix in ("-wal", "-shm"):
        stale = target + suffix
        if os.path.exists(stale):
            os.remove(stale)

    ok, counts = integrity(target)
    print("还原到：%s" % target)
    print("  integrity_check：%s" % ok)
    print("  表行数：%s" % json.dumps(counts, ensure_ascii=False))

    if args.check:
        health, overview, log = start_and_probe(target, args.port)
        print("  自检：/api/v1/health=%s，/api/v1/overview=%s" % (health, overview))
        if health != 200 or overview != 200:
            print("  服务日志：%s" % log)
            return 4
        print("  PASS：这份快照能直接开演")

    if ok != "ok":
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
