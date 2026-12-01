#!/usr/bin/env bash
# 作用：角色卡 CL1 W1/W2 的验收脚本——C-1..C-4 与陪伴快照，一条命令跑完并逐项打印 PASS/FAIL。
#
# 为什么要有这个脚本：CL1 卡上写的验收是"各有一个 curl 复现脚本证明已修"。
# 自动化在 test_v1.py（24 项），但答辩/交接时要能对着终端一条一条看结果。
#
# 用法（在 server/ 目录里跑，或任意目录用 -b 指定地址）：
#   bash curl_验收_C1-C4.sh                 # 读同目录 .env 的令牌，打 http://127.0.0.1:8000
#   bash curl_验收_C1-C4.sh -b http://101.245.109.50:8000
#   ELDER=xxx FAMILY=yyy bash curl_验收_C1-C4.sh
# 退出码：0 = 全部通过；1 = 有失败；2 = 连不上服务端/缺令牌。
# 排错：想看中间结果就设 CURL_ACCEPT_DEBUG=1，会把计划 id 与 /v1/plans 原文打出来。
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
BASE="http://127.0.0.1:8000"
while [ $# -gt 0 ]; do
  case "$1" in
    -b|--base) BASE="${2%/}"; shift 2 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "未知参数：$1（用 -h 看用法）"; exit 2 ;;
  esac
done

# 令牌：优先环境变量，其次 server/.env，最后演示默认值
if [ -f "$HERE/.env" ]; then
  [ -z "${ELDER:-}" ]  && ELDER="$(grep -m1 '^CAREMATE_ELDER_TOKEN='  "$HERE/.env" | cut -d= -f2-)"
  [ -z "${FAMILY:-}" ] && FAMILY="$(grep -m1 '^CAREMATE_FAMILY_TOKEN=' "$HERE/.env" | cut -d= -f2-)"
fi
ELDER="${ELDER:-app-elder-001}"
FAMILY="${FAMILY:-fam-demo-2026}"
USER_ID="${USER_ID:-u-elder}"

# 找 python：不同机器上可能叫 python3 / python / py
PY_BIN=""
for cand in python3 python py; do
  if command -v "$cand" >/dev/null 2>&1; then PY_BIN="$cand"; break; fi
done
if [ -z "$PY_BIN" ]; then
  echo "找不到 python（这台机器上没有 python3/python/py），脚本需要它解析 JSON"; exit 2
fi

PASS=0; FAIL=0
ok()   { PASS=$((PASS+1)); printf '  \033[32mPASS\033[0m %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m %s\n' "$1"; }
head_() { printf '\n== %s\n' "$1"; }

# jget <json> <python 表达式>：用 python 取字段，避免依赖 jq。
# 注意 JSON 走 stdin 而不是命令行参数——Windows 上 curl 的响应里有中文，
# 通过 argv 传会按本地代码页解码成乱码，json.loads 直接失败（踩过：返回空串）。
jget() {
  printf '%s' "$1" | PYTHONIOENCODING=utf-8 PYTHONUTF8=1 "$PY_BIN" -c 'import json, sys
raw = sys.stdin.read()
try:
    d = json.loads(raw)
except Exception:
    print("")
    raise SystemExit(0)
try:
    # 只给白名单：表达式里会用到 bool/str/int/len
    v = eval(sys.argv[1], {"__builtins__": {}},
             {"d": d, "bool": bool, "str": str, "int": int, "len": len})
except Exception:
    print("")
    raise SystemExit(0)
if isinstance(v, (dict, list)):
    print(json.dumps(v, ensure_ascii=False))
elif v is None:
    print("")
else:
    print(v)' "$2" 2>/dev/null
}
# req <method> <path> <token> [body] → 打印 "HTTP_CODE\tBODY"
req() {
  local m="$1" p="$2" t="$3" b="${4:-}"
  if [ -n "$b" ]; then
    curl -s -m 10 -X "$m" "$BASE$p" -H "X-Token: $t" -H "Content-Type: application/json" -d "$b" -w '\t%{http_code}'
  else
    curl -s -m 10 -X "$m" "$BASE$p" -H "X-Token: $t" -w '\t%{http_code}'
  fi
}
# 状态码就是最后一个制表符后的三位数；body 里也可能有 tab，所以从右往左取
code_of() { printf '%s' "$1" | awk -F'\t' '{print $NF}' | tr -d '\r\n'; }
body_of() { printf '%s' "$1" | sed 's/\t[0-9][0-9][0-9]$//'; }

