# 作用：CareMate 后端的容器镜像（本地/答辩机兜底部署，对应第二阶段计划 W4）。
# 只用标准库、不装任何 pip 包，所以基础镜像用 slim 且没有 requirements.txt。
FROM python:3.12-slim

# 时区数据要单独装：Windows 上我们内置了夏令时规则兜底，Linux 镜像里直接用 tzdata 更准
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

# 不用 root 跑：数据库和备份都由 caremate 读写
RUN useradd -r -u 10001 -m -d /home/caremate caremate \
 && mkdir -p /data /opt/caremate \
 && chown -R caremate:caremate /data /opt/caremate

WORKDIR /opt/caremate
COPY --chown=caremate:caremate . /opt/caremate

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CAREMATE_DB=/data/caremate.db \
    CAREMATE_TZ=Asia/Shanghai

USER caremate
EXPOSE 8000
VOLUME ["/data"]

# --host 0.0.0.0 必须写：默认只监听 127.0.0.1，容器外连不进来
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"

CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8000"]
