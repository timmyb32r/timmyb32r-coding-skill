package main

import (
	"bytes"
	"testing"
)

func TestDefaultJSON(t *testing.T) {
	var out bytes.Buffer
	if code := export([]string{"export", "--id", "7"}, &out); code != 0 || out.String() != "{\"id\":7}\n" {
		t.Fatalf("exit %d, stdout %q", code, out.String())
	}
}

func TestYAML(t *testing.T) {
	var out bytes.Buffer
	if code := export([]string{"export", "--id", "7", "--format", "yaml"}, &out); code != 0 || out.String() != "id: 7\n" {
		t.Fatalf("exit %d, stdout %q", code, out.String())
	}
}

func TestInvalidFormat(t *testing.T) {
	var out bytes.Buffer
	if code := export([]string{"export", "--id", "9", "--format", "csv"}, &out); code != 2 || out.Len() != 0 {
		t.Fatalf("exit %d, stdout %q", code, out.String())
	}
}
