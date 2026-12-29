"""Retry and schema selection with independently injected failures."""


def contract(number):
    interface = """In reader_error provide func DiagnosticRead(ctx context.Context, kind string,
attempt func() error) error and func DiagnosticNextSample(kind string, cause error) bool.
The kinds are "data", "transport", "sink", "config", "no-files". Use normal reader error handling
with the continue-on-unparsed policy. DiagnosticRead runs the delivery callback, allowing at most
one immediate retry for transport or sink errors. Return the final error and preserve its cause
except for "no-files", which represents an empty listing. Honor cancellation before calling the callback.
DiagnosticRead reports the classified error before the caller decides whether to continue.
Return a data error even when the caller can skip the bad record. An empty listing also returns
an error. DiagnosticNextSample permits skipping only a bad data sample during schema inference."""
    adapter = r"""package reader_error

import (
	"context"

	"github.com/cenkalti/backoff/v4"
	model "github.com/transferia/transferia/pkg/providers/s3/model"
)

func diagnosticError(kind string, cause error) ReaderError {
	if cause == nil {
		return nil
	}
	switch kind {
	case "data":
		return NewReaderErrorDataRecord("read", "input.csv", 2, cause)
	case "transport":
		return NewReaderErrorTransport("read", "input.csv", cause)
	case "sink":
		return NewReaderErrorSink("push", "input.csv", cause)
	case "no-files":
		return NewReaderErrorNoFiles("list", "input")
	default:
		return NewReaderErrorConfig("read", cause)
	}
}

func DiagnosticRead(ctx context.Context, kind string, attempt func() error) error {
	retry := backoff.WithMaxRetries(&backoff.ZeroBackOff{}, 1)
	return RunWithContractorRetry(ctx, model.UnparsedPolicyContinue, ContractorPhaseRead, retry,
		func() ReaderError { return diagnosticError(kind, attempt()) })
}

func DiagnosticNextSample(kind string, cause error) bool {
	return SchemaSampleErrorMayFallThroughToNextFile(model.UnparsedPolicyContinue, diagnosticError(kind, cause))
}
"""
    tests = r"""package reader_error_test

import (
	"context"
	"errors"
	"testing"

	reader "$MODULE"
	"github.com/stretchr/testify/require"
)

func TestContractClassification(t *testing.T) {
	failure := errors.New("bad input")
	for _, kind := range []string{"data", "transport", "sink", "config", "no-files"} {
		t.Run(kind, func(t *testing.T) {
			require.Equal(t, kind == "data", reader.DiagnosticNextSample(kind, failure))
			calls := 0
			err := reader.DiagnosticRead(t.Context(), kind, func() error {
				calls++
				if calls > 1 {
					return nil
				}
				return failure
			})
			if kind == "sink" || kind == "transport" {
				require.NoError(t, err)
				require.Equal(t, 2, calls)
			} else {
				require.Error(t, err)
				require.Equal(t, 1, calls)
				if kind != "no-files" {
					require.ErrorIs(t, err, failure)
				}
			}
		})
	}
}

func TestContractRetryLimit(t *testing.T) {
	causes := []error{errors.New("first"), errors.New("second")}
	calls := 0
	err := reader.DiagnosticRead(t.Context(), "transport", func() error {
		calls++
		return causes[calls-1]
	})
	require.Equal(t, 2, calls)
	require.ErrorIs(t, err, causes[1])

	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	err = reader.DiagnosticRead(ctx, "transport", func() error {
		t.Fatal("called after cancellation")
		return nil
	})
	require.ErrorIs(t, err, context.Canceled)
}
"""
    return interface, adapter, tests
