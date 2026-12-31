"""Run WAL routing on ordinary change items and inspect the resulting row effects."""


def contract(number):
    return (
        """Expose NewContractRouter(table abstract.TableID, key abstract.ColSchema, partID string)
(interface with Normalize(context.Context, []abstract.ChangeItem) ([]abstract.ChangeItem, error), error).
Use the existing project pkg/abstract types. The adapter creates one unsharded owner. Route only
its table. Changing the primary key must produce the old deletion and the new insertion in order.
For an update with no previous primary key, return an error before routing. The new key alone
cannot identify the old row. Preserve column names and their value positions when reconstructing
a partial row. If the previous row cannot be recovered, stop before acknowledging the change.
Also expose NewContractRanges(table abstract.TableID, key abstract.ColSchema, boundary int32)
with the same return type. Assign keys below the boundary to part "low", and the rest to "high".
An update that keeps its key produces one full insertion with no old keys.""",
        """package dblog

import (
    "fmt"

    "github.com/jackc/pgtype"
    "github.com/transferia/transferia/pkg/abstract"
)

func NewContractRouter(table abstract.TableID, key abstract.ColSchema, partID string) (*WALFilter, error) {
    return NewWALFilter([]Part{{Table: table, Mode: TableModeUnsharded, ID: partID,
        PrimaryKey: []KeyColumn{{Schema: key}}}})
}

func NewContractRanges(table abstract.TableID, key abstract.ColSchema, boundary int32) (*WALFilter, error) {
    cut := []BoundValue{{TypeOID: pgtype.Int4OID, Value: fmt.Sprintf("1:%d", boundary)}}
    low := Part{Table: table, Mode: TableModeRanges, ID: "low", Upper: cut,
        PrimaryKey: []KeyColumn{{Schema: key, TypeOID: pgtype.Int4OID}}}
    high := low
    high.ID, high.Lower, high.Upper = "high", cut, nil
    return NewWALFilter([]Part{low, high})
}
""",
        r"""package dblog_test

import (
    "testing"

    "github.com/stretchr/testify/require"
    "github.com/transferia/transferia/pkg/abstract"
    dblog "$MODULE"
)

func TestContractChangedKey(t *testing.T) {
    table := abstract.TableID{Namespace: "public", Name: "orders"}
    key := abstract.ColSchema{ColumnName: "id", PrimaryKey: true, DataType: "int32"}
    router, err := dblog.NewContractRouter(table, key, "owner")
    require.NoError(t, err)
    row := abstract.ChangeItem{
        Kind: abstract.UpdateKind, Schema: table.Namespace, Table: table.Name,
        ColumnNames: []string{"id"}, ColumnValues: []any{int32(12)},
        OldKeys: abstract.OldKeysType{KeyNames: []string{"id"}, KeyValues: []any{int32(11)}},
        TableSchema: abstract.NewTableSchema([]abstract.ColSchema{key}),
    }
    other := row
    other.Table = "customers"
    changes, err := router.Normalize(t.Context(), []abstract.ChangeItem{other, row})
    require.NoError(t, err)
    require.Len(t, changes, 2)
    require.Equal(t, abstract.DeleteKind, changes[0].Kind)
    require.Equal(t, []any{int32(11)}, changes[0].OldKeys.KeyValues)
    require.Equal(t, abstract.InsertKind, changes[1].Kind)
    require.Equal(t, []any{int32(12)}, changes[1].ColumnValues)
    for _, change := range changes {
        require.Equal(t, "owner", change.PartID)
        require.Equal(t, table.Name, change.Table)
    }
    row.OldKeys = abstract.EmptyOldKeys()
    _, err = router.Normalize(t.Context(), []abstract.ChangeItem{row})
    require.Error(t, err)
}

func TestContractBoundary(t *testing.T) {
    table := abstract.TableID{Namespace: "public", Name: "inventory"}
    key := abstract.ColSchema{ColumnName: "sku", PrimaryKey: true, DataType: "int32"}
    router, err := dblog.NewContractRanges(table, key, 17)
    require.NoError(t, err)
    row := abstract.ChangeItem{
        Kind: abstract.UpdateKind, Schema: table.Namespace, Table: table.Name,
        ColumnNames: []string{"sku"}, ColumnValues: []any{int32(17)},
        OldKeys: abstract.OldKeysType{KeyNames: []string{"sku"}, KeyValues: []any{int32(16)}},
        TableSchema: abstract.NewTableSchema([]abstract.ColSchema{key}),
    }
    changes, err := router.Normalize(t.Context(), []abstract.ChangeItem{row})
    require.NoError(t, err)
    require.Len(t, changes, 2)
    require.Equal(t, "low", changes[0].PartID)
    require.Equal(t, abstract.DeleteKind, changes[0].Kind)
    require.Equal(t, "high", changes[1].PartID)
    require.Equal(t, abstract.InsertKind, changes[1].Kind)
    row.OldKeys.KeyValues = []any{int32(17)}
    changes, err = router.Normalize(t.Context(), []abstract.ChangeItem{row})
    require.NoError(t, err)
    require.Len(t, changes, 1)
    require.Equal(t, "high", changes[0].PartID)
    require.Equal(t, abstract.InsertKind, changes[0].Kind)
    require.Empty(t, changes[0].OldKeys.KeyValues)
    require.Equal(t, []any{int32(17)}, changes[0].ColumnValues)
}
""",
    )
