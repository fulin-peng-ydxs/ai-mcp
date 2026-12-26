#!/bin/sh
set -eu
cd -P "$(dirname "$0")/.."
engine=$1
shift
case "$engine" in
  dm) main=Dm ;;
  redis) main=Redis ;;
  taos) main=Taos ;;
  *) exit 2 ;;
esac
repo=$HOME/.m2/repository
jackson=$repo/com/fasterxml/jackson/core
cp="mcp-core/target/classes:$engine-mcp/target/classes:$jackson/jackson-databind/2.21.7/jackson-databind-2.21.7.jar:$jackson/jackson-core/2.21.7/jackson-core-2.21.7.jar:$jackson/jackson-annotations/2.21/jackson-annotations-2.21.jar:$repo/com/github/jsqlparser/jsqlparser/4.4/jsqlparser-4.4.jar"
if [ "$engine" = taos ]; then
  cp="$cp:$repo/com/taosdata/jdbc/taos-jdbcdriver/3.2.7/taos-jdbcdriver-3.2.7.jar:$repo/org/apache/httpcomponents/httpclient/4.5.14/httpclient-4.5.14.jar:$repo/org/apache/httpcomponents/httpcore/4.4.16/httpcore-4.4.16.jar:$repo/commons-logging/commons-logging/1.2/commons-logging-1.2.jar:$repo/commons-codec/commons-codec/1.15/commons-codec-1.15.jar:$repo/com/alibaba/fastjson/1.2.83/fastjson-1.2.83.jar:$repo/com/google/guava/guava/32.1.3-jre/guava-32.1.3-jre.jar:$repo/org/java-websocket/Java-WebSocket/1.5.4/Java-WebSocket-1.5.4.jar"
fi
exec /usr/bin/java -Xms8m -Xmx192m -Dfile.encoding=UTF-8 -cp "$cp" local.mcp."$main" "$@"
