#!/bin/sh
# 作用：容器入口——开服前先自检并把问题说成人话，崩了按退避自动重起，答辩现场不用人盯着日志。
# 用法（镜像里已设为 ENTRYPOINT）：
#   docker run ... caremate/server:1.0.2                  → 默认 serve
#   docker run ... caremate/server:1.0.2 restart-in-loop   → 后台常驻，崩了自动拉起
#   docker run --rm ... caremate/server:1.0.2 preflight    → 只做自检，不进服务
# 兼容旧写法：第一个参数是 python / server.py 时原样执行（老的 compose command 不用改）。
set -eu

APP_DIR="${CAREMATE_APP:-/opt/caremate}"
PORT="${CAREMATE_PORT:-8000}"
BACKOFF="${CAREMATE_BACKOFF:-1 2 5 10 30}"

log() { printf '[caremate] %s\n' "$*"; }

preflight() {
    python - "$APP_DIR" "$PORT" <<'PY'
import os, socket, sys

app, port = sys.argv[1], int(sys.argv[2])
bad = []
warn = []

db = os.environ.get("CAREMATE_DB") or os.path.join(app, "caremate.db")
parent = os.path.dirname(db) or "."
if not os.path.isdir(parent):
    bad.append("数据库目录不存在：%s（卷没挂上？）" % parent)
elif not os.access(parent, os.W_OK):
    bad.append("数据库目录不可写：%s（容器里用户是 caremate，检查 ./data 权限）" % parent)

code = os.environ.get("CAREMATE_PAIR_CODE") or ""
if code and len(code) < 4:
    bad.append("配对码只有 %d 位，现场老人输不进去（至少 4 位）" % len(code))

if not (os.environ.get("CAREMATE_FAMILY_TOKEN") or "").strip():
    warn.append("家属令牌为空：看板打开会 401。把 server/.env 复制成 deploy/.env，或设 CAREMATE_FAMILY_TOKEN")

if not os.path.exists(os.path.join(app, "server.py")):
    bad.append("找不到 %s/server.py，镜像里少了代码" % app)

s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(("0.0.0.0", port))
except OSError as exc:
    bad.append("端口 %d 已被占用（%s）：先 docker ps 看旧容器，或换 CAREMATE_PORT" % (port, exc))
finally:
    s.close()

for w in warn:
    print("[caremate] 注意：%s" % w)
for b in bad:
    print("[caremate] 自检未通过：%s" % b)
if bad:
    sys.exit(1)
print("[caremate] 自检通过：库=%s 端口=%d 时区=%s" % (db, port, os.environ.get("CAREMATE_TZ", "-")))
PY
}

serve_once() {
    exec python "$APP_DIR/server.py" --host 0.0.0.0 --port "$PORT" "$@"
}

restart_loop() {
    log "常驻模式：崩了自动重起（退避 ${BACKOFF} 秒）"
    while :; do
        for wait in $BACKOFF; do
            if preflight; then
                set +e
                python "$APP_DIR/server.py" --host 0.0.0.0 --port "$PORT" "$@"
                rc=$?
                set -e
                log "服务退出（退出码 $rc），${wait} 秒后重起；要看崩溃原因请往上翻日志或 journalctl"
            fi
            sleep "$wait"
        done
    done
}

cmd="${1:-serve}"
case "$cmd" in
    serve)
        shift || true
        preflight || { log "自检失败，不启动；按上面提示改完再 up"; exit 2; }
        serve_once "$@"
        ;;
    restart-in-loop|loop)
        shift || true
        restart_loop "$@"
        ;;
    preflight)
        preflight
        ;;
    python|server.py|*/server.py)
        exec "$@"
        ;;
    *)
        exec "$@"
        ;;
esac
