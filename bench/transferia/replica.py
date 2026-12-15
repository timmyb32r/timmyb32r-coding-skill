"""Exercise shard recovery across Push calls with a controlled cluster factory."""

from pathlib import Path

PACKAGE = "pkg/providers/clickhouse"

REPLICA_TEST = r"""package clickhouse

import (
	"errors"
	"io"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/blang/semver/v4"
	"github.com/cenkalti/backoff/v4"
	"github.com/stretchr/testify/require"
	"github.com/transferia/transferia/internal/logger"
	"github.com/transferia/transferia/pkg/abstract/model"
	clickhouse_model "github.com/transferia/transferia/pkg/providers/clickhouse/model"
	"github.com/transferia/transferia/pkg/stats"
)

func newProbeShard(t *testing.T) *sinkShard {
	t.Helper()
	dst := &clickhouse_model.ChDestination{
		Database:                  "db",
		IsSchemaMigrationDisabled: true,
		ShardsList: []clickhouse_model.ClickHouseShard{
			{Name: "s", Hosts: []string{"a", "b", "c"}},
		},
	}
	dst.WithDefaults()
	config, err := dst.ToSinkParams(new(model.Transfer))
	require.NoError(t, err)
	shard := &sinkShard{
		shardName: "s",
		config:    config.MakeChildShardParams(config.Shards()["s"]),
		logger:    logger.Log,
		metrics:   stats.NewSinkerStats(emptyRegistry()),
		retryFunc: func(f func() error) error {
			return backoff.Retry(f, backoff.WithMaxRetries(&backoff.ZeroBackOff{}, 2))
		},
	}
	shard.cluster = newProbeCluster(t, shard.config, "a", io.ErrUnexpectedEOF)
	return shard
}

// Only the named host may receive the INSERT. Each reset builds fresh servers.
func newProbeCluster(t *testing.T, config clickhouse_model.ChSinkShardParams, target string, failures ...error) *sinkCluster {
	t.Helper()
	cluster := newInsertTestCluster()
	for _, host := range config.AltHosts() {
		db, queries, err := sqlmock.New()
		require.NoError(t, err)
		server := NewSinkServerImpl(config.MakeChildServerParams(host), db, semver.MustParse("26.3.1"),
			time.UTC, logger.Log, stats.NewChStats(emptyRegistry()), cluster)
		cacheInsertTestTable(server, "t")
		cluster.pool.servers = append(cluster.pool.servers, server)
		if host.Name == target {
			for _, failure := range failures {
				expectClusterInsert(queries, "t", failure)
			}
		}
		queries.ExpectClose()
		t.Cleanup(func() { require.NoError(t, queries.ExpectationsWereMet()) })
	}
	t.Cleanup(func() { require.NoError(t, cluster.Close()) })
	return cluster
}

func TestProbeReplicaCooldownAcrossRefreshes(t *testing.T) {
	shard := newProbeShard(t)
	// The first two attempts fail on a and b. Only c is eligible after two resets.
	resets := 0
	shard.newCluster = func(config clickhouse_model.ChSinkShardParams) (*sinkCluster, error) {
		resets++
		if resets == 1 {
			return newProbeCluster(t, config, "b", io.ErrUnexpectedEOF), nil
		}
		return newProbeCluster(t, config, "c", nil, nil), nil
	}
	rows := clusterInsertRows("t")
	require.NoError(t, shard.Push(rows))
	require.NoError(t, shard.Push(rows))
}

func TestProbeReplicaRecoveryAfterExhaustion(t *testing.T) {
	shard := newProbeShard(t)
	old := shard.cluster
	unavailable := errors.New("replacement unavailable")
	shard.newCluster = func(clickhouse_model.ChSinkShardParams) (*sinkCluster, error) {
		return nil, unavailable
	}
	rows := clusterInsertRows("t")
	require.ErrorIs(t, shard.Push(rows), unavailable)
	require.Same(t, old, shard.cluster)
	select {
	case <-old.pool.closeCh:
		t.Fatal("failed reset closed the previous pool")
	default:
	}
	shard.newCluster = func(config clickhouse_model.ChSinkShardParams) (*sinkCluster, error) {
		return newProbeCluster(t, config, "b", nil), nil
	}
	require.NoError(t, shard.Push(rows))
	require.NotSame(t, old, shard.cluster)
}
"""


def probe(snapshot: Path) -> tuple[str, str] | None:
    package = snapshot / PACKAGE
    shard = package / "sink_shard.go"
    inserts = package / "cluster_insert_test.go"
    if not shard.is_file() or not inserts.is_file():
        return None
    code = " ".join(shard.read_text().split())
    if (
        "newCluster func(clickhouse_model.ChSinkShardParams) (*sinkCluster, error)"
        not in code
        or "retryFunc func(func() error) error" not in code
    ):
        return None
    helpers = inserts.read_text()
    required = (
        "newInsertTestCluster",
        "cacheInsertTestTable",
        "expectClusterInsert",
        "clusterInsertRows",
    )
    if any(f"func {name}(" not in helpers for name in required):
        return None
    return PACKAGE, REPLICA_TEST
