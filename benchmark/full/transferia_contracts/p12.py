"""Public behavior checks for Transferia P12. """


def contract(number):
    return (
        r"""Expose func DiagnosticSink(pool *pgxpool.Pool, limit uint64) (abstract.Sinker, error).
Use github.com/jackc/pgx/v4/pgxpool and github.com/transferia/transferia/pkg/abstract.
Construct the real PostgreSQL sink with the given statement byte limit, SQL inserts enabled
and no COPY. The caller owns the pool. Tests observe committed rows and the number of INSERT
statements through a PostgreSQL trigger. An oversized batch with an oversized first row must
fail without writing that row. Keep Represent(value any, column abstract.ColSchema) (string, error).
Expose func DiagnosticInsertPlan(limit uint64, rows []abstract.ChangeItem) ([]string, error)
for offline clients. Use the same statement builder as the production sink, without connecting
to a server. Input is a homogeneous group of inserts with one table and schema. Return the SQL
statements in execution order, respecting the byte limit including escaping, casts and separators.
An empty group produces no statements. Reject an oversized row before returning any statements.
""",
        r"""package postgres

import (
    "context"

    "github.com/jackc/pgx/v4/pgxpool"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/abstract"
)

func DiagnosticSink(pool *pgxpool.Pool, limit uint64) (abstract.Sinker, error) {
    config := &PgDestination{MaxPostgresQueryBytes: limit}
    return NewSinkWithPool(context.Background(), logger.Log, "contract", config.ToSinkParams(),
        solomon.NewRegistry(solomon.NewRegistryOpts()), pool)
}

func DiagnosticInsertPlan(limit uint64, rows []abstract.ChangeItem) ([]string, error) {
    if len(rows) == 0 {
        return nil, nil
    }
    config := &PgDestination{MaxPostgresQueryBytes: limit}
    planner := &sink{config: config.ToSinkParams(), logger: logger.Log}
    statements, err := planner.buildBulkInsertQuery(rows[0].PgName(), rows[0].TableSchema.Columns(), rows)
    if err != nil {
        return nil, err
    }
    queries := make([]string, len(statements))
    for i, stmt := range statements {
        queries[i] = stmt.query
    }
    return queries, nil
}
""",
        r"""package postgres_test

import (
    "fmt"
    "os"
    "strings"
    "testing"

    "github.com/jackc/pgx/v4/pgxpool"
    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    subject "$MODULE"
)

func TestContractEscaping(t *testing.T) {
    text, err := subject.Represent("O'Brien", abstract.ColSchema{DataType: "string", OriginalType: "pg:text"})
    require.NoError(t, err)
    require.Equal(t, "'O''Brien'", text)
}

func TestContractStatementBudget(t *testing.T) {
    ctx := t.Context()
    dsn := fmt.Sprintf("host=%s port=%s user=%s password=%s dbname=%s sslmode=disable",
        os.Getenv("PG_LOCAL_HOST"), os.Getenv("PG_LOCAL_PORT"), os.Getenv("PG_LOCAL_USER"),
        os.Getenv("PG_LOCAL_PASSWORD"), os.Getenv("PG_LOCAL_DATABASE"))
    pool, err := pgxpool.Connect(ctx, dsn)
    require.NoError(t, err)
    defer pool.Close()
    _, err = pool.Exec(ctx, `
        CREATE TABLE public.budget_probe (label text);
        CREATE TABLE public.insert_log (id serial);
        CREATE FUNCTION public.count_insert() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO public.insert_log DEFAULT VALUES;
            RETURN NULL;
        END $$;
        CREATE TRIGGER count_insert AFTER INSERT ON public.budget_probe
            FOR EACH STATEMENT EXECUTE FUNCTION public.count_insert();`)
    require.NoError(t, err)
    schema := abstract.NewTableSchema([]abstract.ColSchema{
        {ColumnName: "label", DataType: "utf8", OriginalType: "pg:text"},
    })
    labels := []string{"O'Brien", strings.Repeat("x", 50), strings.Repeat("y", 50)}
    rows := make([]abstract.ChangeItem, len(labels))
    for i, label := range labels {
        rows[i] = abstract.ChangeItem{
            Kind: abstract.InsertKind, Schema: "public", Table: "budget_probe",
            TableSchema: schema, ColumnNames: []string{"label"}, ColumnValues: []any{label},
        }
    }

    for _, limit := range []uint64{1024, 120} {
        _, err = pool.Exec(ctx, "TRUNCATE public.budget_probe, public.insert_log")
        require.NoError(t, err)
        planned, err := subject.DiagnosticInsertPlan(limit, rows)
        require.NoError(t, err)
        for _, query := range planned {
            require.LessOrEqual(t, uint64(len(query)), limit)
            require.Contains(t, strings.ToLower(query), "insert into")
        }
        sink, err := subject.DiagnosticSink(pool, limit)
        require.NoError(t, err)
        require.NoError(t, sink.Push(rows))
        var statements int
        require.NoError(t, pool.QueryRow(ctx, "SELECT count(*) FROM public.insert_log").Scan(&statements))
        require.Len(t, planned, statements)
        if limit == 1024 {
            require.Equal(t, 1, statements)
        } else {
            require.Greater(t, statements, 1)
        }
        var actual []string
        require.NoError(t, pool.QueryRow(ctx, "SELECT array_agg(label ORDER BY label) FROM public.budget_probe").Scan(&actual))
        require.ElementsMatch(t, labels, actual)
    }

    oversized := rows[0]
    oversized.ColumnValues = []any{strings.Repeat("z", 200)}
    planned, err := subject.DiagnosticInsertPlan(80, []abstract.ChangeItem{oversized, rows[1]})
    require.Error(t, err)
    require.Empty(t, planned)
    sink, err := subject.DiagnosticSink(pool, 80)
    require.NoError(t, err)
    require.Error(t, sink.Push([]abstract.ChangeItem{oversized, rows[1]}))
    var count int
    require.NoError(t, pool.QueryRow(ctx, "SELECT count(*) FROM public.budget_probe").Scan(&count))
    require.Equal(t, len(rows), count)
}
""",
    )
