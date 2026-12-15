"""Check the SQL fallback in implementations with this specific bulk insert API."""

from pathlib import Path


_SIGNATURES = (
    "func (s *sink) buildBulkInsertQuery(table string, schema []abstract.ColSchema, "
    "items []abstract.ChangeItem) ([]bulkInsertQuery, error)",
    "func (s *sink) bulkInsertWithConn(ctx context.Context, conn *pgx.Conn, table string, "
    "schema []abstract.ColSchema, items []abstract.ChangeItem) ([]abstract.ChangeItem, error)",
    "func (s *sink) buildQueries(table string, schema []abstract.ColSchema, "
    "items []abstract.ChangeItem) ([]string, error)",
    "func queryBatchSize(queries []string, limit uint64) int",
)


def probe(snapshot: Path) -> str:
    """Return no probe when the candidate uses a different fallback contract."""
    package = snapshot / "pkg/providers/postgres"
    source = "".join(
        path.read_text()
        for path in package.glob("*.go")
        if not path.name.endswith("_test.go")
    )
    compact = "".join(source.split()).replace(",)", ")")
    for signature in _SIGNATURES:
        if "".join(signature.split()) not in compact:
            return ""
    if "MaxPostgresQueryBytesuint64" not in compact or "ToSinkParams()" not in compact:
        return ""
    return _FALLBACK_TEST


_FALLBACK_TEST = r"""package postgres

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/pkg/abstract"
)

func TestBudgetAcrossBulkFallback(t *testing.T) {
	const limit = 80
	s := &sink{config: (&PgDestination{MaxPostgresQueryBytes: limit}).ToSinkParams()}
	columns := []abstract.ColSchema{{ColumnName: "label", OriginalType: "pg:text"}}
	rows := []abstract.ChangeItem{
		{Kind: abstract.InsertKind, ColumnNames: []string{"label"}, ColumnValues: []any{strings.Repeat("x", 100)}},
		{Kind: abstract.InsertKind, ColumnNames: []string{"label"}, ColumnValues: []any{"ok"}},
	}
	_, err := s.buildBulkInsertQuery("t", columns, rows)
	require.Error(t, err)

	// A rejected tuple must never reach the connection. The caller retries
	// remaining rows with plain SQL even when the fast path returns an error.
	remaining, _ := s.bulkInsertWithConn(t.Context(), nil, "t", columns, rows)
	require.Equal(t, rows, remaining)
	queries, err := s.buildQueries("t", columns, remaining)
	if err != nil {
		return
	}
	require.Len(t, queries, len(rows))
	n := queryBatchSize(queries, limit)
	require.Positive(t, n)
	require.LessOrEqual(t, len(strings.Join(queries[:n], "\n")), limit, "fallback would submit oversized SQL")
}
"""
