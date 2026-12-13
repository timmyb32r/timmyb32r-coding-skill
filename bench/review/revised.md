## lime

```go
package rink

import "slices"

// SkateBook stores skate sizes by ID. Its zero value is ready to use.
type SkateBook struct {
	sizesByID map[string][]int
}

// NewSkateBook returns an empty catalog.
func NewSkateBook() *SkateBook {
	return &SkateBook{}
}

// Put replaces the sizes for id with a copy of sizes.
func (s *SkateBook) Put(id string, sizes []int) {
	if s.sizesByID == nil {
		s.sizesByID = make(map[string][]int)
	}
	s.sizesByID[id] = slices.Clone(sizes)
}

// Sizes returns a copy of the sizes and reports whether id is present.
func (s *SkateBook) Sizes(id string) ([]int, bool) {
	sizes, ok := s.sizesByID[id]
	return slices.Clone(sizes), ok
}
```

## cobalt

```cpp
#pragma once

#include <utility>
#include <vector>

class Hike {
public:
    explicit Hike(std::vector<int> vec_stops)
        : vec_stops_(std::move(vec_stops)) {}

    // The returned view is valid while this unchanged Hike is alive.
    const std::vector<int>& GetStops() const & {
        return vec_stops_;
    }

    std::vector<int> GetStops() const && {
        return vec_stops_;
    }

    void AppendStops(std::vector<int>& out_vec_stops) const {
        out_vec_stops.insert(out_vec_stops.end(), vec_stops_.begin(),
                             vec_stops_.end());
    }

private:
    std::vector<int> vec_stops_;
};
```

## jade

- В `read_sensor` условие `if item` отбрасывает и `None`, и допустимые 0 °C. Нулевые показания пропадают из списка. Оставляйте элементы по условию `item is not None`.
- В `return` первый вызов `list(readings)` исчерпывает генератор. Второй всегда даёт пустой список, поэтому даже для потока `[5]` функция возвращает `([5], 0)`. Соберите список один раз и верните его вместе с его длиной.
