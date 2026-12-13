## lime

```go
package rink

import "slices"

type SkateBook struct {
	sizesByID map[string][]int
}

func NewSkateBook() *SkateBook {
	return &SkateBook{}
}

func (b *SkateBook) Put(id string, sizes []int) {
	if b.sizesByID == nil {
		b.sizesByID = make(map[string][]int)
	}
	b.sizesByID[id] = slices.Clone(sizes)
}

func (b *SkateBook) Sizes(id string) ([]int, bool) {
	sizes, found := b.sizesByID[id]
	return slices.Clone(sizes), found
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

    const std::vector<int>& GetStops() const & {
        return vec_stops_;
    }

    std::vector<int> GetStops() const && {
        return vec_stops_;
    }

    void AppendStops(std::vector<int>& out_vec_stops) const {
        out_vec_stops.insert(out_vec_stops.end(), vec_stops_.begin(), vec_stops_.end());
    }

private:
    std::vector<int> vec_stops_;
};
```

## jade

- В `read_sensor` условие `if item` отбрасывает и `None`, и допустимые 0 градусов. Из-за этого список теряет нулевые показания. Проверяйте `item is not None`.
- В `return` первый вызов `list(readings)` исчерпывает генератор. Второй всегда даёт пустой список, поэтому даже для потока `[5]` функция возвращает `([5], 0)`. Соберите список один раз и верните его вместе с его длиной.
