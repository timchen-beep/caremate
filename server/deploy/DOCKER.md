# CareMate 本地 Docker 兜底（第二阶段计划 W4）

作用：答辩机 / 临时演示机上没有 systemd、不想装 Python 时，用容器把后端跑起来。
只有一个进程、一个数据卷，调度器同进程内运行（多进程会出现两个调度循环，别开副本）。

## 一、最快启动（答辩机演示用）

在仓库根目录：

```bash
cd server/deploy
docker compose up -d --build
docker compose logs -f caremate        # 看到「自检」那行就成了
```

然后浏览器打开 `http://127.0.0.1:8000/dashboard`，令牌取下面这两处之一：

- 首次启动自动生成，打印在 `docker compose logs caremate | grep TOKEN`；
- 或者你自己在 `server/.env` 里写好，容器会读（compose 里 `env_file: ../.env`，文件不存在也不报错）。

数据落在 `server/deploy/data/caremate.db`（容器内 `/data`），删容器不丢数据；想重来就
`docker compose down && rm -rf data`。

## 二、文件

| 文件 | 作用 |
| --- | --- |
| `Dockerfile` | `python:3.12-slim` + 只拷 `server/`，非 root 用户 `caremate` 运行，带 HEALTHCHECK |
| `docker-compose.yml` | 一个服务：映射 8000、挂 `./data:/data`、`CAREMATE_DB=/data/caremate.db`、`restart: unless-stopped` |
| `data/` | （运行时创建，已 gitignore）数据库与备份 |

## 三、和 systemd 部署的区别

| 项目 | systemd（云主机） | Docker（本地兜底） |
| --- | --- | --- |
| 适用 | 有公网 IP、要长期跑 | 答辩机、临时演示、无 root |
| 进程数 | 1（`caremate.service`） | 1（容器内同样是 `server.py` 单进程） |
| 数据 | `/opt/caremate/caremate.db` | 宿主机 `server/deploy/data/caremate.db` |
| 重启 | `systemctl restart`（先 stop 再 start，见 `docs/云部署.md`） | `docker compose restart`（容器内没有旧进程残留问题） |
| HTTPS | Caddy + 域名 | 不做；需要就套一层 Caddy 或 NGINX |

## 四、验收清单

1. `docker compose up -d --build` 之后 `docker compose ps` 是 `healthy`。
2. `curl -s http://127.0.0.1:8000/api/v1/health` 里 `"ok": true`、`"mode": "local"`、`"scheduler": true`。
3. 打开 `/dashboard` 填家属令牌能看到今日进度；`/app` 能填设备令牌。
4. `docker compose restart` 后数据还在（同一个 `data/caremate.db`）。
5. 停掉容器再 `docker compose up -d`，令牌不变（读的是 `server/.env` 或卷里的库）。

## 五、注意

- **本目录的 Docker 文件没有在真实 Docker 里跑过**（开发机没装 Docker），只做了静态检查；
  首次使用请照上面「验收清单」逐条过一遍，有问题按 `docker compose logs caremate` 的报错改。
- 容器里**没有** `bridge.py` 的 MQTT 连接（那是另一种跑法），硬件联调仍在宿主机跑 `bridge.py`，
  或者另起一个容器执行 `python bridge.py --host <broker> --api http://caremate:8000`。
- 不要在同一个数据库上同时跑容器版和 systemd 版：两个调度循环会互相抢 SQLite 写锁。

## 实测记录（2026-12-01，真 Docker，Windows + WSL2）

环境：Docker Desktop `4.101.0.247714` / 引擎 `29.10.1` / compose `v5.8.1`，`python:3.12-slim` 基础镜像。

