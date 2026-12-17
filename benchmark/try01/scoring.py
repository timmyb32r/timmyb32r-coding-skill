"""All percentages are calculated before rounding. Diagnostics never add points."""

from statistics import mean

WEIGHTS = {
    "correctness": 30,
    "evolution": 25,
    "architecture": 15,
    "readability": 10,
    "reliability": 10,
    "tests": 10,
}
ALTERNATIVES = {
    "default": WEIGHTS,
    "design": {**WEIGHTS, "architecture": 25, "correctness": 25, "evolution": 20},
    "behavior": {**WEIGHTS, "correctness": 40, "architecture": 10, "readability": 5},
}


def percentage(groups):
    if not groups or any(type(value) is not bool for value in groups.values()):
        raise ValueError("Missing or invalid functional checks")
    return 100 * sum(groups.values()) / len(groups)


def total(metrics, *, compiled, startup_fatal=False, weights=WEIGHTS):
    active = {key: weight for key, weight in weights.items() if metrics.get(key) is not None}
    weighted = sum(metrics[key] * weight for key, weight in active.items()) / sum(active.values())
    if not compiled:
        return 0
    if metrics["correctness"] < 50 or startup_fatal:
        return min(49, weighted)
    return weighted


def score(grades, review, weights=WEIGHTS):
    def quality(*names):
        scores = [review[name]["score"] for name in names]
        if any(type(s) is not int or s not in range(5) for s in scores):
            raise ValueError("Invalid review")
        return 25 * mean(scores)

    groups = grades["first"]
    correctness = percentage(groups)
    evolution = None
    if "new" in grades:
        if groups.keys() != grades["retained"].keys():
            raise ValueError("Handoff suite changed")
        evolution = (2 * percentage(grades["new"]) + percentage(grades["retained"])) / 3
    metrics = {
        "correctness": correctness,
        "evolution": evolution,
        "architecture": quality("boundaries", "contracts", "proportionality"),
        "readability": quality("comprehension", "naming"),
        "reliability": quality("reliability"),
        "tests": quality("tests") if grades["selftest"] else 0,
    }
    startup_fatal = grades.get("startup_fatal", False) or (
        groups.get("startup") is False and groups.get("lifecycle") is False
    )
    return {
        **metrics,
        "total": total(metrics, compiled=grades["compiled"], startup_fatal=startup_fatal, weights=weights),
    }
