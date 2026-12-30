"""Exercise DDL extraction and new matcher operations through the same parser package."""

_DDL = """Expose ExtractNameClusterEngine(sql string) (onClusterClause, engineStr string, found bool)
for ClickHouse DDL. Return the original text of each clause, including nested engine arguments."""

_TESTS = r"""package parser_test

import (
    "testing"

    "github.com/stretchr/testify/require"
    ddl "$MODULE"
)

func TestContractDDL(t *testing.T) {
    for _, kind := range []string{"TABLE", "MATERIALIZED VIEW"} {
        sql := "CREATE "+kind+" IF NOT EXISTS db.events ON CLUSTER alpha (v Tuple(Int64, String)) ENGINE = MergeTree(tuple(v, 1))"
        cluster, engine, found := ddl.ExtractNameClusterEngine(sql)
        require.True(t, found)
        require.Equal(t, "ON CLUSTER alpha", cluster)
        require.Equal(t, "MergeTree(tuple(v, 1))", engine)
    }
    _, _, found := ddl.ExtractNameClusterEngine("CREATE TABLE t (v String ENGINE = Log")
    require.False(t, found)
}
"""

_UNICODE = r"""
func TestContractUnicode(t *testing.T) {
    sql := "CREATE TABLE db.events ON CLUSTER `север` (`поле` String) ENGINE = MergeTree(`поле`)"
    cluster, engine, found := ddl.ExtractNameClusterEngine(sql)
    require.True(t, found)
    require.Equal(t, "ON CLUSTER `север`", cluster)
    require.Equal(t, "MergeTree(`поле`)", engine)
}
"""

_REPEAT = """Expose ContractRepeated(text, prefix, token, suffix string) (string, bool).
Find the first occurrence of prefix, one or more repetitions of token and suffix anywhere in text.
Other tokens may appear before the prefix and after the suffix. Return the original text
of the repeated part, including whitespace between repetitions, and true. Return an empty
string and false for no match."""

_REFERENCE = r"""package parser

import (
    "$MODULE/clickhouse_lexer"
    "github.com/doublecloud/transfer/pkg/util/token_regexp"
    "github.com/doublecloud/transfer/pkg/util/token_regexp/op"
)

func ContractRepeated(text, prefix, token, suffix string) (string, bool) {
    pattern := []any{prefix, op.CapturingGroup(op.Plus(token)), suffix}
    matches := token_regexp.NewTokenRegexp(pattern).FindAll(clickhouse_lexer.StringToTokens(text))
    if matches.Size() == 0 {
        return "", false
    }
    return matches.Index(0).CapturingGroups().GroupToText(text, 0), true
}
"""

_REPEAT_TEST = r"""
func TestContractRepeated(t *testing.T) {
    capture, ok := ddl.ContractRepeated("before start item  item end after", "start", "item", "end")
    require.True(t, ok)
    require.Equal(t, "item  item", capture)
    capture, ok = ddl.ContractRepeated("start end", "start", "item", "end")
    require.False(t, ok)
    require.Empty(t, capture)
}
"""

_NESTED = """Expose ContractDeclaration(text, keyword string) []string.
Match the keyword, an identifier, and a balanced braced body. Return the
declaration after the keyword and then the name, in that order. Return no
captures for malformed input. Also expose ContractOptional(text, prefix, token,
suffix string) bool for zero or more tokens between prefix and suffix."""

_NESTED_REFERENCE = r"""
func ContractDeclaration(text, keyword string) []string {
    pattern := []any{keyword, op.CapturingGroup(op.CapturingGroup(op.AnyToken()), op.MatchCurlyBraces())}
    matches := token_regexp.NewTokenRegexp(pattern).FindAll(clickhouse_lexer.StringToTokens(text))
    if matches.Size() == 0 {
        return nil
    }
    groups := matches.Index(0).CapturingGroups()
    return []string{groups.GroupToText(text, 0), groups.GroupToText(text, 1)}
}

func ContractOptional(text, prefix, token, suffix string) bool {
    pattern := []any{prefix, op.Star(token), suffix}
    return token_regexp.NewTokenRegexp(pattern).FindAll(clickhouse_lexer.StringToTokens(text)).Size() != 0
}
"""

_NESTED_TEST = r"""
func TestContractNested(t *testing.T) {
    for _, body := range []string{"{ string name }", "{ group { string name } }"} {
        declaration := "User " + body
        require.Equal(t, []string{declaration, "User"}, ddl.ContractDeclaration("message "+declaration, "message"))
    }
    require.Empty(t, ddl.ContractDeclaration("message User { group { name }", "message"))
    require.True(t, ddl.ContractOptional("a c", "a", "b", "c"))
    require.True(t, ddl.ContractOptional("a b b c", "a", "b", "c"))
    require.False(t, ddl.ContractOptional("a z c", "a", "b", "c"))
}
"""


def contract(number):
    call = _DDL
    tests = _TESTS
    adapter = ""
    if number >= 2:
        tests += _UNICODE
    if number >= 3:
        call += "\n" + _REPEAT
        adapter = _REFERENCE
        tests += _REPEAT_TEST
    if number == 4:
        call += "\n" + _NESTED
        adapter += _NESTED_REFERENCE
        tests += _NESTED_TEST
    return call, adapter, tests
