# AGENTS.md

## Domain language

Use `GLOSSARY.md` for domain terms when naming behavior, tests, and docs.

## Interface reference

Read `docs/controls-and-saving.md` before changing TUI bindings, preview
behavior, or save flows. It documents the full control map, focus behavior, and
save-run outcomes that the README leaves out.

## Python tooling

- pyinstrument: https://pyinstrument.readthedocs.io/en/stable/guide.html
- Ruff: https://docs.astral.sh/ruff/llms.txt
- ty: https://docs.astral.sh/ty/llms.txt
- uv: https://docs.astral.sh/uv/llms.txt

## Python libraries

- AnyIO: https://anyio.readthedocs.io/en/stable/index.html
- Pydantic: https://pydantic.dev/docs/validation/latest/llms.txt
- Textual: https://textual.textualize.io/guide/
- Textual testing: https://textual.textualize.io/guide/testing/

## Code quality tooling

- Biome: https://biomejs.dev/reference/configuration/
- Lychee: https://lychee.cli.rs/guides/config/
- Prek: https://prek.j178.dev/llms.txt

## Workflow

When finishing a Python change, run `prek run -q --all-files` and
`uv run pytest -q --tb=short`. You can skip the final `prek` run when you are
about to commit, since the installed pre-commit hooks run during commit; if they
modify files, stage those changes and retry the commit. Run the integration
suite with `uv run pytest -m integration --no-cov`; it requires `ffmpeg` and
`ffprobe` on `PATH`. Run pytest commands sequentially; concurrent runs share
`.coverage` and can corrupt coverage results.

To drive the TUI, run `uv run reorder-subtitles` under herdr-core. Start the app
with `hc run --bg ...`, inspect with `hc read <t>`, and send keys with
`hc keys <t> ...`.

## Testing

### Seams

Test behavior through the public CLI and TUI seams only: `main` with fake
`ffprobe_runner`/`run_app`, and `ReorderSubtitlesApp` driven with `pilot`. Tests
may import this project's internal `_`-prefixed modules for type annotations:
the seam rule constrains the behavior exercised, not the types referenced. See
the `testing` skill for test design.

### Fixtures

Pair real temp dummy files with fake ffprobe responses in the `Workspace`
fixture; keep unit tests free of external executables. TUI test timing fixtures
live in `tests/conftest.py` (`_fast_pilot_idle`, `_disable_textual_animations`,
`_fast_process_cleanup`, `_skip_textual_rendering`); check them before profiling
or adding TUI test timing work.

### Integration tests

Integration tests live under `tests/integration`, run real `ffmpeg`/`ffprobe`
against the committed samples staged by `SampleVideos`, and are selected with
`-m integration`.

### Slow tests

For slow tests, start with `uv run pytest --durations --no-cov` so coverage does
not distort timings. Pyinstrument's default renderer hides work in asyncio
tasks, so profile Textual tests with `cProfile` or time individual pilot steps;
avoid `--show-all` and full pstats dumps.

## Type annotations

Type every value with its real type, importing this project's internal modules
when needed. Define third-party signatures with `Protocol` (structural
subtyping) instead of importing a library's internals for type hints; use
`Protocol` for poorly typehinted libraries as well. Use `object` when nothing is
assumed of a value. Reserve `Any` for values no type can express.
