<!-- 作用：文件索引：每个文件一行说明（由 tools/gen_index.py 生成，勿手改） -->
# 文件索引（189 个）

| 文件 | 作用 |
|---|---|
| `.gitattributes` | 行尾规则：仓库存 LF、bat 用 CRLF、二进制文件不做转换 |
| `.github/workflows/ci.yml` | CI：push/PR 时在 Ubuntu 上跑 tools/verify_all.py（语法 + 十套验收 + 页面检查 + 完整性守卫） |
| `.github/workflows/flutter-build.yml` | 手动触发的 APK 构建（release/debug 可选，产物上传为 artifact） |
| `.gitignore` | 忽略规则：数据库、令牌文件、签名私钥、构建产物、APK、CI 临时文件 |
| `CONTRIBUTING.md` | 开发规约：三条铁律、改完就发、迭代分支与 main 合并、提交与分支规范、踩过的坑 |
| `FILES.md` | 文件索引：每个文件一行说明（由 tools/gen_index.py 生成，勿手改） |
| `FUNCTIONS.md` | 函数索引：每个函数一行说明（由代码里的「函数 xxx：…」注释生成，勿手改） |
| `GUIDE.md` | 给第一次看这个仓库的人：项目是什么、代码怎么跑、从哪读起、改功能改哪里 |
| `LICENSE` | 开源许可：MIT（作业演示用，引用第三方库见 third_party 许可） |
| `PUSH.md` | 推送到 GitHub 的 3 条命令、常见报错与仓库内容边界 |
| `README.md` | 项目总览：架构、目录、三条分支（main/web/qt）与历史 tag、怎么迭代、快速开始、验收、设计取舍、已知限制 |
| `app/.gitignore` | Flutter 默认忽略规则（构建产物、工具链临时文件） |
| `app/.metadata` | Flutter 项目元数据：版本与迁移信息，不要手改 |
| `app/README.md` | 老人端 App 说明：老人端/看护端形态分工、权限、构建与安装步骤 |
| `app/analysis_options.yaml` | Dart 静态检查规则（flutter_lints） |
| `app/android/.gitignore` | Android 模块忽略规则（本地 SDK 路径、构建缓存） |
| `app/android/app/build.gradle` | 应用模块构建：namespace、targetSdk、release 签名（无 key.properties 时退回 debug 签名） |
| `app/android/app/src/debug/AndroidManifest.xml` | 调试清单（Flutter 生成）：允许明文 HTTP，便于本地联调 |
| `app/android/app/src/main/AndroidManifest.xml` | 老人端清单：通知、精确闹钟、开机重排、振动与唤醒锁 |
| `app/android/app/src/main/kotlin/com/caremate/caremate/MainActivity.kt` | Android 宿主 Activity，只负责把 Flutter 引擎挂起来（无业务逻辑） |
| `app/android/app/src/main/res/drawable-v21/launch_background.xml` | 启动画面背景的 API 21+ 变体（Flutter 生成） |
| `app/android/app/src/main/res/drawable/launch_background.xml` | 启动画面背景（Flutter 生成） |
| `app/android/app/src/main/res/mipmap-hdpi/ic_launcher.png` | 二进制资源 |
| `app/android/app/src/main/res/mipmap-mdpi/ic_launcher.png` | 二进制资源 |
| `app/android/app/src/main/res/mipmap-xhdpi/ic_launcher.png` | 二进制资源 |
| `app/android/app/src/main/res/mipmap-xxhdpi/ic_launcher.png` | 二进制资源 |
| `app/android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png` | 二进制资源 |
| `app/android/app/src/main/res/values-night/styles.xml` | 夜间主题样式（Flutter 生成） |
| `app/android/app/src/main/res/values/styles.xml` | 日间主题样式（Flutter 生成） |
| `app/android/app/src/profile/AndroidManifest.xml` | 性能分析清单（Flutter 生成）：申请网络权限 |
| `app/android/build.gradle` | Android 构建根配置：AGP 与 Kotlin 插件版本、仓库 |
| `app/android/gradle.properties` | Gradle 运行参数：JVM 内存、AndroidX 开关 |
| `app/android/gradle/wrapper/gradle-wrapper.jar` | 二进制资源 |
| `app/android/gradle/wrapper/gradle-wrapper.properties` | Gradle 版本与分发地址（CI 里换回官方源） |
| `app/android/gradlew` | Gradle wrapper（Unix 脚本），构建入口之一 |
| `app/android/gradlew.bat` | Gradle wrapper（Windows 脚本），构建入口之一 |
| `app/android/settings.gradle` | Gradle 设置：加载 Flutter 插件、声明依赖仓库（FAIL_ON_PROJECT_REPOS） |
| `app/lib/README.md` | Flutter 端源码的说明：文件分工与数据流 |
| `app/lib/api.dart` | HTTP 客户端：Bearer 令牌、JSON 编解码、错误码映射，含端云同步两条（/state?since= 回灌、/events 批量上行） |
| `app/lib/device_scheduler.dart` | 端上 30 秒 tick（4.1 架构图第 3 层）：到点把本地实例置 notified 并触发本机通知；升级与告警仍由云端兜底 |
| `app/lib/local_db.dart` | 手机端本地库（4.1 架构图第 3 层）：plans / occurrences / events 三表 + 同步游标，冷启动先读这里 |
| `app/lib/main.dart` | App 入口：初始化状态与本地通知，挂三个 tab（今天/记录/我的） |
| `app/lib/models.dart` | 数据模型：Occurrence / Plan / AppEvent，字段与契约 v0.1 一一对应 |
| `app/lib/notify.dart` | 本地通知：通知渠道、按计划重排精确闹钟（setExactAndAllowWhileIdle）、开机重排、端上 tick 到点弹提醒（showReminder） |
| `app/lib/screens/records.dart` | 记录页：今日统计、今天要做的事、已提交动作（含未同步标记） |
| `app/lib/screens/settings.dart` | 我的页：服务器地址与令牌、配对码、通知自检、同步状态 |
| `app/lib/screens/today.dart` | 今天页：到点卡片 + 吃了/等会儿/没做 三个大按钮 |
| `app/lib/state.dart` | 全局状态与动作：冷启动读本地主副本、点确认/稍后、事件入本地库、批量上行、按游标回灌合并 |
| `app/pubspec.lock` | 依赖版本锁定文件，保证不同机器装到同一批依赖 |
| `app/pubspec.yaml` | Flutter 依赖：本地库（sqflite）、本地通知、精确闹钟、离线设置 |
| `device/README.md` | 刷机方向的说明：选什么机型、怎么刷、怎么回滚、风险在哪 |
| `device/flash-lineage.sh` | 刷机骨架：校验机型、备份 boot/dtbo/vbmeta、解锁、刷官方 LineageOS |
| `device/rollback.sh` | 回滚：解除 kiosk、禁用 Magisk 模块、按需卸载 App、重启验证 |
| `device/机型对照.md` | 选机标准与 LineageOS 官方支持机型对照，含小米解锁等 7 天时延提示 |
| `docs/Opening_Report_Web_Cloud_修订版_v4.docx` | 二进制资源 |
| `docs/README.md` | 文档目录的说明：每份文档解决什么问题、什么时候看 |
| `docs/topics.md` | MQTT topic 与 payload 约定，含发布方/订阅方与频率说明 |
| `docs/云端同步_11-23四个问题_处理记录.md` | 云组对 11-23 待办清单（1124TODO §五）四个同步问题的处理记录：根因、改了哪几行、怎么验、哪些要端上配合 |
| `docs/云部署.md` | 上云部署完整手册：选机、无域名/有域名两条路、令牌、systemd、HTTPS、备份、防火墙、排错 |
| `docs/固定域名上线_Cloudflare隧道.md` | 把本机 CareMate 服务挂到固定域名的操作手册（Cloudflare 命名隧道），含每步命令与排错 |
| `docs/固定域名上线_Tailscale.md` | 用 Tailscale Funnel 给本机 CareMate 一个固定公网地址（免域名、免服务器），含实测步骤与排错 |
| `docs/备份与恢复.md` | 备份与恢复怎么做、演练结果是多少、真出事按哪几步回滚 |
| `docs/契约_手机端对接_v0.1.md` | 手机端与后端的接口契约回执：七条接口逐条确认与差异说明 |
| `docs/安全边界与取舍.md` | 安全相关的取舍说明：认证现状、传输现状、为什么不上真 HTTPS 与真 JWT、什么条件下改主意、已做的防护与仍存的风险 |
| `docs/客户端框架说明.md` | 回答"4.1 到底是 Flutter 还是 Qt"：章节归属、交付物、两套代码各自定位、以及为什么最终统一到 Qt |
| `docs/容器与快照与断网兜底.md` | 容器、快照与断网兜底：容器入口三用法、outbox 上限与 queue 指标、演示快照与还原、现场没网六步、W4 验收口径 |
| `docs/按4.1架构改造计划.md` | 按 4.1 架构图（端上主副本 + 端上调度）改造的实施计划：目标、与现状的 5 处差异、分步清单、已踩的坑 |
| `docs/接口与指标口径.md` | 接口与指标口径：前缀、两族划分、event_id 归属、时间双字段、格式约定、P95 口径与复现 |
| `docs/接口冻结清单_给AG1.md` | 给 AG1（陪伴 agent + App）的云端接口冻结清单：哪些已经定死、哪些本次新增、端上要改哪几行、怎么自己验，避免联调时反复问。 |
| `docs/演示现场没网怎么办.md` | 第二阶段 W4 的交付物之一（角色卡 CL2）。现场可能没网、校园网要认证、酒店 WiFi 连不上设备—— |
| `docs/演示脚本.md` | 演示脚本：中期答辩用的云端 6 分钟流程 + 本地完整功能 8 分钟流程，含兜底与复位 |
| `docs/版本与变更记录.md` | CareMate 云端的版本号、改了什么、什么时候改的。**倒序**，最新的在最上面。 |
| `docs/硬件接入.md` | 硬件接入：香橙派/树莓派/ESP32 分工、接线、topic 表、没网怎么演示 |
| `docs/端上对接_颐伴手机端.md` | 颐伴手机端（Qt/QML）如何对接本后端：/v1/* 契约的落点、映射规则、我方已实现项与对方待做项 |
| `docs/端云同步接口.md` | 端云同步接口说明：三条接口的语义、请求/响应示例、与 4.1 架构图第 5 层的对应 |
| `docs/自查报告_2026-11-12.md` | 本轮自查/修复记录：查了什么、修了什么、怎么验证的、还有什么没验证 |
| `docs/评审答复_4.2.md` | 对 4.2 评审意见的答复：三条报告修改的结论、四个接口问题的取舍、方案 B 的实施与实测 |
| `docs/路线对照_R1-R8.md` | 需求编号 R1–R8 → 落地位置与状态（已有实现/骨架/未做） |
| `docs/陪伴对话_大模型接入设计.md` | 陪伴对话接大模型的设计稿：三种落点对比、云端 /v1/chat 接口草案、上下文拼装、安全边界、chat_turns 表、成本延迟估算、工作量分解与待定问题；尚未实施，供组内决策 |
| `docs/陪伴记录_端上对接_给AG1.md` | 给 AG1（端上/陪伴助手）的对接说明——把老人与陪伴助手的对话按天归档到云端，含字段上限、幂等语义、上传时机、Qt 代码骨架与 curl 自验 |
| `docs/陪伴记录上云接口.md` | 陪伴记录上云接口（第二阶段计划 §3.5）的对外契约：给 AG1（手机端上传）和 CL2（家属看板读取）照着对接，含字段上限、幂等语义、五个计划里没写清的点的默认值、curl 与自动化验收方式。 |
| `docs/验收清单.md` | 验收清单：后端十套、App 真机、硬件、系统改造四类检查项 |
| `integration/yiban_client/README.md` | 把颐伴手机端（fspro7967/yiban_android_app）接到本后端的改动包：补丁、说明、应用方法 |
| `integration/yiban_client/对接后端.patch` | 给颐伴手机端仓库的补丁（git am 可用）：真 HTTP 传输 + 同步引擎 + 端上灌入入口 |
| `integration/yiban_client/对接后端_改动说明.md` | 颐伴手机端接入 CareMate 后端的改动说明：三个补丁各改了什么、怎么打、怎么配、怎么排错 |
| `magisk-module/README.md` | Magisk 定制层的说明：模块结构、安装方式、为什么能一键回滚 |
| `magisk-module/customize.sh` | Magisk 安装时执行：检查 APK 是否就位、设置 priv-app 权限 |
| `magisk-module/module.prop` | Magisk 模块元信息（id、名称、版本、描述），安装器据此识别本模块 |
| `magisk-module/post-fs-data.sh` | 开机早期：修正 priv-app 目录权限（部分 ROM 会校验 SELinux 上下文） |
| `magisk-module/service.sh` | 开机后：Doze 白名单、精确闹钟 appops、免打扰、沉浸式，逐条失败不影响开机 |
| `magisk-module/system/etc/permissions/privapp-permissions-com.caremate.caremate.xml` | 特权应用权限白名单：精确闹钟、通知、免打扰策略、开机、前台服务 |
| `magisk-module/system/priv-app/CareMate/README.txt` | 说明：把 app/CareMate-release.apk 复制到本目录并命名为 CareMate.apk |
| `pi/README.md` | 树莓派/香橙派部署说明：装什么、怎么起、怎么自检 |
| `pi/bridge.py` | 树莓派/香橙派上的 MQTT 桥（与 server/bridge.py 同一实现，按板子部署习惯放置） |
| `pi/caremate-bridge.service` | 树莓派 systemd 单元：跑 MQTT 桥（outbox → broker） |
| `pi/caremate-server.service` | 树莓派 systemd 单元：板子上以单进程跑后端 |
| `pi/mosquitto.conf` | mosquitto 配置：监听 1883、持久化、日志位置 |
| `pi/setup-pi.sh` | 板子一键安装：apt 装 mosquitto、放 broker 配置、装两个 systemd、起服务并自检 |
| `push-all.bat` | 一次推送 main 与 web/qt 两条迭代分支（本地辅助脚本） |
| `qt/CMakeLists.txt` | Qt 工程构建：QML 模块声明、Android 包源码目录 |
| `qt/README.md` | Qt 端骨架说明：它是什么、怎么连后端、与新契约 /v1/* 的对应、验证边界 |
| `qt/android/AndroidManifest.xml` | Qt 端清单：精确闹钟、通知、开机重排、前台服务权限 |
| `qt/android/build.gradle` | Qt for Android 的 Gradle 配置（AGP 8.1、compileSdk 34） |
| `qt/android/jni/AlarmBridge.cpp` | 用 QJniObject 调 Java 侧的闹钟与通知渠道，桌面构建时打印模拟 |
| `qt/android/jni/AlarmBridge.h` | Android 精确闹钟桥的 C++ 接口（schedule/cancel/canScheduleExactAlarms） |
| `qt/android/src/com/caremate/app/AlarmBridge.java` | Java 侧：AlarmManager.setExactAndAllowWhileIdle + 通知渠道（普通/呼救两级） |
| `qt/core/LocalStore.cpp` | Qt 端本地库实现：建表、快照读写、游标存取（SQLite / WAL） |
| `qt/core/LocalStore.h` | Qt 端本地库（SQLite 四表 + 游标）：规则/实例/记录/事件与 server_seq 落盘，冷启动不丢 |
| `qt/core/ReminderModel.cpp` | Qt 规则模型的实现：七种规则展开、30 秒刷新到期判断（对照后端 slots_on/transition） |
| `qt/core/ReminderModel.h` | Qt 规则模型的接口：规则→实例、确认/稍后/未做、到期列表 |
| `qt/main.cpp` | Qt 入口：注册 ReminderModel、加载 main.qml（Android 走 Qt for Android） |
| `qt/main.qml` | Qt 外壳：三 tab 布局、字号/按钮尺寸常量（32px 正文、84px 按钮） |
| `qt/net/HttpClient.cpp` | Qt 端 HTTP 实现：地址/令牌解析、请求跟踪、JSON 解码与错误分类 |
| `qt/net/HttpClient.h` | Qt 端唯一 HTTP 出口：/v1/* 的 GET/POST 封装（令牌、地址、JSON 解码都集中在这里） |
| `qt/net/SyncPuller.cpp` | Qt 端同步实现：串行请求、增量游标、事件批量上行、呼救上报与离线退避 |
| `qt/net/SyncPuller.h` | Qt 端同步器：拉 /v1/plans 与 /v1/state 灌进 ReminderModel，把本地动作队列推给 /v1/events |
| `qt/pages/FamilyPage.qml` | Qt 家属模式：今日实例列表 + 代确认（同一 APK 的另一种界面） |
| `qt/pages/RecordPage.qml` | Qt 记录页：喝水/入睡/起床一键记录 |
| `qt/pages/SosButton.qml` | Qt 呼救按钮：按住 3 秒才触发，松手取消 |
| `qt/pages/TodayPage.qml` | Qt 今天页：到点卡片 + 三个 84 高的大按钮 |
| `scripts/10-privapp-install.sh` | 把 APK 装成系统特权应用（/system/priv-app）并放权限白名单，免授权拿到精确闹钟 |
| `scripts/20-kiosk-on.sh` | 开启专注模式：设为默认桌面、隐藏状态栏导航栏、屏幕常亮 |
| `scripts/30-kiosk-off.sh` | 一键恢复：还原桌面、状态栏、常亮与自动时间（演示前必须先演这一条） |
| `scripts/40-chaos.sh` | 四种异常一键复现：断网 / 重启 / 改时间 / 连点，用于验收 |
| `scripts/50-verify-system.sh` | 系统改造 8 项自检：priv-app、精确闹钟、通知、Doze、默认桌面、状态栏、进程、AlarmManager |
| `scripts/README.md` | Android 系统级改造脚本的说明：每个脚本做什么、按什么顺序执行、怎么回滚 |
| `server/.dockerignore` | 容器构建白名单（构建上下文是 server/，别把本地数据库、备份、缓存烤进镜像）。 |
| `server/DEMO.md` | 8 分钟演示脚本（后端侧）：怎么起服务、怎么演到点与呼救 |
| `server/Dockerfile` | CareMate 后端的容器镜像（本地/答辩机兜底部署，对应第二阶段计划 W4）。 |
| `server/README.md` | 后端说明：接口清单、部署方式、验收命令与设计取舍 |
| `server/bridge.py` | MQTT 桥：把 outbox 里的事件用零依赖 MQTT 3.1.1 客户端 publish 到 broker，再标记已消费；并订阅 home/sensor/presence 把雷达上报转成一次 HTTP POST |
| `server/curl_验收_C1-C4.sh` | 角色卡 CL1 W1/W2 的验收脚本——C-1..C-4 与陪伴快照，一条命令跑完并逐项打印 PASS/FAIL。 |
| `server/deploy/Caddyfile` | 反向代理与自动 HTTPS：把域名转发到 127.0.0.1:8000 |
| `server/deploy/DOCKER.md` | 答辩机 / 临时演示机上没有 systemd、不想装 Python 时，用容器把后端跑起来。 |
| `server/deploy/README.md` | 部署说明：反代终止 TLS、应用单进程的原因与步骤 |
| `server/deploy/caremate.service` | systemd 单元：以单进程跑后端（多进程会有两个调度循环） |
| `server/deploy/compose-tls.yml` | 只在“容器里直接跑 HTTPS”这条验证路径上用；正常演示不要带这个文件。 |
| `server/deploy/docker-compose.yml` | CareMate 后端容器编排（本地/答辩机兜底，对应第二阶段计划 W4）。 |
| `server/deploy/entrypoint.sh` | 容器入口——开服前先自检并把问题说成人话，崩了按退避自动重起，答辩现场不用人盯着日志。 |
| `server/deploy/setup.sh` | 服务器一键部署：装依赖、建账号目录、生成/复用 .env 令牌、systemd、可选 Caddy、自检 |
| `server/docs/HARDWARE.md` | 硬件接入：香橙派/树莓派/ESP32 分工、接线、topic 表 |
| `server/evidence-验收汇总.md` | CareMate 验收汇总（2026-12-27，VERSION=1.42.1）：十套自动化逐项结果与合计 133 条断言；本文件可随时用 tools/collect_evidence.py 重跑覆盖，旧记录在 git 历史里 |
| `server/firmware/esp32_node.ino` | ESP32 传感器节点：读 LD2410C 雷达并上报 presence，收告警按语义表点灯/蜂鸣（不含业务判断） |
| `server/server.py` | CareMate 云端唯一服务：规则展开、实例物化、状态迁移、升级链调度（到点 notified→2 分钟 escalated→5 分钟再提醒家属→15 分钟 missed）、统计、备份、页面路由、端云同步三接口（零第三方依赖） |
| `server/start-caremate.bat` | 开机/登录时静默拉起 CareMate 后端（配合 Tailscale Funnel 提供固定公网地址） |
| `server/start-caremate.vbs` | 静默启动 CareMate 后端（开机/登录时由启动文件夹调用；不弹窗、不依赖 cmd start） |
| `server/start.bat` | Windows 本地启动器：ASCII 输出，避免中文代码页乱码 |
| `server/test_accept.py` | 可靠性验收 6 项：P95 派发、断网补传、越权 403、升级链自驱、10 次重启不丢不重 |
| `server/test_align.py` | 一致性 9 项：from/to 反序 400、改计划历史不变、换时区不新增行、单入口检查 |
| `server/test_auto_scheduler.py` | 调度器手动验证脚本：不碰页面也能自己升级（开发用） |
| `server/test_bridge.py` | 验证 MQTT 桥的上行（订阅 home/sensor/presence → POST /api/v1/sensor/presence）与防回环，不用真的装 mosquitto |
| `server/test_contract.py` | 契约验收 18 项：鉴权、from/to、事件提交幂等、数组/信封、错误码 |
| `server/test_extra.py` | 新增能力 27 项（含同步日志/会话/作息/作息时区回归/作息告警/按 sid 下线/过期与僵尸会话清理/会话自动顺延/一键顺延全部会话/删计划清理未处理实例/告警整批确认/陪伴归档保留期）：七天预览、传感器事件、通知通道、专注模式、--demo/--preview、补建静默、outbox 窗口 |
| `server/test_p2.py` | 令牌与权限 9 项：配对换令牌、越权访问、一次性规则、角色边界 |
| `server/test_steps.py` | 交互 7 项：呼救、5 秒撤销、记录撤销留痕、久未活动、专注模式页 |
| `server/test_sync.py` | 端云同步验收 5 项：批量上行、幂等去重、越权拒绝、回灌游标、端侧告警 |
| `server/test_v06.py` | 工程性 7 项：派发延迟、限流 429、磁盘水位 507、备份、单实例保护 |
| `server/test_v1.py` | 颐伴手机端（Qt/QML）v1.1 契约验收：7 个 /v1/* 接口 + 4 份 fixtures 形状 + 端上 ID 公式 + 批量拒收 + 手机端 fire/呼救两种真实动作 + 看板改删计划的增量同步 + 记录幂等/撤销 + 陪伴按天归档/导出/上传权限 |
| `server/v1_adapter.py` | 颐伴手机端（Qt/QML，fspro7967/yiban_android_app）对接层：把 /v1/* 的冻结契约翻译到本服务的领域模型 |
| `server/web/README.md` | 服务端页面的说明：四个页面各给谁用、关键函数、令牌从哪来、哪些东西不写死在页面里 |
| `server/web/app.html` | 老人端网页/PWA：大字高对比、语音播报、长按呼救、确认/稍后、记录与自检 |
| `server/web/apple-touch-icon.png` | 二进制资源 |
| `server/web/dashboard.html` | 家属看板：5 秒刷新今日进度、长轮询收告警弹红条、计划/记录/告警/统计五个业务分区， |
| `server/web/icon-192.png` | 二进制资源 |
| `server/web/icon-512.png` | 二进制资源 |
| `server/web/index.html` | 落地页：项目介绍与三个入口（/app、/dashboard、/kiosk） |
| `server/web/kiosk.html` | 专注模式页面：四个大按钮，长按左上角 5 秒退出 |
| `server/web/manifest.webmanifest` | PWA 清单：应用名、图标、显示模式（装到桌面像原生 App） |
| `server/web/sw.js` | Service Worker：缓存静态页，让老人端可离线打开 |
| `tools/README.md` | tools/ 下每个脚本干什么、什么时候跑、失败怎么读；改完代码一律先 verify_all 再 publish |
| `tools/audit_branches.py` | 逐分支静态体检：乱码/缺作用头/语法错/过期数字/写死令牌/失效链接/文件被截断，输出清单供逐条修 |
| `tools/backup_offsite.py` | 把线上 SQLite 热备到另一个位置（U 盘、NAS、另一台机器），带校验和与清单，可定期跑 |
| `tools/cloudflared-config.yml.template` | Cloudflare 命名隧道（固定域名）配置模板：本机服务 → 你自己的域名，重启不变 |
| `tools/collect_evidence.py` | 跑全部套件并把结果汇总成一份 markdown 证据文件（自动定位仓库、缺套件就报错，不再产出"0/0 通过"的假证据） |
| `tools/demo_preflight.py` | 演示前一条命令自检云端实例（健康、四个页面、数据是否齐全、未确认告警），任何硬项失败就退出码 1 |
| `tools/deploy_cloud.py` | 一条命令把本机改好的服务端文件送上云（scp → 覆盖 → 语法检查 → 停服清端口 → 清孤儿 → 起服 → 健康检查）。 |
| `tools/gen_index.py` | 生成 FILES.md（每个文件一行说明）与 FUNCTIONS.md（每个函数一行说明），需在仓库根目录运行 |
| `tools/merge_from_branches.py` | 按"分支迭代、main 定期合并"的流程，把 web / qt 分支的成果合并回 main（按归属路径拉取，验证后提交推送） |
| `tools/publish.py` | 一条命令发布：先全量验证，再逐文件提交（说明取自文件自己的「作用」注释），最后推送并等 CI |
| `tools/push_helper.py` | 推送助手：代理没开时先试直连，最后给出"代理未启动"的明确提示，而不是干等 5 分钟 |
| `tools/release.py` | 一条命令发版：验证一次 → 逐文件提交并推 main → 同步 web/qt 两条分支 → 查 CI 结论；用 --no-verify 跳过验证、--skip-sync 只推 main |
| `tools/restore_demo.py` | 把演示快照还原成一个能跑的库，并可选地真起一次服务自检——证明"这份快照能用"，而不只是"存在"。 |
| `tools/restore_drill.py` | 拿最新一份备份真起一次服务，量出恢复耗时（RTO），证明备份能用而不只是"存在" |
| `tools/rotate_tokens.py` | 生成随机令牌与配对码并写入 server/.env（已被 .gitignore 忽略），供上公网时替换演示值 |
| `tools/sample_p95.py` | 一键取 P95 真实样本：干净端口 + 临时库 → 建 40 秒后的计划 → 等调度器派发 → 打印派发延迟 |
| `tools/seed_demo_cloud.py` | 演示前把云端实例的数据补到能看的状态（确认旧告警、补一条喝水计划、补三条记录），可重复执行 |
| `tools/snapshot_demo.py` | 把当前数据库热备成一份「演示快照」目录（库 + 清单 + 校验和），断网现场直接换库开演。 |
| `tools/sync_branches.py` | 一条命令把 main 的服务端核心同步到两条迭代分支（web / qt）：差异核对 → 覆盖 → 起服务验证 → 逐文件提交 → 推送；文件一致但有未推提交时补推 |
| `tools/verify_all.py` | 一键全量验证：截断守卫 + 二进制魔数 + 语法 + 起服务 + 全部套件 + 产物卫生 + 四个页面 HTTP 检查（可选 flutter analyze） |
