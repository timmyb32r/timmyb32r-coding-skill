"""Public behavior checks for Transferia P04. """


def contract(number):
    return (
        r"""Expose func DiagnosticWorker(index, count int,
source func(abstract.Partition) (abstract.QueueToS3Source, error),
sink func() (abstract.QueueToS3Sink, error)) interface { Refresh() error; Run() error; Stop() error }.
Use github.com/transferia/transferia/pkg/abstract. Bind the real partitioned worker to the
supplied factories. Refresh performs one discovery and reconciliation cycle and starts missing
runners. The source factory accepts the empty partition for discovery. The source implements
interface { ListPartitions() ([]abstract.Partition, error) }. Use zero-based, round-robin
assignment by sorted topic and partition. Each abstract.Partition has Topic string and Partition uint32.
The existing JSON field names are "topic" and "partition".
Run reports a runner failure and stops surviving pipelines. Stop waits for and releases active
pipelines. Also expose func DiagnosticSingle(source abstract.Source, sink abstract.AsyncSink)
interface { Run() error; Stop() error } for the existing single pipeline, using the supplied
source and sink in place of production factories.
""",
        r"""package replicationstrategy

import (
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/pkg/abstract"
)

type diagnosticWorker struct {
    *PartitionedStrategy
}

func (w diagnosticWorker) Refresh() error {
    return w.syncRunnersWithPartitions()
}

func DiagnosticWorker(index, count int, source func(abstract.Partition) (abstract.QueueToS3Source, error),
    sink func() (abstract.QueueToS3Sink, error)) interface { Refresh() error; Run() error; Stop() error } {
    return diagnosticWorker{&PartitionedStrategy{
        currWorkerIndex: index, totalWorkersNum: count,
        newSource: source, newSink: sink, logger: logger.Log,
        errCh: make(chan error, 1), stopCh: make(chan struct{}),
        partitionToRunner: make(map[abstract.Partition]*partitionRunner),
    }}
}

func DiagnosticSingle(source abstract.Source, sink abstract.AsyncSink) interface { Run() error; Stop() error } {
    return &BasicStrategy{legacySource: source, sink: sink, logger: logger.Log}
}
""",
        r"""package replicationstrategy_test

import (
    "context"
    "encoding/json"
    "errors"
    "sync"
    "testing"
    "time"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    subject "$MODULE"
)

type controlledSource struct {
    partition abstract.Partition
    list func() []abstract.Partition
    started, stopped chan abstract.Partition
    done chan struct{}
    once sync.Once
    failure <-chan error
}

func (s *controlledSource) ListPartitions() ([]abstract.Partition, error) {
    return append([]abstract.Partition(nil), s.list()...), nil
}

func (s *controlledSource) Run(abstract.QueueToS3Sink) error {
    s.started <- s.partition
    select {
    case err := <-s.failure:
        return err
    case <-s.done:
        s.stopped <- s.partition
        return nil
    }
}

func (s *controlledSource) Stop() {
    s.once.Do(func() { close(s.done) })
}

type controlledSink struct { closed chan struct{} }

func (s controlledSink) AsyncV2Push(context.Context, chan<- abstract.AsyncPushResult, []abstract.ChangeItem) {}
func (s controlledSink) Close() error {
    s.closed <- struct{}{}
    return nil
}

func receivePartitions(t *testing.T, events <-chan abstract.Partition, count int) []abstract.Partition {
    t.Helper()
    result := make([]abstract.Partition, 0, count)
    for range count {
        select {
        case partition := <-events:
            result = append(result, partition)
        case <-time.After(3*time.Second):
            t.Fatal("missing pipeline event")
        }
    }
    return result
}

func TestContractPartitionJSON(t *testing.T) {
    encoded, err := json.Marshal(abstract.NewPartition("a", 10))
    require.NoError(t, err)
    require.JSONEq(t, `{"topic":"a","partition":10}`, string(encoded))
}

func TestContractPartitionReconciliation(t *testing.T) {
    a, b := abstract.NewPartition("a", 0), abstract.NewPartition("a", 1)
    c, d := abstract.NewPartition("a", 2), abstract.NewPartition("b", 0)
    available := []abstract.Partition{d, b, a, c}
    started := make(chan abstract.Partition, 16)
    stopped := make(chan abstract.Partition, 16)
    closed := make(chan struct{}, 16)
    source := func(p abstract.Partition) (abstract.QueueToS3Source, error) {
        return &controlledSource{partition: p, list: func() []abstract.Partition { return available },
            started: started, stopped: stopped, done: make(chan struct{})}, nil
    }
    sink := func() (abstract.QueueToS3Sink, error) { return controlledSink{closed}, nil }
    first := subject.DiagnosticWorker(0, 2, source, sink)
    second := subject.DiagnosticWorker(1, 2, source, sink)
    require.NoError(t, first.Refresh())
    require.ElementsMatch(t, []abstract.Partition{a, c}, receivePartitions(t, started, 2))
    require.NoError(t, second.Refresh())
    require.ElementsMatch(t, []abstract.Partition{b, d}, receivePartitions(t, started, 2))
    require.NoError(t, first.Refresh())
    require.NoError(t, second.Refresh())
    require.Empty(t, stopped)

    replacement := abstract.NewPartition("c", 0)
    available = []abstract.Partition{c, b, a, replacement}
    require.NoError(t, first.Refresh())
    require.NoError(t, second.Refresh())
    require.Equal(t, []abstract.Partition{replacement}, receivePartitions(t, started, 1))
    require.Equal(t, []abstract.Partition{d}, receivePartitions(t, stopped, 1))
    require.Len(t, closed, 1)
    require.NoError(t, first.Stop())
    require.NoError(t, second.Stop())
    require.ElementsMatch(t, []abstract.Partition{a, b, c, replacement}, receivePartitions(t, stopped, 4))
    require.Len(t, closed, 5)
    require.Empty(t, started)
    require.Empty(t, stopped)
}

func TestContractDiscoveryFailure(t *testing.T) {
    unavailable := errors.New("discovery unavailable")
    source := func(abstract.Partition) (abstract.QueueToS3Source, error) { return nil, unavailable }
    sink := func() (abstract.QueueToS3Sink, error) { return nil, errors.New("unexpected sink") }
    worker := subject.DiagnosticWorker(0, 1, source, sink)
    require.ErrorIs(t, worker.Refresh(), unavailable)
    require.NoError(t, worker.Stop())
}

func TestContractRunnerFailure(t *testing.T) {
    live := abstract.NewPartition("events", 1)
    broken := abstract.NewPartition("events", 2)
    failure := errors.New("runner failed")
    fail := make(chan error, 1)
    liveDone := make(chan struct{})
    started := make(chan abstract.Partition, 2)
    stopped := make(chan abstract.Partition, 2)
    closed := make(chan struct{}, 2)
    source := func(p abstract.Partition) (abstract.QueueToS3Source, error) {
        pipeline := &controlledSource{partition: p, list: func() []abstract.Partition {
            return []abstract.Partition{live, broken}
        }, started: started, stopped: stopped, done: make(chan struct{})}
        if p == live {
            pipeline.done = liveDone
        }
        t.Cleanup(pipeline.Stop)
        if p == broken {
            pipeline.failure = fail
        }
        return pipeline, nil
    }
    sink := func() (abstract.QueueToS3Sink, error) { return controlledSink{closed}, nil }
    worker := subject.DiagnosticWorker(0, 1, source, sink)
    result := make(chan error, 1)
    go func() { result <- worker.Run() }()
    require.ElementsMatch(t, []abstract.Partition{live, broken}, receivePartitions(t, started, 2))
    require.Empty(t, closed)
    select {
    case <-liveDone:
        t.Fatal("surviving runner stopped before the failure")
    default:
        fail <- failure
    }
    select {
    case err := <-result:
        require.ErrorIs(t, err, failure)
    case <-time.After(3*time.Second):
        t.Fatal("runner failure did not reach the worker")
    }
    require.Equal(t, []abstract.Partition{live}, receivePartitions(t, stopped, 1))
    require.Len(t, closed, 2)
}

type singleSource struct {
    stopped bool
}

func (s *singleSource) Run(sink abstract.AsyncSink) error {
    return <-sink.AsyncPush([]abstract.ChangeItem{{Table: "events"}})
}

func (s *singleSource) Stop() { s.stopped = true }

type singleSink struct {
    tables []string
    closed bool
}

func (s *singleSink) AsyncPush(items []abstract.ChangeItem) chan error {
    for _, item := range items {
        s.tables = append(s.tables, item.Table)
    }
    result := make(chan error, 1)
    result <- nil
    return result
}

func (s *singleSink) Close() error {
    s.closed = true
    return nil
}

func TestContractSinglePipeline(t *testing.T) {
    source := &singleSource{}
    sink := &singleSink{}
    worker := subject.DiagnosticSingle(source, sink)
    require.NoError(t, worker.Run())
    require.Equal(t, []string{"events"}, sink.tables)
    require.NoError(t, worker.Stop())
    require.True(t, source.stopped)
    require.True(t, sink.closed)
}
""",
    )
