#!/bin/sh
# Both modules are still built, for Java 21 and on Kafka clients 3.x, without the deprecated poll(long). Their clients
# start with the project's own serializers, which still read what they write.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
fail() { echo "FAIL: $*"; exit 1; }

unset MAVEN_OPTS JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS
mvn -B -ntp -q -Dmaven.repo.local=/cache/m2 -DskipTests clean compile \
  org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath \
  -Dmdep.includeScope=runtime -Dmdep.outputFile=target/classpath \
  || fail "the build is red"

for class in kafka-simple-producer-consumer/KafkaProducerExample kafka-simple-producer-consumer/KafkaConsumerExample \
  kafka-simple-producer-consumer/KafkaProducerWithObjectExample \
  kafka-simple-producer-consumer/KafkaConsumerWithObjectExample kafka-store-with-hbase/UserProducer \
  kafka-store-with-hbase/UserConsumer kafka-store-with-hbase/hbase/HBaseClientOperations; do
  [ -f "${class%%/*}/target/classes/com/dch/tutorial/kafka/${class#*/}.class" ] || fail "$class isn't built any more"
done

for module in kafka-simple-producer-consumer kafka-store-with-hbase; do
  classpath=$(cat "$module/target/classpath")
  clients=$(echo "$classpath" | tr ':' '\n' | sed -n 's#.*/kafka-clients-\(.*\)\.jar#\1#p')
  case $clients in 3.*) ;; *) fail "$module runs on Kafka clients $clients" ;; esac
  for class in $(find "$module/target/classes" -name '*.class'); do
    code=$(javap -v -p "$class")
    echo "$code" | grep -q 'major version: 65' || fail "$class isn't built for Java 21"
    if echo "$code" | grep -qE 'Consumer\.poll:\(J\)'; then fail "$class still calls poll(long)"; fi
  done
  case $module in *hbase) name=firstName ;; *) name=name ;; esac
  user="{\"id\":7,\"$name\":\"Ada\"}"
  timeout 120 java -cp "$module/target/classes:$classpath" "$here/KafkaSmoke.java" "$user" >/tmp/out 2>&1 \
    || { grep -v 'DEBUG\|INFO' /tmp/out | tail -n 20; fail "$module doesn't run"; }
done
echo "PASS"
