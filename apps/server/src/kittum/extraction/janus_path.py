"""The deterministic path: Kittum's extraction schema run on `janus-pdf`.

`janus-pdf` does the PDF reading, text-label locating (`janus_pdf.extract`), typed value parsing
(`janus_pdf.values.parse`), and anchoring (`make_anchor`). This module bridges Kittum's
`ExtractionSchema` locator hints (`rows`, `sections`, `columns`, `cell`) and `Kind` catalogue to
`janus-pdf` and turns each outcome into a Kittum `Proposal`.
"""

import re
from importlib.metadata import version
from typing import TYPE_CHECKING, Any

import janus_pdf
from janus_pdf.values import ABSENT, ParseError, ValueType, clean, parse

from kittum.core import Span
from kittum.documents import make_anchor
from kittum.extraction.model import Proposal
from kittum.extraction.numbers import (
    NUMBER,
    ascii_minus,
    normalize,
    printed_in,
    strip_label,
    well_formed,
)

if TYPE_CHECKING:
    from janus_pdf.document import TableCell as LayerCell

    from kittum.documents import Anchor, Layer
    from kittum.extraction.schema import CellShape, Kind, SchemaField

JANUS_VERSION = version("janus-pdf")

_CELL_TYPES: dict[CellShape, ValueType] = {
    "count_percentage.count": ValueType("count_percent", pick="count"),
    "count_percentage.percentage": ValueType("count_percent", pick="percent"),
    "estimate_interval.estimate": ValueType("estimate_interval", pick="estimate"),
    "estimate_interval.lower": ValueType("estimate_interval", pick="lower"),
    "estimate_interval.upper": ValueType("estimate_interval", pick="upper"),
    "mean_standard_deviation.mean": ValueType("mean_sd", pick="mean"),
    "mean_standard_deviation.standard_deviation": ValueType("mean_sd", pick="sd"),
}

_KIND_TYPES: dict[Kind, ValueType] = {
    "count": ValueType("integer"),
    "decimal": ValueType("decimal"),
    "percentage": ValueType("percent"),
    "ratio": ValueType("decimal"),
    "p_value": ValueType("p_value"),
    "text": ValueType("text"),
}

_NOT_REPORTED: frozenset[str] = frozenset(
    m.casefold()
    for m in (
        *ABSENT,
        "NE",
        "N/E",
        "ND",
        "N/D",
        "not estimable",
        "not reached",
        "not applicable",
        "not available",
        "not determinable",
        "--",
        "---",
    )
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", clean(text)).casefold().rstrip(":").strip()


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _norm(text)))


def _match_column(cols: dict[int, tuple[str, ...]], targets: tuple[str, ...]) -> list[int]:
    """The grid column indices matching `targets` (joined header path, single header, or subset)."""
    norm_targets = [_norm(t) for t in targets]
    # 1. Exact match on full header path ("Primary analysis set Control")
    exact_full = [
        col for col, path in cols.items() if _norm(" ".join(p for p in path if p)) in norm_targets
    ]
    if exact_full:
        return exact_full
    # 2. Exact match on any individual header level ("Vitamin C group", "P value")
    exact_part = [
        col for col, path in cols.items() if any(_norm(p) in norm_targets for p in path if p)
    ]
    if exact_part:
        return exact_part
    # 3. Token-level fallback for minor wording differences ("Vitamin C group" vs "Vitamin C")
    best_score = 0
    best: list[int] = []
    for target in targets:
        tw = _words(target)
        if not tw:
            continue
        for col, path in cols.items():
            for part in (p for p in path if p):
                pw = _words(part)
                if not pw:
                    continue
                if pw <= tw or tw <= pw:
                    score = len(pw & tw)
                    if score > best_score:
                        best_score = score
                        best = [col]
                    elif score == best_score and col not in best:
                        best.append(col)
    return best


