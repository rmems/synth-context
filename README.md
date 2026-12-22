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
| AMC `pipelines/amc/catalog.py` | `config/amc/CATALOG.json`, `config/amc/pairs.jsonl`, and `tests/test_amc.py`. The AMC manifest points to legacy revision `bb0775859c86d4692112c4845790fa1623ab8abb`; source blobs and pair identities are part of its catalog checks. | Keep in Factory. Stable IDs and strict schemas inform the fresh fixture interface. Row-level rights and source parity were not established here. |
| RAG `pipelines/rag/catalog.py`, `_contract.py`, `generate.py` | `config/rag/CATALOG.json`, `config/rag/plants.jsonl`, Factory registry lookup, and `tests/test_rag.py`. The manifest pins `experiments/rag-mill-lll-r670.py` at `813f93f1969c1c4421e5663492e9663739efa642`, with an AST-based extraction and a stored plants digest. | Keep in Factory. Explicit steps and outcome metadata inform the replay shape. Historical replay parity and artifact-level rights remain under [RM-2805](https://linear.app/rpd-34/issue/RM-2805). |

No Factory implementation, catalog rows, teacher outputs, or vendor payloads were imported. Fixtures in `fixtures/` were authored for this offline verification and are pinned in Git. Preserve their IDs and split assignments for comparable results. This work confers no training or publication approval.
