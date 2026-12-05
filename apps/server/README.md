# kittum-server

The Kittum backend. See [AGENTS.md](../../AGENTS.md) for how to work on it.

## Janus

Document parsing, anchoring, page rendering, and deterministic extraction use
[Janus](https://github.com/nebu-tools/janus)'s `janus-pdf` package, pinned to a commit in
`pyproject.toml` under `[tool.uv.sources]`. `src/kittum/documents/` and
`src/kittum/extraction/janus_path.py` import from `janus_pdf` and `janus_pdf.document`. To move
to a newer Janus, change `rev` and run `uv lock`. To work on both at once, point the source at a
local checkout: `janus-pdf = { path = "../../../janus/packages/janus", editable = true }`, and do
not commit that.
