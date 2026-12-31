"""Public behavior checks for Transferia P10. """


def contract(number):
    return (
        r"""Expose func DiagnosticSnapshot(maxRows, maxBytes int, layout string,
upload func(key string, data io.Reader) error) abstract.Sinker.
Use github.com/transferia/transferia/pkg/abstract. Bind the real snapshot sink to the upload
callback, with model.ParsingFormatJSON (newline-delimited objects), no compression and a fixed
operation timestamp. Zero means no limit.
Use ChangeItem.Size.Read (uint64) for byte accounting. Use abstract.RawEventSize(readBytes uint64)
to construct that size. Each uploaded object key starts with
<layout>/<schema>/<table>/, omitting empty parts. Sink.Push accepts inserts and a final DoneTableLoad event.
""",
        r"""package sink

import (
    "io"

    "github.com/aws/aws-sdk-go/service/s3"
    "github.com/aws/aws-sdk-go/service/s3/s3manager"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/abstract/model"
    provider "github.com/transferia/transferia/pkg/providers/s3"
    "github.com/transferia/transferia/pkg/stats"
)

type diagnosticUploader func(string, io.Reader) error

func (upload diagnosticUploader) Upload(input *s3manager.UploadInput) (*s3manager.UploadOutput, error) {
    return &s3manager.UploadOutput{}, upload(*input.Key, input.Body)
}

func (diagnosticUploader) DeleteObject(*s3.DeleteObjectInput) (*s3.DeleteObjectOutput, error) {
    return &s3.DeleteObjectOutput{}, nil
}

func DiagnosticSnapshot(maxRows, maxBytes int, layout string, upload func(string, io.Reader) error) abstract.Sinker {
    return &SnapshotSink{
        transferID: "diagnostic", operationTimestamp: "1700000000", logger: logger.Log,
        metrics: stats.NewSinkerStats(solomon.NewRegistry(solomon.NewRegistryOpts())),
        cfg: &provider.S3Destination{Layout: layout, OutputFormat: model.ParsingFormatJSON,
            OutputEncoding: provider.NoEncoding, MaxItemsPerFile: maxRows, MaxBytesPerFile: maxBytes},
        fileSplitter: newFileSplitter(maxRows, maxBytes), s3Client: diagnosticUploader(upload),
    }
}
""",
        r"""package sink_test

import (
    "encoding/json"
    "io"
    "maps"
    "path"
    "slices"
    "strings"
    "sync"
    "testing"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    subject "$MODULE"
)

func TestContractRotation(t *testing.T) {
    labels := []string{"a", "b", "c", "d", "e"}
    singles := [][]string{{"a"}, {"b"}, {"c"}, {"d"}, {"e"}}
    schema := abstract.NewTableSchema([]abstract.ColSchema{{ColumnName: "label", DataType: "utf8"}})
    load := func(maxRows, maxBytes int, namespace, part string, expected [][]string) map[string][]string {
        t.Helper()
        var mu sync.Mutex
        objects := make(map[string][]string)
        sink := subject.DiagnosticSnapshot(maxRows, maxBytes, "history", func(key string, data io.Reader) error {
            decoder := json.NewDecoder(data)
            var contents []string
            for {
                var row map[string]any
                err := decoder.Decode(&row)
                if err == io.EOF { break }
                if err != nil { return err }
                label, _ := row["label"].(string)
                contents = append(contents, label)
            }
            mu.Lock()
            defer mu.Unlock()
            if _, duplicate := objects[key]; duplicate { t.Errorf("duplicate object key %q", key) }
            objects[key] = contents
            return nil
        })
        rows := make([]abstract.ChangeItem, len(labels))
        for i, label := range labels {
            rows[i] = abstract.ChangeItem{Kind: abstract.InsertKind, Schema: namespace, Table: "events",
                PartID: part, ColumnNames: []string{"label"}, ColumnValues: []any{label},
                TableSchema: schema, Size: abstract.RawEventSize(5)}
        }
        require.NoError(t, sink.Push(rows[:1]))
        require.NoError(t, sink.Push(rows[1:]))
        require.NoError(t, sink.Push([]abstract.ChangeItem{{Kind: abstract.DoneTableLoad, Schema: namespace, Table: "events"}}))
        mu.Lock()
        defer mu.Unlock()
        require.ElementsMatch(t, expected, slices.Collect(maps.Values(objects)))
        for key := range objects { require.True(t, strings.HasPrefix(key, path.Join("history", namespace, "events")+"/"), key) }
        return maps.Clone(objects)
    }
    pairs := [][]string{{"a", "b"}, {"c", "d"}, {"e"}}
    for _, namespace := range []string{"public", ""} {
        a := load(2, 0, namespace, "shard-a", pairs)
        require.Equal(t, a, load(2, 0, namespace, "shard-a", pairs))
        for key := range load(2, 0, namespace, "shard-b", pairs) { require.NotContains(t, a, key) }
    }
    load(0, 9, "public", "shard-a", singles)
    load(2, 3, "public", "shard-a", singles)
    load(0, 0, "public", "shard-a", [][]string{labels})
}
""",
    )
