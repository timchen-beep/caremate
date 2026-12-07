# 作用：把当前数据库热备成一份「演示快照」目录（库 + 清单 + 校验和），断网现场直接换库开演。
# 用法：
#   python tools/snapshot_demo.py                          → 用 CAREMATE_DB 或 server/caremate.db
#   python tools/snapshot_demo.py --db path\to.db --out demo_snapshot
#   python tools/snapshot_demo.py --with-web               → 顺带拷 server/web/（离线页面）
# 为什么不用 copy 命令：SQLite 在写的时候直接拷文件可能拷到半页，sqlite3 的 backup API 会加锁重放，
# 拿到的一定是一致快照。
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(BASE, "server", "caremate.db")
TABLES = ("plans", "occurrences", "events", "records", "alarms", "outbox", "sync_log")


def table_counts(path):
    """打开快照，数一遍关键表的行数：还原后对不上就是没还原对。"""
    conn = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
    try:
        out = {}
        for name in TABLES:
            try:
                out[name] = conn.execute("SELECT COUNT(*) FROM %s" % name).fetchone()[0]
            except sqlite3.Error:
                out[name] = None
        return out
    finally:
        conn.close()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description="把数据库热备成演示快照")
    ap.add_argument("--db", default=os.environ.get("CAREMATE_DB") or DEFAULT_DB)
    ap.add_argument("--out", default=os.path.join(BASE, "demo_snapshot"))
    ap.add_argument("--with-web", action="store_true", help="同时把 server/web 拷进快照，离线也能开页面")
    ap.add_argument("--keep", type=int, default=0, help="保留最近 N 份旧快照（0=不清理）")
    args = ap.parse_args()

    if not os.path.isfile(args.db):
        print("找不到数据库：%s" % args.db)
        print("先起一次服务，或用 --db 指定路径。")
        return 2

    os.makedirs(args.out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    snap_db = os.path.join(args.out, "caremate-%s.db" % stamp)

    src = sqlite3.connect(args.db)
    dst = sqlite3.connect(snap_db)
    try:
        src.execute("PRAGMA wal_checkpoint(FULL)")
        src.backup(dst)
        dst.execute("PRAGMA optimize")
    finally:
        dst.close()
        src.close()

    # 数行数要先打开库，而 WAL 库一打开就会生成 -shm/-wal；所以先数完再清边车，
    # 顺序反了会留下两个空壳文件，让"快照只有一个 .db"这句话不成立。
    counts = table_counts(snap_db)
    for suffix in ("-wal", "-shm"):
        sidecar = snap_db + suffix
        if os.path.exists(sidecar):
            os.remove(sidecar)

    manifest = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source_db": os.path.abspath(args.db),
        "snapshot": os.path.basename(snap_db),
        "bytes": os.path.getsize(snap_db),
        "sha256": sha256(snap_db),
        "tables": counts,
        "note": "还原用 tools/restore_demo.py --snapshot <这份 db>；清单里的 sha256 用来校验有没有拷坏",
    }

    if args.with_web:
        web_src = os.path.join(BASE, "server", "web")
        web_dst = os.path.join(args.out, "web")
        if os.path.isdir(web_src):
            shutil.rmtree(web_dst, ignore_errors=True)
            shutil.copytree(web_src, web_dst)
            manifest["web"] = {"dir": "web", "files": len(os.listdir(web_dst))}

    with open(os.path.join(args.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    with open(os.path.join(args.out, "manifest-%s.json" % stamp), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print("快照完成：%s（%.1f KB）" % (snap_db, manifest["bytes"] / 1024.0))
    print("  表行数：%s" % json.dumps(manifest["tables"], ensure_ascii=False))
    print("  sha256：%s" % manifest["sha256"][:16] + "…")
    if args.with_web:
        print("  页面已附带：%s/web（%d 个文件）" % (args.out, manifest["web"]["files"]))

    if args.keep > 0:
        snaps = sorted(g for g in os.listdir(args.out) if g.startswith("caremate-") and g.endswith(".db"))
        for old in snaps[:-args.keep]:
            os.remove(os.path.join(args.out, old))
            print("  清理旧快照：%s" % old)
    return 0


if __name__ == "__main__":
    sys.exit(main())
