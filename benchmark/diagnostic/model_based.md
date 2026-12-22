# Model-based checks for sample-driven transformations

A finite program model describes a transformation independently of the submitted
generator. Its interpreter deliberately uses whole-sequence operations, such as
slices and reductions, to avoid repeating the streaming implementation under
test.

`model_based.dynamic_cases(checkpoint, seed=...)` produces a known model, training
rows and separate probe rows. The model family declares the bounded alternatives
that are enumerated. The training output comes from the same model. Every
alternative that agrees on training must also agree on the probe before a case
can be used. The recorded count of matching hypotheses refers to this finite
family. It does not establish uniqueness across every transformation allowed by
the public specification.

## Integration

`dynamic_witnesses(checkpoint, requirements, *, seed, languages, mode, limit)`
returns records compatible with `public_witness.evaluate`. The requirement quote
must occur in the supplied public requirements. Python and JavaScript are
supported; C++ and Rust are available from checkpoint 3 for numeric results.
Run each record in a fresh offline workspace through the existing witness
driver. Native witnesses compile the actual generated library, then run a
separate harness. A witness that exceeds its runtime budget is inconclusive.

Two modes serve different purposes.

- `contract` checks reconstruction of the training output, invariance across
  buffer sizes and, for Python from checkpoint 2, persistence of the same output
  sequence across a resume. These obligations hold for every admissible
  hypothesis. A failure is independently justified by the public contract.
- `hypothesis` checks the result on a fresh probe against the bounded model.
  Reference agreement provides additional corroboration. A reference disagreement
  alone does not establish a defect or authorize changing the official grader.

For a reproducible larger suite, enumerate predeclared seeds, namespace witness
IDs by seed, and save the complete selection before executing candidates. Keep
the seed used for author-visible examples separate from the seed used to measure
generalization. Do not select seeds based on official grader results.

The current matrix contains 21 operation families.

| Public capability | Independent cases |
| --- | --- |
| Per-row transforms | Affine transformation and string concatenation |
| Selection | Numeric threshold, Boolean selection, AND and OR |
| Neighbor relations | Equality and inequality, both directions, explicit endpoint behavior |
| Stateful operations | Threshold bands, transitions, filtered prefix sum |
| Windows | Trailing mean, centered median, grouped bounded window |
| Partition and segment | Grouped sum, segmented sum, shared segment ID and sum, multiple reset flags, dense rank, grouped ordinal, segment median |

Each case uses independently sampled values, identifiers and categorical fields.
Threshold fixtures contain integer observations on both sides of the boundary.
Boolean fixtures exercise the complete truth table while identifiers vary.
Long grouped sequences distinguish bounded windows from prefixes. Shared segment
fixtures compare the segment ID and aggregate together across independently
changing reset flags. The matrix remains a bounded subset of the public
operation grammar; expand it using public requirements and independently
constructed data.

The regression suite checks seed repeatability, ambiguous hypotheses, empty
input, explicit examples, representative mutants, witness source and native
stage restrictions. Executable fixtures exercise generated modules against
mutated column dependencies, numerical boundaries and identifier memorization.
The independent multi-stage code-generation pilot also exercises emitted code
and the reuse of previous behavior across stages.

## V5 cumulative Dynamic Buffer bank

The V5 builder consumes the frozen V4 bank and verifies its recorded digests.
Prior public witnesses and method checks carry forward with their executable
content and identifier; an explicit change to the rising-edge toggle contract
removes its obsolete witness. Repeated generated scripts that differ solely in
an inert checkpoint value are retained once, while the stage-2 resume branch
remains distinct. Later conflicting IDs receive a checkpoint suffix.

The additional independently seeded model families cover lowercase, uppercase,
trimming, prefix, suffix, splitting and decimal affine computation. The decimal
model calculates using decimal arithmetic before producing a JSON number; the
checker preserves the contract's numeric tolerance. Modes retain their separate
meaning: bounded hypotheses are reference-screened clues, while unconditional
contract mode checks replay and consistency. The new row-local checks run from
the first checkpoint and carry forward, with alternating Python/JavaScript
targets across modes.
