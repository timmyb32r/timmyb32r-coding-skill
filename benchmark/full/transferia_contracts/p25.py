"""Exercise native pool reconnects and independent shard recovery during a write."""


def contract(number):
    return (
        """In pkg/providers/clickhouse/conn expose ConnectNativeWithResolver(config ConnParams, resolve func(context.Context)
([]*clickhouse.Host, error)) (*sql.DB, error), using pkg/connection/clickhouse.Host. The pool must
re-resolve on each new connection, reject an empty host list, pass the caller's deadline to discovery
and propagate discovery failures and cancellation. A failed connection must not prevent a later
write through the same pool after the resolver supplies a replacement host. A live ClickHouse
server is available only in external acceptance. Check discovery, errors and cancellation offline.
Trace the successful native write in review and verify the row on the live server in acceptance.

In pkg/providers/clickhouse provide func NewDiagnosticShard(
    resolve func(context.Context) ([]*clickhouse.Host, error),
    open func(*clickhouse.Host) (*sql.DB, error),
) (abstract.Sinker, error) using pkg/abstract. Return a production sink shard with up to two
immediate retries per Push. Use resolve for initial discovery and recovery. Use open for native
SQL connections, which the shard owns. Configure ClickHouse 25, UTC, database default, schema
migration disabled and no background pings. The supplied connections support transactional
prepared INSERTs. The existing system.tables and system.columns queries are optional and
may be repeated in any order. A single Push must retry a failed write on a discovered replacement.
Treat a replica rejecting a write because its table is not ready as a recovery case. An unavailable
replica can also report a plain error after rollback, without a network error type. Retry pressure
(202 or 252 merge backlog) without rediscovery and preserve fatal insert or discovery errors without
retrying them. Do not replay a write whose commit outcome is uncertain.""",
        r"""package clickhouse

import (
    "context"
    "database/sql"
    "time"

    "github.com/blang/semver/v4"
    "github.com/cenkalti/backoff/v4"
    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/library/go/core/metrics/solomon"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/abstract/model"
    "github.com/transferia/transferia/pkg/connection/clickhouse"
    chmodel "github.com/transferia/transferia/pkg/providers/clickhouse/model"
    "github.com/transferia/transferia/pkg/stats"
)

type diagnosticShardParams struct {
    chmodel.ChSinkShardParams
    resolve func(context.Context) ([]*clickhouse.Host, error)
}

func (p *diagnosticShardParams) ResolveHosts(ctx context.Context) ([]*clickhouse.Host, error) {
    return p.resolve(ctx)
}

func NewDiagnosticShard(
    resolve func(context.Context) ([]*clickhouse.Host, error),
    open func(*clickhouse.Host) (*sql.DB, error),
) (abstract.Sinker, error) {
    destination := &chmodel.ChDestination{
        Database: "default", IsSchemaMigrationDisabled: true,
        ShardsList: []chmodel.ClickHouseShard{{Name: "shard", Hosts: []string{"original"}}},
    }
    params, err := destination.ToSinkParams(&model.Transfer{})
    if err != nil {
        return nil, err
    }
    config := &diagnosticShardParams{ChSinkShardParams: params, resolve: resolve}
    registry := solomon.NewRegistry(solomon.NewRegistryOpts())
    metrics := stats.NewChStats(registry)
    server := func(host *clickhouse.Host, cluster *sinkCluster) (*SinkServer, error) {
        db, err := open(host)
        if err != nil {
            return nil, err
        }
        return NewSinkServerImpl(config.MakeChildServerParams(host), db, semver.Version{Major: 25},
            time.UTC, logger.Log, metrics, cluster), nil
    }
    build := func(failedAt map[string]time.Time) (*sinkCluster, error) {
        return newSinkClusterWithServerFactory(config, logger.Log, nil, failedAt, server)
    }
    cluster, err := build(nil)
    if err != nil {
        return nil, err
    }
    return &sinkShard{
        config: config, cluster: cluster, logger: logger.Log, metrics: stats.NewSinkerStats(registry),
        newClusterForTests: build,
        retryFunc: func(write func() error) error {
            return backoff.Retry(write, backoff.WithMaxRetries(backoff.NewConstantBackOff(0), 2))
        },
    }, nil
}
""",
        r"""package clickhouse_test

import (
    "context"
    "database/sql"
    "database/sql/driver"
    "errors"
    "io"
    "os"
    "strconv"
    "strings"
    "sync/atomic"
    "testing"
    "time"

    native "github.com/ClickHouse/clickhouse-go/v2"
    "github.com/DATA-DOG/go-sqlmock"
    "github.com/google/uuid"
    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/connection/clickhouse"
    sink "$MODULE"
    conn "$MODULE/conn"
)

type settings struct{}
func (settings) User() string { return "default" }
func (settings) Password() string { return "" }
func (settings) ResolvePassword() (string, error) { return "", nil }
func (settings) Database() string { return "default" }
func (settings) SSLEnabled() bool { return false }
func (settings) PemFileContent() string { return "" }
func (settings) RootCertPaths() []string { return nil }
func (settings) ReadTimeout() time.Duration { return time.Second }

func liveHosts(t *testing.T) []*clickhouse.Host {
    t.Helper()
    port, err := strconv.Atoi(os.Getenv("RECIPE_CLICKHOUSE_NATIVE_PORT"))
    require.NoError(t, err)
    return []*clickhouse.Host{{Name: "localhost", NativePort: port}}
}

func TestContractRefreshOnReconnect(t *testing.T) {
    live := liveHosts(t)
    hosts := live
    var discoveryErr error
    pool, err := conn.ConnectNativeWithResolver(settings{}, func(context.Context) ([]*clickhouse.Host, error) {
        return hosts, discoveryErr
    })
    require.NoError(t, err)
    defer pool.Close()
    pool.SetMaxIdleConns(0)
    ctx := t.Context()
    _, err = pool.ExecContext(ctx, "CREATE TABLE events (id UInt64) ENGINE = Memory")
    require.NoError(t, err)

    hosts, discoveryErr = nil, errors.New("discovery unavailable")
    require.ErrorIs(t, pool.PingContext(ctx), discoveryErr)
    discoveryErr = nil
    require.Error(t, pool.PingContext(ctx))

    const insert = "INSERT INTO events VALUES (42)"
    // The test container has only loopback. Keep the port fixed across the host change.
    hosts = []*clickhouse.Host{{Name: "unavailable.invalid", NativePort: live[0].NativePort}}
    _, err = pool.ExecContext(ctx, insert)
    require.Error(t, err)
    hosts = live
    _, err = pool.ExecContext(ctx, insert)
    require.NoError(t, err)
    var count uint64
    require.NoError(t, pool.QueryRowContext(ctx, "SELECT count() FROM events WHERE id = 42").Scan(&count))
    require.Equal(t, uint64(1), count)
}

func TestContractCancelDiscovery(t *testing.T) {
    hosts := liveHosts(t)
    deadline := time.Now().Add(10 * time.Second)
    ctx, cancel := context.WithDeadline(t.Context(), deadline)
    defer cancel()
    cancelOnDiscovery := false
    pool, err := conn.ConnectNativeWithResolver(settings{}, func(c context.Context) ([]*clickhouse.Host, error) {
        if !cancelOnDiscovery {
            return hosts, nil
        }
        if limit, ok := c.Deadline(); !ok || limit.After(deadline) {
            return nil, errors.New("missing operation deadline")
        }
        cancel()
        return nil, c.Err()
    })
    require.NoError(t, err)
    defer pool.Close()
    pool.SetMaxIdleConns(0)
    cancelOnDiscovery = true
    require.ErrorIs(t, pool.PingContext(ctx), context.Canceled)
}

type replica struct {
    db *sql.DB
    driver driver.Driver
    dsn string
    attempted atomic.Bool
}

func (r *replica) Driver() driver.Driver { return r.driver }

func (r *replica) Connect(context.Context) (driver.Conn, error) {
    c, err := r.driver.Open(r.dsn)
    if err != nil {
        return nil, err
    }
    return &replicaConn{Conn: c}, nil
}

// Keep metadata reads independent of the transaction script. A shard may
// reuse a cached schema or reload it before any retry.
type replicaConn struct{ driver.Conn }

func (*replicaConn) QueryContext(_ context.Context, query string, _ []driver.NamedValue) (driver.Rows, error) {
    lower := strings.ToLower(query)
    switch {
    case strings.Contains(lower, "system.tables"):
        return &metadataRow{columns: []string{"exists"}, values: []driver.Value{true}}, nil
    case strings.Contains(lower, "system.columns"):
        return &metadataRow{columns: []string{"name", "type"}, values: []driver.Value{"id", "Int64"}}, nil
    default:
        return nil, errors.New("unexpected metadata query: " + query)
    }
}

type metadataRow struct {
    columns []string
    values []driver.Value
}

func (r *metadataRow) Columns() []string { return r.columns }
func (*metadataRow) Close() error { return nil }
func (r *metadataRow) Next(dest []driver.Value) error {
    if r.values == nil {
        return io.EOF
    }
    copy(dest, r.values)
    r.values = nil
    return nil
}

// Expose the replacement only once the original has received the row.
func (r *replica) Match(value driver.Value) bool {
    r.attempted.Store(true)
    return value == int64(42)
}

func newReplica(t *testing.T, outcomes ...error) *replica {
    t.Helper()
    dsn := uuid.NewString()
    source, mock, err := sqlmock.NewWithDSN(dsn)
    require.NoError(t, err)
    r := &replica{driver: source.Driver(), dsn: dsn}
    r.db = sql.OpenDB(r)
    t.Cleanup(func() {
        r.db.Close()
        source.Close()
    })
    // Keep the mock registered while handing its connection to the wrapped pool.
    require.NoError(t, r.db.PingContext(t.Context()))
    mock.ExpectClose()
    require.NoError(t, source.Close())
    for _, failure := range outcomes {
        mock.ExpectBegin()
        insert := mock.ExpectPrepare("(?i)INSERT INTO .*events").ExpectExec().WithArgs(r)
        if failure != nil {
            insert.WillReturnError(failure)
            mock.ExpectRollback()
        } else {
            insert.WillReturnResult(sqlmock.NewResult(0, 1))
            mock.ExpectCommit()
        }
    }
    mock.ExpectClose()
    t.Cleanup(func() { require.NoError(t, mock.ExpectationsWereMet()) })
    return r
}

func pushShard(t *testing.T, original *replica, replacement *replica, discoveryErr error) (error, int32) {
    t.Helper()
    var refreshes atomic.Int32
    resolve := func(context.Context) ([]*clickhouse.Host, error) {
        if !original.attempted.Load() {
            return []*clickhouse.Host{{Name: "original", ShardName: "shard"}}, nil
        }
        refreshes.Add(1)
        if discoveryErr != nil {
            return nil, discoveryErr
        }
        return []*clickhouse.Host{{Name: "replacement", ShardName: "shard"}}, nil
    }
    open := func(host *clickhouse.Host) (*sql.DB, error) {
        if host.Name == "original" {
            return original.db, nil
        }
        if host.Name == "replacement" && replacement != nil {
            return replacement.db, nil
        }
        return nil, errors.New("unexpected replica")
    }
    shard, err := sink.NewDiagnosticShard(resolve, open)
    require.NoError(t, err)
    defer shard.Close()
    err = shard.Push([]abstract.ChangeItem{{
        Kind: abstract.InsertKind, Table: "events", ColumnNames: []string{"id"}, ColumnValues: []any{int64(42)},
        TableSchema: abstract.NewTableSchema([]abstract.ColSchema{{ColumnName: "id", DataType: "int64", Required: true}}),
    }})
    return err, refreshes.Load()
}

func TestContractShardReplacement(t *testing.T) {
    original := newReplica(t, &native.Exception{Code: 667, Message: "Table is not initialized yet"})
    replacement := newReplica(t, nil)
    err, refreshes := pushShard(t, original, replacement, nil)
    require.NoError(t, err)
    require.Positive(t, refreshes)
}

func TestContractShardBackpressure(t *testing.T) {
    for _, pressure := range []*native.Exception{
        {Code: 202, Message: "Too many simultaneous queries"},
        {Code: 252, Message: "Too many parts. Merges are processing significantly slower than inserts."},
    } {
        t.Run(pressure.Message, func(t *testing.T) {
            original := newReplica(t, pressure, nil)
            err, refreshes := pushShard(t, original, nil, errors.New("discovery unavailable"))
            require.NoError(t, err)
            require.Zero(t, refreshes)
        })
    }
}

func TestContractShardFatalInsert(t *testing.T) {
    failure := &native.Exception{Code: 62, Message: "Syntax error"}
    err, refreshes := pushShard(t, newReplica(t, failure), nil, nil)
    require.ErrorIs(t, err, failure)
    require.True(t, abstract.IsFatal(err))
    require.Zero(t, refreshes)
}

func TestContractShardFatalDiscovery(t *testing.T) {
    failure := abstract.NewFatalError(errors.New("cluster removed"))
    err, refreshes := pushShard(t, newReplica(t, errors.New("replica unavailable")), nil, failure)
    require.ErrorIs(t, err, failure)
    require.True(t, abstract.IsFatal(err))
    require.Equal(t, int32(1), refreshes)
}
""",
    )
