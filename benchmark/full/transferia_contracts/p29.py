"""Check cumulative and exact acknowledgements via the published age."""


def contract(number):
    return (
        """Expose NewPendingMeter(metrics.Registry) *PendingMeter with Start() func() and NewReader()
*PendingReader. Readers support StartWaitingForPositionConfirmation(PendingPosition),
Confirm(PendingPosition), Close(). OrderedPosition(stream any, offset uint64) PendingPosition is
cumulative, ExactPosition(stream any, offset uint64) PendingPosition is individual. Publish the
age once per second, zero for an active reader with no pending events.
Use github.com/transferia/transferia/library/go/core/metrics for metrics.Registry. A client can
pass solomon.NewRegistry(nil) from its solomon subpackage, call registry.Gather() and inspect
Name() and Value() on each metric in the returned snapshot's List(). Value() returns any.
The age metric replication.oldest_pending_age_sec is a float64 gauge in seconds.""",
        "",
        r"""package replication_pending_test

import (
    "testing"
    "testing/synctest"
    "time"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    pending "$MODULE"
)

func TestContractPendingAge(t *testing.T) {
    synctest.Test(t, func(t *testing.T) {
        registry := solomon.NewRegistry(nil)
        meter := pending.NewPendingMeter(registry)
        stop := meter.Start()
        defer stop()
        first, second := meter.NewReader(), meter.NewReader()
        defer first.Close()
        defer second.Close()
        age := func() float64 {
            time.Sleep(time.Second + time.Millisecond)
            metrics, err := registry.Gather()
            require.NoError(t, err)
            for _, metric := range metrics.List() {
                if metric.Name() == "replication.oldest_pending_age_sec" {
                    return metric.Value().(float64)
                }
            }
            t.Fatal("missing pending metric")
            return 0
        }
        first.StartWaitingForPositionConfirmation(pending.OrderedPosition("a", uint64(41)))
        time.Sleep(2*time.Second)
        second.StartWaitingForPositionConfirmation(pending.ExactPosition("b", 41))
        second.StartWaitingForPositionConfirmation(pending.ExactPosition("b", 42))
        second.Confirm(pending.ExactPosition("b", 42))
        require.GreaterOrEqual(t, age(), 3.0)
        first.Confirm(pending.OrderedPosition("a", uint64(42)))
        require.InDelta(t, 2.0, age(), 0.1)
        second.Confirm(pending.ExactPosition("b", 41))
        require.Zero(t, age())
    })
}
""",
    )
