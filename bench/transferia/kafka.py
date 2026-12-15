"""Source-side Kafka checks for partition delivery. The offline overlay is partial."""

import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

PACKAGE = "pkg/providers/kafka"

ROUTE_IMPORTS = r"""package kafka

import (
	"testing"

	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/internal/logger"
	"github.com/transferia/transferia/pkg/abstract"
	"github.com/transferia/transferia/pkg/abstract/model"
	"github.com/transferia/transferia/pkg/providers"
	"github.com/transferia/transferia/pkg/providers/s3"
)

"""

COMMIT_IMPORTS = r"""package kafka

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/internal/logger"
	"github.com/transferia/transferia/library/go/core/metrics/solomon"
	"github.com/transferia/transferia/pkg/abstract"
	"github.com/transferia/transferia/pkg/abstract/model"
	"github.com/transferia/transferia/pkg/parsequeue"
	"github.com/transferia/transferia/pkg/providers"
	"github.com/transferia/transferia/pkg/providers/s3"
	mocksink "github.com/transferia/transferia/tests/helpers/mock_sink"
	"github.com/twmb/franz-go/pkg/kgo"
)

"""

ROUTE = r"""func TestProbeKafkaSourceFactory(t *testing.T) {
	transfer := &model.Transfer{
		Type: abstract.TransferTypeIncrementOnly,
		Src:  &KafkaSource{Topic: "events"},
		Dst:  &s3.S3Destination{},
	}
	if transfer.IsQueueToS3Replication() {
		_, ok := providers.Source[providers.AsyncReplication](logger.Log, nil, nil, transfer)
		require.True(t, ok, "async source selected but no async provider registered")
		return
	}
	_, ok := providers.Source[providers.Replication](logger.Log, nil, nil, transfer)
	require.True(t, ok, "no ordinary Kafka provider registered")
}
"""

COMMIT = r"""
type probeCommitReader struct {
	messageReader
	failure error
}

func (r *probeCommitReader) CommitMessages(context.Context, ...kgo.Record) error {
	return r.failure
}

func (*probeCommitReader) Close() error { return nil }

func TestProbeKafkaCommitFailure(t *testing.T) {
	failure := errors.New("commit failed")
	src, err := newSource(&KafkaSource{Topic: "events"}, logger.Log, solomon.NewRegistry(solomon.NewRegistryOpts()))
	require.NoError(t, err)
	src.reader = &probeCommitReader{failure: failure}
	defer src.Stop()

	records := []kgo.Record{{Topic: "events", Partition: 3, Offset: 7}}
	require.NoError(t, src.sequencer.StartProcessing(recordsToQueueMessages(records)))
	parse := func(batch []kgo.Record) ([]abstract.ChangeItem, error) {
		return src.parseBatch(batch, false)
	}
	q := parsequeue.NewWaitableWithErrors(logger.Log, 2, mocksink.NewMockAsyncSink(nil), parse, src.ack)
	defer q.Close()
	require.NoError(t, q.Add(records))
	select {
	case <-q.Done():
	case <-time.After(2 * time.Second):
		t.Fatal("commit failed without notifying the queue")
	}
	q.Wait()
	require.ErrorIs(t, q.Error(), failure)
	require.ErrorIs(t, q.Add(records), failure)
}
"""


def probes(name: str, snapshot: Path) -> dict[str, str]:
    """An empty result means unsupported, never a successful check."""
    if name not in {"P05", "E03-3", "E03-4"}:
        return {}
    model = snapshot / PACKAGE / "model_source.go"
    if not model.is_file() or "type KafkaSource struct" not in model.read_text():
        return {}
    if name == "P05":
        return {PACKAGE: ROUTE_IMPORTS + ROUTE}

    # The commit test uses the ordinary queue and its actual Kafka callback.
    source = snapshot / PACKAGE / "source.go"
    if not source.is_file():
        return {}
    code = source.read_text()
    required = (
        "type messageReader interface",
        "func newSource(",
        "recordsToQueueMessages(",
        "parsequeue.NewWaitableWithErrors(",
        "parseBatch(",
        ".ack)",
    )
    mock = snapshot / "tests/helpers/mock_sink/async_sink.go"
    if not mock.is_file() or not all(token in code for token in required):
        return {}
    return {PACKAGE: COMMIT_IMPORTS + ROUTE + COMMIT}


def _source_only(file: Path, methods: tuple[str, ...]) -> str:
    """Drop only the named, gofmt-formatted destination methods and their imports."""
    source = file.read_text()
    for method in methods:
        start = source.index(method)
        end = source.index("\n}\n", start) + 3
        source = source[:start] + source[end:]
    removed = {
        '"github.com/transferia/transferia/pkg/middlewares"',
        '"github.com/transferia/transferia/pkg/util/queues/coherence_check"',
        "_ providers.Sinker = (*Provider)(nil)",
    }
    return "".join(
        line
        for line in source.splitlines(keepends=True)
        if " ".join(line.split()) not in removed
    )


def _cached_modules(snapshot: Path, scratch: Path) -> Path | None:
    """Reuse the extracted franz-go sources at the exact versions in go.mod."""
    cache = Path(
        subprocess.check_output(["go", "env", "GOMODCACHE"], text=True).strip()
    )
    module = (snapshot / "go.mod").read_text()
    replacements = []
    for package in (
        "github.com/twmb/franz-go",
        "github.com/twmb/franz-go/pkg/kmsg",
        "github.com/twmb/franz-go/pkg/kadm",
    ):
        version = re.search(
            rf"(?m)^\s*{re.escape(package)} (v\d+\.\d+\.\d+)\s*$", module
        )
        if not version:
            continue
        directory = cache / f"{package}@{version[1]}"
        if (directory / "go.mod").is_file():
            replacements.append(f'replace {package} => "{directory}"')
    if not replacements:
        return None
    target = scratch / "kafka.mod"
    target.write_text(module + "\n" + "\n".join(replacements) + "\n")
    target.with_suffix(".sum").write_bytes((snapshot / "go.sum").read_bytes())
    return target


@contextmanager
def offline_kafka(snapshot: Path):
    """Only for --compatible Kafka probes. This excludes sink and native tests.

    Keep the provider registration, source, partition, queues and callback intact.
    Run the normal package gate separately and report this as a partial check.
    """
    folder = snapshot.resolve() / PACKAGE
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work)
        overlay = {str(file): "" for file in folder.glob("*_test.go")}
        for name in ("recipe.go", "sink.go"):
            overlay[str(folder / name)] = ""
        for name, methods in [
            (
                "provider.go",
                ("func (p *Provider) Sink(", "func (p *Provider) SnapshotSink("),
            ),
            ("model_destination.go", ("func (d *KafkaDestination) Compatible(",)),
        ]:
            target = scratch / name
            target.write_text(_source_only(folder / name, methods))
            overlay[str(folder / name)] = str(target)
        yield _cached_modules(snapshot, scratch), overlay
