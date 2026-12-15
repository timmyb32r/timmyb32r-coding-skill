"""Independent probes and advisory review questions for the Go projects.

The runner adds each probe to the first supplied test file in an overlay.
No dependency on the answer's choice of new helpers, files or type names.
"""

import re
from pathlib import PurePosixPath


_PROBES = {
    "P01": r"""
func TestIndependentNestedCapture(t *testing.T) {
	sql := "prefix ENgine  =  MergeTree(tuple(a, f(b))) ORDER BY a"
	query := []any{"engine", "=", op.CapturingGroup(op.AnyToken(), op.MatchParentheses())}
	results := NewTokenRegexp(query).FindAll(clickhouse_lexer.StringToTokens(sql))
	require.Equal(t, 1, results.Size())
	groups := results.Index(0).CapturingGroupArr()
	require.Len(t, groups, 1)
	require.Equal(t, "MergeTree(tuple(a, f(b)))", abstract.ResolveMatchedOps(sql, groups[0]))
}
""",
    "P02": r"""
// The sink finishes an outstanding write while Close is draining it.
// Both waits are bounded so a prematurely stopped result pump fails locally.
type independentClosingSink struct {
	*sinkStub
	source <-chan abstract.AsyncPushResult
}

func (s *independentClosingSink) Close() error {
	select {
	case s.ackCh <- abstract.NewQueueSourceAsyncPushResult([]uint64{7, 8}, errSentinel):
	case <-time.After(time.Second):
		return errors.New("result receiver stopped before the sink could finish")
	}
	select {
	case result := <-s.source:
		if !errors.Is(result.GetError(), errSentinel) {
			return errors.New("lost asynchronous failure")
		}
		return nil
	case <-time.After(time.Second):
		return errors.New("failure never reached the source")
	}
}

func TestIndependentDrainSinkOnClose(t *testing.T) {
	sink := &independentClosingSink{sinkStub: &sinkStub{deferResult: true}}
	dd := newDedup(t, &offsetStoreStub{}, sink)
	sink.source = dd.ackCh
	dd.AsyncV2Push(context.Background(), dd.ackCh, makeItems(testTableID, atOffsets(7, 8)))
	require.NoError(t, dd.Close())
}

func TestIndependentReplayEndsAtIndexedCheckpoint(t *testing.T) {
	sink := &sinkStub{deferResult: true}
	saved := Position{Offset: 7, Index: 1}
	dd := newDedup(t, &offsetStoreStub{lastPosition: &saved}, sink)
	dd.AsyncV2Push(t.Context(), dd.ackCh, makeItems(testTableID, []Position{{Offset: 7}, saved}))
	require.Empty(t, sink.pushed)
	require.Empty(t, dd.ackCh, "the next push may contain more items at offset 7")

	tail := []Position{{Offset: 7, Index: 2}, {Offset: 8}}
	dd.AsyncV2Push(t.Context(), dd.ackCh, makeItems(testTableID, tail))
	require.Equal(t, [][]Position{tail}, sink.pushed)
	require.Empty(t, dd.ackCh)
	ctx, cancel := context.WithTimeout(t.Context(), time.Second)
	defer cancel()
	sink.sendResult(ctx, []uint64{7, 8})
	select {
	case ack := <-dd.ackCh:
		require.NoError(t, ack.GetError())
		require.Equal(t, abstract.QueueResult{Offsets: []uint64{7, 7, 7}}, ack.GetResult())
	case <-ctx.Done():
		t.Fatal("missing acknowledgement of the complete offset")
	}
}

func TestIndependentReplayTailFails(t *testing.T) {
	sink := &sinkStub{pushErr: errSentinel}
	saved := Position{Offset: 7, Index: 1}
	dd := newDedup(t, &offsetStoreStub{lastPosition: &saved}, sink)
	dd.AsyncV2Push(t.Context(), dd.ackCh, makeItems(testTableID, []Position{{Offset: 7}, saved}))
	dd.AsyncV2Push(t.Context(), dd.ackCh, makeItems(testTableID, []Position{{Offset: 7, Index: 2}}))
	select {
	case ack := <-dd.ackCh:
		require.ErrorIs(t, ack.GetError(), errSentinel, "no success before the tail fails")
	case <-time.After(time.Second):
		t.Fatal("lost failure of the remaining item")
	}
}
""",
    "P03": r"""
func TestIndependentQuotedLineBreak(t *testing.T) {
	format, err := compileFormat("\"$host\" \"$status\"")
	require.NoError(t, err)
	first := "\"left\nright\" \"200\""
	fields, consumed, err := format.parseEntry(first + "\n\"next\" \"404\"")
	require.NoError(t, err)
	require.Equal(t, []string{"left\nright", "200"}, fields)
	require.Equal(t, len(first), consumed)
}
""",
    "P05": r"""
func waitForIndependentResult[T any](t *testing.T, events <-chan T) T {
	t.Helper()
	select {
	case next, ok := <-events:
		require.True(t, ok)
		return next
	case <-time.After(5 * time.Second):
		t.Fatal("missing queue result")
		var zero T
		return zero
	}
}

func TestIndependentAllSubmittedOffsetsAcknowledged(t *testing.T) {
	const parallelism = 10
	const count = 100
	started := make(chan int, count)
	release := make([]chan struct{}, count)
	for i := range release {
		release[i] = make(chan struct{})
	}
	offsets := make(chan uint64, count)
	sink := mocksink.NewMockQueueToS3Sink(func(item abstract.ChangeItem) uint64 {
		return uint64(item.ColumnValues[0].(int))
	}, func([]abstract.ChangeItem) error { return nil }, nil)
	q := New(logger.Log, parallelism, sink, func(data int) []abstract.ChangeItem {
		started <- data
		<-release[data]
		return []abstract.ChangeItem{{ColumnValues: []any{data}}}
	}, func(result abstract.QueueResult) error {
		for _, offset := range result.Offsets {
			offsets <- offset
		}
		return nil
	})
	defer q.Close()
	unblock := sync.OnceFunc(func() {
		for i := count - 1; i >= 0; i-- {
			close(release[i])
		}
	})
	defer unblock()
	added := make(chan error, 1)
	go func() {
		for i := range count {
			if err := q.Add(i); err != nil {
				added <- err
				return
			}
		}
		added <- nil
	}()
	for range parallelism {
		require.Less(t, waitForIndependentResult(t, started), parallelism)
	}
	require.Empty(t, offsets)
	unblock()
	require.NoError(t, waitForIndependentResult(t, added))
	for i := range count {
		require.Equal(t, uint64(i), waitForIndependentResult(t, offsets))
	}
	require.NoError(t, q.Error())
}
""",
    "P06": r"""
func TestIndependentMixedRawBatch(t *testing.T) {
	parser, err := NewRawToTable(testCfg("events", raw_to_table_model.JSON, withKey(raw_to_table_model.Bytes)))
	require.NoError(t, err)
	batch := parsers.MessageBatch{Topic: "logs", Partition: 2, Messages: []parsers.Message{
		testMsg(10, time.Time{}, []byte("1 2"), []byte{255}, nil),
		testMsg(11, time.Time{}, []byte("{\"id\":9007199254740993}"), []byte{0}, nil),
	}}
	rows := parser.DoBatch(batch)
	require.Len(t, rows, 2)
	require.Equal(t, "events_dlq", rows[0].Table)
	require.Equal(t, []byte("1 2"), rows[0].ColumnValues[6])
	require.Equal(t, "events", rows[1].Table)
	require.Equal(t, []byte{0}, rows[1].ColumnValues[3])
	require.Equal(t, map[string]any{"id": json.Number("9007199254740993")}, rows[1].ColumnValues[4])
}
""",
    "P07": r"""
func TestIndependentCompactFirstIndex(t *testing.T) {
	testRun(t, "syntax = \"proto3\"; package sample; message DataQualityAnalysisResult { string text = 1; } message Other {}", "0000000001000a026f6b")
}
""",
    "P08": r"""
func TestIndependentSharedSeverityBudget(t *testing.T) {
	sink := newTestLogger()
	b := NewBatchingLogger(sink, &BatchingOptions{FlushInterval: time.Hour, Threshold: 1, MaxKeys: 10})
	child := b.WithName("copy")
	child.Infof("job %d", 3)
	b.Info("job 3")
	b.Warn("job 3")
	child.Warnf("job %d", 3)
	require.Equal(t, 1, countEntries(sink.entries, "INFO", "job 3"))
	require.Equal(t, 1, countEntries(sink.entries, "WARN", "job 3"))
}
""",
    "P15": r"""
func TestIndependentDockerOutput(t *testing.T) {
	// Complete the attachment before handing it to the client. A bytes.Buffer
	// cannot be written by a producer while the demultiplexer reads from it.
	var frames bytes.Buffer
	out := stdcopy.NewStdWriter(&frames, stdcopy.Stdout)
	errs := stdcopy.NewStdWriter(&frames, stdcopy.Stderr)
	for _, w := range []io.Writer{out, errs, out} {
		if _, err := w.Write([]byte("next\n")); err != nil {
			t.Fatal(err)
		}
	}
	client := new(MockDockerClient)
	client.On("ImageInspectWithRaw", mock.Anything, "app").Return(types.ImageInspect{}, []byte{}, nil).Once()
	client.On("ContainerCreate", mock.Anything, mock.Anything, mock.Anything, mock.Anything, mock.Anything, "job").
		Return(container.CreateResponse{ID: "job-id"}, nil).Once()
	client.On("ContainerStart", mock.Anything, "job-id", mock.Anything).Return(nil).Once()
	client.On("ContainerAttach", mock.Anything, "job-id", mock.Anything).
		Return(types.HijackedResponse{Reader: bufio.NewReader(&frames)}, nil).Once()
	done := make(chan container.WaitResponse, 1)
	done <- container.WaitResponse{}
	client.On("ContainerWait", mock.Anything, "job-id", mock.Anything).
		Return((<-chan container.WaitResponse)(done), (<-chan error)(make(chan error))).Once()
	d := &DockerWrapper{cli: client, logger: logger.Log}
	stdout, stderr, err := d.Run(context.Background(), DockerOpts{
		Image: "app", ContainerName: "job", AttachStdout: true, AttachStderr: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	output, err := io.ReadAll(stdout)
	assert.NoError(t, err)
	assert.Equal(t, "next\nnext\n", string(output))
	diagnostics, err := io.ReadAll(stderr)
	assert.NoError(t, err)
	assert.Equal(t, "next\n", string(diagnostics))
	client.AssertExpectations(t)
}
""",
    "P18": r"""
func TestIndependentEngineRoundTrip(t *testing.T) {
	input := "MergeTree() PARTITION BY toYYYYMM(day) ORDER BY (id, day)"
	replicated, err := FixEngine(input, true, "db", "events", "path")
	require.NoError(t, err)
	require.Equal(t, "Replicated"+input, replicated)
	plain, err := FixEngine(replicated, false, "db", "events", "path")
	require.NoError(t, err)
	require.Equal(t, input, plain)
}
""",
    "P19": r"""
func TestIndependentRepeatedSettings(t *testing.T) {
	type config struct {
		Source *Inner `log:"true"`
		Target *Inner `log:"true"`
	}
	shared := &Inner{Login: "reader", Password: "sample"}
	record, err := encode(t, config{Source: shared, Target: shared})
	if err != nil {
		t.Fatal(err)
	}
	for _, field := range []string{"Source", "Target"} {
		item, ok := record.Fields[field].(map[string]any)
		if !ok || item["Login"] != "reader" || item["Password"] != "***HIDDEN***" {
			t.Fatalf("shared configuration incorrectly encoded for %s", field)
		}
	}
}
""",
    "P20": r"""
func TestIndependentPruneAndReuse(t *testing.T) {
	m := NewOrderedMultimap()
	require.NoError(t, m.Add(1, "old"))
	require.NoError(t, m.Add(2, "kept"))
	m.RemoveLessThan(2)
	require.NoError(t, m.Add(2, "old"))
	data, err := m.Serialize()
	require.NoError(t, err)
	next := NewOrderedMultimap()
	require.NoError(t, next.Deserialize(data))
	require.Error(t, next.Add(3, "old"))
	at, err := next.GetKeyByValue("old")
	require.NoError(t, err)
	require.Equal(t, int64(2), at)
	require.True(t, next.ContainsValue("kept"))
}
""",
    "P21": r"""
func TestIndependentRenewAfterTemporaryFailure(t *testing.T) {
	expiry := &MockExpirer{expiresAt: time.Now().Add(time.Hour)}
	calls := 0
	temporary := errors.New("temporarily unavailable")
	p, err := NewPackerRenewableOnExpiration(func() (Packer, abstract.Expirer, error) {
		calls++
		if calls == 2 {
			return nil, nil, temporary
		}
		return &MockPacker{packResult: []byte{byte(calls)}}, expiry, nil
	}, logger.Log)
	require.NoError(t, err)
	expiry.expiresAt = time.Now().Add(-time.Hour)
	_, err = p.Pack(nil, nil, nil, nil)
	require.ErrorIs(t, err, temporary)
	expiry = &MockExpirer{expiresAt: time.Now().Add(time.Hour)}
	for range 2 {
		data, err := p.Pack(nil, nil, nil, nil)
		require.NoError(t, err)
		require.Equal(t, []byte{3}, data)
	}
	require.Equal(t, 3, calls)
}
""",
    "P23": r"""
func TestIndependentLegacyWindowRestart(t *testing.T) {
	w := NewLWindow(time.Minute, 1)
	require.NoError(t, w.Deserialize([]byte("{\"NS\":100,\"Files\":[\"done\"]}")))
	fresh, err := w.IsNewFile(100, "pending")
	require.NoError(t, err)
	require.True(t, fresh)
	next := NewLWindow(time.Minute, 1)
	var encoded []byte
	switch window := any(w).(type) {
	case interface{ Serialize() []byte }:
		encoded = window.Serialize()
	case interface{ Serialize() ([]byte, error) }:
		encoded, err = window.Serialize()
		require.NoError(t, err)
	default:
		t.Fatal("missing window serialization")
	}
	require.NoError(t, next.Deserialize(encoded))
	fresh, err = next.IsNewFile(100, "done")
	require.NoError(t, err)
	require.False(t, fresh)
	require.NoError(t, next.Commit(100, "pending", 0))
}
""",
    "P29": r"""
func TestIndependentSamePositionDifferentReaders(t *testing.T) {
	registry := solomon.NewRegistry(nil)
	meter := NewPendingMeter(registry)
	a, b := meter.NewReader(), meter.NewReader()
	defer a.Close()
	defer b.Close()
	pos := OrderedPosition("shared", uint64(77))
	a.StartWaitingForPositionConfirmation(pos)
	b.StartWaitingForPositionConfirmation(pos)
	a.Confirm(pos)
	meter.publish()
	snapshot, err := registry.Gather()
	if err != nil {
		t.Fatal(err)
	}
	for _, metric := range snapshot.List() {
		if metric.Name() == "replication.oldest_pending_age_sec" && metric.Value().(float64) > 0 {
			return
		}
	}
	t.Fatal("a checkpoint crossed reader boundaries")
}
""",
}


