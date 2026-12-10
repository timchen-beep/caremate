<!-- 作用：给 AG1（陪伴 agent + App）的云端接口冻结清单：哪些已经定死、哪些本次新增、端上要改哪几行、怎么自己验，避免联调时反复问。 -->

# 云端接口冻结清单（给 AG1）

> 一句话：**判定永远在手机上，云端只做副本 + 通知通道。**
> 这份清单只列 `/v1/*`（手机族）；看板族 `/api/v1/*` 由 CL2 用，端上不用。

## 1. 已经冻结的（不会再加字段，只会加新接口）

| 接口 | 用途 | 冻结要点 |
|---|---|---|
| `POST /v1/pair` | 6 位配对码换会话令牌 | 无令牌可调；同 IP 10 分钟最多 10 次；回 `token/device_id/cursor/elder_id/elder_name` |
| `GET /v1/state?since=` | 拉实例变化 | 游标是**全局自增整数**，只在 `has_more` 为真时继续拉 |
| `GET /v1/plans?since=` | 拉计划变化 | 计划改了 `version` 会 +1；删了回 `deleted:true` |
| `POST /v1/events` | 上报事件（单条或批量） | `event_id` 端上生成、云端去重；批量里**逐条**给结论 |
| `POST /v1/alarm` | 呼救 / 告警 | `occurrence_id` 可空；`source=manual` 走 SOS |
| `POST/PATCH/DELETE /v1/plans/{id}` | 端上建改删计划 | 删是软删，留 tombstone |
| `POST/PATCH/DELETE /v1/records` | 端上记记录 / 撤销 | `client_id` 幂等；撤销 30 分钟窗口 |
| `PUT/GET/DELETE /v1/companion/snapshot` | 陪伴记录全量上传 / 家属读 | 按 `device_id` 全量覆盖；同内容重传 `unchanged:true`；按 `snapshot_at` 的本地日期归档。端上怎么接（字段上限、上传时机、Qt 骨架、curl 五步）见 `docs/陪伴记录_端上对接_给AG1.md` |
| `GET /v1/companion/days`、`GET /v1/companion/export` | 按天翻历史 / 导出某天（md、csv） | 看板在用；`--prune-companion --keep-days 90` 清过期归档 |

## 2. 本次新增 / 改过行为的（端上要跟一下）

### 2.1 `POST /v1/pair/refresh`（新增，本轮）
会话令牌 30 天到期。以前没有任何续期办法，到期后只能上门重配；现在端上在启动和每次同步成功时可以顺手续一次。

```
POST /v1/pair/refresh
Authorization: Bearer <当前令牌>
{"days": 30}            // 1..365，缺省 30

200 {"token": "<原令牌不变>", "expires_at": "2027-01-03T10:00:00Z", "days": 30}
400 not_a_session        // 固定令牌（老人/家属/社区）本来就不会过期，不需要续
401 auth                 // 令牌无效或已过期
```

端上建议：`expires_at` 距离现在不足 7 天时调一次，成功就更新本地 `expires_at`；失败按 `retryable` 处理（见 2.3）。

### 2.2 `/v1/events` 限速（新增，本轮）
每个令牌 **每分钟最多 300 条**（`CAREMATE_EVENT_RATE` 可调）。正常一轮最多 200 条，打不到；打到了说明在死循环重发同一批。

```
429 {"error":"too_many_events","code":"too_many_events","retryable":true,
     "detail":"每分钟最多 300 条，59 秒后再试"}
```

端上要按 `detail` 里的等待时间退避，**不要立刻重发**——否则下一轮还是 429。

### 2.3 错误体统一（本轮）
所有 `/v1/*` 的错误现在都同时带三样：

```
{"error": "auth", "code": "auth", "detail": "令牌无效或已过期", "retryable": false}
```

- `code`：`auth` / `bad_request` / `state_conflict` / `occurrence_not_found` / `too_many_events` / `not_a_session` / `internal_error`
- `retryable`：`false` = 从队列删掉（重发也没用）；`true` = 留着下轮再试

老的 `error` 字符串字段没删，所以现在只按字符串判断的版本也不会坏。

### 2.4 三条一直存在、但端上还没落实的（B2-1 / B2-8）
1. `rejected[]` 里 `retryable=false` 的事件要从队列删掉；`retryable=true` 的留着重发。旧版把 `rejected` 全部 `expireEvents`，`busy` 那类本来能成功的事件被永久丢掉。
2. `accepted[]` 里 `applied:false`（服务端去重命中）**等于已上传**，要回执 `server_seq`，否则永远卡在待传队列。
3. 撤销记录用 `DELETE /v1/records/{id}`；超窗回 `409 too_late`（不要重试），别人的记录回 `404`。

## 3. 云端不会做的事（免得白等）

- **不做调度、不判状态、不算升级档位**：`/v1/state` 里的 `window_min` / `escalate_after_min` 只是把配置告诉端上。
- **不做大模型调用**：话术、摘要、意图都在手机上。
- **不做账号体系/多老人/权限矩阵**：一个老人一套部署，令牌三种固定 + 配对会话。

## 4. 自验（不用装 Qt，curl 就够）

```bash
B=http://127.0.0.1:8000
T=<server/.env 里的 CAREMATE_ELDER_TOKEN>

# 会话续期：先配对拿 tok，再用 tok 续期
TOK=$(curl -s -X POST $B/v1/pair -d '{"pair_code":"<配对码>","device_id":"dev"}' | python -c "import json,sys;print(json.load(sys.stdin)['token'])")
curl -s -X POST $B/v1/pair/refresh -H "Authorization: Bearer $TOK" -d '{"days":30}'

# 统一错误体
curl -s $B/v1/state -H "X-Token: not-a-token"      # 期望 401 + code=auth + retryable=false

# 能力协商（端上启动时先问一句）
curl -s $B/v1/hello -H "X-Token: $T"
```

`python server/test_v1.py`（30 项）覆盖上面全部路径；验收时贴它的输出即可。
