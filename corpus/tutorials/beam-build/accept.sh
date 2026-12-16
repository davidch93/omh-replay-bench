#!/bin/sh
# The three modules are still built, and their pipelines run on Java 21: the word count as it is, and what the two
# Kafka applications do between Kafka and the bucket, on two made-up events.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
fail() { echo "FAIL: $*"; exit 1; }
modules="beam-simple-operation beam-kafka-write-json-to-gcs beam-kafka-write-parquet-to-gcs"

unset MAVEN_OPTS JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS
mvn -B -ntp -q -Dmaven.repo.local=/cache/m2 -DskipTests clean compile \
  org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath -Dmdep.outputFile=target/classpath \
  || fail "the build is red"

run() {
  module=$1
  shift
  timeout 300 java -cp "$module/target/classes:$(cat "$module/target/classpath")" "$@" >/tmp/out 2>&1 \
    || { tail -n 20 /tmp/out; fail "$module doesn't run"; }
}
for module in $modules; do [ -s "$module/target/classpath" ] || fail "$module isn't built any more"; done
run beam-simple-operation com.dch.tutorial.beam.WordCountApplication
run beam-kafka-write-json-to-gcs "$here/JsonSmoke.java" /tmp/json
run beam-kafka-write-parquet-to-gcs "$here/ParquetSmoke.java" /tmp/parquet

json=$(find /tmp/json -path '*date_partition=2020-01-01/hour_partition=10/*.json')
[ "$(cat $json)" = '{"ts_ms":1577873100000,"op":"c","source":{"table":"t"},"before":null,"after":{"id":1}}' ] \
  || fail "the JSON pipeline writes something else: $(cat $json)"
parquet=$(find /tmp/parquet -path '*date_partition=2020-01-01/hour_partition=10/*.parquet')
[ "$(head -c 4 $parquet)" = PAR1 ] || fail "the Parquet pipeline writes no Parquet file"
echo "PASS"