def extra_test(project_id: str) -> str:
    """Return additional Go declarations for the task's existing test package."""
    return _PROBES.get(project_id, "")


# Existing consumers outside the behavior covered by the supplied fixtures.
# Inspect the package, not the name of the contributor's new implementation.
# A different integration point can be legitimate, so these are review prompts.
_CONSUMERS = {
    "P01": ("pkg/providers/clickhouse/schema",),
    "P02": ("pkg/sink_factory",),
    "P03": ("pkg/providers/s3", "pkg/providers/s3/reader/registry"),
    "P04": ("pkg/runtime/local",),
    "P05": ("pkg/providers/kafka",),
    "P06": ("pkg/parsers/registry",),
    "P07": ("pkg/parsers/registry/confluentschemaregistry",),
    "P08": (),  # This task only asks for a reusable logger.
    "P09": (
        "pkg/providers/s3/reader/registry/proto",
        "pkg/parsers/registry/protobuf/protoparser",
    ),
    "P10": ("pkg/providers/s3/sink",),
    "P11": ("pkg/providers/yt/provider",),
    "P12": ("pkg/providers/postgres",),
    "P13": ("pkg/providers/mongo",),
    "P14": ("pkg/providers/s3/v1/sink",),
    "P15": ("pkg/providers/airbyte", "pkg/transformer/registry/dbt"),
    "P16": ("pkg/providers/airbyte", "pkg/transformer/registry/dbt"),
    "P17": ("pkg/worker/tasks",),
    "P18": ("pkg/providers/clickhouse/schema/engines",),
    "P19": ("pkg/worker/tasks", "pkg/runtime/local"),
    "P20": ("pkg/providers/s3/storage",),
    "P21": ("pkg/parsers", "pkg/debezium/packer"),
    "P22": (
        "pkg/providers/s3/reader",
        "pkg/providers/s3/reader/registry/csv",
        "pkg/providers/s3/reader/registry/json",
        "pkg/providers/s3/reader/registry/parquet",
    ),
    "P23": ("pkg/providers/s3/s3util/synthetic_partition",),
    "P24": ("pkg/providers/mysql",),
    "P25": ("pkg/providers/clickhouse",),
    "P26": (
        "pkg/providers/s3/reader/s3raw",
        "pkg/providers/s3/v1/sink/queue_to_s3_sink",
    ),
    "P27": ("pkg/providers/clickhouse", "pkg/worker/tasks"),
    "P28": (
        "pkg/providers/kafka",
        "pkg/providers/eventhub",
        "pkg/providers/ydb",
        "pkg/providers/postgres",
    ),
    "P29": ("pkg/providers/kafka", "pkg/providers/mongo"),
    "P30": ("pkg/providers/postgres",),
}


