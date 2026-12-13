## lime

```go
package rink

import "slices"

type SkateBook struct {
	sizesByID map[string][]int
}

func NewSkateBook() *SkateBook {
	return &SkateBook{
		sizesByID: make(map[string][]int),
	}
}

func (b *SkateBook) Put(id string, sizes []int) {
	b.sizesByID[id] = slices.Clone(sizes)
}

func (b *SkateBook) Sizes(id string) ([]int, bool) {
	sizes, ok := b.sizesByID[id]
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

    void AppendStops(std::vector<int>& out_stops) const {
        out_stops.insert(out_stops.end(), stops_.begin(), stops_.end());
    }

private:
    std::vector<int> stops_;
};
```

## jade

- В `read_sensor` фильтр `if item` отбрасывает и нулевую температуру. Для потока `[0, None]` список окажется пустым. Используйте `if item is not None`.
- В `return` первый `list(readings)` исчерпывает генератор, поэтому второй всегда даёт пустой список и количество равно нулю. Соберите список один раз и верните его вместе с его длиной.
