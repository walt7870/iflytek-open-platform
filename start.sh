#!/usr/bin/env bash
set -e
# 1. 确保能找到头文件/库（编译阶段已带 rpath，可省略 CFLAGS/LDFLAGS）
export DYLD_LIBRARY_PATH=/opt/homebrew/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}
# 2. 启动
exec gunicorn -k eventlet -w 1 -b 0.0.0.0:3000 server.app:app