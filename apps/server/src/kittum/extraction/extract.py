"""Both paths over one layer, validated and reconciled. No I/O except the model calls."""

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kittum.core import SystemClock
from kittum.extraction import janus_path, llm_path
from kittum.extraction.model import (
    Adjustment,
    IntervalKind,
    Proposal,
    ProposalSet,
    ValueInterval,
)
from kittum.extraction.reconcile import reconcile_all
from kittum.extraction.schema import QUANTITIES
from kittum.extraction.validators import validate

if TYPE_CHECKING:
    from kittum.core import Clock
    from kittum.documents import Anchor, Layer
    from kittum.extraction.llm_path import AgentConfig, Transcript
    from kittum.extraction.model import Reconciliation
    from kittum.extraction.schema import ExtractionSchema, SchemaField
    from kittum.models import LlmBackend


@dataclass(frozen=True)
class Extraction:
    proposals: ProposalSet
    anchors: dict[str, Anchor]  # by ID; not yet saved
    reconciliations: list[Reconciliation]
    transcript: Transcript | None = None
    fields: tuple[SchemaField, ...] = field(default=())


def extract(
    layer: Layer,
    document_hash: str,
    schema: ExtractionSchema,
    fields: tuple[SchemaField, ...],
    *,
    backend: LlmBackend | None = None,
    agent: AgentConfig | None = None,
    clock: Clock | None = None,
) -> Extraction:
    """Run the Janus path and, with a backend and an agent config, the LLM path; validate each
    path on its own; reconcile per semantic key."""
    janus, anchors = janus_path.run(layer, document_hash, fields, schema.name)
    proposals: list[Proposal] = validate(janus, fields, schema)
    transcript = None
    if agent is not None:
        if backend is None:
            llm = [
                Proposal(
                    key=f.key,
                    value=None,
                    unit=None,
                    status="error",
                    path="llm",
                    anchor_ids=(),
                    message=f"no backend serves {agent.model_id}",
                )
                for f in fields
            ]
        else:
            llm, found, transcript = llm_path.run(
                layer, fields, backend, agent, clock or SystemClock()
            )
            anchors = {**anchors, **found}
        proposals += validate(llm, fields, schema)
    proposals = _annotate_estimates(proposals, fields, anchors)
    return Extraction(
        proposals=ProposalSet(layer_id=layer.id, proposals=tuple(proposals)),
        anchors=anchors,
        reconciliations=reconcile_all(fields, proposals),
        transcript=transcript,
        fields=fields,
    )


_UNADJUSTED = re.compile(r"\b(unadjusted|crude)\b", re.IGNORECASE)
_ADJUSTED_ABBR = re.compile(r"\b(AOR|aOR|AOdds|aHR|AHR|aRR|ARR)\b")
_ADJUSTED = re.compile(r"\badjusted\b", re.IGNORECASE)
_NUMBER = r"[-\u2212\u2013]?\d+(?:[.,\u00b7]\d+)?"
_KIND_MAP: dict[str, IntervalKind] = {
    "ci": "ci",
    "confidence interval": "ci",
    "cri": "cri",
    "credible interval": "cri",
    "pi": "pi",
    "prediction interval": "pi",
    "iqr": "iqr",
    "interquartile range": "iqr",
    "range": "range",
}
_KIND_PATTERN = (
    r"confidence\s+interval|credible\s+interval|prediction\s+interval"
    r"|interquartile\s+range|CrI|CI|PI|IQR|range"
)


def infer_adjustment(text: str) -> Adjustment | None:
    if _UNADJUSTED.search(text):
        return "unadjusted"
    if _ADJUSTED_ABBR.search(text) or _ADJUSTED.search(text):
        return "adjusted"
    return None


