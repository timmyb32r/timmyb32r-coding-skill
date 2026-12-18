"""Select detailed engineering rules before generation, without hidden test data."""

import json
from pathlib import Path


LIMIT = 4


def applicable_rules(catalog, language):
    groups = json.loads(Path(catalog).read_text())
    return {rule for group in groups if group['language'] in ('pseudo', language)
            for rule in group['ids'] if not rule.startswith('UI')}


def selected_details(plan, rules, applicable):
    chosen = [rule for rule in dict.fromkeys(plan['requested_rules']) if rule in applicable and rule in rules][:LIMIT]
    fallback = not chosen
    if fallback and 'D51' in applicable and 'D51' in rules:
        chosen = ['D51']
    return chosen, [f'{rule} {rules[rule]["A"]}' for rule in chosen], fallback


def prompt(profile, task, material):
    # The author will receive the complete current workspace later. The preflight
    # needs the public contract and file inventory, not hidden grader evidence.
    return ('Before implementation, identify the most important explicit public guarantees, '
            'constraints and concrete behavior checks. Do not write code or guess hidden tests. '
            'Choose up to four relevant detailed rule IDs from the Index, including at least one '
            'when the profile contains applicable rules. Prefer general rules or the task language. '
            'Return a short list of independently checkable contracts and the rule IDs.\n'
            f'<engineering_guidance>{profile}</engineering_guidance>\n'
            f'<language>{task["lang"]}</language>\n'
            '<public_task>' + json.dumps({'requirement': material['requirement'], 'files': sorted(material['files'])}, ensure_ascii=False) + '</public_task>')


def augment(base, plan, details):
    result = base + '\n<preflight_contracts>' + json.dumps(plan['checks'][:6], ensure_ascii=False) + '</preflight_contracts>'
    if details:
        result += '\n<selected_rule_details>' + '\n'.join(details) + '</selected_rule_details>'
    return result + '\nImplement the task using the public contract. Return an empty requested_rules array.'
