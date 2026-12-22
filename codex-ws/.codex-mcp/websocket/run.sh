#!/bin/sh
set -eu
umask 077
cd -P "$(dirname "$0")/../.."
exec .venv/bin/python -u "$PWD/.codex-mcp/websocket/server.py"
