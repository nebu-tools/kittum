"""Focused unit tests for the `janus-pdf` extraction adapter."""

import pymupdf
from janus_pdf.document import recipe_hash

from kittum.core import canonical_json, new_id, sha256_hex
from kittum.documents import Layer, PyMuPDFParser
from kittum.documents.testing import TextParser
from kittum.extraction import load_schema
from kittum.extraction.janus_path import _parse, run


def _make_layer(parser: PyMuPDFParser | TextParser, data: bytes) -> Layer:
    raw = parser.parse(data)
    return Layer(
        id=new_id(),
        document_id=new_id(),
        document_hash=sha256_hex(data),
        recipe=parser.recipe,
        recipe_hash=recipe_hash(parser.recipe),
        output_hash=sha256_hex(canonical_json(raw)),
        **raw.model_dump(),
    )


def test_missing_column_hints_preserve_ambiguity_across_competing_columns() -> None:
    schema = load_schema(
        """
name: arm selection
arms: [{id: treatment, label: Treatment}, {id: control, label: Control}]
endpoints:
- id: participants
  label: Participants
  timepoints: [{id: baseline, label: Baseline}]
  locate: {rows: [Participants]}
  quantities: [{quantity: n_analysed, arms: [treatment, control]}]
"""
    )
    pdf = pymupdf.open()
    page = pdf.new_page()
    xs = [40, 190, 290, 390]
    for r, row in enumerate([["Outcome", "Treatment", "Control"], ["Participants", "10", "100"]]):
        for c, text in enumerate(row):
            page.insert_text((xs[c] + 3, 114 + r * 20), text, fontsize=8)
    for r in range(3):
        page.draw_line((40, 100 + r * 20), (390, 100 + r * 20))
    for x in xs:
        page.draw_line((x, 100), (x, 140))

    layer = _make_layer(PyMuPDFParser(), pdf.tobytes())
    proposals, _ = run(layer, layer.document_hash, schema.fields(new_id(), new_id()), schema.name)
    assert [(p.key.arm, p.status, p.value) for p in proposals] == [
        ("treatment", "ambiguous", None),
        ("control", "ambiguous", None),
    ]


def test_text_label_locators_disambiguate_with_section_hints() -> None:
    schema = load_schema(
        """
name: section disambiguation
arms: [{id: treatment, label: Treatment}]
endpoints:
- id: mean
  label: Mean
  timepoints: [{id: baseline, label: Baseline}]
  locate: {strategy: text_label, rows: [Result], sections: [TREATMENT]}
  quantities: [{quantity: mean, arms: [treatment]}]
"""
    )
    fields = schema.fields(new_id(), new_id())
    layer = _make_layer(TextParser(["TREATMENT\nResult: 10\n\nCONTROL\nResult: 100"]), b"sections")
    proposals, _ = run(layer, layer.document_hash, fields, schema.name)
    assert [(p.status, p.value) for p in proposals] == [("extracted", "10")]

    # A single match under an unrelated section is not extracted when sections are required.
    wrong = _make_layer(TextParser(["CONTROL\nResult: 100"]), b"wrong-section")
    proposals_wrong, _ = run(wrong, wrong.document_hash, fields, schema.name)
    assert [(p.status, p.value) for p in proposals_wrong] == [("missing", None)]


def test_not_reported_markers_map_to_missing_including_text_and_ne() -> None:
    schema = load_schema(
        """
name: absent markers
arms: [{id: treatment, label: Treatment}]
endpoints:
- id: summary
  label: Summary
  timepoints: [{id: baseline, label: Baseline}]
  locate: {strategy: text_label, rows: [Note]}
  quantities:
  - {quantity: description, arms: [treatment]}
  - {quantity: n_analysed, arms: [treatment]}
"""
    )
    text_field, count_field = schema.fields(new_id(), new_id())
    assert _parse("NR", text_field) == (None, None, True)
    assert _parse("NE", count_field) == (None, None, True)
    assert _parse("Median: N/A", count_field) == (None, None, True)

    layer = _make_layer(TextParser(["Note: NR"]), b"nr-text")
    proposals, _ = run(layer, layer.document_hash, (text_field,), schema.name)
    assert [(p.status, p.value) for p in proposals] == [("missing", None)]
