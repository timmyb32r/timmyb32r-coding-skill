"""Public behavior checks for Transferia P11. """


def contract(number):
    return (
        r"""Expose func DiagnosticSkiff(table table.YtTable, index string) (*skiff.Format,
func(yt.TableReader, uint64) ([]any, error)).
Use github.com/transferia/transferia/pkg/providers/yt/provider/table, go.ytsaurus.tech/yt/go/skiff
and go.ytsaurus.tech/yt/go/yt. Return the production wire format and a reusable row decoder.
The decoder receives the current row through Scan and its physical index. A nonempty index
names a synthetic column omitted from the wire and populated by the decoder.
Preserve the declared width of primitive columns in the wire format, for example
skiff.TypeUint8 for an unsigned byte. Use skiff.TypeVariant8 for nullable values and
skiff.TypeRepeatedVariant8 for lists. Return values in declared column order, including
the synthetic index as int64, nulls as nil and lists as []any with native element types.
Read the table schema with skiff.SingleSchema(format *skiff.Format) (*skiff.Schema, error).
For a column type, use resolved, err := types.Resolve(kind) from the provider/types package.
Check the error before passing resolved to table.NewColumn.
The installed YTsaurus HTTP client expects a skiff.Format value in ReadTableOptions.Format.
It can issue metadata requests before the table read. Keep these separate from row decoding.
""",
        r"""package provider

import (
    "github.com/transferia/transferia/pkg/providers/yt/provider/table"
    "go.ytsaurus.tech/yt/go/skiff"
    "go.ytsaurus.tech/yt/go/yt"
)

func DiagnosticSkiff(metadata table.YtTable, index string) (*skiff.Format, func(yt.TableReader, uint64) ([]any, error)) {
    decoder := newRowDecoder(metadata, index).cloneForReader()
    return buildSkiffFormat(metadata, index), decoder.decode
}
""",
        r"""package provider_test

import (
    "testing"

    "github.com/stretchr/testify/require"
    subject "$MODULE"
    "github.com/transferia/transferia/pkg/providers/yt/provider/table"
    "github.com/transferia/transferia/pkg/providers/yt/provider/types"
    "go.ytsaurus.tech/yt/go/schema"
    "go.ytsaurus.tech/yt/go/skiff"
    "go.ytsaurus.tech/yt/go/yson"
    "go.ytsaurus.tech/yt/go/yt"
)

type memoryRow struct {
    yt.TableReader
    data []byte
}

func (r memoryRow) Scan(target any) error {
    return yson.Unmarshal(r.data, target)
}

func TestContractSkiffRows(t *testing.T) {
    metadata := table.NewTable("orders")
    add := func(name string, kind schema.ComplexType, nullable bool) {
        resolved, err := types.Resolve(kind)
        require.NoError(t, err)
        metadata.AddColumn(table.NewColumn(name, resolved, kind,
            schema.Column{Name: name, ComplexType: kind, Required: !nullable}, nullable))
    }
    add("id", schema.TypeUint8, false)
    add("position", schema.TypeInt64, false)
    add("reference", schema.TypeInt64, true)
    add("amounts", schema.List{Item: schema.TypeInt64}, false)
    format, decode := subject.DiagnosticSkiff(metadata, "position")
    wire, err := skiff.SingleSchema(format)
    require.NoError(t, err)
    require.Len(t, wire.Children, 3)
    require.Equal(t, skiff.TypeUint8, wire.Children[0].Type)
    require.Equal(t, skiff.TypeVariant8, wire.Children[1].Type)
    require.Equal(t, skiff.TypeRepeatedVariant8, wire.Children[2].Type)

    amounts := []any{int64(5), int64(9)}
    row := memoryRow{data: []byte(`{amounts=[5;9;];id=7u;reference=#;}`)}
    values, err := decode(row, 34)
    require.NoError(t, err)
    require.Equal(t, []any{uint8(7), int64(34), nil, amounts}, values)
    row.data = []byte(`{amounts=[5;9;];id=3u;reference=12;}`)
    values, err = decode(row, 35)
    require.NoError(t, err)
    require.Equal(t, []any{uint8(3), int64(35), int64(12), amounts}, values)
}
""",
    )
