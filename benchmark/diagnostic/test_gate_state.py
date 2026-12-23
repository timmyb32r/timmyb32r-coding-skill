import socket
import tempfile
import unittest
from pathlib import Path

import gate_state
import public_witness_driver


# Small public contract excerpts, with no benchmark files or implementations.
REQUIREMENTS = [
    gate_state._CANDIDATES, gate_state._LIMIT, gate_state._SKIP,
    gate_state._FAILURE, gate_state._BAD_LIMIT, gate_state._PARTIAL,
]


def execute(files, witness, labels):
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for path, code in files.items():
            (workspace / path).write_text(code)
        return public_witness_driver.run_witness(workspace, witness["code"], required_labels=labels)


class StateChecksTest(unittest.TestCase):
    def test_third_independent_contracts(self):
        original = [*REQUIREMENTS, gate_state._DETAIL, gate_state._LIST_ITEM]
        clarified = [*original, gate_state._IDENTITY, gate_state._PARTIAL_IDENTITY]
        self.assertEqual([], gate_state.propose_third(2, clarified))
        self.assertEqual(["third-state-media-canonical"],
                         [row["witness"]["id"] for row in gate_state.propose_third(3, original)])
        self.assertEqual(["third-state-media-canonical", "third-state-media-named", "third-state-media-partial"],
                         [row["witness"]["id"] for row in gate_state.propose_third(3, clarified)])
        direct = gate_state.propose_third(5, [gate_state._LIST_ITEM, gate_state._DETAIL])
        self.assertEqual(["third-state-named-media-listing", "third-state-named-media-detail"],
                         [row["witness"]["id"] for row in direct])
        direct = gate_state.propose_third(4, [gate_state._LIST_IDENTITY, gate_state._LIST_VISUAL, gate_state._LIST_NAVIGATION])
        self.assertEqual([gate_state._LIST_NAVIGATION, gate_state._LIST_IDENTITY], [row["witness"]["requirement"] for row in direct])
        self.assertEqual("hypothesis", direct[1]["status"])
        self.assertTrue(all(row["improvement"] == "I2.media" for row in gate_state.propose_third(5, clarified)))

    def test_third_media_calibration(self):
        from gate_calibration_cases import validate
        import public_witness_bank
        requirements = [*REQUIREMENTS, gate_state._IDENTITY, gate_state._PARTIAL_IDENTITY,
                        gate_state._LIST_IDENTITY, gate_state._LIST_VISUAL, gate_state._LIST_NAVIGATION,
                        gate_state._DETAIL]
        for proposal in gate_state.propose_third(5, requirements):
            witness = proposal["witness"]
            labels = proposal["required_labels"]
            case = proposal["calibration"]
            public_witness_bank.validate_witness(witness, requirements)
            transfer = validate(case, set(labels))
            public_witness_bank.validate_witness(transfer["witness"], requirements)
            for variant in ("reference", "alternative"):
                with self.subTest(witness=witness["id"], variant=variant):
                    result = execute(case[variant], witness, labels)
                    self.assertEqual("ok", result["status"], result)
            with self.subTest(witness=witness["id"], variant="transfer"):
                result = execute(transfer["files"], transfer["witness"], transfer["required_labels"])
                self.assertEqual("ok", result["status"], result)
            for mutation in case["mutations"]:
                with self.subTest(witness=witness["id"], mutation=mutation["id"]):
                    result = execute(mutation["files"], witness, labels)
                    self.assertEqual("caught", result["status"], result)
                    self.assertEqual(mutation["fact"], result["fact"])

    def test_third_viewer_local_state_and_url_resolution(self):
        requirements = [gate_state._LIST_IDENTITY, gate_state._LIST_VISUAL, gate_state._LIST_NAVIGATION,
                        gate_state._DETAIL]
        navigation, listing, detail = gate_state.propose_third(5, requirements)

        noisy_clean = gate_state._third_list_files()["main.py"].replace(
            'self.send_response(200)', 'result += f"<footer>{port}</footer>".encode()\n        self.send_response(200)')
        result = execute({"main.py": noisy_clean}, listing["witness"], listing["required_labels"])
        self.assertEqual("ok", result["status"], result)
        nested = gate_state._third_list_files()["main.py"].replace(
            "<ul>", "<main><div>").replace("</ul>", "</div></main>").replace(
            "<li>", '<div class="record"><div class="inner">').replace(
            "</a><span>", "</a></div><span>").replace("</li>", "</div>")
        result = execute({"main.py": nested}, listing["witness"], listing["required_labels"])
        self.assertEqual("ok", result["status"], result)
        exact_stem = gate_state._third_list_files(readiness='(root / "media" / (name + ".mp4")).exists()')
        result = execute(exact_stem, listing["witness"], listing["required_labels"])
        self.assertEqual("state-distinction", result["fact"]["label"])

        hidden = {"main.py": gate_state._third_list_files()["main.py"].replace("<span>", "<span hidden>")}
        unlabelled = gate_state._list_files()
        for files in (hidden, unlabelled):
            result = execute(files, listing["witness"], listing["required_labels"])
            self.assertEqual("inconclusive", result["status"], result)
            self.assertIsNone(result["fact"])
            result = execute(files, navigation["witness"], navigation["required_labels"])
            self.assertEqual("ok", result["status"], result)

        alternate = navigation["calibration"]["alternative"]
        strict, _ = gate_state.propose_third(4, requirements + [gate_state._LIST_ITEM])
        result = execute(alternate, strict["witness"], strict["required_labels"])
        self.assertEqual("entry-link-ready", result["fact"]["label"])

        relative = gate_state._viewer_files(link='''f'<base href="/vault/{vault}/media/"><a href="{name}">Play</a>'.encode()''')
        result = execute(relative, detail["witness"], detail["required_labels"])
        self.assertEqual("ok", result["status"], result)
        unrelated = gate_state._viewer_files(link='''f'<script src="/vault/{vault}/media/{name}"></script>'.encode()''')
        result = execute(unrelated, detail["witness"], detail["required_labels"])
        self.assertEqual("inconclusive", result["status"], result)
        self.assertEqual(["detail-reference"], result["missing_labels"])

        optional_end = {"main.py": gate_state._third_list_files()["main.py"].replace("</li>", "").replace(
            '{category + "/" + name}', '{category + "/" + name}?view=local#entry')}
        result = execute(optional_end, strict["witness"], strict["required_labels"])
        self.assertEqual("ok", result["status"], result)

    def test_third_viewer_footer_script_and_embedded_media(self):
        requirements = [gate_state._LIST_IDENTITY, gate_state._LIST_VISUAL, gate_state._LIST_NAVIGATION,
                        gate_state._DETAIL]
        navigation, _, detail = gate_state.propose_third(5, requirements)
        strict, _ = gate_state.propose_third(4, requirements + [gate_state._LIST_ITEM])
        legacy = gate_state._named_media_listing()
        footer = gate_state._third_list_files()["main.py"].replace("<a href=", "<footer><a href=").replace(
            "</a>", "</a></footer>")
        for proposal in (navigation, strict, legacy):
            result = execute({"main.py": footer}, proposal["witness"], proposal["required_labels"])
            self.assertEqual("ok", result["status"], result)
        article = footer.replace("<ul>", "<section>").replace("</ul>", "</section>").replace(
            "<li>", "<article>").replace("</li>", "</article>")
        result = execute({"main.py": article}, navigation["witness"], navigation["required_labels"])
        self.assertEqual("ok", result["status"], result)

        dynamic = gate_state._third_list_files()["main.py"].replace(
            '<a href="{category + "/" + name}">{name}</a>',
            '<a data-target="{category + "/" + name}">{name}</a>').replace(
                'self.send_response(200)', 'result += b\'<script>document.querySelectorAll("a[data-target]").forEach(a => a.href = a.dataset.target)</script>\'\n        self.send_response(200)')
        result = execute({"main.py": dynamic}, navigation["witness"], navigation["required_labels"])
        self.assertEqual("inconclusive", result["status"], result)
        self.assertIsNone(result["fact"])

        for element in ('<iframe src="{name}"></iframe>', '<embed src="{name}">', '<object data="{name}"></object>'):
            with self.subTest(element=element):
                files = gate_state._viewer_files(link='f\'<base href="/vault/{vault}/media/">' + element + "'.encode()")
                result = execute(files, detail["witness"], detail["required_labels"])
                self.assertEqual("ok", result["status"], result)
        old_detail = gate_state._named_media_detail()
        self.assertNotEqual(old_detail["witness"]["code"], detail["witness"]["code"])
        result = execute(files, old_detail["witness"], old_detail["required_labels"])
        self.assertEqual("ok", result["status"], result)

    def test_named_media_detail_dynamic_playback(self):
        dynamic = '''f'<video id="player"></video><script>document.getElementById("player").src = "/vault/{vault}/media/{name}";</script>'.encode()'''
        script_only = '''f'<script src="/vault/{vault}/media/{name}"></script>'.encode()'''
        wrong_static = '''f'<video src="/vault/{vault}/media/wrong.mp4"></video>'.encode()'''
        nested_template = '''f'<template id="outer"><template><video src="/vault/{vault}/media/{name}"></video></template></template>'.encode()'''
        activated_template = nested_template.replace("</template>'.encode()", '</template><script>document.body.append(document.getElementById("outer").content.firstChild.content.cloneNode(true))</script>\'.encode()')
        for proposal in (gate_state._named_media_detail(), gate_state._third_media_detail()):
            for link in (dynamic, script_only, activated_template):
                with self.subTest(witness=proposal["witness"]["id"], link=link):
                    result = execute(gate_state._viewer_files(link=link), proposal["witness"], proposal["required_labels"])
                    self.assertEqual("inconclusive", result["status"], result)
                    self.assertEqual(["detail-reference"], result["missing_labels"])
                    self.assertIsNone(result["fact"])
            result = execute(gate_state._viewer_files(link=dynamic, content='b"wrong"'),
                             proposal["witness"], proposal["required_labels"])
            self.assertEqual("caught", result["status"], result)
            self.assertEqual("served-saved-bytes", result["fact"]["label"])
            for link in (wrong_static, nested_template):
                result = execute(gate_state._viewer_files(link=link), proposal["witness"], proposal["required_labels"])
                self.assertEqual("caught", result["status"], result)
                self.assertEqual("detail-reference", result["fact"]["label"])

    def test_scopes_and_ambiguous_names(self):
        self.assertIsInstance(gate_state.propose(2, REQUIREMENTS), str)
        self.assertIsInstance(gate_state.propose(3, [gate_state._CANDIDATES]), str)
        proposals = gate_state.propose(3, REQUIREMENTS)
        ready = [record["witness"]["id"] for record in proposals if "witness" in record]
        self.assertEqual(ready, ["state-media-limit", "state-media-skip-metadata", "state-media-recovery",
                                 "state-invalid-limit", "state-interrupted-download"])
        hypotheses = [record for record in proposals if record.get("status") == "hypothesis"]
        self.assertEqual([record["check"] for record in hypotheses], ["state-stale-partial-name"])
        later = gate_state.propose(5, [*REQUIREMENTS, gate_state._DETAIL])
        self.assertEqual(later[-1]["status"], "hypothesis")
        self.assertTrue(all(any(record["witness"]["requirement"] in spec for spec in REQUIREMENTS)
                            for record in proposals if "witness" in record))

    def test_independent_mutation_facts(self):
        with socket.socket() as sock:
            try:
                sock.bind(("localhost", 0))
            except PermissionError:
                self.skipTest("Loopback sockets unavailable; run live fixtures in loopback-enabled environment")
        for proposal in gate_state.propose(5, [*REQUIREMENTS, gate_state._DETAIL]):
            if "witness" not in proposal:
                continue
            witness = proposal["witness"]
            labels = proposal["required_labels"]
            case = proposal["calibration"]
            for variant in ("reference", "alternative"):
                with self.subTest(witness=witness["id"], variant=variant):
                    result = execute(case[variant], witness, labels)
                    self.assertEqual(result["status"], "ok", result)
            transfer = case["transfer"]
            with self.subTest(witness=witness["id"], variant="transfer"):
                self.assertNotEqual(transfer["witness"]["code"], witness["code"])
                result = execute(transfer["files"], transfer["witness"], transfer["required_labels"])
                self.assertEqual(result["status"], "ok", result)
            for mutation in case["mutations"]:
                with self.subTest(witness=witness["id"], mutation=mutation["id"]):
                    observed = execute(mutation["files"], witness, labels)
                    self.assertEqual(observed["status"], "caught", observed)
                    self.assertEqual(observed["fact"], mutation["fact"])


    def test_transfer_document_cache_with_unfinished_record(self):
        witness = {"code": '''
from pathlib import Path
cache = Path("cache")
cache.mkdir()
(cache / "red.txt").write_text("red source")
(cache / "blue.part").write_text("unfinished")
run_cli("refresh", "cache", expected_returncode=0)
expected = ["blue"]
observed = Path("requests").read_text().splitlines()
check(expected == observed, expected, observed, label="requests")
expected = "blue source"
observed = (cache / "blue.txt").read_text()
check(expected == observed, expected, observed, label="bytes")
'''}
        # The public cache operation chooses one missing document. The already
        # complete red file contains exactly the same bytes as its source.
        program = '''
import sys
from pathlib import Path
cache = Path(sys.argv[2])
for name in ("red", "blue"):
    if READY:
        continue
    with Path("requests").open("a") as log:
        log.write(name + "\\n")
    (cache / (name + ".txt")).write_text(name + " source")
    break
Path("requests").touch(exist_ok=True)
'''
        for predicate, expected in (
            ('(cache / (name + ".txt")).exists()', "ok"),
            ('False', "caught"),
            ('any(cache.glob(name + ".*"))', "caught"),
        ):
            with self.subTest(predicate=predicate):
                result = execute({"main.py": program.replace("READY", predicate)}, witness, ["requests", "bytes"])
                self.assertEqual(result["status"], expected, result)
                if expected == "caught":
                    self.assertEqual(result["fact"]["label"], "requests")


    def test_next_version_scopes_and_calibration(self):
        with socket.socket() as sock:
            try:
                sock.bind(("localhost", 0))
            except PermissionError:
                self.skipTest("Loopback sockets unavailable")
        from gate_calibration_cases import validate
        import public_witness_bank
        original = [*REQUIREMENTS, gate_state._DETAIL]
        clarified = [*original, gate_state._IDENTITY, gate_state._LIST_ITEM, gate_state._METADATA_ERROR]
        before = gate_state.propose_next(3, original)
        self.assertEqual(["hypothesis"], [entry["status"] for entry in before])
        early = gate_state.propose_next(1, [gate_state._METADATA_ERROR])
        self.assertEqual(["next-state-metadata-error"], [row["witness"]["id"] for row in early])
        self.assertEqual(1, early[0]["origin_stage"])
        self.assertEqual(early, gate_state.propose_next(2, clarified))
        self.assertEqual(early, [row for row in gate_state.propose_next(5, clarified)
                                 if row["improvement"] == "H6.state-other"])
        self.assertEqual(4, len(gate_state.propose_next(5, clarified)))
        self.assertEqual("hypothesis", gate_state.propose_next(5, original)[0]["status"])
        for proposal in gate_state.propose_next(5, clarified):
            witness = proposal["witness"]
            labels = proposal["required_labels"]
            case = proposal["calibration"]
            public_witness_bank.validate_witness(witness, clarified)
            validate(case, set(labels))
            for variant in ("reference", "alternative"):
                with self.subTest(witness=witness["id"], variant=variant):
                    self.assertEqual("ok", execute(case[variant], witness, labels)["status"])
            transfer = case["transfer"]
            result = execute(transfer["files"], transfer["witness"], transfer["required_labels"])
            self.assertEqual("ok", result["status"], result)
            for mutation in case["mutations"]:
                with self.subTest(witness=witness["id"], mutation=mutation["id"]):
                    result = execute(mutation["files"], witness, labels)
                    self.assertEqual("caught", result["status"], result)
                    self.assertEqual(mutation["fact"], result["fact"])

        previous = gate_state.propose(3, REQUIREMENTS)[0]
        mutation = gate_state._named_media_selection(gate_state._CANDIDATES)["calibration"]["mutations"][0]
        self.assertEqual("ok", execute(mutation["files"], previous["witness"], previous["required_labels"])["status"])

        listing = gate_state._named_media_listing()
        absolute = gate_state._list_files(href='f"http://localhost:{port}" + link')
        result = execute(absolute, listing["witness"], listing["required_labels"])
        self.assertEqual("ok", result["status"], result)
        external = gate_state._list_files(href='"http://example.invalid" + link')
        result = execute(external, listing["witness"], listing["required_labels"])
        self.assertEqual("caught", result["status"], result)
        self.assertEqual("entry-link-ready", result["fact"]["label"])


if __name__ == "__main__":
    unittest.main()
