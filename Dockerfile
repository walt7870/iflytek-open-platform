# 1. 官方 arm64 3.12 slim 镜像
# FROM python:3.12-slim-bookworm

FROM python:3.12-slim

# 换阿里 apt 源 & 安装系统依赖（含音频库 + swig）
RUN sed -Ei 's@https?://(deb|security)\.debian\.org@https://mirrors.aliyun.com@g ' \
        /etc/apt/sources.list.d/*.sources && \
    apt-get update -qq && \
    apt-get install -y --no-install-recommends \
        gcc g++ make cmake libssl-dev vim libffi-dev \
        libopus-dev libspeexdsp-dev ffmpeg pkg-config \
        swig && \
    apt-get clean && rm -rf /var/lib/apt/lists/* /tmp/*

# 2. 装 Python 依赖
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

# 3. 复制代码与启动脚本
# .dockerignore 过滤了非必要文件 (如 tests, venv, doc 等)
COPY . .
# 如果业务需要静态文件收集，可在这里执行
# RUN python -m app.collect_static

EXPOSE 3000

# ENTRYPOINT ["python", "server/app.py"]
ENTRYPOINT ["python", "-m", "gunicorn", "-k", "eventlet", "-w", "1", "-b", "0.0.0.0:3000", "server.app:app"]
