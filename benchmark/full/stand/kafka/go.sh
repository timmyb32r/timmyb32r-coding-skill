#!/bin/bash
# Every test container has its own loopback and disposable scratch space.
set -eu
go=/usr/local/go/bin/go
if [[ ${1:-} != test ]]; then
    exec "$go" "$@"
fi

export KAFKA_RECIPE_BROKER_LIST=localhost:9092
work=$(mktemp -d) || exit 125
java=(/opt/java/openjdk/bin/java -Xms64m -Xmx256m -XX:+UseSerialGC -XX:ActiveProcessorCount=2
      -XX:TieredStopAtLevel=1 -Djava.net.preferIPv4Stack=true -Djava.io.tmpdir="$work" -cp '/opt/kafka/libs/*')

cat > "$work/server.properties" <<EOF || exit 125
process.roles=broker,controller
node.id=1
controller.quorum.voters=1@localhost:9093
listeners=PLAINTEXT://$KAFKA_RECIPE_BROKER_LIST,CONTROLLER://localhost:9093
advertised.listeners=PLAINTEXT://$KAFKA_RECIPE_BROKER_LIST
controller.listener.names=CONTROLLER
listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT
log.dirs=$work/logs
offsets.topic.replication.factor=1
transaction.state.log.replication.factor=1
transaction.state.log.min.isr=1
group.initial.rebalance.delay.ms=0
num.network.threads=1
num.io.threads=2
EOF

cluster=$("${java[@]}" kafka.tools.StorageTool random-uuid 2> "$work/uuid.log") || exit 125
"${java[@]}" kafka.tools.StorageTool format -t "$cluster" -c "$work/server.properties" > "$work/format.log" 2>&1 || exit 125
"${java[@]}" kafka.Kafka "$work/server.properties" > "$work/broker.log" 2>&1 &
broker=$!
trap 'kill "$broker" 2>/dev/null || true' EXIT
if ! timeout 35 "${java[@]}" org.apache.kafka.tools.TopicCommand \
        --bootstrap-server "$KAFKA_RECIPE_BROKER_LIST" --list > "$work/topics.log" 2>&1; then
    echo "Kafka fixture failed to start" >&2
    exit 125
fi

status=0
"$go" "$@" || status=$?
kill -0 "$broker" || exit 125
exit "$status"
