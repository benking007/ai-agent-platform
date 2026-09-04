# Report harness regression matrix

This directory freezes eight minimized, public-market report cases from historical
automation run artifacts. It does not read the production database, start an
automation run, or call a model in its default mode.

Each `fixtures/<case>/` directory contains:

- `task.json`: task contract plus provenance and any synthesis disclosure;
- `synthesis_input.json`: accepted/failed child material consumed by the replay;
- `writer_output.md`: deterministic fake-writer response;
- `expected.json`: semantic contract and key fact set.

`goldens/<case>.md` is a separately reviewed acceptable rendering. The runner
validates both renderings against the same semantic contract; it never performs
an exact text comparison. `negatives/` holds known bad report seeds and the rule
each seed must violate.

Run the offline matrix through the project test entrypoint:

```bash
./run_tests.sh tests/report_regression/test_matrix.py
```

For a concise standalone report (still offline):

```bash
.venv/bin/python tests/report_regression/run_matrix.py
```

`--live` replaces the fake writer with the configured `invoke_agent` model. It
only replays frozen inputs in a temporary run workspace, but may use configured
read-only tools and consume model quota. Use it only on a developer machine or a
separately configured nightly CI job, never in the blocking deterministic gate:

```bash
.venv/bin/python tests/report_regression/run_matrix.py --live
```

The report quality scorer is intentionally absent from pass/fail logic. Its
`quality_score` remains advisory and cannot make a matrix case pass or fail.
