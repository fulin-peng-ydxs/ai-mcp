#!/bin/sh
set -eu
umask 077
cd -P "$(dirname "$0")/.."
exec ./scripts/database.sh redis "$@"
