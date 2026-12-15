"""Extra contract exercised at the caller, outside the format engine package."""

from contextlib import nullcontext
from pathlib import Path
import tempfile

import kafka
import postgres

from gates import run_tests

PARSER = "pkg/parsers/registry/raw_to_table"
REGISTRY_TEST = r"""package raw_to_table

import (
    "testing"

    "github.com/transferia/transferia/pkg/parsers"
    "github.com/transferia/transferia/pkg/parsers/registry/raw_to_table/raw_to_table_model"
)

func TestBothRegisteredConfigurations(t *testing.T) {
    for _, config := range []any{
        &ParserConfigRawToTableCommon{TableName: "events", ValueType: raw_to_table_model.JSON, KeyType: raw_to_table_model.Bytes},
        &ParserConfigRawToTableLb{TableName: "events", ValueType: raw_to_table_model.JSON},
    } {
        parser, err := NewParserRawToTable(config, false, nil, nil)
        if err != nil {
            t.Fatalf("%T: %v", config, err)
        }
        rows := parser.DoBatch(parsers.MessageBatch{
            Topic: "logs",
            Messages: []parsers.Message{{Value: []byte("1 2")}},
        })
        if len(rows) != 1 || rows[0].Table != "events_dlq" {
            t.Fatalf("%T lost configured failure routing: %v", config, rows)
        }
    }
}
"""


NGINX = "pkg/providers/s3/reader/registry/nginx"
NGINX_TEST = r"""package reader

import (
    "testing"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/providers/s3"
    "go.ytsaurus.tech/yt/go/schema"
)

func TestIndependentNginxProjectionAndTrailingPolicy(t *testing.T) {
	const input = "localhost||200||api||extra"
	src := nginxSource("$remote_addr||$status||$host")
	src.HideSystemCols = true
	alias := abstract.NewColSchema("code", schema.TypeInt64, false)
	alias.Path = "1"
	src.OutputSchema = []abstract.ColSchema{
		abstract.NewColSchema("host", schema.TypeString, false),
		abstract.NewColSchema("unknown", schema.TypeString, false),
		abstract.NewColSchema("remote_addr", schema.TypeString, false),
		alias,
	}
	defaultReader := memoryReader(t, src, input)
	src.Format.NginxSetting.UnexpectedFieldBehavior = s3.Error
	strictReader := memoryReader(t, src, input)
	require.Empty(t, src.OutputSchema[0].Path)

	table, err := defaultReader.ResolveSchema(t.Context())
	require.NoError(t, err)
	require.Equal(t, []string{"host", "remote_addr", "code"}, table.ColumnNames())
	dst := newRecordingPusher()
	require.NoError(t, defaultReader.Read(t.Context(), "access.log", dst))
	require.Len(t, dst.chunks, 2)
	require.Len(t, dst.chunks[0].Items, 1)
	item := dst.chunks[0].Items[0]
	require.Equal(t, table.ColumnNames(), item.ColumnNames)
	require.Equal(t, []any{"api", "localhost", int64(200)}, item.ColumnValues)

	dst = newRecordingPusher()
	require.ErrorContains(t, strictReader.Read(t.Context(), "access.log", dst), "unexpected fields")
	require.Empty(t, dst.chunks)
}

func TestIndependentNginxTrailingAfterQuote(t *testing.T) {
	const input = `"200"junk`
	src := nginxSource(`"$status"`)
	dst := newRecordingPusher()
	require.NoError(t, memoryReader(t, src, input).Read(t.Context(), "access.log", dst))
	require.Len(t, dst.chunks, 2)
	require.Equal(t, []any{"access.log", uint64(1), int64(200)}, dst.chunks[0].Items[0].ColumnValues)

	src.Format.NginxSetting.UnexpectedFieldBehavior = s3.Error
	dst = newRecordingPusher()
	require.ErrorContains(t, memoryReader(t, src, input).Read(t.Context(), "access.log", dst), "unexpected fields")
	require.Empty(t, dst.chunks)
}
"""


def _source(name, snapshot):
    if name == "E01-4":
        helpers = snapshot / NGINX / "reader_nginx_test.go"
        if helpers.exists() and all(
            word in helpers.read_text()
            for word in (
                "func nginxSource(",
                "func memoryReader(",
                "func newRecordingPusher(",
            )
        ):
            return NGINX, NGINX_TEST
        return None
    if name == "P06":
        return PARSER, REGISTRY_TEST
    if name == "P12":
        body = postgres.probe(snapshot)
        if body:
            return "pkg/providers/postgres", body
    if name == "P25":
        import replica

        return replica.probe(snapshot)
    for package, code in kafka.probes(name, snapshot).items():
        return package, code
    return None


def check(name, snapshot, compatible, modfile=None):
    if name not in {"E01-4", "P05", "E03-3", "E03-4", "P06", "P12", "P25"}:
        return None
    probe = _source(name, snapshot)
    if not probe:
        return {
            "status": "unsupported",
            "reason": "check the equivalent public contract manually",
        }
    package, code = probe
    partial = compatible and package == kafka.PACKAGE
    context = kafka.offline_kafka(snapshot) if partial else nullcontext((modfile, {}))
    with tempfile.TemporaryDirectory() as work, context as (modules, overlay):
        test = Path(work) / "independent_boundary_test.go"
        test.write_text(code)
        target = snapshot.resolve() / package / test.name
        if target.exists():
            raise ValueError(f"{test.name} already exists")
        overlay[str(target)] = str(test)
        result = run_tests(
            snapshot,
            package,
            [],
            compatible=compatible,
            modfile=modules,
            overrides=overlay,
            injected_test=test,
        )
        result.update(package=package, partial=partial)
        return result