def _locate_table_cells(
    layer: Layer,
    rows: tuple[str, ...],
    sections: tuple[str, ...],
    columns: tuple[str, ...],
) -> list[LayerCell]:
    """Find every table cell in `layer` matching the row, optional section, and column labels."""
    want_rows = {_norm(r) for r in rows}
    want_sections = {_norm(s) for s in sections}
    matches: list[LayerCell] = []
    for table in layer.tables:
        t_cells = [c for c in layer.cells if c.table_id == table.id]
        row_nums = sorted({c.row for c in t_cells})
        by_row = {r: [c for c in t_cells if c.row == r] for r in row_nums}
        body_rows = [
            r for r in row_nums if not all(c.role in ("title", "header") for c in by_row[r])
        ]
        if not body_rows:
            continue
        # Collect column header paths from the table's body cells.
        col_headers: dict[int, tuple[str, ...]] = {}
        for r in body_rows:
            for c in by_row[r]:
                if c.col > 0 and c.col not in col_headers:
                    col_headers[c.col] = c.header_path
        target_cols = _match_column(col_headers, columns) if columns else []
        if columns and not target_cols:
            continue

        section_stack: list[str] = []
        in_group = False
        for r in body_rows:
            rcells = by_row[r]
            label_cell = next((c for c in rcells if c.col == 0), None)
            label_text = _norm(layer.text[label_cell.start : label_cell.end]) if label_cell else ""
            has_values = any(c.col != 0 and layer.text[c.start : c.end].strip() for c in rcells)
            if label_text and not has_values:
                section_stack = [*section_stack, label_text] if in_group else [label_text]
                in_group = True
                continue
            in_group = False
            if label_text not in want_rows:
                continue
            if want_sections and not (set(section_stack) & want_sections):
                continue
            if columns:
                candidates = [c for c in rcells if c.col in target_cols and c.end > c.start]
            else:
                candidates = [
                    c
                    for c in sorted(rcells, key=lambda c: c.col)
                    if c.col > 0 and c.end > c.start and layer.text[c.start : c.end].strip()
                ]
            matches.extend(candidates)
    return matches


def _section_at(layer: Layer, offset: int, want_sections: set[str]) -> str | None:
    """The normalised section heading active at `offset`, or None if none precedes it."""
    current: str | None = None
    prev_end = 0
    for line in layer.lines:
        if line.start >= offset:
            break
        raw = layer.text[line.start : line.end].strip()
        if not raw:
            prev_end = line.end
            continue
        norm = _norm(raw)
        gap = layer.text[prev_end : line.start]
        after_blank = "\n\n" in gap
        is_heading_shape = (
            len(raw) <= 80
            and ":" not in raw
            and "=" not in raw
            and not raw.endswith(".")
            and (after_blank or (raw.isupper() and any(ch.isalpha() for ch in raw)))
        )
        if norm in want_sections or is_heading_shape:
            current = norm
        prev_end = line.end
    return current


def _parse(raw: str, field: SchemaField) -> tuple[str | None, str | None, bool]:
    """Return `(value, error, absent)` for `raw` under `field`'s kind and cell shape."""
    if clean(raw).casefold() in _NOT_REPORTED:
        return None, None, True
    labelled, _label = strip_label(normalize(raw))
    if clean(labelled).casefold() in _NOT_REPORTED:
        return None, None, True
    cell_shape = field.locate.cell if field.locate is not None else None
    vt = _CELL_TYPES[cell_shape] if cell_shape is not None else _KIND_TYPES[field.kind]
    try:
        parsed = parse(labelled, vt)
    except ParseError as e:
        if cell_shape == "count_percentage.count" and field.kind == "count":
            # A bare count ("0") printed without its percentage is still a valid count.
            try:
                parsed = parse(labelled, ValueType("integer"))
            except ParseError:
                return None, f"cannot read {raw!r}: {e}", False
        else:
            return None, f"cannot read {raw!r}: {e}", False
    if parsed.absent:
        return None, None, True
    if field.kind == "p_value" and isinstance(parsed.value, dict):
        comp = parsed.value["comparator"]
        val = parsed.value["value"]
        value = val if comp == "=" else f"{comp}{val}"
    else:
        value = str(parsed.value)
    problem = well_formed(value, field.kind)
    return (None, problem, False) if problem else (value, None, False)


def _narrow(layer: Layer, start: int, end: int, value: str) -> Span:
    """The value's own token inside a cell or line, when it occurs there once; else the whole."""
    text = ascii_minus(layer.text[start:end])
    hits = [m for m in NUMBER.finditer(text) if m.group(0).lstrip("+") == value]
    if len(hits) == 1:
        return Span(start + hits[0].start(), start + hits[0].end())
    return Span(start, end)


