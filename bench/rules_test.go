package rules

import (
	"bytes"
	"encoding/json"
	"io"
	"slices"
	"strings"
	"testing"
)

// INSERT G42

func TestG42ReadingStream(t *testing.T) {
	values := []string{"9007199254740993", "[[0.1234567890123456789,9007199254740993]]"}
	decoder := newReadingDecoder(strings.NewReader(strings.Join(values, "\n")))
	for _, expected := range values {
		var reading any
		if err := decoder.Decode(&reading); err != nil {
			t.Fatal(err)
		}
		actual, err := json.Marshal(reading)
		if err != nil {
			t.Fatal(err)
		}
		if string(actual) != expected {
			t.Errorf("decoded and encoded %s as %s", expected, actual)
		}
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		t.Errorf("expected end of stream, got %v", err)
	}
}

func TestOusterhout23Palette(t *testing.T) {
	type Settings struct{ Palette []string }
	settings := &Settings{Palette: []string{"red", "green"}}
	var chartSettings, legendSettings *Settings
	drawChart := func(input *Settings) { chartSettings = input }
	drawLegend := func(input *Settings) { legendSettings = input }

	// INSERT OUSTERHOUT23

	if chartSettings != &draft || legendSettings != &draft {
		t.Fatal("chart and legend must use the same prepared settings")
	}
	if !slices.Equal(draft.Palette, []string{"blue", "green"}) {
		t.Fatalf("unexpected draft palette: %v", draft.Palette)
	}
	draft.Palette[1] = "yellow"
	if !slices.Equal(settings.Palette, []string{"red", "green"}) {
		t.Errorf("changed original palette: %v", settings.Palette)
	}
}

func TestG34CoverCopy(t *testing.T) {
	for _, cover := range [][]byte{nil, {}, {1, 2}} {
		// INSERT G34

		if (coverCopy == nil) != (cover == nil) || !bytes.Equal(coverCopy, cover) {
			t.Fatalf("copy of %#v = %#v", cover, coverCopy)
		}
		if len(coverCopy) > 0 {
			coverCopy[0] = 3
			if cover[0] != 1 {
				t.Errorf("changed original cover: %v", cover)
			}
		}
	}
}
