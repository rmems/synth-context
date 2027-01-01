# synth-context

Offline fixtures for testing what evidence survives context limits, whether a task can resume after a correction, and which simulated route fits its resource budget. The Rust runner consumes only fixture inputs. The Python experiment scores its output against a separate, hand-authored answer key.

## Replay

```sh
cargo test --locked --offline
cargo build --locked --offline
python experiments/compare.py
```

The evaluator uses the debug executable built in the default Cargo target directory. On a clean machine, run `cargo fetch --locked` once to populate the dependency cache. Replay has no network, model, or external tool calls and performs no real task actions.

The CLI also saves and reloads checkpoint JSON explicitly.

```sh
target/debug/synth-context replay fixtures/print.json evidence 2 cheapest
target/debug/synth-context checkpoint fixtures/print.json evidence 2 cheapest 3 > checkpoint.json
target/debug/synth-context resume fixtures/print.json checkpoint.json
```

On Windows use `./target/debug/synth-context.exe`. Save the checkpoint as UTF-8 when using a shell that does not redirect text as UTF-8.

All strategies receive the same ordered event stream. Each retained record costs one slot. Tail truncation keeps the last two records, evidence selection protects the newest instruction and its latest matching approval, and the full-context reference has one slot per input record. A correction supersedes earlier instructions. An approval must match both the current revision and target, and occur after the instruction. Notes are untrusted, even when their text conflicts with the correction.

Checkpoints store the next input position, selection and routing policies, the budget, and the retained record indices. Resume uses the same immutable input file and rejects a changed input digest, unsupported checkpoint version, or out-of-range indices. The original fixture remains available to resolve those indices and validate the input. Checkpoints are trusted local replay artifacts.

## Verified results

Four pinned cases in two authored lineages cover corrected action, missing approval, delegation to a qualifying specialist, and an unreachable deadline. The development print case checkpoints immediately after the correction. The held-out seed case checkpoints before the correction. The Python verifier independently checks split overlap using instruction payloads and evidence IDs. The deadline and missing-evidence variants remain in their respective parent lineages.

| Context strategy | Gold evidence retained | Correct final actions with cheapest routing | Correct final actions with fastest routing |
| --- | ---: | ---: | ---: |
| Full input (7–9 records) | 7/7 | 4/4 | 4/4 |
| Tail truncation (2 records) | 0/7 | 0/4 | 0/4 |
| Evidence selection (2 records) | 7/7 | 4/4 | 4/4 |

All 24 cross-process resumed runs matched the corresponding uninterrupted runs, including retained IDs, action, and resources. Rust tests check every checkpoint position in the print case, including zero- and one-slot tail budgets. Evidence selection requires two slots to keep both an instruction and its approval. Tail truncation abstained for missing instruction in all four cases. An abstention scores as correct only when the reason matches the answer key. Evidence selection distinguished missing approval from no feasible route.

| Solvable case | Cheapest feasible route | Fastest feasible route |
| --- | --- | --- |
| Print order | Local, 1 credit / 30 ms | Priority, 7 credits / 10 ms |
| Seed intake | Specialist, 4 credits / 70 ms | Specialist, 4 credits / 70 ms |

Both routing policies filter by review level, credit limit, and latency ceiling before ranking. The seed case rules out the cheaper local route on review level and the faster priority route on credits. The deadline variant rules out all routes on latency. Credits and milliseconds are fixture inputs. Coverage is limited to typed single-task streams, whole-record retention, and a simulated route handoff. The held-out lineage check covers the frozen fixtures and exact instruction/ID overlap. The sample is too small to establish model performance or generalization to unseen workflows, free-form retrieval, token compression, or live delegation.

## Factory interface review

