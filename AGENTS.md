# AGENTS.md

## Tools

- Biome: https://biomejs.dev/reference/configuration/
- Lychee: https://lychee.cli.rs/guides/config/
- Prek: https://prek.j178.dev/llms.txt
- Ruff: https://docs.astral.sh/ruff/llms.txt
- ty: https://docs.astral.sh/ty/llms.txt
- uv: https://docs.astral.sh/uv/llms.txt

## Python Libraries

- Textual: https://textual.textualize.io/guide/

## Workflow

When finishing a Python change, run `uv run pytest`.

To drive the TUI, run `uv run reorder-subtitles` under herdr-core. Start the app with
`hc run --bg ...`, inspect with `hc read <t>`, and send keys with `hc keys <t> ...`.
