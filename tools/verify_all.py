# 作用：一键全量验证：截断守卫 + 二进制魔数 + 语法 + 起服务 + 全部套件 + 产物卫生 + 四个页面 HTTP 检查（可选 flutter analyze）
# -*- coding: utf-8 -*-
"""一键全量验证：语法检查 + 全部套件 + 三个页面 HTTP 检查 + 完整性守卫。

用法:
    python tools/verify_all.py              # 标准验证（十套验收，约 2 分钟）
    python tools/verify_all.py --fast       # 快速模式：只跑守卫/语法/起服务/四页面，约 20 秒
    python tools/verify_all.py --flutter    # 额外跑 flutter analyze

任何一项失败 → 退出码 1（CI 的 acceptance 工作流跑的是同一套脚本）。
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server")
PORT = 8400
BASE = "http://127.0.0.1:%d" % PORT
USE_FLUTTER = "--flutter" in sys.argv
# 快速模式：改文档、调注释时用。跳过十套验收与「项数」守卫（项数依赖套件结果），
# 保留截断/二进制/语法/起服务/四页面——这些才是「文件被写坏」最容易出问题的地方。
FAST = "--fast" in sys.argv

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("%-48s %s %s" % (name, "PASS" if ok else "FAIL", detail))


# ---------------------------------------------------------------- 1) 完整性守卫
def check_truncation():
    """对比工作区与 HEAD 的文件大小，找出被异常截断的文本文件（批量脚本事故的护栏）。"""
    try:
        files = subprocess.run(["git", "-C", ROOT, "-c", "core.quotepath=false", "ls-files"],
                               capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    except OSError:
        record("完整性守卫", True, "非 git 目录，跳过")
        return
    bad = []
    for rel in files:
        if not rel.lower().endswith((".py", ".html", ".js", ".dart", ".md", ".sh", ".qml", ".cpp")):
            continue
        p = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(p):
            continue
        old = subprocess.run(["git", "-C", ROOT, "cat-file", "-s", "HEAD:%s" % rel],
                             capture_output=True, text=True, encoding="utf-8").stdout.strip()
        if not old.isdigit():
            continue
        now = os.path.getsize(p)
        if int(old) - now > 1000:      # 少了 1 KB 以上：很可能被截断
            bad.append("%s %d→%d" % (rel, int(old), now))
    record("完整性守卫（文件没被截断）", not bad, "；".join(bad[:3]))


# ---------------------------------------------------------------- 二进制完整性
BINARY_MAGIC = {
    ".png": b"\x89PNG",
    ".jpg": b"\xff\xd8",
    ".jpeg": b"\xff\xd8",
    ".jar": b"PK",
    ".apk": b"PK",
    ".aab": b"PK",
    ".ico": b"\x00\x00\x01\x00",
    ".db": b"SQLite format 3",
}


def check_binaries():
    """二进制文件必须以正确魔数开头。

    为什么需要这条：早期一个批量脚本用 encoding="utf-8", errors="replace" 读写**所有**文件，
    把 PNG 与 gradle-wrapper.jar 一并当文本处理，魔数被替换字符（efbfbd）覆盖——文件还在、
    大小也正常，但 AAPT 与 Gradle 直接失败。文本扫描发现不了，只有这里能发现。
    """
    try:
        files = subprocess.run(["git", "-C", ROOT, "-c", "core.quotepath=false", "ls-files"],
                               capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    except OSError:
        record("二进制完整性", True, "非 git 目录，跳过")
        return
    bad = []
    for rel in files:
        ext = os.path.splitext(rel)[1].lower()
        magic = BINARY_MAGIC.get(ext)
        if not magic:
            continue
        p = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as f:
                head = f.read(16)
        except OSError:
            continue
        if not head.startswith(magic):
            bad.append("%s（头 %s）" % (rel, head[:4].hex()))
    record("二进制完整性（PNG/JAR/APK 魔数）", not bad, "；".join(bad[:3]))


# ---------------------------------------------------------------- 2) 语法
def check_syntax():
    bad = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in (".git", "build", ".dart_tool")]
        for n in filenames:
            if n.endswith(".py"):
                p = os.path.join(dirpath, n)
                r = subprocess.run([sys.executable, "-m", "py_compile", p], capture_output=True)
                if r.returncode != 0:
                    bad.append(os.path.relpath(p, ROOT))
    record("Python 语法", not bad, "；".join(bad[:3]))

    # 装了 Docker Desktop 之后 Windows 会多一个 bash 垫片
    # （%LOCALAPPDATA%\Microsoft\WindowsApps\bash.exe → wsl.exe），
    # shutil.which 会优先拿到它；没装发行版时它连 "bash -n" 都跑不起来，
    # 会把所有 .sh 误判成语法错。所以先探一次"能不能用"，再决定用哪个。
    bash = None
    cands = []
    if os.name == "nt":
        cands = [r"C:\Program Files\Git\bin\bash.exe",
                 r"C:\Program Files (x86)\Git\bin\bash.exe",
                 r"C:\msys64\usr\bin\bash.exe"]
    found = shutil.which("bash")
    if found and found not in cands:
        cands.append(found)
    for cand in cands:
        if not os.path.exists(cand):
            continue
        try:
            probe = subprocess.run([cand, "-c", "exit 0"], capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0:
            bash = cand
            break
    if not bash:
        record("Shell 语法", True, "未找到 bash，跳过")
        return
    bad = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for n in filenames:
            if n.endswith(".sh"):
                p = os.path.join(dirpath, n)
                r = subprocess.run([bash, "-n", p], capture_output=True)
                if r.returncode != 0:
                    bad.append(os.path.relpath(p, ROOT))
    record("Shell 语法", not bad, "；".join(bad[:3]))


# ---------------------------------------------------------------- 产物卫生
def check_artifacts():
    """跑完测试后，仓库里不应出现"可以被提交"的测试产物。

    为什么需要：`test_accept.py` 会在 server/ 下建 caremate.db，若 .gitignore 漏了规则、
    或分支从别的仓库拷来时没带 .gitignore，`git add -A` 就会把测试库一起提交——
    本仓库历史上已经发生过三次（当时的归档分支，现已转成 archive/* tag）。这里提前拦住。
    """
    try:
        tracked = subprocess.run(["git", "-C", ROOT, "-c", "core.quotepath=false", "ls-files"],
                                 capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
        status = subprocess.run(["git", "-C", ROOT, "-c", "core.quotepath=false", "status", "--porcelain"],
                                capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    except OSError:
        record("产物卫生", True, "非 git 目录，跳过")
        return

    bad_tracked = [p for p in tracked
                   if p.endswith((".db", ".db-wal", ".db-shm", ".pyc", "acceptance.json"))
                   or "__pycache__/" in p]
    stray = []
    for line in status:
        if not line.startswith("??"):
            continue
        p = line[3:].strip().strip('"')
        if p.endswith((".db", ".db-wal", ".db-shm", "acceptance.json")) or "__pycache__" in p:
            stray.append(p)

    detail = ""
    if bad_tracked:
        detail += "已入库：%s " % ", ".join(bad_tracked[:3])
    if stray:
        detail += "待提交产物：%s" % ", ".join(stray[:3])
    record("产物卫生（无 .db / __pycache__ 可入库）", not bad_tracked and not stray,
           detail or "干净")


# ---------------------------------------------------------------- 文档数字一致
CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10}

# 检查范围：全仓所有被 git 追踪的文本文件（不再只查 6 个文档）。
# 为什么改成全仓：加了 test_bridge 之后，`tools/*.py` 的表头注释、`.github/workflows/ci.yml`、
# 自动生成的 FILES.md 里还留着「九套」，而它们都不在原来那份手写清单里 —— 手工维护清单必然漏。
TEXT_EXT = (".md", ".py", ".yml", ".yaml", ".html", ".js", ".json", ".sh",
            ".txt", ".dart", ".qml", ".cpp", ".h", ".hpp", ".ini", ".cfg")


def tracked_text_files():
    r = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return []
    return [f for f in r.stdout.splitlines() if f.lower().endswith(TEXT_EXT)]


def check_doc_counts():
    """文档里写的「N 套验收」「verify_all 是 N 项」必须与实际一致。

    快速模式跳过：这一项的期望值来自本轮 RESULTS 条数，跳过套件后必然对不上。

    为什么需要：加了 test_sync 之后，全仓 12 处还写着「九套」，是人工扫出来的；
    这类数字对不上没法靠读代码发现，只能在这里比对。
    """
    if FAST:
        print("快速模式：跳过文档数字守卫（它依赖套件结果）")
        return
    problems = []
    expected_suites = len(SUITES)
    expected_items = len(RESULTS) + 1        # +1：本项守卫自身
    for rel in tracked_text_files():
        p = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(p):
            continue
        section = ""
        with io.open(p, encoding="utf-8", errors="replace") as f:
            for no, line in enumerate(f, 1):
                if line.startswith("## "):
                    section = line
                # 两处豁免：
                #  1) 「分支」说明行写的是那条分支自己的套数（web/qt 只有部分套件），不该按 main 要求；
                #  2) 变更记录（`## v0.x` 之类）里的数字是当时的事实，改掉就是篡改历史。
                if "分支" in line or "历史" in section or section.startswith("## v"):
                    continue
                for m in re.finditer(r"([一二三四五六七八九十\d]+)\s*套验收", line):
                    raw = m.group(1)
                    n = int(raw) if raw.isdigit() else CN_NUM.get(raw, -1)
                    if n != expected_suites:
                        problems.append("%s:%d 写 %s 套（应 %d）" % (rel, no, raw, expected_suites))
                for m in re.finditer(r"verify_all[^（\n]*（(\d+)\s*项", line):
                    n = int(m.group(1))
                    if n != expected_items:
                        problems.append("%s:%d 写 %d 项（应 %d）" % (rel, no, n, expected_items))
    # 版本号：server.py 的 VERSION 必须等于 docs/版本与变更记录.md 最上面那条
    # 为什么要管：这轮真踩过"云上跑 1.0.2、仓库已经 1.1.0，health 也照常 200"的坑，
    # 版本号不跟文档走就没人能一眼看出部署是不是最新的。
    version = ""
    src = os.path.join(ROOT, "server", "server.py")
    if os.path.isfile(src):
        with io.open(src, encoding="utf-8") as f:
            for line in f:
                m = re.match(r'VERSION\s*=\s*"([0-9][0-9.]*)"', line)
                if m:
                    version = m.group(1)
                    break
    if not version:
        problems.append("server/server.py 里没找到 VERSION")
    log = os.path.join(ROOT, "docs", "版本与变更记录.md")
    if not os.path.isfile(log):
        problems.append("缺 docs/版本与变更记录.md")
    else:
        top = ""
        with io.open(log, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"##\s+(\d+\.\d+\.\d+)", line)
                if m:
                    top = m.group(1)
                    break
        if not top:
            problems.append("变更记录里没有 `## 1.2.3` 形式的标题")
        elif version != top:
            problems.append("server.py VERSION=%s 与变更记录最新 %s 不一致" % (version, top))
    record("文档数字一致（套数/项数/版本）", not problems,
           "；".join(problems[:3]) or "一致，VERSION=%s" % (version or "?"))


# ---------------------------------------------------------------- 构建引用一致
SRC_EXT = (".cpp", ".cc", ".c", ".h", ".hpp", ".qml", ".ui", ".rc", ".dart")


def check_build_refs():
    """CMakeLists / pubspec 里引用的源文件必须存在，而且必须已被 git 追踪。

    为什么需要：有一次新增了 `qt/net/` 四个文件，本地能编译、`git status` 显示
    `?? qt/net/`（目录），逐文件提交脚本把它跳过了——远端仓库因此缺文件，
    但 CI 只跑 Python 测试，看不出来。这条守卫把"引用即必须入库"变成硬检查。
    """
    tracked = set(subprocess.run(
        ["git", "-C", ROOT, "-c", "core.quotepath=false", "ls-files"],
        capture_output=True, text=True, encoding="utf-8").stdout.splitlines())

    problems = []
    checked = 0
    for cmake in sorted(f for f in tracked if f.endswith("CMakeLists.txt")):
        base = os.path.dirname(os.path.join(ROOT, cmake.replace("/", os.sep)))
        try:
            text = io.open(os.path.join(base, "CMakeLists.txt"), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for m in re.finditer(r"[\w./-]+\.(?:cpp|cc|c|h|hpp|qml|ui|rc)\b", text):
            ref = m.group(0)
            if ref.startswith("/") or "$" in ref:
                continue
            target = os.path.normpath(os.path.join(base, ref))
            rel = os.path.relpath(target, ROOT).replace(os.sep, "/")
            checked += 1
            if not os.path.isfile(target):
                problems.append("%s 引用不存在的 %s" % (cmake, ref))
            elif rel not in tracked:
                problems.append("%s 引用的 %s 未入库" % (cmake, ref))

    # Flutter：pubspec 声明的目录下的 .dart 必须都在库里
    if "app/pubspec.yaml" in tracked:
        lib_dir = os.path.join(ROOT, "app", "lib")
        if os.path.isdir(lib_dir):
            for dirpath, _dirs, files in os.walk(lib_dir):
                for name in files:
                    if not name.endswith(".dart"):
                        continue
                    rel = os.path.relpath(os.path.join(dirpath, name), ROOT).replace(os.sep, "/")
                    checked += 1
                    if rel not in tracked:
                        problems.append("%s 未入库" % rel)

    record("构建引用一致（源文件存在且已入库）", not problems,
           "；".join(problems[:3]) or "检查 %d 处引用" % checked)


# ---------------------------------------------------------------- 3) 服务与套件
def wait_health(timeout=30):
    for _ in range(timeout * 2):
        try:
            with urllib.request.urlopen(BASE + "/api/v1/health", timeout=2) as r:
                return r.status == 200
        except Exception:
            time.sleep(0.5)
    return False


DB_PATH = ""      # run_server 用的临时库；子进程复用，避免和生产实例抢同一个 SQLite 文件


LEGACY_DB_SNIPPET = r'''
# 用当前代码建一个库，再把它改成"线上老库"的样子：records 没有 client_id 列。
# 然后重新跑 init_db()——这一步就是线上真实发生过的崩溃点：
#   sqlite3.OperationalError: no such column: client_id
# （SCHEMA 里 CREATE TABLE IF NOT EXISTS 对已存在的表是空操作，只有 migrate() 会补列，
#   所以任何把索引/约束写进 SCHEMA、却引用后加列的地方都会在老库上启动即死。）
import sqlite3, sys
import server as S

S.init_db()                                     # 1) 当前 schema 建库
with S.connect() as c:
    try:
        c.execute("DROP INDEX IF EXISTS idx_rec_client")
        c.execute("ALTER TABLE records DROP COLUMN client_id")
    except sqlite3.OperationalError as exc:     # 老 SQLite 不支持 DROP COLUMN 就跳过
        print("SKIP:", exc)
        sys.exit(0)
S.init_db()                                     # 2) 老库启动路径：必须不抛异常
with S.connect() as c:
    cols = {r[1] for r in c.execute("PRAGMA table_info(records)")}
    idx = {r[1] for r in c.execute("PRAGMA index_list(records)")}
if "client_id" not in cols:
    print("FAIL: migrate() 没补上 client_id")
    sys.exit(3)
if "idx_rec_client" not in idx:
    print("FAIL: migrate() 没建 idx_rec_client")
    sys.exit(4)
print("OK")
'''


def legacy_db_check():
    """老库能不能启动（把 records.client_id 删掉再 init_db 一次）。"""
    db = os.path.join(tempfile.gettempdir(), "caremate_legacy.db")
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            os.remove(p)
    env = dict(os.environ, CAREMATE_DB=db, CAREMATE_SKIP_ENV="1",
               PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-c", LEGACY_DB_SNIPPET], cwd=SERVER, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    if "SKIP:" in out:
        return True, "本机 SQLite 不支持 DROP COLUMN，跳过"
    ok = r.returncode == 0 and "OK" in out
    return ok, "老库（无 client_id 列）启动正常" if ok else out.strip().replace("\n", " ")[-200:]


def empty_token_check():
    """令牌环境变量传成空串时能不能启动（docker-compose 的 ${VAR:-} 就长这样）。

    历史 bug：三个用户 token 全是 "" 会撞 users.token 的 UNIQUE 约束，
    容器起来就崩、日志刷 sqlite3.IntegrityError，而这个错误只有在"没配 .env + 用 compose"
    的组合下才出现，本机直接跑永远碰不到。
    """
    db = os.path.join(tempfile.gettempdir(), "caremate_emptytoken.db")
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            os.remove(p)
    env = dict(os.environ, CAREMATE_DB=db, CAREMATE_SKIP_ENV="1", PYTHONIOENCODING="utf-8",
               CAREMATE_ELDER_TOKEN="", CAREMATE_FAMILY_TOKEN="", CAREMATE_COMMUNITY_TOKEN="",
               CAREMATE_PAIR_CODE="")
    r = subprocess.run([sys.executable, "-c",
                        "import server; "
                        "assert server.CONFIG['elder_token'], 'elder_token 是空的'; "
                        "assert server.CONFIG['family_token'], 'family_token 是空的'; "
                        "server.init_db(); print('OK')"],
                       cwd=SERVER, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = ((r.stdout or "") + (r.stderr or "")).strip().replace("\n", " ")
    ok = r.returncode == 0 and "OK" in out
    return ok, "空令牌环境变量：回落到演示默认值并正常建库" if ok else out[-220:]


def run_server():
    global DB_PATH
    mig_ok, mig_detail = legacy_db_check()
    et_ok, et_detail = empty_token_check()
    db = os.path.join(tempfile.gettempdir(), "caremate_verify.db")
    DB_PATH = db
    for suf in ("", "-wal", "-shm"):
        p = db + suf
        if os.path.exists(p):
            os.remove(p)
    env = dict(os.environ, CAREMATE_DB=db, CAREMATE_TZ="Asia/Shanghai",
               CAREMATE_SKIP_ENV="1")     # 验证用演示令牌，不读 server/.env
    proc = subprocess.Popen([sys.executable, "server.py", "--port", str(PORT)],
                            cwd=SERVER, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = wait_health()
    detail = "" if ok else "健康检查失败"
    if not mig_ok:
        detail = ("迁移检查：" + mig_detail + "；" + detail).strip("；")
    if not et_ok:
        detail = ("空令牌检查：" + et_detail + "；" + detail).strip("；")
    record("服务启动（%s）" % BASE, ok and mig_ok and et_ok,
           detail if detail else (mig_detail if "跳过" in mig_detail else ""))
    return proc, db


SUITES = ["test_contract.py", "test_p2.py", "test_align.py", "test_steps.py",
          "test_v06.py", "test_extra.py", "test_sync.py", "test_v1.py",
          "test_bridge.py", "test_accept.py"]
# 不是每条分支都带全部套件：web / qt 分支没有 MQTT 桥，就没有 test_bridge.py。
# 按实际存在的文件过滤，文档数字守卫也跟着用过滤后的长度（否则分支上永远差一套）。
_MISSING_SUITES = [s for s in SUITES if not os.path.isfile(os.path.join(SERVER, s))]
SUITES = [s for s in SUITES if os.path.isfile(os.path.join(SERVER, s))]


def run_suites():
    # 子进程统一输出 UTF-8，否则 Windows 下是 GBK，判定与显示都会乱
    # 关键：把临时库传给套件。否则子进程默认用 server/caremate.db，
    # 而生产实例（开机自启）可能正占着它 —— SQLite 锁会让套件自起的服务起不来。
    env = dict(os.environ, PYTHONIOENCODING="utf-8", CAREMATE_TZ="Asia/Shanghai",
               CAREMATE_SKIP_ENV="1")
    if DB_PATH:
        env["CAREMATE_DB"] = DB_PATH
    for suite in SUITES:
        r = subprocess.run([sys.executable, suite], cwd=SERVER, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        tail = [l for l in r.stdout.strip().splitlines() if l.strip()]
        line = tail[-1].strip() if tail else ""
        # 判定只看退出码（套件全过返回 0），文字仅用于展示
        ok = r.returncode == 0
        record(suite, ok, line[-40:] if line else "退出码 %d" % r.returncode)


# ---------------------------------------------------------------- 4) 页面
# 函数 ensure_server：页面检查前确认 8400 上有服务。
# 为什么要这步：test_accept 的"10 次强制重启"用例会杀掉占着 8400 的进程（正是本脚本起的服务），
# 跑完不留服务；不补起一个的话，后面的页面检查会全部 connection refused。
_ensure_proc = None          # ensure_server 补起的服务，退出前要关掉


def ensure_server():
    global _ensure_proc
    import socket as _socket
    def alive():
        try:
            with _socket.create_connection(("127.0.0.1", PORT), timeout=1.0):
                return True
        except OSError:
            return False
    if alive():
        return True
    db = os.path.join(tempfile.gettempdir(), "caremate_verify.db")
    env = dict(os.environ, CAREMATE_DB=db, CAREMATE_TZ="Asia/Shanghai")
    _ensure_proc = subprocess.Popen([sys.executable, "server.py", "--port", str(PORT)],
                                    cwd=SERVER, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if alive():
            return True
        time.sleep(0.3)
    return False


PAGES = [
    ("/dashboard", 30000, "watchAlarms"),
    ("/app", 20000, "speak"),
    ("/kiosk", 4000, "呼救"),
]


def _js_syntax(body):
    """内联脚本语法检查：环境里有 node 就真解析一遍，没有就跳过。

    由来：看板曾经因为同一函数里重复声明变量（let days 与 const days）整体语法错误，
    页面照样 200、字节数也对，但脚本一行都没执行——只比大小的检查抓不到，必须真解析。
    """
    node = shutil.which("node")
    if not node:
        return True, ""
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", body, re.S)
    for i, s in enumerate(scripts):
        s = s.strip()
        if not s:
            continue
        fd, tmp = tempfile.mkstemp(suffix=".js")
        os.close(fd)
        try:
            with io.open(tmp, "w", encoding="utf-8") as f:
                f.write(s)
            r = subprocess.run([node, "--check", tmp], capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                tail = (r.stderr or "").strip().splitlines()
                return False, "内联脚本第 %d 段语法错误：%s" % (i + 1, tail[-1][:90] if tail else "?")
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return True, ""


def check_pages():
    # 根路径不再显示落地页：必须 302 到家属看板（不跟随跳转，防止把「碰巧有 CareMate 字样」当通过）
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    try:
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            r = opener.open(BASE + "/", timeout=10)
            code, loc = r.status, r.headers.get("Location", "")
        except urllib.error.HTTPError as err:
            code, loc = err.code, err.headers.get("Location", "")
        ok = code in (301, 302, 303, 307, 308) and loc in ("/dashboard", "/dashboard/")
        record("根路径 / 跳转家属看板", ok, "%d → %s" % (code, loc or "（没有 Location）"))
    except Exception as exc:
        record("根路径 / 跳转家属看板", False, str(exc)[:60])
    for path, min_size, marker in PAGES:
        try:
            with urllib.request.urlopen(BASE + path, timeout=10) as r:
                body = r.read().decode("utf-8", "replace")
            ok = r.status == 200 and len(body.encode()) >= min_size and marker in body
            note = "" if marker in body else "（少了 %s）" % marker
            if ok:
                js_ok, js_note = _js_syntax(body)
                if not js_ok:
                    ok = False
                    note = "；" + js_note
                elif js_note:
                    note = "；" + js_note
            record("页面 %s" % path, ok, "%d 字节%s" % (len(body.encode()), note))
        except Exception as exc:
            record("页面 %s" % path, False, str(exc)[:60])


# ---------------------------------------------------------------- 5) Flutter
def check_flutter():
    flutter = shutil.which("flutter")
    app = os.path.join(ROOT, "app")
    if not flutter or not os.path.isdir(app):
        record("Flutter analyze", True, "环境没有 flutter，跳过")
        return
    r = subprocess.run([flutter, "analyze"], cwd=app, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    ok = r.returncode == 0
    record("Flutter analyze", ok, (r.stdout or "").strip().splitlines()[-1][:50] if r.stdout else "")


def main():
    print("=" * 78)
    print("CareMate 全量验证")
    print("=" * 78)
    if _MISSING_SUITES:
        print("提示：本分支没有 %s，按 %d 套跑（main 是 %d 套）"
              % ("、".join(_MISSING_SUITES), len(SUITES),
                 len(SUITES) + len(_MISSING_SUITES)))
    check_truncation()
    check_binaries()
    check_syntax()
    proc, db = run_server()
    try:
        if FAST:
            print("快速模式：跳过十套验收（要全量请去掉 --fast）")
        else:
            run_suites()
        check_artifacts()
        check_build_refs()
        ensure_server()
        check_pages()
    finally:
        for target in (proc, _ensure_proc):
            if target is None:
                continue
            target.terminate()
            try:
                target.wait(timeout=5)
            except Exception:
                target.kill()
        # Windows 上文件可能还被句柄占着：删不掉只提示，不让整轮验证失败
        for suf in ("", "-wal", "-shm"):
            path = db + suf
            if not os.path.exists(path):
                continue
            try:
                os.remove(path)
            except PermissionError:
                print("  [提示] 临时库还被占用，稍后自动清理：%s" % os.path.basename(path))
    if USE_FLUTTER:
        check_flutter()
    check_doc_counts()

    print("-" * 78)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("总计：%d/%d 通过" % (passed, total))
    if passed != total:
        print("失败项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print("   - %s：%s" % (name, detail))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