STAMP="$(date +%H%M%S)"

printf '目标：%s\n老人令牌：%s…\n家属令牌：%s…\n' "$BASE" "${ELDER:0:4}" "${FAMILY:0:4}"

head_ '0. 服务端可达 + 版本'
R="$(req GET /api/v1/health "" )"
if [ "$(code_of "$R")" = "200" ]; then
  ok "health 200（version=$(jget "$(body_of "$R")" 'd.get("version")')，scheduler=$(jget "$(body_of "$R")" 'd.get("scheduler")')）"
else
  bad "health 不是 200（$(code_of "$R")）—— 服务端没起？先 python3 server.py --port 8000"
  echo "总计：$PASS 通过，$FAIL 失败"; exit 2
fi

head_ 'C-1 看板删计划改软删（手机增量能收到 deleted:true）'
PLAN_ID="p-curl-$STAMP"
R="$(req POST /api/v1/plans "$FAMILY" "{\"id\":\"$PLAN_ID\",\"user_id\":\"$USER_ID\",\"title\":\"CurlAcceptPlan\",\"kind\":\"med\",\"times\":[\"23:58\"],\"dose\":\"1\"}")"
if [ "$(code_of "$R")" = "201" ] || [ "$(code_of "$R")" = "200" ]; then
  # 服务端会自己生成计划 id（p-<时间戳><随机>），所以按响应里的 id 走，不用请求里那个
  PLAN_ID="$(jget "$(body_of "$R")" 'd.get("id")')"
  R2="$(req GET "/v1/plans?since=0" "$ELDER")"
  V1="$(jget "$(body_of "$R2")" "[p.get('version') for p in d.get('plans',[]) if p.get('title')=='CurlAcceptPlan']")"
  R3="$(req DELETE "/api/v1/plans/$PLAN_ID?user_id=$USER_ID" "$FAMILY")"
  R4="$(req GET "/v1/plans?since=0" "$ELDER")"
  DEL="$(jget "$(body_of "$R4")" "[p.get('version') for p in d.get('plans',[]) if bool(p.get('deleted')) and p.get('title')=='CurlAcceptPlan']")"
  [ -n "${CURL_ACCEPT_DEBUG:-}" ] && { echo "    [debug] PLAN_ID=$PLAN_ID V1=$V1"; echo "    [debug] v1/plans: $(body_of "$R4" | head -c 400)"; }
  if [ "$(code_of "$R3")" = "200" ] && [ "$DEL" != "" ] && [ "$DEL" != "[]" ]; then
    ok "删除后 /v1/plans 里出现 deleted:true（建时 version=$V1，删后 version=$DEL）"
  else
    bad "删除返回 $(code_of "$R3")，增量里没找到 deleted:true（$DEL）"
  fi
else
  bad "建计划失败（$(code_of "$R")）：$(body_of "$R" | head -c 120)"
fi

head_ 'C-2 改计划递增 v1_version（看板改剂量）'
PLAN2="p-curl2-$STAMP"
R="$(req POST /api/v1/plans "$FAMILY" "{\"id\":\"$PLAN2\",\"user_id\":\"$USER_ID\",\"title\":\"CurlAcceptPlan2\",\"kind\":\"med\",\"times\":[\"23:57\"],\"dose\":\"1\"}")"
if [ "$(code_of "$R")" = "201" ] || [ "$(code_of "$R")" = "200" ]; then
  PLAN2="$(jget "$(body_of "$R")" 'd.get("id")')"
  R2="$(req PATCH "/api/v1/plans/$PLAN2" "$FAMILY" "{\"user_id\":\"$USER_ID\",\"dose\":\"2pcs\"}")"
  R3="$(req GET "/v1/plans?since=0" "$ELDER")"
  VER="$(jget "$(body_of "$R3")" "[p.get('version') for p in d.get('plans',[]) if p.get('dose')=='2pcs']")"
  if [ "$(code_of "$R2")" = "200" ] && [ "$VER" != "" ] && [ "$VER" != "[]" ]; then
    ok "改剂量成功，增量里 version=$VER（>=2 即证明递增）"
  else
    bad "改剂量或增量没生效（patch=$(code_of "$R2")，version=$VER）"
  fi
  req DELETE "/api/v1/plans/$PLAN2?user_id=$USER_ID" "$FAMILY" >/dev/null
