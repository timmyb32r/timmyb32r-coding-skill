"""Read the same in-memory log through the registered S3 reader and its pusher."""

_CALL = """Register the Nginx format for pkg/providers/s3/reader.New. The caller sets
pkg/providers/s3.S3Source.InputFormat to model.ParsingFormatNginx and supplies
Format.NginxSetting as *NginxSetting with Format and BlockSize, HideSystemCols=true and UnparsedPolicyFail.
Read must deliver typed items through the existing pusher and support ResolveSchema.
With repeated names use suffixes _2, _3, and so on. In an explicit schema, a numeric ColSchema.Path
selects the field at that zero-based position in the format. Emit the supplied column name and type
even when the name differs from the format variable. The test uses a local S3 endpoint."""

_READER = r"""package reader_test

import (
    "context"
    "net/http"
    "net/http/httptest"
    "strings"
    "testing"
    "time"

    "github.com/aws/aws-sdk-go/aws"
    "github.com/aws/aws-sdk-go/aws/credentials"
    "github.com/aws/aws-sdk-go/aws/session"
    "github.com/stretchr/testify/require"
    _ "$MODULE"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/abstract/model"
    source "github.com/transferia/transferia/pkg/providers/s3"
    "github.com/transferia/transferia/pkg/providers/s3/pusher"
    "github.com/transferia/transferia/pkg/providers/s3/reader"
    "github.com/transferia/transferia/pkg/stats"
    "go.ytsaurus.tech/yt/go/schema"
)

type collected struct {
    pusher.Pusher
    rows []abstract.ChangeItem
}

func (c *collected) Push(_ context.Context, chunk pusher.Chunk) error {
    c.rows = append(c.rows, chunk.Items...)
    return nil
}

func (c *collected) IsEmpty() bool { return len(c.rows) == 0 }

func readLog(t *testing.T, format, contents string, columns []abstract.ColSchema, strict bool) ([]abstract.ChangeItem, error) {
    t.Helper()
    return readLogWithPolicy(t, format, contents, columns, strict, source.UnparsedPolicyFail)
}

func readLogWithPolicy(t *testing.T, format string, contents string, columns []abstract.ColSchema,
    strict bool, policy source.UnparsedPolicy) ([]abstract.ChangeItem, error) {
    t.Helper()
    server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
        http.ServeContent(w, r, "access.log", time.Unix(1700000000, 0), strings.NewReader(contents))
    }))
    defer server.Close()
    sess := session.Must(session.NewSession(&aws.Config{
        Endpoint: aws.String(server.URL), Region: aws.String("us-east-1"),
        S3ForcePathStyle: aws.Bool(true), Credentials: credentials.AnonymousCredentials,
    }))
    settings := &source.NginxSetting{Format: format, BlockSize: 13}
    @STRICT@
    src := &source.S3Source{
        Bucket: "access", TableName: "events", InputFormat: model.ParsingFormatNginx,
        Format: source.Format{NginxSetting: settings}, ReadBatchSize: 1, HideSystemCols: true,
        UnparsedPolicy: policy, OutputSchema: columns,
    }
    metrics := stats.NewSourceStats(solomon.NewRegistry(solomon.NewRegistryOpts()))
    input, err := reader.New(src, logger.Log, sess, metrics)
    require.NoError(t, err)
    resolved, err := input.ResolveSchema(t.Context())
    require.NoError(t, err)
    output := &collected{}
    err = input.Read(t.Context(), "access.log", output)
    for _, row := range output.rows {
        if row.Table == "events_unparsed" { continue }
        require.Equal(t, len(resolved.Columns()), len(row.ColumnValues))
    }
    return output.rows, err
}

func TestContractChunkedRows(t *testing.T) {
    rows, err := readLog(t, "$status \"$request\" $status", "200  \"GET /a\" 201\n404 \"GET /b\" 405", nil, false)
    require.NoError(t, err)
    require.Len(t, rows, 2)
    require.Equal(t, []string{"status", "request", "status_2"}, rows[0].ColumnNames)
    require.Equal(t, []any{int64(200), "GET /a", int64(201)}, rows[0].ColumnValues)
    require.Equal(t, []any{int64(404), "GET /b", int64(405)}, rows[1].ColumnValues)
}

func TestContractQuotedNewline(t *testing.T) {
    const format = "$status \"$request\""
    // The first 13-byte chunk ends at the newline inside the quoted request.
    const contents = "200 \"GET /ab\nbroken\"\n201 \"GET /ok\"\n"
    rows, err := readLog(t, format, contents, nil, false)
    @QUOTED_NEWLINE@
    require.Equal(t, []any{int64(201), "GET /ok"}, rows[len(rows)-1].ColumnValues)
}

func TestContractExplicitSchema(t *testing.T) {
    col := abstract.NewColSchema("alias", schema.TypeString, false)
    col.Path = "1"
    rows, err := readLog(t, "$status $request", "202 /new\n", []abstract.ColSchema{col}, false)
    require.NoError(t, err)
    require.Len(t, rows, 1)
    require.Equal(t, []string{"alias"}, rows[0].ColumnNames)
    require.Equal(t, []any{"/new"}, rows[0].ColumnValues)
}
"""

