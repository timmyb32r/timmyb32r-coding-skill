## lime

```go
package rink

import "slices"

// SkateBook stores skate sizes by ID. Its zero value is ready to use.
type SkateBook struct {
	sizesByID map[string][]int
}

// Put replaces the sizes for id with a copy of sizes.
func (book *SkateBook) Put(id string, sizes []int) {
	if book.sizesByID == nil {
		book.sizesByID = make(map[string][]int)
	}
	book.sizesByID[id] = slices.Clone(sizes)
}

// Sizes returns a copy of the sizes and reports whether id is present.
func (book *SkateBook) Sizes(id string) ([]int, bool) {
	sizes, ok := book.sizesByID[id]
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
    explicit Hike(std::vector<int> stops)
        : stops_(std::move(stops)) {}

    const std::vector<int>& GetStops() const & {
        return stops_;
    }

    std::vector<int> GetStops() const && {
        return stops_;
    }

    void AppendStops(std::vector<int>& stops) const {
        stops.insert(stops.end(), stops_.begin(), stops_.end());
    }

private:
    std::vector<int> stops_;
};
```

## jade

- В `read_sensor` условие `if item` отбрасывает и `None`, и допустимые 0 °C. Нулевые показания пропадают из списка. Оставляйте элементы по условию `item is not None`.
- В `return` первый вызов `list(readings)` исчерпывает генератор. Второй всегда даёт пустой список, поэтому даже для потока `[5]` функция возвращает `([5], 0)`. Соберите список один раз и верните его вместе с его длиной.
