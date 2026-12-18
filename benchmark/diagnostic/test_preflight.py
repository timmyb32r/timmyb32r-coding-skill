from pathlib import Path
import unittest
import preflight


class PreflightTest(unittest.TestCase):
    def test_select_only_applicable_rules_and_fallback(self):
        rules = {'D51': {'A': 'test'}, 'D74': {'A': 'cardinality'}, 'G01': {'A': 'Go files'}}
        plan = {'checks': ['check'], 'requested_rules': ['D74', 'G01', 'D74', 'missing']}
        self.assertEqual(preflight.selected_details(plan, rules, {'D51','D74'}), (['D74'], ['D74 cardinality'], False))
        self.assertEqual(preflight.selected_details({'checks': [], 'requested_rules': []}, rules, {'D51'}), (['D51'], ['D51 test'], True))

    def test_planner_cannot_see_previous_candidate_contents_or_hidden_evidence(self):
        prompt = preflight.prompt('Index', {'lang': 'python'}, {'requirement': 'public task', 'files': {'solution.py': 'private code'}, 'official': 'hidden'})
        self.assertIn('solution.py', prompt)
        self.assertNotIn('private code', prompt)
        self.assertNotIn('hidden"', prompt)
        plan = {'checks': ['check'], 'requested_rules': ['D51']}
        control = preflight.augment('author', plan, [])
        details = preflight.augment('author', plan, ['D51 test'])
        self.assertIn('<preflight_contracts>["check"]</preflight_contracts>', control)
        self.assertNotIn('D51 test', control)
        self.assertIn('D51 test', details)

    def test_catalog_general_and_language_rules_only(self):
        chosen = preflight.applicable_rules(Path(__file__).resolve().parents[2] / 'tools/catalog.json', 'python')
        self.assertIn('D51', chosen)
        self.assertIn('P01', chosen)
        self.assertNotIn('G01', chosen)
        self.assertNotIn('UI01', chosen)


if __name__ == '__main__':
    unittest.main()
