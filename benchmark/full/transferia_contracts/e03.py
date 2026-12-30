"""Exercise the observable order, completion and failures of the two queues."""

_HANDLE = "type ContractQueueHandle interface { Add(int) error; Wait(); Close(); Error() error@DONE@ }"
_API = """Use abstract from github.com/transferia/transferia/pkg/abstract.
Expose @HANDLE@.
Use at least two concurrent parsers. Push in submission order, acknowledge only
offsets delivered by the sink, and expose the first error. Close joins outstanding
workers. Wait blocks until work is acknowledged or a failure stops processing.
The parse callback may return rows without QueueMessageMeta. The sink supplies the
offsets to acknowledge in its asynchronous result, independently of the submitted IDs."""

_QUEUE = """func ContractQueue(sink abstract.QueueToS3Sink, parse func(int) []abstract.ChangeItem,
    ack func(abstract.QueueResult) error) ContractQueueHandle"""
_WITH_ERRORS = """func ContractQueueWithErrors(sink abstract.QueueToS3Sink, parse func(int) ([]abstract.ChangeItem, error),
    ack func(abstract.QueueResult) error) ContractQueueHandle"""
_REGULAR = """func ContractOrdinaryQueue(sink abstract.AsyncSink, parse func(int) ([]abstract.ChangeItem, error),
    ack func(int, time.Time) error) ContractQueueHandle"""
_ROTATING = _WITH_ERRORS.replace("ContractQueueWithErrors", "ContractRotatingQueue")

_REFERENCE = r"""package queue_to_s3_parsequeue

import (
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/pkg/abstract"
    @REGULAR@
)

@HANDLE@
"""

_WRAP_PARSE = """    return ContractQueueWithErrors(sink, func(id int) ([]abstract.ChangeItem, error) {
        return parse(id), nil
    }, ack)"""

_TESTS = r"""package queue_to_s3_parsequeue_test

import (
    @CMP@
    "context"
    "errors"
    "sync"
    "testing"
    "time"

    "github.com/stretchr/testify/require"
    subject "$MODULE"
    "github.com/transferia/transferia/pkg/abstract"
)

type sink struct {
    pushed chan int
    pending chan chan<- abstract.AsyncPushResult
    err error
}

func (s *sink) AsyncV2Push(ctx context.Context, out chan<- abstract.AsyncPushResult, rows []abstract.ChangeItem) {
    id := rows[0].ColumnValues[0].(int)
    s.pushed <- id
    if s.pending != nil {
        s.pending <- out
        return
    }
    result := abstract.QueueResult{Offsets: []uint64{uint64(id+100)}}
    select {
    case out <- &abstract.QueueSourceAsyncPushResult{Result: result, Err: s.err}:
    case <-ctx.Done():
    }
}

func (*sink) Close() error { return nil }

func receive[T any](t *testing.T, ch <-chan T) (value T) {
    t.Helper()
    select {
    case value = <-ch:
    case <-time.After(3*time.Second):
        t.Fatal("no progress")
    }
    return value
}

func row(id int) []abstract.ChangeItem {
    return []abstract.ChangeItem{{ColumnValues: []any{id}}}
}

func deliver(t *testing.T, results chan<- abstract.AsyncPushResult, offsets ...uint64) {
    t.Helper()
    select {
    case results <- &abstract.QueueSourceAsyncPushResult{Result: abstract.QueueResult{Offsets: offsets}}:
    case <-time.After(3*time.Second):
        t.Fatal("sink result was not accepted")
    }
}

func requireWaiting(t *testing.T, wait func()) <-chan bool {
    t.Helper()
    waiting := make(chan bool)
    go func() { wait(); close(waiting) }()
    select {
    case <-waiting:
        t.Fatal("Wait returned with outstanding work")
    case <-time.After(100*time.Millisecond):
    }
    return waiting
}

func TestContractWaitForSink(t *testing.T) {
    output := &sink{pushed: make(chan int, 1), pending: make(chan chan<- abstract.AsyncPushResult, 1)}
    acked := make(chan []uint64, 1)
    ack := func(result abstract.QueueResult) error {
        acked <- append([]uint64(nil), result.Offsets...)
        return nil
    }
    checkWait := func(q subject.ContractQueueHandle) {
        t.Helper()
        defer q.Close()
        require.NoError(t, q.Add(5))
        require.Equal(t, 5, receive(t, output.pushed))
        results := receive(t, output.pending)
        waiting := requireWaiting(t, q.Wait)
        require.Empty(t, acked)
        deliver(t, results, 105)
        receive(t, waiting)
        require.NoError(t, q.Error())
        require.Len(t, acked, 1)
        require.Equal(t, []uint64{105}, <-acked)
    }
    checkWait(subject.ContractQueue(output, row, ack))
    @WAIT_WITH_ERRORS@
}

func TestContractOrderedDelivery(t *testing.T) {
    first, second := make(chan struct{}), make(chan struct{}, 1)
    output := &sink{pushed: make(chan int, 2)}
    acks := make(chan uint64, 2)
    q := subject.ContractQueue(output, func(id int) []abstract.ChangeItem {
        if id == 1 { <-first } else { second <- struct{}{} }
        return row(id)
    }, func(result abstract.QueueResult) error {
        acks <- result.Offsets[0]
        return nil
    })
    defer q.Close()
    release := sync.OnceFunc(func() { close(first) })
    defer release()
    require.NoError(t, q.Add(1))
    require.NoError(t, q.Add(2))
    receive(t, second)
    require.Empty(t, output.pushed)
    waiting := requireWaiting(t, q.Wait)
    release()
    receive(t, waiting)
    for _, id := range []int{1, 2} {
        require.Equal(t, id, receive(t, output.pushed))
        require.Equal(t, uint64(id+100), receive(t, acks))
    }
    require.NoError(t, q.Error())
}

func TestContractTerminalSinkError(t *testing.T) {
    failure := errors.New("write failed")
    output := &sink{pushed: make(chan int, 1), err: failure}
    acked := make(chan bool, 1)
    q := subject.ContractQueue(output, row,
        func(abstract.QueueResult) error { acked <- true; return nil })
    checkFailure(t, q, failure)
    require.Empty(t, acked)
}

func checkFailure(t *testing.T, q subject.ContractQueueHandle, failure error) {
    t.Helper()
    require.NoError(t, q.Add(7))
    checkStopped(t, q, failure)
}

func checkStopped(t *testing.T, q subject.ContractQueueHandle, failure error) {
    t.Helper()
    defer q.Close()
    @STOP@
    require.ErrorIs(t, q.Error(), failure)
    require.Error(t, q.Add(8))
    waiting := make(chan bool)
    go func() { q.Wait(); close(waiting) }()
    receive(t, waiting)
    require.ErrorIs(t, q.Error(), failure)
}
"""

