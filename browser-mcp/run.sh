#!/bin/sh
set -eu
umask 077
cd -P "$(dirname "$0")"
exec /usr/local/bin/python3 -u server.py "$@"
