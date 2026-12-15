package offsetdedup

import (
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

// Index zero identifies the first row. It says nothing about the last row.
// This stronger contract conflicts with the historical immediate replay ACK.
func TestReplayZeroIndexTailFailure(t *testing.T) {
	saved := Position{Offset: 7, Index: 0}
	dedup := newDedup(t, &offsetStoreStub{lastPosition: &saved}, &sinkStub{pushErr: errSentinel})
	first := makeItems(testTableID, []Position{saved})
	tail := makeItems(testTableID, []Position{{Offset: 7, Index: 1}})
	dedup.AsyncV2Push(t.Context(), dedup.ackCh, first)
	dedup.AsyncV2Push(t.Context(), dedup.ackCh, tail)

	select {
	case ack := <-dedup.ackCh:
		require.ErrorIs(t, ack.GetError(), errSentinel, "an incomplete offset was acknowledged before its tail failed")
	case <-time.After(time.Second):
		t.Fatal("missing failure for the second row")
	}
}