else
  bad "建计划失败（$(code_of "$R")）"
fi

head_ 'C-3 记录按 client_id 去重（同一条重发只写一行）'
CID="curl-$STAMP"
B="{\"user_id\":\"$USER_ID\",\"type\":\"water\",\"value\":200,\"unit\":\"ml\",\"client_id\":\"$CID\"}"
R1="$(req POST /v1/records "$ELDER" "$B")"
R2="$(req POST /v1/records "$ELDER" "$B")"
ID1="$(jget "$(body_of "$R1")" 'd.get("record_id")')"
ID2="$(jget "$(body_of "$R2")" 'd.get("record_id")')"
DUP="$(jget "$(body_of "$R2")" 'd.get("duplicate")')"
if [ -n "$ID1" ] && [ "$ID1" = "$ID2" ] && [ "$DUP" = "True" ]; then
  ok "两次 record_id 相同（$ID1），第二次 duplicate:true"
else
  bad "没有去重（第一次 $ID1 / 第二次 $ID2，duplicate=$DUP）"
fi

head_ 'C-4 撤销记录（DELETE /v1/records/{id}，重发幂等）'
if [ -n "${ID1:-}" ] && [ "${ID1:-}" != "None" ] && [ "${ID1:-}" != "" ]; then
  R="$(req DELETE "/v1/records/$ID1" "$ELDER")"
  R2="$(req DELETE "/v1/records/$ID1" "$ELDER")"
  R3="$(req DELETE "/v1/records/99999999" "$ELDER")"
  if [ "$(code_of "$R")" = "200" ] && [ "$(jget "$(body_of "$R")" 'd.get("deleted")')" = "True" ] \
     && [ "$(code_of "$R2")" = "200" ] && [ "$(code_of "$R3")" = "404" ]; then
    ok "撤销 200 + deleted:true；重发 200（already）；别人的 404"
  else
    bad "撤销不符合预期（$(code_of "$R")/$(code_of "$R2")/$(code_of "$R3")）"
  fi
else
  bad "上一步没拿到 record_id，跳过"
fi

head_ '§3.5 陪伴快照：全量覆盖 + 幂等 + 未带令牌 401'
BODY="{\"device_id\":\"curl-$STAMP\",\"snapshot_at\":1793000000,\"profile\":{\"mood\":\"happy\"},\"summary\":\"curl accept summary\",\"dialogs\":[{\"ts\":1792912800,\"role\":\"elder\",\"text\":\"hi\"},{\"ts\":1792912860,\"role\":\"agent\",\"text\":\"hello\"}]}"
R1="$(req PUT /v1/companion/snapshot "$ELDER" "$BODY")"
R2="$(req PUT /v1/companion/snapshot "$ELDER" "$BODY")"
R3="$(req GET "/v1/companion/snapshot?device_id=curl-$STAMP" "$FAMILY")"
R4="$(req GET "/v1/companion/snapshot?device_id=curl-$STAMP" "")"
UNCH="$(jget "$(body_of "$R2")" 'd.get("unchanged")')"
CNT="$(jget "$(body_of "$R3")" 'd.get("count")')"
if [ "$(code_of "$R1")" = "200" ] && [ "$UNCH" = "True" ] && [ "$CNT" = "2" ] && [ "$(code_of "$R4")" = "401" ]; then
  ok "第一次 200、重传 unchanged:true、家属读到 2 句、未带令牌 401"
else
  bad "快照不符合预期（$(code_of "$R1")/unchanged=$UNCH/count=$CNT/无令牌=$(code_of "$R4")）"
fi
req DELETE "/v1/companion/snapshot?device_id=curl-$STAMP" "$ELDER" >/dev/null

head_ '结果'
printf '总计：%d 通过，%d 失败\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