| 验收项 | 命令 | 结果 |
|---|---|---|
| 镜像构建 | `docker compose build` | ✅ `caremate/server:1.0.2`，178 MB；`apt-get install tzdata` 通过，`useradd` 只有一条 uid>999 的提示 |
| 起容器 | `CAREMATE_PORT=8001 docker compose up -d` | ✅ `Up (healthy)`，`0.0.0.0:8001->8000/tcp` |
| HEALTHCHECK | 容器内 `urlopen('/api/v1/health')` | ✅ healthy（compose ps 显示 healthy，不是自己骗自己） |
| 四页面 | `/dashboard` `/app` `/kiosk` `/` | ✅ 200，53095 / 30793 / 7192 / 3747 字节 |
| 手机族接口 | `/v1/hello` `/v1/state?since=0` | ✅ 200，version 1.0.2 |
| 非 root 运行 | `docker exec caremate python -c "print(os.getuid())"` | ✅ `10001`，`CAREMATE_DB=/data/caremate.db` |
| 卷持久化 | 建数据 → `docker stop` → `docker start` | ✅ 事件仍在，health 200 |
| 优雅退出 | `docker stop caremate` | ✅ **0.6 秒**退出，`ExitCode=0`，日志打印「收到退出信号 15，正在收尾…」 |
| 清库 | `docker exec caremate python server.py --reset-data --yes` | ✅ 六张业务表清零，事件表只留 `data_reset` |

### 2026-12-08 重建：正式镜像里带新 `ENTRYPOINT`

| 验收项 | 命令 | 结果 |
|---|---|---|
| 重建镜像 | `docker compose build` | ✅ `caremate/server:1.1.0`，178 MB；`apt-get …tzdata` 与 `useradd` 两层命中缓存，只重跑了 `COPY` 与 `chmod +x entrypoint.sh` |
| 入口生效 | `CAREMATE_PORT=8001 docker compose up -d` | ✅ 日志首行「[caremate] 自检通过：库=/data/caremate.db 端口=8000 时区=Asia/Shanghai」，即镜像内 `ENTRYPOINT` 在跑，没挂任何代码 |
| 版本与指纹 | `curl 127.0.0.1:8001/api/v1/health` | ✅ `version 1.1.0`、`build a136d4d2@2026-12-07T14:54:02Z`（`COPY` 保留源文件 mtime，与本地指纹一致） |
| 四页与队列 | `/dashboard` `/app` `/kiosk` `/`、`/api/v1/metrics` | ✅ 200，63329 / 30793 / 7192 / 3747 字节；`queue={"depth":4,"dropped":0,"max":2000}` |
| 优雅退出 | `docker stop caremate` | ✅ **0.5 秒**，`ExitCode=0` |
| 自愈（镜像内入口） | 起 `restart-in-loop` → 容器内给 `server.py` 发 SIGTERM | ✅ 日志「服务退出（退出码 0），1 秒后重起」→ 再「自检通过」→「已启动」，health 仍 200 |

### 2026-12-08 晚再重建：tag 跟到 1.2.0，镜像内验证自愈

`docker-compose.yml` 的 `image:` 从 `1.1.0` 改成 `1.2.0`，用仓库当前代码重建并复验（本机 8000 被 systemd/VBS 那套占着，所以容器映射到 8001）：

| 验收项 | 命令 | 结果 |
|---|---|---|
| 构建 | `CAREMATE_PORT=8001 docker compose up -d --build` | ✅ `caremate/server:1.2.0`，178 MB，naming to `docker.io/caremate/server:1.2.0` |
| 健康与版本 | `curl 127.0.0.1:8001/api/v1/health` | ✅ `Up (healthy)`，`version 1.2.0`、`build 66bd881d@2026-12-08T15:05:42Z` |
| 自检（独立容器） | `docker run --rm -e CAREMATE_DB=/tmp/probe.db caremate/server:1.2.0 preflight` | ✅ 「自检通过：库=/tmp/probe.db 端口=8000 时区=Asia/Shanghai」；家属令牌为空只告警 |
| 崩溃自愈 | 容器内 `os.kill(1, SIGTERM)` 让服务退出 | ✅ 约 10 秒内 `Up (healthy)` 自动拉起，日志重新出现「自检通过」与「已启动」 |
| 优雅退出 | `docker stop caremate` | ✅ **0.8 秒**，`ExitCode=0`，日志「收到退出信号 15，正在收尾…」 |
| 清理 | `docker rmi` 旧的 1.0.2 / 1.1.0 | ✅ 只剩 `caremate/server:1.2.0` 与基础镜像 `python:3.12-slim` |