_FAILURE = r"""
func parseRow(id int) ([]abstract.ChangeItem, error) {
    return row(id), nil
}

func TestContractParseError(t *testing.T) {
    checkParseError(t, subject.ContractQueueWithErrors)
}

func checkParseError(t *testing.T, queue func(abstract.QueueToS3Sink, func(int) ([]abstract.ChangeItem, error),
    func(abstract.QueueResult) error) subject.ContractQueueHandle) {
    t.Helper()
    failure := errors.New("invalid data")
    output := &sink{pushed: make(chan int, 2)}
    acked, release := make(chan bool, 2), make(chan struct{})
    q := queue(output, func(id int) ([]abstract.ChangeItem, error) {
        if id == 7 { return row(id), nil }
        select {
        case <-release: return nil, failure
        case <-time.After(3*time.Second): return nil, errors.New("second submission stalled")
        }
    }, func(abstract.QueueResult) error { acked <- true; return nil })
    require.NoError(t, q.Add(6))
    require.NoError(t, q.Add(7))
    close(release)
    checkStopped(t, q, failure)
    require.Empty(t, output.pushed)
    require.Empty(t, acked)
}
"""

_ORDINARY = r"""
type regularSink struct {
    completion chan error
    submitted chan bool
}

func (s *regularSink) AsyncPush([]abstract.ChangeItem) chan error {
    s.submitted <- true
    return s.completion
}

func (*regularSink) Close() error { return nil }

func TestContractS3AckFailure(t *testing.T) {
    failure := errors.New("Kafka commit failed")
    ack := func(abstract.QueueResult) error { return failure }
    output := &sink{pushed: make(chan int, 2)}
    checkFailure(t, subject.ContractQueue(output, row, ack), failure)
    checkFailure(t, subject.ContractQueueWithErrors(output, parseRow, ack), failure)
}

func TestContractOrdinaryAckFailure(t *testing.T) {
    for _, writeErr := range []error{nil, errors.New("write failed")} {
        output := &regularSink{submitted: make(chan bool, 1), completion: make(chan error, 1)}
        output.completion <- writeErr
        ackErr := errors.New("Kafka commit failed")
        q := subject.ContractOrdinaryQueue(output, parseRow, func(int, time.Time) error { return ackErr })
        checkFailure(t, q, cmp.Or(writeErr, ackErr))
    }
}

func TestContractOrdinaryFailure(t *testing.T) {
    failure := errors.New("bad record")
    output := &regularSink{submitted: make(chan bool, 1)}
    queue := subject.ContractOrdinaryQueue(output,
        func(_ int) ([]abstract.ChangeItem, error) { return nil, failure },
        func(int, time.Time) error { return nil })
    checkFailure(t, queue, failure)
    require.Empty(t, output.submitted)
}
"""

