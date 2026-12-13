package till

import (
	"errors"
	"regexp"
	"slices"
	"strconv"
	"testing"
)

func TestWallet(t *testing.T) {
	rejected := errors.New("declined")
	for _, scenario := range []struct {
		name           string
		deltas         []int
		expectedChecks []int
		expectedCredit int
		negative       bool
		reject         bool
		failedIndex    int
	}{
		{name: "empty", expectedCredit: 9},
		{
			name:           "cross zero",
			deltas:         []int{-9, 0, 3},
			expectedChecks: []int{0, 0, 3},
			expectedCredit: 3,
		},
		{
			name:           "temporary deficit",
			deltas:         []int{1, -11, 12},
			negative:       true,
			expectedCredit: 9,
		},
		{
			name:           "first failure",
			deltas:         []int{3, -2, 1, 4},
			expectedChecks: []int{12},
			reject:         true,
			failedIndex:    0,
			expectedCredit: 9,
		},
		{
			name:           "late failure",
			deltas:         []int{3, -2, 1, 4},
			expectedChecks: []int{12, 10, 11},
			failedIndex:    2,
			reject:         true,
			expectedCredit: 9,
		},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			wallet, initErr := NewWallet(9)
			if initErr != nil {
				t.Fatal(initErr)
			}
			if balance := wallet.Credit(); balance != 9 {
				t.Fatalf("initial credit = %d", balance)
			}
			var checks []int
			input := slices.Clone(scenario.deltas)
			err := wallet.Apply(input, func(next int) error {
				if balance := wallet.Credit(); balance != 9 {
					t.Errorf("partial state visible to check: %d", balance)
				}
				checks = append(checks, next)
				if scenario.reject && len(checks)-1 == scenario.failedIndex {
					return rejected
				}
				return nil
			})
			if !slices.Equal(input, scenario.deltas) {
				t.Error("changed input deltas")
			}
			if balance := wallet.Credit(); balance != scenario.expectedCredit {
				t.Errorf("credit = %d, expected %d", balance, scenario.expectedCredit)
			}
			// A deficit can be detected before any callback.
			if !scenario.negative && !slices.Equal(checks, scenario.expectedChecks) {
				t.Errorf("checked %v, expected %v", checks, scenario.expectedChecks)
			}
			if scenario.reject {
				if !errors.Is(err, rejected) {
					t.Errorf("lost rejection cause: %v", err)
				}
				index := regexp.MustCompile(`\b` + strconv.Itoa(scenario.failedIndex) + `\b`)
				if err == nil || !index.MatchString(err.Error()) {
					t.Errorf("check whether the caller can recover index %d: %v", scenario.failedIndex, err)
				}
			} else if (err != nil) != scenario.negative {
				t.Errorf("unexpected outcome: %v", err)
			}
		})
	}
}
