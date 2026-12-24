"""Prospective whole-family sensitivity on separately registered calibration summaries."""

from random import Random

import gate_inputs


def estimate(families, size, minimums, components, *, draws=1000, seed=82431):
    """Simulate both the paired numerical criterion and the registered readiness criteria."""
    if not isinstance(families, list) or not families or type(size) is not int or size < 2:
        raise ValueError("A prospective design needs calibrated families and a target family count")
    for family in families:
        for field in ("red", "green", "gained", "lost", "false_blocking"):
            if type(family.get(field)) is not int or family[field] < 0:
                raise ValueError("Invalid calibrated family count")
        if (family["gained"] + family["lost"] > family["red"] or
                type(family.get("complete")) is not bool or not isinstance(family.get("green_by_component"), dict)):
            raise ValueError("Invalid calibrated family comparison")
        if any(type(family["green_by_component"].get(component)) is not int
               or not 0 <= family["green_by_component"][component] <= family["green"]
               for component in components):
            raise ValueError("Invalid calibrated component control")

    def effect(selected):
        red = sum(family["red"] for family in selected)
        return (sum(family["gained"] - family["lost"] for family in selected) / red) if red else None

    random = Random(seed)
    passing, numeric = 0, 0
    for _ in range(draws):
        selected = random.choices(families, k=size)
        point = effect(selected)
        if point is None or point < .15:
            continue
        samples = sorted(value for _ in range(draws)
                         if (value := effect(random.choices(selected, k=size))) is not None)
        if not samples or samples[int(.025 * (len(samples) - 1))] <= 0:
            continue
        numeric += 1
        if (sum(family["red"] > 0 for family in selected) >= minimums["minimum_red_families"]
                and sum(family["red"] for family in selected) >= minimums["minimum_red_drafts"]
                and sum(family["green"] for family in selected) >= minimums["minimum_green_drafts"]
                and all(sum(family["green_by_component"][component] for family in selected)
                        >= minimums.get("minimum_green_by_key", {}).get(component, minimums["minimum_green_per_component"])
                        for component in components)
                and all(sum(family["green_by_component"][component] > 0 for family in selected)
                        >= minimums.get("minimum_green_families_by_key", {}).get(component,
                            minimums.get("minimum_green_families_per_component", 0)) for component in components)
                and all(family["complete"] and not family["false_blocking"] for family in selected)):
            passing += 1
    return {"draws": draws, "seed": seed, "numeric_probability": numeric / draws,
            "joint_probability": passing / draws}


def validate(descriptor, components):
    power = descriptor["power_registration"]
    design = power.get("prospective")
    if not isinstance(design, dict) or not isinstance(design.get("separate_calibration"), dict):
        raise ValueError("Sixth-round adequate power needs a pinned prospective family design")
    threshold = design.get("minimum_joint_probability")
    if type(threshold) not in (int, float) or not 0 < threshold <= 1:
        raise ValueError("Prospective design needs a registered acceptance probability")
    calibration = gate_inputs.load_registered(design["separate_calibration"])
    result = estimate(calibration, len(descriptor["independent_families"]), power, components)
    if design.get("result") != result or result["joint_probability"] < threshold:
        raise ValueError("Registered power calculation does not meet its prospective criterion")