_WAIT = r"""
func TestContractRotatingParseError(t *testing.T) {
    checkParseError(t, subject.ContractRotatingQueue)
}

func TestContractRotatingAckFailure(t *testing.T) {
    for _, writeErr := range []error{nil, errors.New("write failed")} {
        output := &sink{pushed: make(chan int, 1), err: writeErr}
        ackErr := errors.New("Kafka commit failed")
        q := subject.ContractRotatingQueue(output, parseRow, func(abstract.QueueResult) error { return ackErr })
        checkFailure(t, q, cmp.Or(writeErr, ackErr))
    }
}

func TestContractWaitPolicy(t *testing.T) {
    output := &sink{pushed: make(chan int, 2), pending: make(chan chan<- abstract.AsyncPushResult, 2)}
    acked := make(chan []uint64, 2)
    q := subject.ContractRotatingQueue(output, parseRow, func(result abstract.QueueResult) error {
        acked <- append([]uint64(nil), result.Offsets...)
        return nil
    })
    defer func() {
        q.Close()
        require.NoError(t, q.Error())
        require.Empty(t, acked, "duplicate rotation acknowledgment")
    }()
    require.NoError(t, q.Add(5))
    require.NoError(t, q.Add(8))
    require.Equal(t, 5, receive(t, output.pushed))
    require.Equal(t, 8, receive(t, output.pushed))
    receive(t, output.pending)
    results := receive(t, output.pending)
    done := make(chan bool)
    go func() { q.Wait(); close(done) }()
    receive(t, done)
    require.Empty(t, acked)
    deliver(t, results, 105, 108)
    require.Equal(t, []uint64{105, 108}, receive(t, acked))

    regular := &regularSink{completion: make(chan error, 1), submitted: make(chan bool, 1)}
    ordinary := subject.ContractOrdinaryQueue(regular, parseRow, func(int, time.Time) error { return nil })
    defer ordinary.Close()
    require.NoError(t, ordinary.Add(5))
    receive(t, regular.submitted)
    waiting := requireWaiting(t, ordinary.Wait)
    regular.completion <- nil
    receive(t, waiting)
}
"""


def contract(number):
    handle = _HANDLE.replace("@DONE@", "; Done() <-chan struct{}" if number >= 3 else "")
    call = _API.replace("@HANDLE@", handle)
    waitable = "    return NewWaitable[int](logger.Log, 4, sink, parse, ack)"
    constructors = [(_QUEUE, waitable if number == 1 else _WRAP_PARSE)]
    imports = ""
    wait_with_errors = "checkWait(subject.ContractQueueWithErrors(output, parseRow, ack))"
    tests = _TESTS.replace("@CMP@", '"cmp"' if number >= 3 else "")
    tests = tests.replace("@WAIT_WITH_ERRORS@", wait_with_errors if number >= 2 else "")
    if number >= 2:
        call += "\nUse ContractQueueWithErrors for parsers that can fail. Keep ContractQueue for infallible parsers."
        constructors.append((_WITH_ERRORS, waitable))
        tests += _FAILURE
    if number >= 3:
        call += ("\nDone closes on parse, push or ack failure, even with no more input. "
                 "Keep the first cause in Error and reject later Add calls. ContractOrdinaryQueue uses the "
                 "ordinary queue in pkg/parsequeue. Its ack receives the input and push start time.")
        imports = '"time"\n    "github.com/transferia/transferia/pkg/parsequeue"'
        constructors.append((_REGULAR, "    return parsequeue.NewWaitable[int](logger.Log, 2, sink, parse, ack)"))
        tests += _ORDINARY
    if number == 4:
        call += ("\nUse ContractRotatingQueue for the S3 route with batched offsets. Only its Wait returns immediately. "
                 "A later rotation result must reach ack once with all its offsets. "
                 "The earlier calls still wait for delivery. A parse failure stops this route too.")
        constructors.append((_ROTATING, "    return New[int](logger.Log, 4, sink, parse, ack)"))
        tests += _WAIT
    adapter = _REFERENCE.replace("@HANDLE@", handle).replace("@REGULAR@", imports)
    for signature, body in constructors:
        call += "\n" + signature
        adapter += f"\n{signature} {{\n{body}\n}}\n"
    tests = tests.replace("@STOP@", "receive(t, q.Done())" if number >= 3 else "q.Wait()")
    return call, adapter, tests
