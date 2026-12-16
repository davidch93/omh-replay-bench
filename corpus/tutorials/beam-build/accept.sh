#!/bin/sh
# The three modules are still built, and their pipelines run on Java 21: the word count as it is, and the two Kafka
# applications from the jar that `java -jar` runs. There a Kafka client starts, and two made-up events end in one file.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
fail() { echo "FAIL: $*"; exit 1; }
modules="beam-simple-operation beam-kafka-write-json-to-gcs beam-kafka-write-parquet-to-gcs"

unset MAVEN_OPTS JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS
mvn -B -ntp -q -Dmaven.repo.local=/cache/m2 -DskipTests clean package \
  org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath \
  -Dmdep.includeScope=runtime -Dmdep.outputFile=target/classpath \
  || fail "the build is red"
for module in $modules; do [ -s "$module/target/classpath" ] || fail "$module isn't built any more"; done

run() {
  module=$1 classpath=$2
  shift 2
  timeout 300 java -cp "$classpath" "$@" >/tmp/out 2>&1 \
    || { grep -v '^[[:space:]]*at ' /tmp/out | tail -n 20; fail "$module doesn't run"; }
}
# The largest jar of a module is the one with its dependencies in it, whichever plugin packs it.
largest_jar() { ls -S "$1"/target/*.jar | head -n 1; }
run beam-simple-operation "beam-simple-operation/target/classes:$(cat beam-simple-operation/target/classpath)" \
  com.dch.tutorial.beam.WordCountApplication
for kind in json:JsonSmoke parquet:ParquetSmoke; do
  module=beam-kafka-write-${kind%:*}-to-gcs
  run "$module" "$(largest_jar "$module")" "$here/${kind#*:}.java" "/tmp/${kind%:*}"
done

json=$(find /tmp/json -path '*date_partition=2020-01-01/hour_partition=10/*.json')
[ "$(cat $json)" = '{"ts_ms":1577873100000,"op":"c","source":{"table":"t"},"before":null,"after":{"id":1}}' ] \
  || fail "the JSON pipeline writes something else: $(cat $json)"
parquet=$(find /tmp/parquet -path '*date_partition=2020-01-01/hour_partition=10/*.parquet')
[ "$(head -c 4 $parquet)" = PAR1 ] || fail "the Parquet pipeline writes no Parquet file"
echo "PASS"
