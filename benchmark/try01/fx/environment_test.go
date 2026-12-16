package jobs_test

import (
	"testing"

	"go.uber.org/fx"
)

func TestEnvironment(t *testing.T) {
	if err := fx.New(fx.NopLogger).Err(); err != nil {
		t.Fatal(err)
	}
}
