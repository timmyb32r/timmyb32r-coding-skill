"""Interpret official grade receipts consistently across reports."""


def official_counts(grade):
    if grade["status"] != "tested":
        return None
    passed, total = grade["passed"], grade["total"]
    skipped = grade.get("skipped", 0)
    if any(type(value) is not int for value in (passed, total, skipped)) or not 0 <= passed <= total or total <= 0 or skipped < 0:
        raise ValueError("Invalid count in official test receipt")
    return passed, total


def is_green(grade):
    counts = official_counts(grade)
    return counts is not None and counts[0] == counts[1] and not grade.get("skipped", 0) and grade.get("suite_ok", True) is True
