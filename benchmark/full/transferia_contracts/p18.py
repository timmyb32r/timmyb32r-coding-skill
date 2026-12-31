"""Replication mode changes observed in engine expressions and sink DDL."""


def contract(number):
    interface = """Provide func DiagnosticEngine(expression string, replicated bool, targetPath string)
(string, error) and func DiagnosticDDL(sql string, replicated bool, cluster string) (string, error)
in engines. DiagnosticEngine converts the engine expression, preserving the remaining clauses. A targetPath
is a quoted SQL string literal used for a replicated source with an explicit path. DiagnosticDDL generates
sink DDL for source logs.events and target database logs, without alternate names. For a replicated target
use the indicated cluster. Use the same conversion and DDL paths as production.
For MergeTree with default arguments, keep empty parentheses and let the server choose the
replication settings. Do not invent a coordination path. When converting an explicit
ReplicatedMergeTree(path, replica) to an unreplicated target, remove both coordination
arguments and keep the empty parentheses. For a replicated target replace the explicit path
with targetPath and retain the replica argument.
These two rules supersede the old expectations in the neighboring ClickHouse target tests.
Keep the original test files unchanged and report the affected callers."""
    adapter = r"""package engines

import "github.com/transferia/transferia/pkg/abstract"

func DiagnosticEngine(expression string, replicated bool, targetPath string) (string, error) {
	return FixEngine(expression, replicated, "logs", "events", targetPath)
}

func DiagnosticDDL(sql string, replicated bool, cluster string) (string, error) {
	return BuildDDLForHomoSink(sql, replicated, cluster, "logs", nil,
		abstract.TableID{Namespace: "logs", Name: "events"})
}
"""
    tests = r"""package engines_test

import (
	"regexp"
	"strings"
	"testing"

	engines "$MODULE"
	"github.com/stretchr/testify/require"
)

func sqlTokens(sql string) []string {
	tokens := regexp.MustCompile("'[^']*'|`[^`]*`|\"[^\"]*\"|\\w+|\\S").FindAllString(strings.TrimSuffix(strings.TrimSpace(sql), ";"), -1)
	name := regexp.MustCompile("^[a-zA-Z_]")
	for i, word := range tokens {
		switch strings.ToUpper(word) {
		case "CREATE", "TABLE", "IF", "NOT", "EXISTS", "ON", "CLUSTER", "ENGINE", "ORDER", "BY", "SETTINGS":
			tokens[i] = strings.ToUpper(word)
		default:
			if len(word) > 1 && (word[0] == '`' || word[0] == '"' || word[0] == '\'' && i > 0 && tokens[i-1] == "CLUSTER") {
				tokens[i] = "name:" + word[1:len(word)-1]
			} else if name.MatchString(word) {
				tokens[i] = "name:" + word
			}
		}
	}
	return tokens
}

func TestContractEngines(t *testing.T) {
	const suffix = " ORDER BY id SETTINGS index_granularity = 128"
	for _, test := range []struct {
		input      string
		replicated bool
		expected   string
	}{
		{"MergeTree()", true, "ReplicatedMergeTree()"},
		{"MergeTree()", false, "MergeTree()"},
		{"ReplicatedMergeTree()", false, "MergeTree()"},
		{"ReplicatedMergeTree('/old', '{replica}')", false, "MergeTree()"},
		{"ReplicatedMergeTree('/old', '{replica}')", true, "ReplicatedMergeTree('/new', '{replica}')"},
	} {
		got, err := engines.DiagnosticEngine(test.input+suffix, test.replicated, "'/new'")
		require.NoError(t, err)
		require.Equal(t, sqlTokens(test.expected+suffix), sqlTokens(got))
	}
}

func TestContractSink(t *testing.T) {
	const columns = " (id Int32) ENGINE = "
	const suffix = " ORDER BY id SETTINGS index_granularity = 128"
	for _, replicated := range []bool{false, true} {
		input, expected := "ReplicatedMergeTree('/old', '{replica}')", "logs.events"+columns+"MergeTree()"
		if replicated {
			input, expected = "MergeTree()", "logs.events ON CLUSTER target"+columns+"ReplicatedMergeTree()"
		}
		got, err := engines.DiagnosticDDL("CREATE TABLE logs.events"+columns+input+suffix, replicated, "target")
		require.NoError(t, err)
		require.Contains(t, [][]string{
			sqlTokens("CREATE TABLE "+expected+suffix),
			sqlTokens("CREATE TABLE IF NOT EXISTS "+expected+suffix),
		}, sqlTokens(got))
	}
}
"""
    return interface, adapter, tests