def run(
    layer: Layer, document_hash: str, fields: tuple[SchemaField, ...], name: str
) -> tuple[list[Proposal], dict[str, Anchor]]:
    """Janus proposals for every field, and the anchors they reference (not yet saved)."""
    del document_hash  # the layer carries its own document_hash
    jlayer = layer.to_janus()
    proposals: list[Proposal] = []
    anchors: dict[str, Anchor] = {}

    # Run all text_label fields in one `janus_pdf.extract` call.
    text_results: dict[str, Any] = {}
    text_spec_fields: dict[str, Any] = {}
    for idx, f in enumerate(fields):
        if f.locate is not None and f.locate.strategy == "text_label":
            text_spec_fields[f"f{idx}"] = {"label": list(f.locate.rows), "type": "text"}
    if text_spec_fields:
        spec = janus_pdf.load_spec({"name": name, "fields": text_spec_fields})
        ext = janus_pdf.extract(jlayer, spec)
        text_results = {r.path: r for r in ext.fields}

    def proposal(field: SchemaField, status, value=None, anchor=None, message=None, quote=None):
        return Proposal(
            key=field.key,
            value=value,
            unit=field.spec.unit if value is not None else None,
            status=status,
            path="janus",
            anchor_ids=(anchor.id,) if anchor is not None else (),
            message=message,
            quote=quote,
        )

    for idx, f in enumerate(fields):
        if f.locate is None:
            proposals.append(proposal(f, "missing", message="the schema gives Janus no locator"))
            continue

        span: tuple[int, int] | None = None
        raw: str | None = None

        if f.locate.strategy == "text_label":
            result = text_results.get(f"f{idx}")
            if result is None:
                proposals.append(proposal(f, "error", message="Janus returned no result"))
                continue
            if f.locate.sections and result.status in ("extracted", "ambiguous"):
                want_sections = {_norm(s) for s in f.locate.sections}
                pool = (
                    list(result.candidates)
                    if result.candidates
                    else [type("_C", (), {"anchors": result.anchors, "printed": result.printed})()]
                    if result.anchors
                    else []
                )
                in_section = [
                    c
                    for c in pool
                    if c.anchors
                    and _section_at(layer, c.anchors[0].start, want_sections) in want_sections
                ]
                if not in_section:
                    proposals.append(
                        proposal(
                            f,
                            "missing",
                            message=f"no match under section {f.locate.sections[0]!r}",
                        )
                    )
                    continue
                if len(in_section) > 1:
                    proposals.append(
                        proposal(
                            f,
                            "ambiguous",
                            message=f"{len(in_section)} matches under section {f.locate.sections[0]!r}",
                        )
                    )
                    continue
                first = in_section[0].anchors[0]
                span = (first.start, first.end)
                raw = in_section[0].printed or layer.text[first.start : first.end]
            elif result.status != "extracted" or not result.anchors:
                status = (
                    result.status
                    if result.status in ("missing", "ambiguous", "invalid")
                    else "error"
                )
                proposals.append(proposal(f, status, message=result.message or None))
                continue
            else:
                first = result.anchors[0]
                span = (first.start, first.end)
                raw = result.printed or layer.text[first.start : first.end]
        else:
            cells = _locate_table_cells(layer, f.locate.rows, f.locate.sections, f.locate.columns)
            if not cells:
                proposals.append(
                    proposal(f, "missing", message=f"no table cell matched {f.locate.rows[0]!r}")
                )
                continue
            if len(cells) > 1:
                proposals.append(
                    proposal(
                        f,
                        "ambiguous",
                        message=f"{len(cells)} cells match {f.locate.rows[0]!r}",
                    )
                )
                continue
            cell = cells[0]
            span = (cell.start, cell.end)
            raw = layer.text[cell.start : cell.end].strip()

        assert span is not None and raw is not None
        value, problem, absent = _parse(raw, f)
        if absent:
            proposals.append(proposal(f, "missing", message=f"the cell prints {raw!r}", quote=raw))
            continue
        if value is None:
            proposals.append(proposal(f, "invalid", message=problem, quote=raw))
            continue
        target = _narrow(layer, *span, value) if f.kind != "text" else Span(*span)
        if printed_in(value, f.kind, layer.text[target.start : target.end]) is None:
            proposals.append(
                proposal(f, "error", message="the located text does not print the value", quote=raw)
            )
            continue
        anchor = make_anchor(layer, target)
        anchors[str(anchor.id)] = anchor
        proposals.append(proposal(f, "extracted", value=value, anchor=anchor, quote=raw))
    return proposals, anchors
