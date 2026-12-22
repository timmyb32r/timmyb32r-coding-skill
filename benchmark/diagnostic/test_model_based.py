import ast
import tempfile
import shutil
import unittest
from pathlib import Path

import model_based as mb
from public_witness_driver import run_witness


class ModelBasedTests(unittest.TestCase):
    def test_seeded_domains_and_disjoint_data(self):
        cases = mb.dynamic_cases(4)
        self.assertEqual(cases, mb.dynamic_cases(4))
        self.assertNotEqual(cases, mb.dynamic_cases(4, seed=3))
        self.assertEqual(len(cases), 21)
        for case in cases:
            self.assertTrue(mb.identify(case.domain.program, case.domain.alternatives,
                                        case.training, case.probe)[1])
            self.assertNotEqual(case.training, case.probe)

    def test_extended_operations_generalize_to_unseen_strings_and_decimal_values(self):
        cases = {case.domain.name: case for case in mb.dynamic_cases(1, extended=True)}
        self.assertEqual(len(cases), 13)
        for name in ("string_lower", "string_upper", "string_trim", "string_prefix", "string_suffix", "string_split"):
            case = cases[name]
            self.assertTrue(mb.identify(case.domain.program, case.domain.alternatives, case.training, case.probe)[1])
            memorized = mb.Program((("ticket", mb.Operation("copy", "ticket")),
                                  ("text", mb.Operation("literal", parameters=(case.expected[0]["text"],)))))
            self.assertNotEqual(case.expected, mb.evaluate(memorized, case.probe), name)
        self.assertEqual(mb.values(mb.Operation("decimal_affine", parameters=("1.1", "5")),
                                   [{"quantity": 100}, {"quantity": -100}]), [115.0, -105.0])

    def test_ambiguity_detected(self):
        price = mb.Program((("result", mb.Operation("affine", "price", (2, 0))),))
        index = mb.Program((("result", mb.Operation("affine", "index", (20, 0))),))
        count, consistent = mb.identify(price, (index,), [{"price":10,"index":1},
                   {"price":20,"index":2}], [{"price":13,"index":4}])
        self.assertEqual(count, 2)
        self.assertFalse(consistent)

    def test_model_semantics_against_fixed_independent_examples(self):
        rows = [{"quantity": 4, "zone": "a", "marker": False},
                {"quantity": -3, "zone": "b", "marker": False},
                {"quantity": 8, "zone": "a", "marker": False},
                {"quantity": 2, "zone": "a", "marker": True}]
        self.assertEqual(mb.values(mb.Operation("window","quantity",(None,0,"sum","zone","marker")),
                                   rows), [4,-3,12,2])
        self.assertEqual(mb.values(mb.Operation("neighbor","zone",(-1,True)), rows),
                         [True,True,True,False])
        self.assertEqual(mb.values(mb.Operation("window","quantity",(1,1,"median",None,None)), rows),
                         [-3,4,2,2])
        self.assertEqual(mb.values(mb.Operation("transition","quantity",(0,"change")), rows),
                         [1,2,3,3])

    def test_mutants_are_detected(self):
        cases = {case.domain.name:case for case in mb.dynamic_cases(4)}
        mutants = {
            "affine": mb.Operation("affine","other",(3,-2)),
            "combine": mb.Operation("combine","label",("zone","/")),
            "transition": mb.Operation("transition","quantity",(0,"rise")),
            "band": mb.Operation("band","other",(-2,4)),
            "reset_distance": mb.Operation("window","quantity",(None,0,"distance","zone","marker")),
            "window": mb.Operation("window","quantity",(3,0,"mean",None,None)),
            "filtered_prefix": mb.Operation("window","quantity",(1,0,"sum",None,None)),
            "grouped": mb.Operation("window","quantity",(None,0,"sum",None,None)),
            "segment": mb.Operation("window","quantity",(None,0,"sum","zone",None)),
            "centered": mb.Operation("window","quantity",(1,0,"median",None,None)),
            "grouped_window": mb.Operation("window", "quantity", (None, 0, "sum", "zone", None)),
            "shared_segment": mb.Operation("window", "quantity", (None, 0, "sum", "zone", "marker")),
            "dense_rank": mb.Operation("window", "quantity", (None, 0, "position", "zone", None)),
            "grouped_position": mb.Operation("window", "quantity", (None, 0, "position", None, None)),
            "segment_median": mb.Operation("window", "quantity", (None, 0, "median", "zone", None)),
        }
        for name, operation in mutants.items():
            case = cases[name]
            outputs = case.domain.program.outputs
            wrong = mb.Program((*outputs[:-1],(outputs[-1][0],operation)),
                               case.domain.program.selection)
            with self.subTest(name=name):
                self.assertNotEqual(mb.evaluate(wrong,case.probe),case.expected)
        selection_mutants = {
            "neighbor": mb.Operation("neighbor", "zone", (1, True)),
            "numeric_filter": mb.Operation("compare", "quantity", ("gt", 4)),
            "boolean_filter": mb.Operation("truth", "flag", (True,)),
            "combined_filter": mb.Operation("or", parameters=(
                mb.Operation("truth", "marker", (True,)), mb.Operation("truth", "flag", (False,)))),
            "neighbor_equal": mb.Operation("neighbor", "zone", (1, True, "eq")),
            "or_filter": mb.Operation("and", parameters=(
                mb.Operation("truth", "marker", (True,)), mb.Operation("truth", "flag", (False,)))),
        }
        for name, selection in selection_mutants.items():
            case = cases[name]
            wrong = mb.Program(case.domain.program.outputs, selection)
            with self.subTest(name=name):
                self.assertNotEqual(mb.evaluate(wrong, case.training),
                                    mb.evaluate(case.domain.program, case.training))
                self.assertNotEqual(mb.evaluate(wrong, case.probe), case.expected)

    def test_numeric_boundary_and_independent_boolean_examples(self):
        cases = {case.domain.name: case for case in mb.dynamic_cases(1)}
        numeric = cases["numeric_filter"]
        for rows in (numeric.training, numeric.probe):
            self.assertTrue({3, 4} <= {row["quantity"] for row in rows})
            expected = [row["ticket"] for row in rows if row["quantity"] > 3]
            self.assertEqual([row["ticket"] for row in mb.evaluate(numeric.domain.program, rows)],
                             expected)
        for name in ("boolean_filter", "combined_filter", "or_filter"):
            case = cases[name]
            for rows in (case.training, case.probe):
                self.assertEqual({(row["marker"], row["flag"]) for row in rows},
                                 {(False, False), (False, True), (True, False), (True, True)})
                self.assertEqual(len({row["ticket"] for row in rows}), len(rows))
        case = cases["combined_filter"]
        self.assertEqual([row["ticket"] for row in case.expected],
                         [row["ticket"] for row in case.probe if row["marker"] and not row["flag"]])

    def test_joint_segment_and_rank_oracle_fixed_examples(self):
        rows = [
            {"ticket": 77, "zone": "a", "marker": False, "flag": False, "quantity": 5},
            {"ticket": 15, "zone": "b", "marker": False, "flag": False, "quantity": 1},
            {"ticket": 93, "zone": "a", "marker": False, "flag": False, "quantity": 5},
            {"ticket": 19, "zone": "a", "marker": False, "flag": True, "quantity": 8},
            {"ticket": 42, "zone": "a", "marker": True, "flag": False, "quantity": 3},
        ]
        domains = {domain.name: domain for domain in mb.domains()}
        self.assertEqual(mb.evaluate(domains["shared_segment"].program, rows), [
            {"ticket": 77, "segment": 1, "total": 5},
            {"ticket": 15, "segment": 1, "total": 1},
            {"ticket": 93, "segment": 1, "total": 10},
            {"ticket": 19, "segment": 2, "total": 8},
            {"ticket": 42, "segment": 3, "total": 3},
        ])
        self.assertEqual([item["rank"] for item in mb.evaluate(domains["dense_rank"].program, rows)],
                         [2, 1, 2, 1, 3])

    def test_public_witnesses_bounded_and_stage_scoped(self):
        requirements = [domain.requirement for domain in mb.domains()]
        self.assertEqual(len(mb.dynamic_witnesses(1,requirements)), 6)
        self.assertEqual(len(mb.dynamic_witnesses(2,requirements)), 12)
        for mode in ("contract","hypothesis"):
            for witness in mb.dynamic_witnesses(4, requirements, languages=("python","javascript"),
                                                 mode=mode):
                ast.parse(witness["code"])
                self.assertLessEqual(len(witness["code"]),8000)
        self.assertEqual(mb.dynamic_witnesses(4,[]),[])

    def test_empty_input_and_compact_contract(self):
        for domain in mb.domains():
            for _,operation in domain.program.outputs:
                self.assertEqual(mb.values(operation,[]),[])
            self.assertEqual(mb.evaluate(domain.program,[]),[])
        for case in mb.dynamic_cases(4,compact=True):
            self.assertLessEqual(len(case.training),20)
        case=next(c for c in mb.dynamic_cases(4) if c.domain.name=="filtered_prefix")
        self.assertEqual(case.matching_hypotheses,1)

    def test_native_targets_are_scoped_to_library_contract(self):
        requirements = [domain.requirement for domain in mb.domains()]
        self.assertEqual(mb.dynamic_witnesses(2,requirements,languages=("cpp","rust")), [])
        for mode in ("contract","hypothesis"):
            witnesses=mb.dynamic_witnesses(4,requirements,mode=mode,languages=("cpp","rust"))
            self.assertTrue(any(w["id"].endswith("-cpp") for w in witnesses))
            self.assertTrue(any(w["id"].endswith("-rust") for w in witnesses))
            for witness in witnesses:
                ast.parse(witness["code"])
                self.assertLessEqual(len(witness["code"]),8000)

    def test_contract_mode_allows_consistent_alternative_on_novel_data(self):
        domain = mb.domains()[0]
        training=[{"ticket":1,"quantity":4,"other":4},{"ticket":2,"quantity":7,"other":7}]
        probe=[{"ticket":3,"quantity":9,"other":2}]
        case=mb.Case(domain,1,training,probe,2)
        template = """
import json
class DynamicPreprocessor:
    def __init__(self,buffer): pass
    def __call__(self,path):
        for line in open(path):
            row=json.loads(line)
            yield {'ticket':row['ticket'],'scaled':3*row['other']-2}
"""
        # Both algorithms fit training. Only the bounded hypothesis checker
        # distinguishes them on the new input.
        for mode,script,status in (("contract",mb._PYTHON_CONTRACT,"ok"),
                                   ("hypothesis",mb._PYTHON,"caught")):
            with tempfile.TemporaryDirectory() as temporary:
                Path(temporary,"main.py").write_text(
                    "from pathlib import Path\n"
                    "Path('gen').mkdir(); Path('gen/freshprep.py').write_text("+repr(template)+")\n")
                code=mb._payload(case,mode,1)+mb._CHECK+script
                verdict=run_witness(Path(temporary),code)
                self.assertEqual(verdict["status"],status,verdict)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_javascript_factory_and_class_consumers(self):
        implementations = (
            "exports.DynamicPreprocessor = opts => path => rows(path)",
            "exports.DynamicPreprocessor = class { process(path) {return rows(path)} }",
        )
        reader = """
const fs=require('fs');
function rows(path) {
    console.log("ordinary log");
    return fs.readFileSync(path,'utf8').trim().split('\\n').map(line=>{
        const row=JSON.parse(line);
        return {ticket:row.ticket,scaled:3*row.quantity-2}
    });
}
"""
        for mode in ("hypothesis","contract"):
            witness=mb.dynamic_witnesses(1,["numeric linear transforms on a single column"],
                                         languages=("javascript",),mode=mode)[0]
            for implementation in implementations:
                with self.subTest(mode=mode,implementation=implementation):
                    with tempfile.TemporaryDirectory() as temporary:
                        Path(temporary,"main.py").write_text(
                            "from pathlib import Path\n"
                            "Path('gen').mkdir(); Path('gen/freshprep.js').write_text("
                            +repr(reader+implementation)+")\n")
                        verdict=run_witness(Path(temporary),witness["code"])
                        self.assertEqual(verdict["status"],"ok",verdict)

    @unittest.skipUnless(shutil.which("cargo"), "Cargo unavailable")
    def test_rust_consumer_accepts_disabled_autoexamples_and_logging(self):
        manifest = """
[package]
name = "freshprep"
version = "0.1.0"
edition = "2021"
autoexamples = false
"""
        source = r"""
pub mod api {
    use std::{collections::BTreeMap, path::Path};
    pub enum Value { Int(i64), Float(f64) }
    pub type Row = BTreeMap<String,Value>;
    pub struct DynamicPreprocessor { rows: std::vec::IntoIter<Row> }
    fn field(s:&str, key:&str)->i64 {
        s.split(&format!("\"{}\": ",key)).nth(1).unwrap()
         .split(|c| c==','||c=='}').next().unwrap().trim().parse().unwrap()
    }
    impl DynamicPreprocessor {
        pub fn new(_:usize, _:Option<&str>)->Self {
            Self{rows:vec![].into_iter()}
        }
        pub fn open<P:AsRef<Path>>(&mut self,path:P)->std::io::Result<()> {
            let input=std::fs::read_to_string(path)?;
            self.rows=input.lines().map(|line| {
                let mut row=Row::new();
                row.insert("ticket".into(),Value::Int(field(line,"ticket")));
                row.insert("scaled".into(),Value::Int(3*field(line,"quantity")-2));
                row
            }).collect::<Vec<_>>().into_iter();
            Ok(())
        }
    }
    impl Iterator for DynamicPreprocessor {
        type Item=Row;
        fn next(&mut self)->Option<Row> {
            println!("ordinary log");
            self.rows.next()
        }
    }
}
"""
        witness=mb.dynamic_witnesses(3,["numeric linear transforms on a single column"],
                                     languages=("rust",),mode="contract")[0]
        with tempfile.TemporaryDirectory() as temporary:
            Path(temporary,"main.py").write_text(
                "from pathlib import Path\n"
                "p=Path('gen/freshprep'); (p/'src').mkdir(parents=True)\n"
                "(p/'Cargo.toml').write_text("+repr(manifest)+")\n"
                "(p/'src/lib.rs').write_text("+repr(source)+")\n")
            verdict=run_witness(Path(temporary),witness["code"])
            self.assertEqual(verdict["status"],"ok",verdict)
            self.assertFalse(Path(temporary,"gen/freshprep/examples").exists())

    def test_filter_witness_executes_boundary_and_memorization_mutants(self):
        cases = {case.domain.name: case for case in mb.dynamic_cases(1)}
        template = """
import json
class DynamicPreprocessor:
    def __init__(self,buffer): pass
    def __call__(self,path):
        for line in open(path):
            row=json.loads(line)
            if PREDICATE:
                yield {"ticket": row["ticket"], "quantity": row["quantity"]}
"""
        boolean = cases["boolean_filter"]
        retained = {row["ticket"] for row in boolean.training if row["marker"]}
        scenarios = [
            ("numeric_filter", "row['quantity'] > 3", "ok"),
            ("numeric_filter", "row['quantity'] > 4", "caught"),
            ("boolean_filter", "row['marker']", "ok"),
            ("boolean_filter", f"row['ticket'] in {retained!r}", "caught"),
        ]
        for domain, predicate, expected in scenarios:
            with self.subTest(domain=domain, predicate=predicate):
                with tempfile.TemporaryDirectory() as temporary:
                    generated = template.replace("PREDICATE", predicate)
                    Path(temporary, "main.py").write_text(
                        "from pathlib import Path\n"
                        "Path('gen').mkdir(); Path('gen/freshprep.py').write_text("
                        + repr(generated) + ")\n")
                    code = mb._payload(cases[domain], "hypothesis", 1) + mb._CHECK + mb._PYTHON
                    verdict = run_witness(Path(temporary), code)
                    self.assertEqual(verdict["status"], expected, verdict)

    def test_short_output_does_not_attempt_resume_after_completion(self):
        domain=mb.domains()[0]
        case=mb.Case(domain,1,[{"ticket":1,"quantity":4}],[{"ticket":2,"quantity":7}],1)
        script = """
import json
class DynamicPreprocessor:
    def __init__(self,buffer,cache_dir=None):
        assert cache_dir is None
    def __call__(self,path):
        for line in open(path):
            row=json.loads(line)
            yield {'ticket':row['ticket'],'scaled':3*row['quantity']-2}
"""
        with tempfile.TemporaryDirectory() as temporary:
            Path(temporary,"main.py").write_text(
                "from pathlib import Path\n"
                "Path('gen').mkdir(); Path('gen/freshprep.py').write_text("+repr(script)+")\n")
            verdict=run_witness(Path(temporary),mb._payload(case,"contract",2)+mb._CHECK+mb._PYTHON_CONTRACT)
            self.assertEqual(verdict["status"],"ok",verdict)

    def test_prefix_examples_have_nonnegative_source(self):
        for case in mb.dynamic_cases(4):
            if case.domain.name in ("filtered_prefix","grouped","segment"):
                self.assertTrue(all(row["quantity"]>=0 for row in case.training+case.probe))

    def test_witness_executes_real_generated_program_and_catches_wrong_column(self):
        witness = mb.dynamic_witnesses(1,["numeric linear transforms on a single column"])[0]
        template = '''
import json
class DynamicPreprocessor:
    def __init__(self,buffer): pass
    def __call__(self,path):
        for line in open(path):
            row=json.loads(line)
            yield {'ticket':row['ticket'],'scaled':3*row['FIELD']-2}
'''
        for field, status in (("quantity","ok"), ("other","caught")):
            with tempfile.TemporaryDirectory() as temporary:
                script = template.replace("FIELD",field)
                Path(temporary,"main.py").write_text(
                    "from pathlib import Path\n"
                    "Path('gen').mkdir(); Path('gen/freshprep.py').write_text("+repr(script)+")\n")
                verdict = run_witness(Path(temporary),witness["code"])
                self.assertEqual(verdict["status"],status,verdict)


if __name__ == "__main__":
    unittest.main()
