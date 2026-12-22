"""Two independent finite-program domains with exact, enumerative oracles."""
from itertools import product


PRICE_PROGRAMS = tuple(product(("mass", "volume"), (-2, 0, 1, 3), (-1, 0, 4)))
FILTER_PROGRAMS = (
    ("below", -2), ("below", 0), ("below", 4), ("above", -2),
    ("above", 0), ("above", 4), ("different_previous", 0),
    ("different_next", 0), ("first", 0), ("last", 0),
)

PRICE_REQUIREMENT = """Implement solution.py functions infer_prices(samples) and
price(program, row). A row maps mass and volume to integers. A program is a
(field, factor, offset) tuple, field is mass or volume, factor is one of
-2, 0, 1, 3, offset is one of -1, 0, 4. price computes factor * row[field] +
offset. Samples is a list of (row, observed_price) pairs. infer_prices returns
the sorted list of every allowed program matching all samples exactly, including
an empty list if no program matches. Even if two programs agree on the samples,
both must be returned. An empty sample list matches every program. Neither
function mutates inputs."""
FILTER_REQUIREMENT = """Implement solution.py functions infer_filters(samples)
and select(program, values). values is a list of integers; return increasing
indices (starting from zero) selected by the program. A program is a two-element
tuple (kind, parameter). For below/above, parameter is one of -2, 0, 4 and values
must be strictly below/above it. For different_previous and different_next,
parameter is 0 and a row matches only if the corresponding neighbor exists
and its value differs. first and last, with parameter 0, select the first or
last element if it exists. These ten tuples are the complete grammar.
Samples is a list of (values, observed_indices) pairs. infer_filters returns
all allowed programs matching all samples in sorted tuple order; empty
samples match every program, inconsistent samples match none. No mutation."""


def price(program, row):
    field, factor, offset = program
    return factor * row[field] + offset


def infer_prices(samples):
    return sorted(program for program in PRICE_PROGRAMS
                  if all(price(program, row) == expected
                         for row, expected in samples))


def select(program, values):
    kind, parameter = program
    if kind == "below":
        return [i for i, value in enumerate(values) if value < parameter]
    if kind == "above":
        return [i for i, value in enumerate(values) if value > parameter]
    if kind == "different_previous":
        return [i for i in range(1, len(values)) if values[i] != values[i-1]]
    if kind == "different_next":
        return [i for i in range(len(values)-1) if values[i] != values[i+1]]
    if kind == "first":
        return [0] if values else []
    if kind == "last":
        return [len(values)-1] if values else []
    raise ValueError(program)


def infer_filters(samples):
    return sorted(program for program in FILTER_PROGRAMS
                  if all(select(program, values) == expected
                         for values, expected in samples))


def check(expr, expected):
    return f"actual = {expr}\nassert actual == {expected!r}, (actual, {expected!r})"


def price_case(rng):
    program = rng.choice(PRICE_PROGRAMS)
    shared = rng.randrange(-8, 8)
    ambiguous_rows = [{"mass": v, "volume": v} for v in (shared, shared+2)]
    distinct_rows = [{"mass": shared, "volume": shared+7},
                     {"mass": shared+3, "volume": shared-1}]
    samples = [(row, price(program, row)) for row in ambiguous_rows]
    identified = samples + [(row, price(program, row)) for row in distinct_rows]
    fresh = {"mass": rng.randrange(30, 70), "volume": rng.randrange(-70, -30)}
    return "\n".join((
        check(f"infer_prices({samples!r})", infer_prices(samples)),
        check(f"infer_prices({identified!r})", infer_prices(identified)),
        check(f"price({program!r}, {fresh!r})", price(program, fresh)),
    ))


def filter_case(rng):
    program = rng.choice(FILTER_PROGRAMS)
    v = rng.randrange(-3, 5)
    short = [v, v]
    full = [v, v, v+1, v-2, v-2, v+3]
    samples = [(short, select(program, short))]
    expanded = samples + [(full, select(program, full)), ([], [])]
    fresh = [rng.randrange(-9, 10) for _ in range(11)]
    return "\n".join((
        check(f"infer_filters({samples!r})", infer_filters(samples)),
        check(f"infer_filters({expanded!r})", infer_filters(expanded)),
        check(f"select({program!r}, {fresh!r})", select(program, fresh)),
    ))


GENERATORS = {"infer-price-program": price_case, "infer-filter-program": filter_case}
TASKS = (
    {"id": "infer-price-program", "stages": [{
        "requirement": PRICE_REQUIREMENT,
        "checks": [check("infer_prices([])", sorted(PRICE_PROGRAMS)),
                   check("infer_prices([({'mass': 1, 'volume': 1}, 900)])", []),
                   check("infer_prices([({'mass': 7, 'volume': 7}, 21)])",
                         infer_prices([({"mass": 7, "volume": 7}, 21)])),
                   check("price(('volume', -2, 4), {'mass': 9, 'volume': -6})", 16)],
    }]},
    {"id": "infer-filter-program", "stages": [{
        "requirement": FILTER_REQUIREMENT,
        "checks": [check("infer_filters([])", sorted(FILTER_PROGRAMS)),
                   check("infer_filters([([], [0])])", []),
                   check("infer_filters([([5], [0])])", infer_filters([([5], [0])])),
                   check("select(('different_next', 0), [9, 9, 2, 2, 5])", [1, 3]),
                   check("select(('different_previous', 0), [9, 9, 2, 2, 5])", [2, 4])],
    }]},
)
