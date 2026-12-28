#!/bin/zsh
set -eu
cd -P "$(dirname "$0")"
python="../../.venv/bin/python"
if [[ ! -x "$python" ]]; then
  echo "请先按 agent-ws/README.md 的说明创建 .venv 并安装依赖" >&2
  exit 1
fi
if (( $# == 0 )); then
  set -- --open
fi
exec "$python" -B server.py "$@"