_MULTILINE = r"""require.NoError(t, err)
    require.Len(t, rows, 2)
    require.Equal(t, []any{int64(200), "GET /ab\nbroken"}, rows[0].ColumnValues)"""

_PHYSICAL_LINES = r"""require.Error(t, err)
    require.Empty(t, rows)
    rows, err = readLogWithPolicy(t, format, contents, nil, false, source.UnparsedPolicyContinue)
    require.NoError(t, err)
    require.Len(t, rows, 3)
    require.Equal(t, "events_unparsed", rows[0].Table)
    require.Equal(t, "events_unparsed", rows[1].Table)
    require.Equal(t, "events", rows[2].Table)"""

_PROJECTION = r"""
func TestContractProjectByName(t *testing.T) {
    columns := []abstract.ColSchema{
        abstract.NewColSchema("request", schema.TypeString, false),
        abstract.NewColSchema("unknown", schema.TypeString, false),
        abstract.NewColSchema("status", schema.TypeInt64, false),
    }
    rows, err := readLog(t, "$status $host $request", "205 example.org /a\n", columns, false)
    require.NoError(t, err)
    require.Len(t, rows, 1)
    require.Equal(t, []string{"request", "status"}, rows[0].ColumnNames)
    require.Equal(t, []any{"/a", int64(205)}, rows[0].ColumnValues)
}
"""

_ESCAPES = r"""
func TestContractEscapedQuotes(t *testing.T) {
    request := "GET /?q=\\\"a\\\" HTTP/1.1"
    rows, err := readLog(t, "\"$request\" \"$status\"", "\""+request+"\" \"203\"\n", nil, false)
    require.NoError(t, err)
    require.Len(t, rows, 1)
    require.Equal(t, []any{request, int64(203)}, rows[0].ColumnValues)
}
"""

_LINES = r"""
func TestContractLineBoundaries(t *testing.T) {
    _, err := readLog(t, "$status $request", "200\n201 /ok\n", nil, false)
    require.Error(t, err)
    // Quotes delimit the last field. An unquoted request can contain spaces.
    const format = "$status \"$request\""
    const line = "202 \"/a\" extra\n"
    rows, err := readLog(t, format, line, nil, false)
    require.NoError(t, err)
    require.Len(t, rows, 1)
    require.Equal(t, []any{int64(202), "/a"}, rows[0].ColumnValues)
    _, err = readLog(t, format, line, nil, true)
    require.Error(t, err)
}
"""


def contract(number):
    strict = "if strict { settings.UnexpectedFieldBehavior = source.NginxUnexpectedFieldBehaviorError }"
    tests = _READER.replace("@STRICT@", strict if number == 4 else "")
    tests = tests.replace("@QUOTED_NEWLINE@", _PHYSICAL_LINES if number == 4 else _MULTILINE)
    tests += "".join((_PROJECTION, _ESCAPES, _LINES)[:number - 1])
    call = _CALL
    if number == 4:
        call += (" Set NginxSetting.UnexpectedFieldBehavior to NginxUnexpectedFieldBehaviorError for strict mode."
                 " With UnparsedPolicyContinue emit an unparsed item for each malformed physical line"
                 " and preserve the next valid record.")
    return call, "", tests