def infer_interval(value: str, spans: list[str], default_level: str | None) -> ValueInterval | None:
    norm_value = value.replace("\u2212", "-")
    pattern = re.compile(
        rf"(?<![\d.,\u00b7]){re.escape(norm_value)}\s*[(\[]\s*"
        rf"(?:(?P<level>\d{{2}}(?:\.\d+)?)\s*%\s*)?"
        rf"(?:(?P<kind>{_KIND_PATTERN})\b[:\s]*)?"
        rf"(?:(?P<level_after>\d{{2}}(?:\.\d+)?)\s*%\s*[:\s]*)?"
        rf"(?P<lower>{_NUMBER})\s*(?:[;,\u2013\u2014]|\bto\b|-)\s*(?P<upper>{_NUMBER})\s*[)\]]",
        re.IGNORECASE,
    )
    for span in spans:
        norm_span = span.replace("\u2212", "-")
        match = pattern.search(norm_span)
        if match:
            raw_kind = match.group("kind")
            kind: IntervalKind = (
                _KIND_MAP[" ".join(raw_kind.lower().split())] if raw_kind is not None else "ci"
            )
            raw_level = match.group("level") or match.group("level_after")
            if raw_level is not None:
                level: str | None = f"{raw_level}%"
            elif kind in ("ci", "cri", "pi"):
                level = default_level
            else:
                level = None
            return ValueInterval(
                kind=kind,
                level=level,
                lower=match.group("lower").replace("\u2212", "-").replace("\u2013", "-"),
                upper=match.group("upper").replace("\u2212", "-").replace("\u2013", "-"),
            )
    return None


_infer_adjustment = infer_adjustment
_infer_interval = infer_interval


def _cell_key(field: SchemaField) -> tuple[str, str, str, str, str, str]:
    k = field.key
    return (k.endpoint, k.arm, k.timepoint, k.analysis_set, k.subpopulation, k.data_cut)


def _annotate_estimates(
    proposals: list[Proposal],
    fields: tuple[SchemaField, ...],
    anchors: dict[str, Anchor],
) -> list[Proposal]:
    """Attach structured `adjustment` and `interval` to effect-estimate proposals when known."""
    by_key = {f.key: f for f in fields}
    # Index sibling ci_lower / ci_upper proposals by (path, cell_key, quantity)
    siblings: dict[tuple[str, tuple[str, str, str, str, str, str], str], str] = {}
    for p in proposals:
        if (
            p.status == "extracted"
            and p.value is not None
            and p.key.quantity in ("ci_lower", "ci_upper")
        ):
            f = by_key.get(p.key)
            if f is not None:
                siblings[(p.path, _cell_key(f), p.key.quantity)] = p.value

    out: list[Proposal] = []
    for p in proposals:
        f = by_key.get(p.key)
        q = QUANTITIES.get(p.key.quantity)
        if f is None or q is None or not q.estimate:
            out.append(p)
            continue
        spans: list[str] = []
        if p.quote:
            spans.append(p.quote)
        for aid in p.anchor_ids:
            anchor = anchors.get(str(aid))
            if anchor is not None:
                spans.append(anchor.quote.exact)
                for cell in anchor.cells:
                    spans.extend(h for h in cell.header_path if h)
        adjustment = p.adjustment or f.spec.adjustment or _infer_adjustment(f.spec.description)
        if adjustment is None:
            for span in spans:
                adjustment = _infer_adjustment(span)
                if adjustment is not None:
                    break
        interval = p.interval
        if interval is None:
            cell = _cell_key(f)
            lo = siblings.get((p.path, cell, "ci_lower"))
            hi = siblings.get((p.path, cell, "ci_upper"))
            if lo is not None or hi is not None:
                interval = ValueInterval(
                    kind="ci",
                    level=f.spec.interval_level or "95%",
                    lower=lo,
                    upper=hi,
                )
            elif p.status == "extracted" and p.value is not None:
                interval = _infer_interval(p.value, spans, f.spec.interval_level)
        if adjustment != p.adjustment or interval != p.interval:
            out.append(p.model_copy(update={"adjustment": adjustment, "interval": interval}))
        else:
            out.append(p)
    return out
