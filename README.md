<!-- 作用：qt 分支说明：只做 Qt/QML 老人端路线（客户端骨架 + 后端 + 对接补丁），Qt 迭代都在这里 -->
# CareMate · Qt/QML 老人端路线

这个分支**只做 Qt/QML 老人端**：

- `qt/`：Qt 6 客户端骨架（六页界面、规则展开、**本地 SQLite 主副本**、**端上 30 秒 tick**、`/v1/*` 对接层、JNI 精确闹钟）
- `server/`：它要连的后端（零第三方依赖，含 `/v1/*` 适配层与四个网页）
- `integration/yiban_client/`：给正式客户端仓库（`fspro7967/yiban_android_app`）的补丁

**没有 Flutter、没有硬件固件与系统改造脚本**——那些在 `main` 和历史 tag 里。

> Qt 路线的迭代都落在这个分支；`main` 只做整合版。

## 1. 跑后端

```bash
cd server
python3 server.py --port 8400
python3 test_v1.py            # 手机族契约 27 项（先起服务）
```

## 2. 跑 Qt 端（需要 Qt 6.5+）

```bash
cd qt
cmake -S . -B build -DCMAKE_PREFIX_PATH=/opt/Qt/6.11.1/gcc_64
cmake --build build -j6
CAREMATE_API=http://127.0.0.1:8400 CAREMATE_TOKEN=<服务端 server/.env 的 CAREMATE_ELDER_TOKEN> ./build/appCareMate
# 只看离线演示：
CAREMATE_OFFLINE=1 ./build/appCareMate
```

> 别用仓库里写死的 `app-elder-001`：部署轮换过令牌它就 401，真实值在 `server/.env`；
> 也可以在设置页输 6 位配对码，走 `POST /v1/pair` 换一个 30 天的会话令牌（到期用 `POST /v1/pair/refresh` 续）。

Android：换 `-DCMAKE_TOOLCHAIN_FILE=.../android_arm64_v8a/lib/cmake/Qt6/qt.toolchain.cmake`。

## 3. 这个分支里有什么

| 路径 | 作用 |
|---|---|
| `qt/core/ReminderModel.*` | 规则 → 实例、状态机、事件队列、端上 tick（到点置 notified，不吃 pending-only） |
| `qt/core/LocalStore.*` | 本地主副本（SQLite：plans / occurrences / events + 游标），1 秒防抖落盘 |
| `qt/net/HttpClient.*` | 唯一 HTTP 出口（`/v1/*`，令牌与地址三级解析） |
| `qt/net/SyncPuller.*` | 拉计划 / 拉状态、推事件、呼救上报、离线退避；被拒事件按 `retryable` 分流 |
| `qt/pages/*.qml` | 今日、记录、家人、SOS 四个页面 |
| `qt/android/` | JNI 精确闹钟（`AlarmBridge`）与清单 |
| `integration/yiban_client/` | 正式客户端补丁（`git am` 可用）+ 对接文档 |
| `server/` | 后端：升级链、`/v1/*`、四页网页、九套验收 |
| `docs/` | 端上对接、客户端框架、按 4.1 架构改造计划、端云同步、接口口径、验收清单、云部署 |
| `tools/` | `verify_all.py`（21 项）、`publish.py`（验证→提交→推送）、`gen_index.py`、`audit_branches.py`、`rotate_tokens.py`、`sample_p95.py`、`collect_evidence.py` |

## 4. 端上必须配合的两件事（契约 2026-12 版）

1. **被拒事件按 `retryable` 分流**：`false`（`state_conflict` / `bad_request` / `occurrence_not_found`）从队列删掉，
   `true`（`busy` / `internal_error`）留在队列下轮重发；`accepted` 里 `server_seq > 0` 的一律算已上传（`applied:false` 是去重命中，不是失败）。
2. **撤销走 `DELETE /v1/records/{id}`**：成功回 `{"record_id","deleted":true,"server_seq"}`，重发回 `already:true`（幂等）；
   超过撤销窗口回 `409 too_late`（不可重试），别人的记录回 `404`。

另外两条可以直接用：`GET /v1/hello` 做能力协商（返回 `features` / `limits` / `patches`），
SOS 走 `/v1/alarm` 或 `{"occurrence_id":0,"action":"escalate"}`（云端 60 秒内自动去重）。

## 5. 后端运维速查（这个分支也带完整后端）

```bash
python server.py --reset-data --yes --seed   # 清业务数据；--seed 放回三条演示计划（配对会失效，要重配）
python server.py --prune-orphans             # 清"计划已删但实例还在"的孤儿（看板一屏重复行就是它）
python server.py --tls-cert cert.pem --tls-key key.pem   # 直接 https，不套 Nginx
CAREMATE_SCHEDULER=0 python server.py        # 关调度：判定归手机端，云端只做副本（云上默认这样）
```

令牌在 `server/.env`（`CAREMATE_ELDER_TOKEN` 等），换短的：`python tools/rotate_tokens.py --easy --length 8`。

## 5.1 改完怎么发

```bash
python tools/publish.py        # 验证 21 项 → 逐文件提交 → 推送**当前分支**（qt）
```

## 6. 验证边界（如实说明）

| 项 | 状态 |
|---|---|
| 后端九套验收 | ✅ 本分支可跑（`python tools/verify_all.py`，21 项） |
| `/v1/*` 契约（手机族） | ✅ `server/test_v1.py` 27 项：批量拒收、fire、呼救、记录幂等/撤销、快照、续期、统一错误体 |
| Qt 端能否编译 | ❌ 需要装了 Qt 6.5+ 的机器，CI 里不编译 Qt |
| 真机锁屏提醒 / 精确闹钟 | ❌ 未验证（需真机 + Qt for Android kit） |
| 正式客户端补丁 | ⚠️ 未在对方仓库编译过，只做过契约级验证 |

## 7. 与其它分支 / tag 的关系

| 名字 | 内容 |
|---|---|
| `main` | 整合版：网页端 + Qt 骨架 + Flutter 验证版 + 硬件 |
| `web` | 只做网页端 |
| **`qt`（本分支）** | **只做 Qt 老人端**，Qt 迭代在这里 |
| `archive/v1-web`、`archive/v2-qt`、`archive/v3-flash`（各带 `-core`） | 三个历史版本的快照，只读。`git switch --detach archive/v2-qt` 看，看完 `git switch main` |