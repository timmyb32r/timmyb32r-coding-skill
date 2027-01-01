import unittest

from gate.cases import MAX_PACKET_BYTES, calibrate, compare, validate
from gate.contracts import canonical


class Cases(unittest.TestCase):
    def test_semantics(self):
        def match(op, expected, raw):
            return compare({"exit": 0, "stdout": {"op": op, "value": expected}}, 0, raw)

        self.assertTrue(match("json", {"id": 7, "x": None}, b'{"x":null,"id":7}'))
        self.assertFalse(match("json", {"x": None}, b'{}'))
        self.assertFalse(match("json", {"id": 1}, b'{"id":true}'))
        self.assertTrue(match("yaml", {"id": 7}, b'id: 7\n'))
        for invalid in (b'{"id":7}', b'id: 7\nid: 7', b'id: [', b'id: &a 7', b'id: "7"'):
            self.assertFalse(match("yaml", {"id": 7}, invalid))

    def test_yaml_keys_must_be_unique_strings_at_every_depth(self):
        for value, valid, invalid in (
            ({"1": 7}, b'"1": 7', (b"1: 7", b"1: 9\n01: 7", b"true: 9\n1: 7")),
            ({"nested": {"1": 7}}, b'nested:\n  "1": 7', (b"nested:\n  1: 7", b"nested:\n  1: 9\n  01: 7")),
        ):
            expect = {"exit": 0, "stdout": {"op": "yaml", "value": value}}
            self.assertTrue(compare(expect, 0, valid))
            for raw in invalid:
                self.assertFalse(compare(expect, 0, raw), raw)

    def test_array_order_is_optional_but_multiplicity_is_required(self):
        rule = {"op": "json", "value": [1, 1, True, {"a": [2, 3], "b": None}]}
        ordered = b'[1,1,true,{"b":null,"a":[2,3]}]'
        reordered = b'[true,1,{"b":null,"a":[2,3]},1]'
        for options in ({}, {"unordered": False}, {"unordered": True}):
            with self.subTest(options=options):
                expect = {"exit": 0, "stdout": {**rule, **options}}
                calibrate(expect)
                self.assertTrue(compare(expect, 0, ordered))
                self.assertEqual(compare(expect, 0, reordered), options.get("unordered", False))
                for bad in (b'[1,true,{"a":[2,3],"b":null}]',
                            b'[1,true,true,{"a":[2,3],"b":null}]',
                            b'[1,1,true,{"a":[3,2],"b":null}]',
                            b'[1,1,true,{"a":[2,3],"b":null,"b":null}]', b'{}'):
                    self.assertFalse(compare(expect, 0, bad))

    def test_unordered_requires_a_json_array_and_boolean_flag(self):
        for op, value, flag in (("yaml", {"id": 7}, True), ("json", {}, True),
                                ("json", [1], 1), ("json", [1], "false")):
            with self.subTest(op=op, value=value, flag=flag):
                expect = {"exit": 0, "stdout": {"op": op, "value": value, "unordered": flag}}
                with self.assertRaises(ValueError):
                    calibrate(expect)

    def test_packet_limit_counts_escaped_utf8_and_requires_all_sources(self):
        case = dict(case="date", source="date", adapter="cli", fixture="ids",
                    args=["read"], expect={"exit": 0, "stdout": {"op": "empty"}}, reason='день\n"')
        requirements = [dict(source="date", proof="process", kind="add")]
        profile = dict(adapter="cli", fixture="ids", allowed_args=[["read"]])
        packet = dict(cases=[case], assignment="id", gaps=[], questions=[])
        case["reason"] += "a" * (MAX_PACKET_BYTES - len(canonical(packet)))
        self.assertEqual(len(canonical(packet)), MAX_PACKET_BYTES)
        self.assertEqual(validate(packet, "id", requirements, profile), [case])
        with self.assertRaisesRegex(ValueError, "coverage"):
            validate(packet, "id", requirements + [dict(requirements[0], source="zone")], profile)
        case["reason"] += "a"
        with self.assertRaisesRegex(ValueError, "oversized"):
            validate(packet, "id", requirements, profile)

    def test_independent_inputs(self):
        case = dict(case="invalid", source="request#1", adapter="cli", fixture="ids",
                    args=["bad"], expect={"exit": 2, "stdout": {"op": "empty"}}, reason="partial output")
        requirements = [dict(source="request#1", proof="process", kind="add")]
        profile = dict(adapter="cli", fixture="ids", allowed_args=[["bad"]])
        packet = dict(cases=[case], assignment="id", gaps=[], questions=[])
        self.assertEqual(validate(packet, "id", requirements, profile), [case])
        for bad in (dict(assignment="old"), dict(gaps=["missing"]), dict(cases=[case, case]),
                    dict(cases=[dict(case, args=["other"])]), dict(cases=[])):
            with self.assertRaises(ValueError):
                validate(dict(packet, **bad), "id", requirements, profile)
        self.assertFalse(compare(case["expect"], 2, b"partial"))
        self.assertTrue(compare(case["expect"], 2, b""))
