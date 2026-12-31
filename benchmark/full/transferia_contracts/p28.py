"""Observe assignment changes and idle probes through the metrics registry."""


def contract(number):
    return (
        """Expose New(metrics.Registry) *Checks and Partition{Database, Topic, Partition string}.
Checks.RegisterPartition(Partition) and ReplacePartition(Partition) return *Check. Provide Close()
on Checks and Check, Check.RecordResponse(), Check.RecordProbeResponse(startedAt, respondedAt time.Time),
and Check.WaitWithIdleProbe(context.Context, time.Duration, func(context.Context) error) bool.
Publish replication.source_checked_at with the topic and partition labels of the active assignment.
The value is the exact Unix second of the last response, as an int64 or float64 gauge.
The idle probe is due one minute after the last reply and must respect cancellation and the poll deadline.
Use github.com/transferia/transferia/library/go/core/metrics for metrics.Registry. A client can
pass solomon.NewRegistry(nil) from its solomon subpackage, call registry.Gather() and inspect
Name(), Labels() and Value() on each metric in the returned snapshot's List(). Value() returns any.""",
        "",
        r"""package sourcecheck_test

import (
    "context"
    "testing"
    "testing/synctest"
    "time"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    checks "$MODULE"
)

func TestContractAssignmentLifetime(t *testing.T) {
    synctest.Test(t, func(t *testing.T) {
        registry := solomon.NewRegistry(nil)
        registry.Gauge("unrelated").Set(123)
        meter := checks.New(registry)
        defer meter.Close()
        key := checks.Partition{Topic: "orders", Partition: "1"}
        old := meter.RegisterPartition(key)
        old.RecordResponse()
        time.Sleep(time.Second)
        current := meter.ReplacePartition(key)
        current.RecordResponse()
        stamp := time.Now().Unix()
        time.Sleep(time.Second)
        old.RecordResponse()
        old.Close()
        snapshot, err := registry.Gather()
        require.NoError(t, err)
        var matches []solomon.Metric
        for _, metric := range snapshot.List() {
            if metric.Name() == "replication.source_checked_at" &&
                metric.Labels()["topic"] == key.Topic && metric.Labels()["partition"] == key.Partition {
                matches = append(matches, metric)
            }
        }
        require.Len(t, matches, 1)
        switch value := matches[0].Value().(type) {
        case int64:
            require.Equal(t, stamp, value)
        case float64:
            require.Equal(t, float64(stamp), value)
        default:
            t.Fatalf("unexpected timestamp type %T", value)
        }
    })
}

func TestContractIdleProbe(t *testing.T) {
    synctest.Test(t, func(t *testing.T) {
        meter := checks.New(solomon.NewRegistry(nil))
        defer meter.Close()
        row := meter.RegisterPartition(checks.Partition{Topic: "orders", Partition: "1"})
        row.RecordResponse()
        start := time.Now()
        time.Sleep(45*time.Second)
        calls := 0
        require.True(t, row.WaitWithIdleProbe(t.Context(), 20*time.Second, func(ctx context.Context) error {
            calls++
            require.Equal(t, start.Add(time.Minute), time.Now())
            deadline, ok := ctx.Deadline()
            require.True(t, ok)
            require.False(t, deadline.After(start.Add(65*time.Second)))
            return nil
        }))
        require.Equal(t, 1, calls)
        ctx, cancel := context.WithCancel(t.Context())
        cancel()
        require.False(t, row.WaitWithIdleProbe(ctx, time.Hour, func(context.Context) error {
            t.Fatal("canceled wait started a probe")
            return nil
        }))
    })
}
""",
    )