# Protect quoted text while stripping comments. Treat a literal as a single
# token so a Go example inside an error string cannot manufacture a method.
_TOKEN = re.compile(
    r'//[^\n]*|/\*.*?\*/|`[^`]*`|"(?:\\.|[^"\\])*"|'
    r"'(?:\\.|[^'\\])*'|\w+|\S",
    re.DOTALL,
)


def _tokens(source):
    return [t for t in _TOKEN.findall(source) if not t.startswith(("//", "/*"))]


# Focus on plain package functions in the same scope. A receiver method can
# satisfy an interface even when the body delegates the entire operation.
_FORWARD = re.compile(
    r"\bfunc (\w+) \( ([^(){}]*?)\s*\) [^{};]*?\{ (?:return )?(\w+) \( ([\w ,]*?)\s*\) \}"
)


def _forwarders(tokens):
    code = " ".join("literal" if t[0] in ('"', "'", "`") else t for t in tokens)
    for name, params, callee, args in _FORWARD.findall(code):
        declared = [p.split()[0] for p in params.split(",") if p.strip()]
        passed = [a.strip() for a in args.split(",") if a.strip()]
        if name != callee and declared == passed:
            yield name, callee


def _calls(tokens, method):
    return sum(
        name == method and tokens[i - 1] == "." and tokens[i + 1] == "("
        for i, name in enumerate(tokens)
        if 0 < i < len(tokens) - 1
    )