注意：`docker kill`（SIGKILL）在 Docker Desktop 上会被当成"手动停止"，`restart: unless-stopped` **不会**拉起；真正的进程崩溃（退出码非 0 或收到信号后退出）才会触发重启。要更强的自愈，用入口脚本的 `restart-in-loop`。

冷构建仍未验证：本机 `python:3.12-slim` 已在本地，构建全程没联网；换机器请 `docker save/load` 搬镜像。

### 两个坑（都已在代码/文档里处理）

1. **`docker stop` 原来会超时被 SIGKILL（退出码 137）**：容器里 python 是 PID 1，而 PID 1 对默认信号处置免疫，
   不装处理器就只能在 10 秒后被强杀。现在 `server.py` 装了 `SIGTERM`/`SIGINT` 处理器，走 `srv.shutdown()`，
   实测 0.6 秒干净退出 —— 这条对「云端 systemd 重启」同样有效。
2. **国内拉不到 `docker.io`**：`auth.docker.io` 超时。做法是先从一个可达的镜像站拉基础镜像再打回标准名：

   ```bash
   docker pull docker.m.daocloud.io/library/python:3.12-slim
   docker tag  docker.m.daocloud.io/library/python:3.12-slim python:3.12-slim
   docker compose build     # 本地已有基础镜像，不再联网
   ```

   镜像站用 `docker.m.daocloud.io` / `docker.1ms.run` / `hub.rat.dev` 都行，实测前两个可用（`/v2/` 回 401 属正常）。

3. **本机端口冲突**：本机若已有 `server.py` 占着 8000（开机自启的 VBS 就是），容器映射会拿不到流量 ——
   `docker compose ps` 照样显示 healthy（healthcheck 在容器内部跑），但你在宿主上访问 8000 连到的还是老进程。
   所以端口改成可配：`CAREMATE_PORT=8001 docker compose up -d`。

## HTTPS（可选）

容器里也能直接跑 https，不用另起 Nginx：

```bash
mkdir -p tls                       # 把 cert.pem / key.pem 放进去（怎么拿见 docs/云部署.md §13）
# docker-compose.yml 里已留好注释，取消那两行注释（command 与 - ./tls:/tls:ro）即可
docker compose up -d --build
curl -sk https://127.0.0.1:8000/api/v1/health
```

更省事的写法：直接用同目录的 `compose-tls.yml` 覆盖（它已经把 command、证书挂载和 https healthcheck 都写好了）：

```bash
mkdir -p tls && cd tls
openssl req -x509 -newkey rsa:2048 -nodes -days 3 -subj "/CN=localhost" -keyout key.pem -out cert.pem
cd ..
CAREMATE_PORT=8001 docker compose -f docker-compose.yml -f compose-tls.yml up -d --build
curl -sk https://127.0.0.1:8001/api/v1/health
```

实测记录（2026-12-05，真 Docker 29.10.1）：容器 `Up (healthy)`；`https` 下 health 200、
`/dashboard` 48948 字符、带令牌的 `/api/v1/overview` 正常返回；同一端口用 http 请求连不上（`http_code=000`），
说明确实是 TLS 而不是明文。测试用的镜像 `caremate/server:tls-test` 与证书目录在验完就删了，`tls/` 已进 `.gitignore`。

两个坑：

1. **healthcheck 必须换成 https**，否则容器一直 unhealthy（根容器里没有 CA，要 `ssl._create_unverified_context()`）。
   `compose-tls.yml` 已经这么写了。
2. **`${CAREMATE_ELDER_TOKEN:-}` 传空串会把服务打崩**：三个用户 token 全是 `""` 会撞
   `users.token` 的 UNIQUE 约束，日志刷 `sqlite3.IntegrityError: UNIQUE constraint failed: users.token`，
   容器 `Restarting (1)`。这个组合只在「没配 deploy/.env + 用 compose」时出现，直接跑 `python server.py` 碰不到。
   服务端已改成 `os.environ.get(...) or "演示默认值"`，回落成 `app-elder-001` 这类演示令牌并正常建库；
   `verify_all.py` 的「服务启动」项里也加了 `empty_token_check()` 防回归。
