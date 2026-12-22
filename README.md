<!-- 作用：项目总览：架构、目录、三条分支（main/web/qt）与历史 tag、怎么迭代、快速开始、验收、设计取舍、已知限制 -->
# CareMate · 独居老人生活助手

> 老人端 App + 家属 Web 看板 + 一个云端服务。提醒到点必响，未确认会升级，家属随时可看。

课程项目 **CareMate** 的完整源码：可运行的后端与看板、**Qt/QML 老人端（4.1 的交付物）**、早期 Flutter 验证版、
硬件接入与系统级 kiosk 脚本，外加一套"改完自动验证并发布"的工具链。

## 它解决什么

独居老人最常见的两个问题：**忘了吃药** 和 **没人知道他忘没忘**。所以系统做三件事：

1. **提醒在手机上独立成立**：本地闹钟 + 锁屏通知，断网、飞行模式照响（不依赖服务器）
2. **未确认会升级**：到点提醒 → 2 分钟未确认通知家属 → 5 分钟再提醒一次 → 15 分钟记"未确认"，由云端调度器驱动，**不依赖任何页面打开**
3. **家属能看到**：Web 看板实时显示完成情况、告警，呼救 1 秒内弹红条

## 架构

```
[老人手机 Qt/QML App]                  [家属 Web 看板]
  本地 SQLite 主副本                     浏览器即可，无需安装
  端上 30 秒 tick · 离线队列      ▲
        │ HTTPS（JSON，/v1/* 契约）│ 长轮询（告警 <1s 到达）
        ▼                        │
  ┌──────────────────────────────┴─────────┐
  │ 云端：Python 3 标准库 + SQLite（零依赖） │
  │ plan → occurrence → event → outbox     │
  │ transition() 唯一改状态；30s 调度器     │
  │ /api/v1/* 给网页，/v1/* 给手机（同一真相）│
  └──────────────────┬─────────────────────┘
                     │ MQTT（可选）
              [树莓派 broker + ESP32 雷达]
```

## 目录

| 目录 | 内容 |
|---|---|
| `server/` | Python 后端、三个网页（老人端/看板/kiosk）、PWA、十套验收、`/v1/*` 适配层 |
| `qt/` | **Qt/QML 老人端（4.1 交付路线）**：本地 SQLite 主副本 + 端上 tick + `/v1/*` 对接层 |
| `app/` | Flutter 老人端（**早期验证版，非交付物**）：先跑通本地三表 + 端上 30 秒 tick |
| `integration/` | 给正式客户端仓库（`fspro7967/yiban_android_app`）的补丁与改动说明 |
| `pi/` | 树莓派/香橙派部署：mosquitto 配置、systemd、零依赖 MQTT 桥 |
| `scripts/` | 系统改造脚本：priv-app 安装、kiosk 开关、chaos 复现、8 项自检 |
| `device/` | 刷机方向：选机对照、刷 LineageOS、回滚 |
| `magisk-module/` | 可整体禁用的 kiosk 定制层 |
| `docs/` | 接口口径、手机端对接、验收清单、部署、演示脚本、4.2 报告正文 |
| `tools/` | 全量验证、一键发布、分支同步、分支合并、索引生成、P95 采样、证据汇总 |

## 分支：两条迭代分支 + 一个整合分支（历史版本已转 tag）

> **网页端迭代在 `web`，Qt 老人端迭代在 `qt`，`main` 只做整合。**