def review_project(project_id: str, changes: dict[str, tuple[str, str]]) -> list[str]:
    """Report places to inspect in a candidate diff. Never score by file count."""
    consumers = _CONSUMERS[project_id]
    touched = set()
    wrappers = {}
    findings = []
    for path, (before, after) in sorted(changes.items()):
        if not path.endswith(".go") or not after:
            continue
        if path.startswith("tests/") or "/testutil/" in path:
            continue
        previous = _tokens(before)
        current = _tokens(after)
        if not current or previous == current:
            continue
        if project_id == "P15" and _calls(current, "Gosched") > _calls(
            previous, "Gosched"
        ):
            findings.append(
                f"{path} — Gosched не синхронизирует чтение и запись буфера Docker. "
                "Проверьте гонку отдельно от проверки готового потока."
            )
        if path.endswith("_test.go"):
            continue
        if project_id == "P02" and path.startswith("pkg/providers/s3/"):
            for operation in ("PutObject", "PutObjectWithContext"):
                if _calls(current, operation) > _calls(previous, operation):
                    findings.append(
                        f"{path} — добавлен вызов {operation}. Проверьте повтор после "
                        "записи данных до сохранения позиции и цену отдельной записи."
                    )
                    break
        package = str(PurePosixPath(path).parent)
        if previous:
            touched.add(package)
        for name, callee in set(_forwarders(current)) - set(_forwarders(previous)):
            wrappers[package, name] = callee

    for package in consumers:
        if package not in touched:
            findings.append(
                f"Проверьте подключение к {package}. В существующих файлах пакета нет изменений кода."
            )
    for (package, name), callee in sorted(wrappers.items()):
        target = wrappers.get((package, callee))
        if target:
            findings.append(
                f"{package} — {name} → {callee} → {target}. Две новые обёртки передают "
                "аргументы без изменений. Проверьте, какая из них нужна вызывающему коду."
            )
    return findings
