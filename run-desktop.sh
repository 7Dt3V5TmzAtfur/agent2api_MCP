#!/bin/sh
# 启动脚本：把连 Agent2API 需要的环境变量集中在这里，MCP 配置里就只填一个路径。
#
# 真实取值放在同目录的 .env.local（已被 .gitignore 排除，不会进仓库）：
#   A2A_BASE=http://127.0.0.1:3065
#   A2A_API_KEY=你的网关 Key
#   A2A_ALLOW_WRITES=1        # 1 = 允许改配置；0 = 只读
#
# 也可以不建文件，直接 export 同名变量后运行本脚本。

DIR=$(dirname "$0")

# set -a：让 source 进来的变量自动 export 给 python 子进程，否则它们只是 shell 变量
if [ -f "$DIR/.env.local" ]; then
  set -a
  . "$DIR/.env.local"
  set +a
fi

export A2A_BASE="${A2A_BASE:-http://127.0.0.1:3065}"
export A2A_ALLOW_WRITES="${A2A_ALLOW_WRITES:-0}"

exec python3 "$DIR/server.py"
