#include "Hike.h"

#include <type_traits>
#include <utility>
#include <vector>

using Stops = std::vector<int>;

// Inspect the return types without dereferencing any potentially dangling
// result.
static_assert(std::is_same_v<decltype(std::declval<const Hike&>().GetStops()),
                             const Stops&>,
              "K2: borrow from a stable owner");
static_assert(
    std::is_same_v<decltype(std::declval<Hike&>().GetStops()), const Stops&>,
    "K2: borrow from a mutable owner");
static_assert(
    std::is_same_v<
        std::remove_cv_t<decltype(std::declval<Hike&&>().GetStops())>, Stops>,
    "K3: own the stops of a temporary");
static_assert(
    std::is_same_v<
        std::remove_cv_t<decltype(std::declval<const Hike&&>().GetStops())>,
        Stops>,
    "K3: own the stops of a const temporary");

int main() {
    const Stops vec_expected{7, 3, 7};
    const Hike hike(vec_expected);
    if (hike.GetStops() != vec_expected) {
        return 1;
    }

    Stops vec_result{2, 4};
    hike.AppendStops(vec_result);
    if (vec_result != Stops{2, 4, 7, 3, 7} || hike.GetStops() != vec_expected) {
        return 2;
    }

    Hike(Stops{}).AppendStops(vec_result);
    if (vec_result != Stops{2, 4, 7, 3, 7}) {
        return 3;
    }
    const auto vec_snapshot = Hike(vec_expected).GetStops();
    return vec_snapshot == vec_expected ? 0 : 4;
}
