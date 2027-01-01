# Factory code for synth-context

This directory owns the Python implementation and regression tests for the agent memory compaction catalog and its strict reader. The packages are `amc`.

The 3 Python files came unchanged from [Synthetic Factory at 94f7a20a](https://github.com/rmems/synthetic-factory/tree/94f7a20a1a437fe615a89a53b3aed39b3e8902cc). Their paths below this directory match the original paths. Factory supplies the shared Python runtime, catalogs, schemas and test helpers. The [Apache license](LICENSE) and [notice](NOTICE) apply to this directory. The original data restrictions still apply. Replay gives no training or publication permission.

## Run the 1 test module offline

Use Python 3.15 on Linux or WSL. From this repository's root, point `factory` at a local full clone with the pinned commit. The commands create a separate temporary checkout and copy this repository's Python code over the historical version. Local edits to the Python files are included.

```sh
set -eu
factory=../synthetic-factory
work=$(mktemp -d)
git clone --quiet --no-hardlinks --no-checkout "$factory" "$work/replay"
git -C "$work/replay" checkout --quiet --detach 94f7a20a1a437fe615a89a53b3aed39b3e8902cc
cp -R factory/pipelines factory/tests "$work/replay/"
(
    cd "$work/replay"
    PYTHONPATH=.:tests python3.15 -B -m unittest -q -b test_amc
)
```

For a source-only comparison, run `git -C "$work/replay" diff --exit-code -- pipelines tests` after the first import. Optional archive checks need Factory's `origin/legacy-mill-lane` or local AST fixtures. Never run historical publisher scripts. Use [Factory's domain assembly command](https://github.com/rmems/synthetic-factory/blob/main/docs/domain-sources.md) to test the current integration against the other repositories.
