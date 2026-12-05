<!-- 作用：web 分支说明：只做网页端路线（后端 + 网页老人端 + 家属看板 + 大屏 + PWA），网页端迭代都在这里 -->
# CareMate · 网页端路线

这个分支**只做网页端**：一个 Python 后端（零第三方依赖）+ 四个页面（老人端 / 家属看板 / 大屏 kiosk / 首页）+ 一个 PWA。
没有 Qt、没有 Flutter、没有硬件固件与系统改造脚本——那些在 `main` 和历史 tag 里。

> 网页端（含后端接口）的迭代都落在这个分支；`main` 只做整合版，定期把这里合回去。

## 1. 一分钟跑起来

```bash
cd server
python3 server.py --port 8000
# 老人端      http://127.0.0.1:8000/app       （给老人用的四个大按钮）
# 家属看板    http://127.0.0.1:8000/dashboard （今日 / 计划 / 记录 / 陪伴 / 统计 / 告警 / 云端）
# 大屏 kiosk  http://127.0.0.1:8000/kiosk     （按钮 ≥84px，给客厅屏用）
# 首页        http://127.0.0.1:8000/
```

只要有 Python 3.9+，`sqlite3` / `http.server` / `ssl` 全是标准库，不用装任何包。

## 2. 这个分支里有什么

| 路径 | 作用 |
|---|---|
| `server/server.py` | 唯一后端：规则展开、实例物化、状态迁移、升级链、统计、备份、页面路由、端云同步、`/v1/*` 适配入口 |
| `server/v1_adapter.py` | 手机端 `/v1/*` 契约层（本分支保留，否则后端 import 失败；手机端自己不在这里跑） |
| `server/web/` | 四个页面 + PWA 清单 / Service Worker / 图标 + 页面说明（`README.md`：令牌从哪来、哪些不写死） |
| `server/test_*.py` | 九套验收：契约 18、可靠性 9、一致性 9、步骤 7、离线 7、扩展 10、同步 5、手机族契约 27、验收 6 |
| `docs/` | 接口口径、端云同步、验收清单、云部署、演示脚本、评审答复、路线对照 |
| `tools/` | `verify_all.py`（21 项全量验证）、`publish.py`（验证→提交→推送）、`gen_index.py`、`audit_branches.py`、`rotate_tokens.py`、`sample_p95.py`、`collect_evidence.py` |

MQTT 桥（`server/bridge.py`、`test_bridge.py`）、ESP32 固件、树莓派脚本、Qt / Flutter 端都**不在**这个分支——要去 `main` 或对应 tag 里找。

## 3. 改完怎么发

```bash
python tools/publish.py            # 验证 21 项 → 逐文件提交 → 推送本分支
```

验证不过不会提交；提交信息是 `<路径>：<该文件「作用」注释>`。
只想提交不验：`python tools/publish.py --no-verify`（一般别用，除非刚跑过 `verify_all`）。

## 4. 验收

```bash
python tools/verify_all.py         # 21 项：截断、二进制、语法、起服务、九套验收、产物卫生、构建引用、四个页面、文档数字
python tools/collect_evidence.py   # 跑全部套件并汇总成证据文件（可给答辩附）
```

## 5. 设计上要知道的四件事

1. **唯一状态入口** `transition(oid, action, actor, source, client_ts, payload, conn, silent=False)`：任何接口都不直接写 `occurrences.state`。
2. **升级链**：到点 `notified` → 迟到 2 分钟 `escalated`（level 2）→ 5 分钟 level 3 再提醒 → 15 分钟 `missed`。
   另一条边界：**计划建得比到点晚 `max(th3*2, 30)` 分钟以上的档位，只记 `missed` 不告警**（`silent=True`），
   否则下午补一条早上的药，会瞬间收到一串"未确认"。
3. **两族接口**：网页/看板走 `/api/v1/*`（UTC ISO + `limit` 分页），手机端走 `/v1/*`（毫秒 + `since` 游标）；同源同库，两种壳。
4. **调度器可关**：`CAREMATE_SCHEDULER=0` 时云端不推进状态（判定归手机端）。纯网页演示要自己演示升级链，就保持默认为 1。

## 6. 令牌、演示数据、HTTPS

- 页面**不写死令牌**：看板右上角框、老人端「我的」→「设备令牌」，或一次性交接链接 `/dashboard?token=…`（先写 localStorage 再从地址栏抹掉）；
- 真实令牌只在 `server/.env`（`CAREMATE_ELDER_TOKEN` / `FAMILY` / `COMMUNITY` / `PAIR_CODE`），仓库里的 `app-elder-001` 只是**没配 .env 时的兜底值**；
- 数据脏了想重来：`python server.py --reset-data --yes [--seed]`（不带 `--yes` 只打印提示、退出码 2）；
- 清孤儿实例（计划删了但实例还在，看板一屏重复行）：`python server.py --prune-orphans`，服务启动时也会自动跑一次；
- 换短令牌：`python tools/rotate_tokens.py --easy --length 8`；
- 想直接 https 不套 Nginx：`python server.py --tls-cert cert.pem --tls-key key.pem`（证书怎么拿见 `docs/云部署.md` §13）。

## 7. 与其它分支 / tag 的关系

| 名字 | 内容 |
|---|---|
| `main` | 整合版：网页端 + Qt 骨架 + Flutter 验证版 + 硬件与系统脚本 |
| **`web`（本分支）** | **只做网页端**，迭代在这里 |
| `qt` | Qt/QML 老人端迭代 |
| `archive/v1-web`、`archive/v2-qt`、`archive/v3-flash`（各带 `-core`） | 三个历史版本的快照，只读。`git switch --detach archive/v1-web` 看，看完 `git switch main` |

改完后端核心（`server.py` / `v1_adapter.py` / `test_v1.py` / 四个页面）时，记得让 `main` 也拿到：在 main 上跑 `python tools/sync_branches.py --only web` 是反方向，正确的是**在 main 上改、再同步过来**，或改完这边把差异合回 main。