| 分支 | 文件数 | 是什么 | 什么时候看它 |
|---|---|---|---|
| [`main`](https://github.com/timchen-beep/caremate/tree/main) | 172 | 整合版：网页端 + Qt 骨架 + Flutter 验证版 + 硬件脚本 | 交付与答辩用这个 |
| [`web`](https://github.com/timchen-beep/caremate/tree/web) | 49 | **网页端迭代分支**：只有后端 + 三个网页 + PWA + 九套验收 | 改网页端就来这里 |
| [`qt`](https://github.com/timchen-beep/caremate/tree/qt) | 77 | **Qt 老人端迭代分支**：`qt/` 客户端 + 后端 + 对接补丁 | 改 Qt 端就来这里 |

> 三条分支各有自己的 `README.md`（写清本分支能跑什么、怎么验证、边界在哪），看分支说明直接点进去。

早期交付过的三个版本（v1 纯 Web / v2 Qt + 树莓派 / v3 LineageOS）与各自的"核心版"不再留成分支，改成 tag：

| tag | 是什么 | 怎么打开 |
|---|---|---|
| `archive/v1-web`、`archive/v1-web-core` | 第一版：后端 + 看板 + PWA | `git switch --detach archive/v1-web` |
| `archive/v2-qt`、`archive/v2-qt-core` | 第二版：Qt 老人端 + broker + ESP32 | 同上换 tag 名 |
| `archive/v3-flash`、`archive/v3-flash-core` | 第三版：LineageOS + Magisk kiosk | 同上换 tag 名 |

tag 里是完整快照（文件一个不少），只是不再出现在分支列表里，也不会被日常同步/推送撞到。

### 每条分支里有什么（找不到文件时看这张表）

| 想看什么 | 去哪个分支的哪个目录 |
|---|---|
| 后端 + 家属看板 | `main`/`web`/`qt` 的 `server/`（老版本在 tag 里：v1 是 `caremate-cloud/`，v2/v3 是 `legacy-web/`） |
| Qt 老人端 | `main`/`qt` 的 `qt/`；第二版在 `archive/v2-qt` 的 `app-qt/` |
| Flutter 老人端（验证版） | `main` 的 `app/`、`archive/v1-web` 的 `caremate_app/` |
| 手机端对接补丁 | `main`/`qt` 的 `integration/yiban_client/` |
| 树莓派 / 香橙派部署 | `main` 的 `pi/`；老版本在 `archive/v2-qt*` 的 `pi/` |
| 雷达固件 | `main` 的 `server/firmware/`；第二版在 `archive/v2-qt` 的 `esp32/` |
| 系统改造脚本 | `main` 的 `scripts/`；第三版在 `archive/v3-flash*` |
| Magisk 定制层 | `main` 的 `magisk-module/`；第三版在 `archive/v3-flash*` |
| 刷机与回滚 | `main` 的 `device/`；第三版在 `archive/v3-flash*` |

> tag 里的历史与 `main` 互不相关，`git switch --detach archive/v2-qt` 会**整体替换工作区**（看着像项目变了），看完 `git switch main` 切回来。
> 只想看代码就在 GitHub 网页上切 tag，别在本地切。

## 怎么迭代（改完自动发布）

```bash
# 1) 改网页端：在 web 分支上干活
git checkout web
#   …改代码…
python tools/publish.py            # 验证 22 项 → 逐文件提交 → 推送 web

# 2) 改 Qt 老人端：在 qt 分支上干活
git checkout qt
python tools/publish.py            # 同样自动推 qt

# 3) 后端改完后，把 server/ 补到另一条迭代分支
python tools/sync_branches.py --only qt      # 或 --only web

# 4) 定期把两个分支的成果合回整合版
git checkout main
python tools/merge_from_branches.py
```

| 工具 | 干什么 |
|---|---|
| `tools/verify_all.py` | 22 项全量验证（截断、二进制、语法、服务、十套验收、产物卫生、构建引用、页面、文档数字） |
| `tools/publish.py` | 验证 → 逐文件提交 → 推送**当前分支**（验证不过不提交） |
| `tools/sync_branches.py` | 把 `server/` 核心同步到 `web`/`qt`（起服务验证后逐文件提交推送） |
| `tools/merge_from_branches.py` | 在 `main` 上按归属把 `web`/`qt` 拉回来（不删除 main 独有文件） |
| `tools/gen_index.py` | 生成 `FILES.md` / `FUNCTIONS.md` |
| `tools/sample_p95.py` | 取 P95 真实样本（对齐下一分钟 + 等调度） |
| `tools/collect_evidence.py` | 跑十套验收并汇总成证据文件 |

> 详细规约见 [CONTRIBUTING.md](CONTRIBUTING.md)：三条铁律、迭代流程、分支归属、14 条踩过的坑。

## 代码怎么看

| 文件 | 内容 |
|---|---|
| [`GUIDE.md`](GUIDE.md) | **第一次看这个项目先读它**：四个核心概念、一条数据流、阅读顺序、改功能改哪里 |
| [`FILES.md`](FILES.md) | 每个文件是干什么的（172 个文件） |
| [`FUNCTIONS.md`](FUNCTIONS.md) | 每个函数是干什么的（142 个函数） |

每个代码文件第一行都有 `作用：…` 注释；每个函数上方有 `函数 X：…` 注释——索引就是从这些注释生成的。

## 快速开始（3 条命令）

```bash
cd server
python3 server.py --port 8000
# 浏览器打开 http://127.0.0.1:8000/dashboard
```

不想装 Python，或者要在没 systemd 的机器上跑，用容器（实测可用，比 systemd 少一层旧进程残留的坑）：

```bash
cd server/deploy
CAREMATE_PORT=8001 docker compose up -d --build   # 8001：本机 8000 常被开机自启的实例占着
docker compose ps                                 # 等 STATUS 变成 healthy
# 浏览器打开 http://127.0.0.1:8001/dashboard
```

> 国内 `docker.io` 常连不上：先 `docker pull docker.m.daocloud.io/library/python:3.12-slim`
> 再 `docker tag … python:3.12-slim`，然后本地构建。详见 `server/deploy/DOCKER.md`。

| 页面 | 地址 | 用途 |
|---|---|---|
| 首页 | `/` | 入口与健康检查 |
| 老人端 | `/app` | 四个大按钮（确认/稍后/记录/呼救） |
| 家属看板 | `/dashboard` | 今日进度、告警、统计、计划管理 |
| 大屏 kiosk | `/kiosk` | 只有这一个 App 的设备级演示 |

默认账号（**这是没有 `.env` 时程序里的兜底值，仅本地演示**；真实令牌一律写在服务端 `server/.env`，
不进仓库、不写文档、不发群。上公网前必须轮换，旧默认值会被 401 拒绝）：

| 角色 | 令牌 |
|---|---|
| 老人 | `app-elder-001` |
| 家属 | `fam-demo-2026` |
| 社区 | `comm-demo-2026` |

配对码 `8823`。

> 关机再开机：Tailscale 服务自动起、启动文件夹的 VBS 会拉起后端（需登录 Windows 一次），地址自动恢复；详见 `docs/固定域名上线_Tailscale.md`。

> 上公网前先轮换令牌：`python tools/rotate_tokens.py`（写入 `server/.env`，重启生效；旧默认值会被拒 401）。
> 手抄嫌麻烦可以要短令牌：`python tools/rotate_tokens.py --easy --length 8`（去掉 0O1Il 的 8 位），或者直接用一次性交接链接 `/dashboard?token=…`、`/app?token=…&base=…`、`/kiosk?token=…`——
> 页面会先存进浏览器再把令牌从地址栏抹掉，不用打字。
> 演示数据脏了（看板一屏红条、想重来一遍）：
> `python3 server.py --reset-data --yes` 清空计划/实例/事件/记录/告警/待发队列（账号与令牌保留，
> 顺手给每位老人补一条 `data_reset` 事件把「久未活动」计时归零；清完手机端要重新配对，游标被清零了），
> 加 `--seed` 会再放回三条演示计划；不带 `--yes` 只打印提示、退出码 2，防止在云上手滑。
> 计划删了但实例还在（看板早期硬删遗留的孤儿，会天天刷 missed 告警）：
> `python3 server.py --prune-orphans` 只删这些实例（启动时也会自动清一次），事件和告警保留。
> 陪伴归档占空间了：`python3 server.py --prune-companion --keep-days 90` 删掉早于 90 个自然日的对话归档（默认保留含今天在内 90 天，详见 `docs/陪伴记录上云接口.md` §1.7）。
> 想直接上 https（不套 Nginx）：`python3 server.py --tls-cert cert.pem --tls-key key.pem`，
> 端口不变、协议变；证书怎么拿见 `docs/云部署.md` §13。

## 验收

一条命令跑全部：

```bash
python tools/verify_all.py            # 22 项
python tools/verify_all.py --flutter  # 额外跑 flutter analyze
```

分套跑（在 `server/` 下）：

| 脚本 | 内容 |
|---|---|
| `test_contract.py` | 契约 18 项 |
| `test_accept.py` | 可靠性 6 项（重启、离线补传、调度升级） |
| `test_align.py` | 一致性 9 项（改计划不改历史、换时区不新增） |
| `test_p2.py` | 令牌/权限/一次性规则 9 项 |
| `test_steps.py` | 呼救/撤销/无动静 7 项 |
| `test_v06.py` | 派发延迟/限速/磁盘水位/备份 7 项 |
| `test_extra.py` | 扩展 27 项（同步日志、设备会话、作息、作息告警、按 sid 下线、过期会话清理、会话自动顺延、一键顺延全部会话、删计划清理今日实例、告警整批确认） |
| `test_sync.py` | 端云同步 5 项 |
| `test_v1.py` | 手机端 v1.1 契约 30 项（含陪伴归档/导出、批量拒收、会话续期、统一错误体、到点 fire、呼救与去重、计划增量、记录撤销与幂等、陪伴快照、能力协商） |
| `test_bridge.py` | MQTT 桥：订阅雷达 presence 转 HTTP（假 broker，15 项，含 §3.4 的 home/presence 报文） |

> `test_accept.py` 与 `test_v1.py` 需要**先有服务在跑**；`verify_all.py` 会自己起。

## Qt 老人端（4.1 的交）

```bash
cd qt
cmake -S . -B build -DCMAKE_PREFIX_PATH=/opt/Qt/6.11.1/gcc_64
cmake --build build -j6
CAREMATE_API=http://127.0.0.1:8400 CAREMATE_TOKEN=app-elder-001 ./build/appCareMate
CAREMATE_OFFLINE=1 ./build/appCareMate     # 只看离线演示
```

正式客户端在 [`fspro7967/yiban_android_app`](https://github.com/fspro7967/yiban_android_app)，
接本后端的补丁在 `integration/yiban_client/对接后端.patch`（`git am` 即可）。

## 设计取舍（答辩会被问）

| 取舍 | 理由 |
|---|---|
| 4.1 用 Qt/QML | 4.1 由 app 组按 Qt 路线实现（架构图与仓库均为 Qt）；Flutter 版只用于先验证本地主副本与端上 tick |
| 状态以云端为准 | "提醒不丢不重"的前提；手机端保留本地副本只为离线可读 |
| 调度器放两处 | 端上 tick 保证离线也到点响；云端 scheduler 兜底升级与 missed |
| 云端单进程 | 两个 worker 会有两个调度循环，提醒发两遍 |
| 不做电话/短信 | 需要运营商资质与费用；通道预留 Webhook |
| 不做医疗判断 | 只提示"请联系家属/医生"，不给补服建议 |

## 已知限制（如实说明）

1. Qt 老人端**未在本机编译**（无 Qt kit）；真机锁屏通知、精确闹钟待实测。
2. 正式客户端仓库**未打补丁**（补丁已备好，需有写权限的人 `git am`）。
3. Flutter 验证版能出签名 APK，但**未在真机安装验证**。
4. MQTT 桥与 ESP32 固件已写，**未连真实 broker / 未烧录**。
5. 刷机与系统改造脚本**未在真机执行**。
6. 云主机部署（systemd + setup.sh）已在华为云 Ubuntu 22.04 上跑通；本地 Docker 兜底也已实测
   （构建、healthy、卷持久化、`docker stop` 0.6 秒优雅退出）。服务端自带 TLS 开关，
   已在本地用自签证书实测 https 下页面与接口正常，**但云上还没配证书**。
   HTTPS 与 JWT 是**刻意不做**，不是漏做：理由、三方案对比与"什么条件下改主意"写在
   `docs/安全边界与取舍.md`；`CAREMATE_JWT_SECRET` 目前只是开关，没有签发与校验 JWT 的代码。
   异地备份已做（`tools/backup_offsite.py` + 恢复演练）；仍未做的是 Qt 与官方客户端的编译。

## License

MIT

