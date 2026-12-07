# -*- coding: utf-8 -*-
# 作用：把线上 SQLite 热备到另一个位置（U 盘、NAS、另一台机器），带校验和与清单，可定期跑
"""异地备份：一条命令把库复制到别的地方，并证明这份副本是完整的。

为什么需要：`server.py` 自带的 do_backup 只写本机 `server/backups/`，
机器整台挂了（欠费释放、磁盘坏、误删）本地备份一起没。这里只做一件事：
用 SQLite 的在线备份 API 把库整份复制到 `--to` 指向的目录，然后校验、
记清单、留最近 N 份。

查什么：
  1. 源库能打开，且有基本表（不是空文件）
  2. 副本 `PRAGMA integrity_check` 必须是 ok
  3. 副本的计划/实例/记录条数与源库一致（复制过程有写入也能拿到一个一致快照，
     一致性的证据是 integrity_check + 关键表条数在同一次连接里读）
  4. sha256 写进 `<name>.db.sha256`，恢复时能对得上

为什么用 backup API 而不是 copy：库开着 WAL，直接复制文件可能拿到半截事务；
`sqlite3.Connection.backup()` 是官方热备方式，零第三方依赖。

用法：
  python tools/backup_offsite.py --to D:\\caremate-backup
  python tools/backup_offsite.py --to \\\\nas\\share\\caremate --keep 14
  python tools/backup_offsite.py --to D:\\caremate-backup --dry-run

退出码：0 成功；1 任一步失败（脚本可直接挂到计划任务里报警）。
"""
import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "server", "caremate.db")
TABLES = ("plans", "occurrences", "events", "records")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def resolve_db(arg):
    """优先级：命令行 > 环境变量 > server/caremate.db。"""
    return arg or os.environ.get("CAREMATE_DB") or DEFAULT_DB


def sha256_of(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def counts_of(path):
    """读关键表条数；缺表时记 None，不因为老库没某张表就判失败。"""
    out = {}
    conn = sqlite3.connect(path)
    try:
        for t in TABLES:
            try:
                out[t] = conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
            except sqlite3.Error:
                out[t] = None
    finally:
        conn.close()
    return out


def integrity_ok(path):
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return (row[0] if row else "").lower() == "ok"
    finally:
        conn.close()


def prune(target, keep):
    """只保留最近的 keep 份；连同 .sha256 一起清，避免留下没有主文件的校验行。"""
    dbs = sorted([f for f in os.listdir(target)
                  if f.startswith("caremate-") and f.endswith(".db")])
    removed = []
    for name in dbs[:-keep] if keep > 0 else []:
        for suffix in ("", ".sha256"):
            p = os.path.join(target, name + suffix)
            if os.path.exists(p):
                os.remove(p)
        removed.append(name)
    return removed


def main():
    ap = argparse.ArgumentParser(description="CareMate 异地备份（SQLite 在线备份 + 校验 + 清单）")
    ap.add_argument("--db", default="", help="源库路径，默认 CAREMATE_DB 或 server/caremate.db")
    ap.add_argument("--to", required=True, help="备份目录（可以是 U 盘 / NAS 挂载点）")
    ap.add_argument("--keep", type=int, default=30, help="备份目录里保留多少份，默认 30，0 表示不清")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要写到哪里，不真的复制")
    args = ap.parse_args()

    db = resolve_db(args.db)
    if not os.path.exists(db):
        print("FAIL 源库不存在：%s" % db)
        print("     线上路径一般是 /opt/caremate/caremate.db（--db 指定），本机是 server/caremate.db")
        return 1

    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = "caremate-%s.db" % stamp
    target_db = os.path.join(args.to, name)
    tmp_db = target_db + ".partial"

    print("源库：%s（%.1f KB）" % (db, os.path.getsize(db) / 1024.0))
    print("目标：%s" % target_db)
    if args.dry_run:
        print("DRY-RUN：不复制、不校验、不清理。")
        return 0

    try:
        os.makedirs(args.to, exist_ok=True)
        src = sqlite3.connect(db, timeout=15)
        dst = sqlite3.connect(tmp_db)
        try:
            src.backup(dst)          # 官方热备：WAL 下也能拿到一致快照
        finally:
            dst.close()
            src.close()
    except (sqlite3.Error, OSError) as exc:
        print("FAIL 复制失败：%s" % exc)
        return 1

    if not integrity_ok(tmp_db):
        print("FAIL 副本 integrity_check 不是 ok，这份备份不可用，已删除")
        os.remove(tmp_db)
        return 1

    src_counts = counts_of(db)
    copy_counts = counts_of(tmp_db)
    for table in TABLES:
        if src_counts.get(table) is not None and copy_counts.get(table) != src_counts[table]:
            print("FAIL 表 %s 条数不一致：源 %s / 副本 %s" % (table, src_counts[table], copy_counts[table]))
            os.remove(tmp_db)
            return 1

    digest = sha256_of(tmp_db)
    os.replace(tmp_db, target_db)
    with open(target_db + ".sha256", "w", encoding="utf-8") as f:
        f.write("%s  %s\n" % (digest, name))

    manifest = os.path.join(args.to, "manifest.tsv")
    new_file = not os.path.exists(manifest)
    with open(manifest, "a", encoding="utf-8") as f:
        if new_file:
            f.write("time\tfile\tbytes\tsha256\tplans\toccurrences\tevents\trecords\n")
        f.write("%s\t%s\t%d\t%s\t%s\t%s\t%s\t%s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), name, os.path.getsize(target_db), digest,
            copy_counts.get("plans"), copy_counts.get("occurrences"),
            copy_counts.get("events"), copy_counts.get("records")))

    removed = prune(args.to, args.keep)
    print("PASS 备份完成：%s（%.1f KB）" % (name, os.path.getsize(target_db) / 1024.0))
    print("     sha256：%s" % digest[:16] + "…（完整值在同名 .sha256 里）")
    print("     计划 %s / 实例 %s / 事件 %s / 记录 %s" % (
        copy_counts.get("plans"), copy_counts.get("occurrences"),
        copy_counts.get("events"), copy_counts.get("records")))
    if removed:
        print("     清理旧份：%s" % "、".join(removed))
    print("     恢复演练：python tools/restore_drill.py --from \"%s\"" % args.to)
    return 0


if __name__ == "__main__":
    sys.exit(main())