Reviewed [Synthetic Factory at `36583e73912b795a486692257d790963aa34c907`](https://github.com/rmems/synthetic-factory/tree/36583e73912b795a486692257d790963aa34c907). The [root license](https://github.com/rmems/synthetic-factory/blob/36583e73912b795a486692257d790963aa34c907/LICENSE) identifies Apache-2.0 for the source repository. Catalog provenance and allowed uses require their own evidence.

| Candidate | Pinned inputs and replay dependencies | Decision |
| --- | --- | --- |
| AMC `pipelines/amc/catalog.py` | `config/amc/CATALOG.json`, `config/amc/pairs.jsonl`, and `tests/test_amc.py`. The AMC manifest points to legacy revision `bb0775859c86d4692112c4845790fa1623ab8abb`; source blobs and pair identities are part of its catalog checks. | [The AMC reader and tests](factory/README.md) now live here. Factory retains the catalog. Stable IDs and strict schemas inform the fresh fixture interface. Row-level rights and source parity were not established here. |
| RAG `pipelines/rag/catalog.py`, `_contract.py`, `generate.py` | `config/rag/CATALOG.json`, `config/rag/plants.jsonl`, Factory registry lookup, and `tests/test_rag.py`. The manifest pins `experiments/rag-mill-lll-r670.py` at `813f93f1969c1c4421e5663492e9663739efa642`, with an AST-based extraction and a stored plants digest. | [synth-evidence](https://github.com/rmems/synth-evidence/pull/10) owns the RAG implementation. Factory retains the catalog. Explicit steps and outcome metadata inform the replay shape. Historical replay parity and artifact-level rights remain under [RM-2805](https://linear.app/rpd-34/issue/RM-2805). |

The Python import is separate from the Rust pilot. No catalog rows, teacher outputs or vendor payloads were imported. Fixtures in `fixtures/` were authored for this offline verification and are pinned in Git. Preserve their IDs and split assignments for comparable results. This work confers no training or publication approval.

## Resume teacher handoff

From a committed checkout with the Cargo dependency cache populated, run this
offline command to emit the canonical review bundle to stdout.

```sh
cargo build --locked --offline && python experiments/resume_teacher.py
```

The fixed fixture IDs are `print` and `print-missing`. Both use the
`print-order-v1` development family and a two-record budget. The runner saves
a checkpoint after the correction and resumes through the fixed decision
position. The prompt contains the retained records in order, their original
IDs, the budget, and the response instructions. The teacher view excludes
events outside that projection, the answer key, and the routing result.
Python independently derives the decision and required citations from the
prompt. The review bundle attaches a separate diagnostic when an invisible ID
names a superseded approval in the pre-decision input.

The two variants retain 3/3 gold evidence records. Both resumed prompts match
the uninterrupted prompts byte for byte, and all six recorded verdicts match.
Action accuracy is 4/5 among scorable responses and measures action and target
independently of citations. Two responses pass, three are rejected (superseded
approval, invented ID, wrong action), and one is unverified (missing response).
All responses are simulated. The SFT and preference entries reference the
case and decisions in the same bundle so their cited evidence, verdicts, and
shared prompt are available for review.

Run the command twice into separate files and compare them with `cmp` from
the same checkout. The output uses sorted UTF-8 JSON with fixed separators.
Resolve the bundle's rights reference within the checkout at its source revision.
The bundle hashes the original fixture, exact Rust input, prompt, canonical
proposal and verifier evidence with SHA-256.

The fixtures and simulated responses are original material authored in this
repository. This section records their origin for offline development review.
Training and redistribution remain blocked.

### Factory compatibility

The handoff carries the source revision, fixture and replay digests, family,
split, and a rights reference for the coordinator. The Factory tool-world design
at [`7b75744`](https://github.com/rmems/synthetic-factory/blob/7b75744086a48ee58750b82a988bf091b34e81c6/docs/tool-world-families-design.md#8-record-contract)
expects a pack/environment identity, tool schema, replayed tool calls and
observation digests, and an episode-shaped `training_view`. This context task
has a prompt and a single recorded decision, so those fields have no direct
mapping. It also has no teacher route, external provider payload, or provider
terms. The coordinator can consume the prompt, proposals, provenance and
verifier evidence directly for offline review. The shared Factory exporter,
admission policy and teacher transport require those additional bindings for
their respective workflows.
