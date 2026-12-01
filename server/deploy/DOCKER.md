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

## 没有 Docker 的机器上，这条兜底验证到了哪一步

2026-12-01 在没有 Docker / 没有 WSL 的开发机上做的等价验证（**不等于跑过容器**，只覆盖能覆盖的部分）：

| 验证项 | 怎么做的 | 结果 |
|---|---|---|
| `--host 0.0.0.0` 真的对外 | 用 `python server.py --host 0.0.0.0 --port 8555` 起，再从另一进程连 | `/api/v1/health`、四页面、`/v1/state` 全 200 |
| `CAREMATE_DB=/data/...` 目录不存在时能自愈 | 故意给一个不存在的嵌套目录 `...\data\caremate.db` | 服务起得来，`connect()` 自动建目录（以前只会报 `unable to open database file`） |
| HEALTHCHECK 那条命令本身可用 | 原样跑 `python -c "...urlopen('http://127.0.0.1:8000/api/v1/health')..."` | 退出码 0 |
| 容器里没有 `.env` 也不崩 | `CAREMATE_SKIP_ENV=1` + 不传任何令牌 | 回退到演示令牌，服务正常 |

**没验到的**（必须真 Docker）：镜像构建能否成功（`apt-get` 装 tzdata、`COPY --chown`、非 root 用户权限）、卷挂在 `/data` 上时的读写与 WAL 兼容、`docker compose` 的变量替换、容器内信号处理（`docker stop` 能不能优雅退出）。

拿到一台有 Docker 的机器后，照 §2 跑完三条命令 + 下面这份清单即可：

```bash
docker compose up -d --build
docker compose ps                 # STATUS 应为 healthy
curl -s http://127.0.0.1:8000/api/v1/health
docker compose logs --tail 20
docker compose down
```

