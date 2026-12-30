"""Public behavior checks for Transferia P13. """


def contract(number):
    return (
        r"""Expose func DiagnosticOplog() func(raw []byte, previous primitive.Timestamp)
([]*KeyChangeEvent, primitive.Timestamp, bool, error).
Use go.mongodb.org/mongo-driver/bson/primitive. Return a new stateful oplog consumer.
Each call passes a BSON-encoded oplog entry and the preceding timestamp. Report the production
key-change events and the restart bound (timestamp and true while progress must be held).
While transactions are open, the bound is the earliest preceding timestamp recorded at
the start of any still-open transaction. Recompute it after every commit or abort, even
when another transaction keeps progress held. Release the hold when the last one closes.
Use the existing public KeyChangeEvent fields OperationType and ClusterTime.
""",
        r"""package mongo

import (
    "github.com/transferia/transferia/internal/logger"
    "go.mongodb.org/mongo-driver/bson"
    "go.mongodb.org/mongo-driver/bson/primitive"
)

func DiagnosticOplog() func([]byte, primitive.Timestamp) ([]*KeyChangeEvent, primitive.Timestamp, bool, error) {
    tracker := newOplogTxnTracker(logger.Log)
    return func(raw []byte, previous primitive.Timestamp) ([]*KeyChangeEvent, primitive.Timestamp, bool, error) {
        var entry oplogRsChangeEventV2
        if err := bson.Unmarshal(raw, &entry); err != nil {
            return nil, primitive.Timestamp{}, false, err
        }
        events, _, err := tracker.Process(entry, previous, len(raw))
        hold, held := tracker.HoldTS(entry.Timestamp)
        return events, hold, held, err
    }
}
""",
        r"""package mongo_test

import (
    "testing"

    "github.com/stretchr/testify/require"
    subject "$MODULE"
    "go.mongodb.org/mongo-driver/bson"
    "go.mongodb.org/mongo-driver/bson/primitive"
)

func txn(t *testing.T, session byte, ts primitive.Timestamp, command bson.M) []byte {
    t.Helper()
    id := make([]byte, 16)
    id[0] = session
    raw, err := bson.Marshal(bson.M{
        "lsid": bson.M{"id": primitive.Binary{Subtype: 4, Data: id}},
        "txnNumber": int64(7), "op": "c", "ns": "admin.$cmd", "o": command, "ts": ts, "v": int64(2),
    })
    require.NoError(t, err)
    return raw
}

func operations(kind string, id string) bson.A {
    return bson.A{bson.M{"op": kind, "ns": "db.orders", "o": bson.M{"_id": id}}}
}

func TestContractInterleavedTransactions(t *testing.T) {
    consume := subject.DiagnosticOplog()
    start := primitive.Timestamp{T: 10, I: 1}
    first := primitive.Timestamp{T: 11, I: 1}
    second := primitive.Timestamp{T: 12, I: 2}
    third := primitive.Timestamp{T: 13, I: 3}
    fourth := primitive.Timestamp{T: 14, I: 4}

    events, hold, held, err := consume(txn(t, 1, first, bson.M{
        "applyOps": operations("i", "a"), "prepare": true,
    }), start)
    require.NoError(t, err)
    require.Empty(t, events)
    require.True(t, held)
    require.Equal(t, start, hold)
    events, hold, held, err = consume(txn(t, 2, second, bson.M{
        "applyOps": operations("d", "b"), "prepare": true,
    }), first)
    require.NoError(t, err)
    require.Empty(t, events)
    require.True(t, held)
    require.Equal(t, start, hold)

    events, hold, held, err = consume(txn(t, 1, third, bson.M{
        "commitTransaction": int32(1), "commitTimestamp": third,
    }), second)
    require.NoError(t, err)
    require.Len(t, events, 1)
    require.Equal(t, "insert", events[0].OperationType)
    require.Equal(t, third, events[0].ClusterTime)
    require.True(t, held)
    require.Equal(t, first, hold)

    events, _, held, err = consume(txn(t, 2, fourth, bson.M{"abortTransaction": int32(1)}), third)
    require.NoError(t, err)
    require.Empty(t, events)
    require.False(t, held)
}

func TestContractImplicitCommit(t *testing.T) {
    consume := subject.DiagnosticOplog()
    first := primitive.Timestamp{T: 31, I: 1}
    last := primitive.Timestamp{T: 32, I: 1}
    events, _, held, err := consume(txn(t, 3, first, bson.M{
        "applyOps": operations("i", "a"), "partialTxn": true,
    }), primitive.Timestamp{T: 30, I: 1})
    require.NoError(t, err)
    require.True(t, held)
    require.Empty(t, events)
    events, _, held, err = consume(txn(t, 3, last, bson.M{
        "applyOps": operations("d", "b"),
    }), first)
    require.NoError(t, err)
    require.False(t, held)
    require.Len(t, events, 2)
    require.Equal(t, "insert", events[0].OperationType)
    require.Equal(t, "delete", events[1].OperationType)
    require.Equal(t, last, events[0].ClusterTime)
}
""",
    )
