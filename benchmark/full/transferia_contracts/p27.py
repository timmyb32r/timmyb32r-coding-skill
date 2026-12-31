"""Exercise part delivery and reassignment with an isolated ClickHouse."""


def contract(number):
    return (
        """Provide NewContractUploader(shardCount int) with methods AddShard(int, driver.Conn,
clickhouse.QueryOption) error, Write([]abstract.ChangeItem) error, Finish(context.Context,
abstract.TablePartID) error and Close() error. driver and clickhouse are from clickhouse-go/v2,
abstract is the project package. The adapter may return an interface. The uploader owns each
successfully registered connection, rejects duplicate shard owners and rejects writes and completion
outside an open part. Expose Start(context.Context, *common.SnapshotTable, string, *common.Client,
TableOperations) error using pkg/providers/clickhouse/snapshot/common. Provide that package with
SnapshotTable and Client handles and OwnedTable with string fields CommandHostName, TableName
and ExpectedTableUUID. Expose TableOperations in part_uploader.

type TableOperations interface {
    WaitForStagingDDL(context.Context) error
    PrepareLoadingTables(context.Context, string) ([]common.OwnedTable, error)
    RenamePartTable(context.Context, *common.OwnedTable, string) error
    PartTableIdentityHostName(string) string
}

Use these two adapter helpers to hide your naming and metadata conventions.
NewContractStage(id abstract.TableID, hosts []string, db *sql.DB) (*common.SnapshotTable, *common.Client)
configures one logical shard per host in database sample. They share the supplied metadata connection.
Host names are logical identifiers. They need not resolve over the network. Several shards can
share one server, so the ready tables for distinct shards must remain distinguishable on that server.
ContractLoadingTable(partToken, attempt, host string) common.OwnedTable returns a fresh table descriptor
with a valid UUID for this attempt. Pass your part token to PrepareLoadingTables, which creates one
such table per host and returns them in shard order. PartTableIdentityHostName maps a command host to
its identity for recovery. The contract uploader distributes inserts round-robin without adding transfer
columns. A failed staging operation must leave the part unopened and allow a new attempt.
Finish verifies the writes and marks each loading table ready via RenamePartTable. If a rename succeeds
but its reply is lost, a new uploader replaying the same part ID must reuse the ready data and complete
without inserting or publishing it twice. This includes rows inserted into a new loading table, even
if it is never published. Use the supplied shard connections for all data writes.""",
        """package part_uploader

import (
    "database/sql"

    "github.com/transferia/transferia/internal/logger"
    "github.com/transferia/transferia/pkg/abstract"
    "github.com/transferia/transferia/pkg/connection/clickhouse"
    "github.com/transferia/transferia/pkg/providers/clickhouse/model"
    "github.com/transferia/transferia/pkg/providers/clickhouse/sharding"
    common "github.com/transferia/transferia/pkg/providers/clickhouse/snapshot/common"
)

const contractPrefix = "stage_"

func NewContractUploader(shardCount int) *PartUploader {
    return NewUploader(shardCount, "sample", false, nil, sharding.RoundRobinSharder(shardCount))
}

func NewContractStage(id abstract.TableID, hosts []string, db *sql.DB) (*common.SnapshotTable, *common.Client) {
    table := common.NewSnapshotTable(id, id.Name, "", false)
    table.TemporaryTablePrefix = contractPrefix
    nodes := make([][]common.Node, len(hosts))
    for i, host := range hosts {
        nodes[i] = []common.Node{{Host: &clickhouse.Host{Name: host}, DB: db}}
    }
    return table, common.NewClient(&model.ChDestination{Database: "sample"}, logger.Log, nodes)
}

func ContractLoadingTable(partToken, attempt, host string) common.OwnedTable {
    key := partToken + "_" + common.Murmur128Hex(attempt)
    name := contractPrefix + key + "_loading"
    return *common.NewOwnedTable(host, name, common.PartTableUUID(contractPrefix, key, host))
}
""",
        r"""package part_uploader_test

import (
    "context"
    "database/sql"
    "errors"
    "fmt"
    "os"
    "sync"
    "testing"

    "github.com/ClickHouse/clickhouse-go/v2"
    "github.com/ClickHouse/clickhouse-go/v2/lib/driver"
    "github.com/google/uuid"
    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    common "github.com/transferia/transferia/pkg/providers/clickhouse/snapshot/common"
    upload "$MODULE"
)

type connection struct {
    driver.Conn
    closed int
}
func (c *connection) Close() error {
    c.closed++
    return nil
}

func TestContractWriterOwnership(t *testing.T) {
    owner := upload.NewContractUploader(2)
    first, second, duplicate := new(connection), new(connection), new(connection)
    require.NoError(t, owner.AddShard(0, first, nil))
    require.NoError(t, owner.AddShard(1, second, nil))
    require.Error(t, owner.AddShard(1, duplicate, nil))
    require.Error(t, owner.AddShard(2, duplicate, nil))
    require.NoError(t, owner.Close())
    require.NoError(t, owner.Close())
    require.Equal(t, 1, first.closed)
    require.Equal(t, 1, second.closed)
    require.Zero(t, duplicate.closed)
    require.Error(t, owner.AddShard(0, duplicate, nil))
}

func TestContractOpenPartRequired(t *testing.T) {
    uploader := upload.NewContractUploader(1)
    defer uploader.Close()
    item := abstract.ChangeItem{Kind: abstract.InsertKind, Table: "orders", PartID: "one"}
    require.Error(t, uploader.Write([]abstract.ChangeItem{item}))
    require.Error(t, uploader.Finish(t.Context(), item.TablePartID()))
}

type staging struct {
    db *sql.DB
    hosts []string
    logComment string
    failure error
    mu sync.Mutex
    lostReply error
    published []common.OwnedTable
}

func options(logComment string) *clickhouse.Options {
    return &clickhouse.Options{
        Addr: []string{"localhost:" + os.Getenv("RECIPE_CLICKHOUSE_NATIVE_PORT")},
        Auth: clickhouse.Auth{Database: "default", Username: "default"},
        Settings: clickhouse.Settings{"log_queries": 1, "log_comment": logComment},
    }
}

func newStaging(t *testing.T, hosts ...string) *staging {
    t.Helper()
    logComment := uuid.NewString()
    db := clickhouse.OpenDB(options(logComment))
    t.Cleanup(func() { db.Close() })
    _, err := db.ExecContext(t.Context(), "CREATE DATABASE IF NOT EXISTS sample")
    require.NoError(t, err)
    return &staging{db: db, hosts: hosts, logComment: logComment}
}

func (s *staging) WaitForStagingDDL(context.Context) error { return s.failure }
func (s *staging) PartTableIdentityHostName(host string) string { return host }

func (s *staging) PrepareLoadingTables(ctx context.Context, token string) ([]common.OwnedTable, error) {
    tables := make([]common.OwnedTable, len(s.hosts))
    for i, host := range s.hosts {
        // Logical shards share a single server, so give each its own physical table.
        table := upload.ContractLoadingTable(token, uuid.NewString(), host)
        query := fmt.Sprintf("CREATE TABLE sample.`%s` UUID '%s' (label String) ENGINE = MergeTree ORDER BY label",
            table.TableName, table.ExpectedTableUUID)
        if _, err := s.db.ExecContext(ctx, query); err != nil {
            return nil, err
        }
        tables[i] = table
    }
    return tables, nil
}

func (s *staging) RenamePartTable(ctx context.Context, table *common.OwnedTable, name string) error {
    query := fmt.Sprintf("RENAME TABLE sample.`%s` TO sample.`%s`", table.TableName, name)
    if _, err := s.db.ExecContext(ctx, query); err != nil {
        return err
    }
    s.mu.Lock()
    defer s.mu.Unlock()
    ready := *table
    ready.TableName = name
    s.published = append(s.published, ready)
    err := s.lostReply
    s.lostReply = nil
    return err
}

func TestContractFailedStart(t *testing.T) {
    uploader := upload.NewContractUploader(1)
    defer uploader.Close()
    id := abstract.TableID{Name: "orders"}
    stage := newStaging(t, "east")
    table, client := upload.NewContractStage(id, stage.hosts, stage.db)
    stage.failure = errors.New("staging reply lost")
    require.NoError(t, uploader.AddShard(0, new(connection), nil))
    for _, part := range []string{"initial", "retry"} {
        require.ErrorIs(t, uploader.Start(t.Context(), table, part, client, stage), stage.failure)
        row := abstract.ChangeItem{Kind: abstract.InsertKind, Table: id.Name, PartID: part}
        require.Error(t, uploader.Write([]abstract.ChangeItem{row}))
        require.Error(t, uploader.Finish(t.Context(), row.TablePartID()))
    }
}

func (s *staging) deliver(t *testing.T, part string, labels ...string) error {
    t.Helper()
    uploader := upload.NewContractUploader(len(s.hosts))
    defer func() { require.NoError(t, uploader.Close()) }()
    for shard := range s.hosts {
        writer, err := clickhouse.Open(options(s.logComment))
        require.NoError(t, err)
        require.NoError(t, uploader.AddShard(shard, writer, clickhouse.WithSettings(nil)))
    }
    id := abstract.TableID{Name: "orders"}
    table, client := upload.NewContractStage(id, s.hosts, s.db)
    require.NoError(t, uploader.Start(t.Context(), table, part, client, s))
    schema := abstract.NewTableSchema([]abstract.ColSchema{{ColumnName: "label", DataType: "string"}})
    rows := make([]abstract.ChangeItem, len(labels))
    for i, label := range labels {
        rows[i] = abstract.ChangeItem{
            Kind: abstract.InsertKind, Table: id.Name, PartID: part, TableSchema: schema,
            ColumnNames: []string{"label"}, ColumnValues: []any{label},
        }
    }
    require.NoError(t, uploader.Write(rows))
    err := uploader.Finish(t.Context(), rows[0].TablePartID())
    s.requirePublished(t, labels...)
    return err
}

func (s *staging) requirePublished(t *testing.T, expected ...string) {
    t.Helper()
    var hosts, labels []string
    for _, table := range s.published {
        var count uint64
        var label string
        query := fmt.Sprintf("SELECT count(), any(label) FROM sample.`%s`", table.TableName)
        require.NoError(t, s.db.QueryRowContext(t.Context(), query).Scan(&count, &label))
        require.Equal(t, uint64(1), count)
        hosts = append(hosts, table.CommandHostName)
        labels = append(labels, label)
    }
    require.ElementsMatch(t, s.hosts, hosts)
    require.ElementsMatch(t, expected, labels)
}

func TestContractTwoShards(t *testing.T) {
    stage := newStaging(t, "east", "west")
    require.NoError(t, stage.deliver(t, "pair", "red", "blue"))
}

// Count inserts across all attempts, including discarded loading tables.
func (s *staging) insertedRows(t *testing.T) uint64 {
    t.Helper()
    _, err := s.db.ExecContext(t.Context(), "SYSTEM FLUSH LOGS")
    require.NoError(t, err)
    const query = "SELECT sum(written_rows) FROM system.query_log " +
        "WHERE log_comment = ? AND is_initial_query AND query_kind = 'Insert' AND type = 'QueryFinish'"
    var rows uint64
    require.NoError(t, s.db.QueryRowContext(t.Context(), query, s.logComment).Scan(&rows))
    return rows
}

func TestContractLostReply(t *testing.T) {
    stage := newStaging(t, "east")
    lost := errors.New("ready rename reply lost")
    stage.lostReply = lost
    if err := stage.deliver(t, "retry", "green"); err != nil {
        require.ErrorIs(t, err, lost)
    }
    require.Nil(t, stage.lostReply)
    require.Equal(t, uint64(1), stage.insertedRows(t))
    require.NoError(t, stage.deliver(t, "retry", "green"))
    require.Equal(t, uint64(1), stage.insertedRows(t))
}
""",
    )
