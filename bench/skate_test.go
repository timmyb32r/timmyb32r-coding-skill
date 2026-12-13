package rink

import (
	"slices"
	"testing"
)

func TestSkateBook(t *testing.T) {
	book := NewSkateBook()
	expect := func(id string, expected []int) {
		t.Helper()
		actual, present := book.Sizes(id)
		if !present || !slices.Equal(actual, expected) {
			t.Fatalf("Sizes(%q) = %v, %t; expected %v, true", id, actual, present, expected)
		}
	}

	if _, present := book.Sizes("unknown"); present {
		t.Fatal("unknown id reported as present")
	}
	book.Put("blue", []int{29, 33})
	book.Put("red", []int{31})
	book.Put("blue", []int{35, 38, 35})
	expect("blue", []int{35, 38, 35})
	expect("red", []int{31})

	// Empty inventory and an unknown id require different answers.
	book.Put("blue", nil)
	book.Put("green", []int{})
	expect("blue", nil)
	expect("green", nil)
	if _, present := book.Sizes("unknown"); present {
		t.Fatal("empty inventory confused with an unknown id")
	}

	original := []int{30, 34, 32}
	book.Put("red", original)
	original[0] = 45
	expect("red", []int{30, 34, 32})

	delivered, _ := book.Sizes("red")
	delivered[1] = 40
	expect("red", []int{30, 34, 32})
}
