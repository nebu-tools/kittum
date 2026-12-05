"""What the full-text screen shows beside the page, and the reviewer's "wrong document".

Mentions come from the protocol, never from the AI, so a reviewer may see them before deciding
(DESIGN.md, "Reviewer workbench"). Each criterion's terms are its keywords and the content words
of its wording; a mention is every whole-word occurrence in the layer, in document order, as an
unsaved anchor. Adopting one saves it (`POST /api/layers/{id}/anchors` with its offsets). Once the
reviewer's own provisional decision revealed the AI's reading, its verified quote comes as an
unsaved anchor too, so the page can highlight it in place.

A reviewer who finds that the PDF shown is not the record's report marks it as the wrong document
(`mark_wrong_document`): the item leaves screening, the document is detached from the record, and
the record has no full text again. That is not an exclusion.
"""

import re
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from kittum.app.lifecycle import FullText, LifecycleError, full_text
from kittum.appraisal import void_for_document as void_appraisals_for_document
from kittum.core import Id, Record, Span, new_id, sha256_hex
from kittum.documents import Anchor, PyMuPDFParser, derive, ingest, make_anchor
from kittum.extraction import invalidate_document_acceptances
from kittum.ledger import EventDraft
from kittum.runs import CommandIdReused, PostgresReceipts, Receipt

if TYPE_CHECKING:
    from kittum.app.context import AppContext
    from kittum.db import Tx
    from kittum.documents import Layer
    from kittum.protocol import Criterion
    from kittum.screening import AiColumn, QuoteSpan, Reveal

FULL_TEXT_DETACHED = "project.full_text_detached"
FULL_TEXT_REPLACED = "project.full_text_replaced"

MAX_MENTIONS = 40
"""Per criterion; a term on every page helps nobody."""

# Words of criterion wordings that say nothing about a particular record.
_COMMON = frozenset(
    [
        "about",
        "above",
        "after",
        "again",
        "against",
        "among",
        "another",
        "arm",
        "arms",
        "before",
        "being",
        "below",
        "between",
        "both",
        "compares",
        "control",
        "controls",
        "during",
        "either",
        "every",
        "first",
        "following",
        "follow",
        "form",
        "forms",
        "groups",
        "including",
        "least",
        "other",
        "others",
        "receives",
        "received",
        "report",
        "reports",
        "should",
        "since",
        "single",
        "start",
        "status",
        "their",
        "there",
        "these",
        "those",
        "three",
        "through",
        "treatment",
        "under",
        "until",
        "which",
        "while",
        "within",
        "without",
        "years",
        "older",
    ]
)


class CriterionMentions(Record):
    criterion_id: str
    terms: tuple[str, ...]
    mentions: tuple[Anchor, ...]


class AssignmentFullText(Record):
    """The full text behind a reviewer's full-text assignment."""

    document_id: Id
    layer_id: Id
    page_count: int | None
    licence: str | None
    mentions: tuple[CriterionMentions, ...]
    ai_quote: Anchor | None = None
    """The verified quote of the AI's reading shown after the reviewer's own provisional
    decision, as an unsaved anchor; None before that, and when the quote is not in the text."""


class ConflictFullText(Record):
    """The full text behind a full-text conflict, for the adjudicator."""

    document_id: Id
    layer_id: Id
    page_count: int | None
    licence: str | None
    mentions: tuple[CriterionMentions, ...]
    ai_quotes: dict[str, Anchor]
    """The AI's verified quotes on the page, by criterion ID, as unsaved anchors. Empty until
    the adjudicator has adjudicated the conflict."""


class WrongDocument(Record):
    recorded_at: datetime


class ReplacedFullText(Record):
    """Result of the methods lead replacing a report's PDF with a new one."""

    full_text: FullText
    previous_document_id: Id
    stages_affected: int
    decisions_voided: int
    conflicts_withdrawn: int
    recorded_at: datetime


def terms(criterion: Criterion, language: str = "en") -> tuple[str, ...]:
    """Keywords, then content words of the wording (five letters or more), lower-cased."""
    text = criterion.text.get(language) or next(iter(criterion.text.values()))
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{4,}", text)]
    found = [k.lower() for k in criterion.keywords] + [w for w in words if w not in _COMMON]
    return tuple(dict.fromkeys(found))


def mentions(layer: Layer, criteria: tuple[Criterion, ...]) -> tuple[CriterionMentions, ...]:
    out = []
    for criterion in criteria:
        found = terms(criterion)
        spans: dict[int, Span] = {}
        for term in found:
            # A term matches as a word or a word's beginning ("smoke" finds "smokers").
            pattern = re.compile(rf"(?<![\w-]){re.escape(term.rstrip('s'))}[\w-]*", re.IGNORECASE)
            for m in pattern.finditer(layer.text):
                spans.setdefault(m.start(), Span(m.start(), m.end()))
        ordered = [spans[k] for k in sorted(spans)][:MAX_MENTIONS]
        out.append(
            CriterionMentions(
                criterion_id=criterion.id,
                terms=found,
                mentions=tuple(make_anchor(layer, s) for s in ordered),
            )
        )
    return tuple(out)


def ai_quote(layer: Layer, reveal: Reveal | None) -> Anchor | None:
    """The revealed quote on the page."""
    return _on_page(layer, reveal.quote_span if reveal else None)


def ai_quotes(layer: Layer, ai: AiColumn | None) -> dict[str, Anchor]:
    """Each verified quote of the AI column on the page, by criterion ID."""
    if ai is None:
        return {}
    return {
        cid: anchor
        for cid, span in ai.quote_spans.items()
        if (anchor := _on_page(layer, span)) is not None
    }


def _on_page(layer: Layer, span: QuoteSpan | None) -> Anchor | None:
    """A quote span of a full-text item as an anchor. The item's text is its layer's text, so
    text offsets are layer offsets; a span in the title is not on the page."""
    if span is None or span.part != "text" or span.end > len(layer.text):
        return None
    return make_anchor(layer, Span(span.start, span.end))


def mark_wrong_document(
    tx: Tx,
    ctx: AppContext,
    project_id: Id,
    *,
    command_id: Id,
    reviewer_id: Id,
    assignment_id: Id,
    expected_etag: str,
    document_id: Id,
    note: str | None = None,
) -> WrongDocument:
    """The PDF of one of the reviewer's full-text assignments is not the record's report.

    The record leaves every full-text stage (`Screening.withdraw_item`), the document is detached from the
    record, and the ledger records who said so, when, and the note. The record then has no full
    text again: the retrieval list shows it as missing and PRISMA counts it as not retrieved. It is
    not an exclusion. `document_id` is the PDF the reviewer saw; if the record's full text is
    another one by now, nothing changes. A retry with the same `command_id` returns the first
    result.
    """
    screening = ctx.screening()
    ledger = ctx.require_ledger()
    # One operation under the project's command lock: a retry that arrives while the first
    # request is still running waits here, then finds its detachment and returns it.
    screening.lock_project(tx, project_id)
    done = tx.execute(
        "select recorded_at from full_text_detachment where command_id = %s", (command_id,)
    ).fetchone()
    if done is not None:
        return WrongDocument(recorded_at=done["recorded_at"])
    ref, info, _ = screening.assignment_source(tx, project_id, reviewer_id, assignment_id)
    found = full_text(tx, project_id, ref)
    if found is None or found.document_id != document_id:
        raise LifecycleError("This PDF is no longer the record's full text. Reload the queue.")
    screening.withdraw_item(
        tx,
        command_id=command_id,
        project_id=project_id,
        reviewer_id=reviewer_id,
        assignment_id=assignment_id,
        expected_etag=expected_etag,
        reason="wrong_document",
    )
    note = (note or "").strip() or None
    event = ledger.append(
        tx,
        EventDraft(
            project_id=project_id,
            type=FULL_TEXT_DETACHED,
            schema_version=1,
            actor_id=reviewer_id,
            payload={
                "item_ref": ref,
                "document_id": str(found.document_id),
                "layer_id": str(found.layer_id),
                "stage_id": str(info.stage_id),
                "reason": "wrong_document",
                "note": note,
            },
        ),
    )
    tx.execute("delete from full_text where project_id = %s and item_ref = %s", (project_id, ref))
    tx.execute(
        "insert into full_text_detachment (id, project_id, item_ref, document_id, reason, note,"
        " actor_id, command_id, event_id, recorded_at)"
        " values (%s, %s, %s, %s, 'wrong_document', %s, %s, %s, %s, %s)",
        (
            new_id(),
            project_id,
            ref,
            found.document_id,
            note,
            reviewer_id,
            command_id,
            event.event_id,
            event.recorded_at,
        ),
    )
    return WrongDocument(recorded_at=event.recorded_at)


def replace_full_text(
    tx: Tx,
    ctx: AppContext,
    project_id: Id,
    item_ref: str,
    pdf: bytes,
    *,
    command_id: Id,
    actor_id: Id,
    reason: str,
    licence: str | None = None,
) -> ReplacedFullText:
    """Replace a report's full-text PDF with a new one (methods lead action).

    Records a `project.full_text_replaced` ledger event naming the old and new documents, actor,
    and reason; replaces the report's active `full_text` row; and voids all decisions made on the
    old PDF in every affected full-text stage so the report returns to reviewers' queues while
    keeping historical cutoffs and PRISMA counts consistent.
    """
    clean_reason = reason.strip()
    if not clean_reason:
        raise LifecycleError("Replacing a PDF requires a reason.")
    pdf_hash = sha256_hex(pdf)
    screening = ctx.screening()
    ledger = ctx.require_ledger()
    receipts = ctx.receipts or PostgresReceipts()
    screening.lock_project(tx, project_id)
    stored = receipts.find(tx, command_id)
    done = tx.execute(
        "select * from full_text_replacement where command_id = %s",
        (command_id,),
    ).fetchone()
    if stored is not None or done is not None:
        if (
            stored is None
            or done is None
            or stored.project_id != project_id
            or stored.type != FULL_TEXT_REPLACED
        ):
            used_for = stored.type if stored is not None else FULL_TEXT_REPLACED
            raise CommandIdReused(f"command {command_id} was already used for {used_for}")
        if (
            done["project_id"] != project_id
            or done["item_ref"] != item_ref
            or done["artifact_hash"].strip() != pdf_hash
            or done["reason"] != clean_reason
            or done["requested_licence"] != licence
        ):
            raise CommandIdReused(
                f"command {command_id} was already used with a different replacement payload"
            )
        return ReplacedFullText(
            full_text=FullText(
                item_ref=done["item_ref"],
                document_id=done["document_id"],
                layer_id=done["layer_id"],
                page_count=done["page_count"],
                licence=done["licence"],
            ),
            previous_document_id=done["previous_document_id"],
            stages_affected=done["stages_affected"],
            decisions_voided=done["decisions_voided"],
            conflicts_withdrawn=done["conflicts_withdrawn"],
            recorded_at=done["recorded_at"],
        )
    old = full_text(tx, project_id, item_ref)
    if old is None:
        raise LifecycleError(f"record {item_ref} has no full text to replace")
    document = ingest(tx, ctx.artifacts, pdf)
    layer = derive(tx, document, PyMuPDFParser(), artifacts=ctx.artifacts)
    effective_licence = licence if licence is not None else old.licence
    event = ledger.append(
        tx,
        EventDraft(
            project_id=project_id,
            type=FULL_TEXT_REPLACED,
            schema_version=1,
            actor_id=actor_id,
            payload={
                "item_ref": item_ref,
                "old_document_id": str(old.document_id),
                "old_layer_id": str(old.layer_id),
                "document_id": str(document.id),
                "layer_id": str(layer.id),
                "artifact_hash": document.artifact_hash,
                "licence": effective_licence,
                "reason": clean_reason,
            },
        ),
    )
    tx.execute(
        "update full_text set document_id = %s, layer_id = %s, licence = %s, event_id = %s"
        " where project_id = %s and item_ref = %s",
        (document.id, layer.id, effective_licence, event.event_id, project_id, item_ref),
    )
    invalidate_document_acceptances(
        tx,
        ledger,
        project_id=project_id,
        report_id_ref=item_ref,
        document_id=old.document_id,
        actor_id=actor_id,
        reason=clean_reason,
        clock=ctx.clock,
    )
    void_appraisals_for_document(
        tx,
        ledger,
        project_id=project_id,
        report_id_ref=item_ref,
        document_id=old.document_id,
        actor_id=actor_id,
        reason=clean_reason,
    )
    reset = screening.reset_full_text_item(
        tx,
        command_id=uuid.uuid5(command_id, "screening.reset_full_text_item"),
        project_id=project_id,
        actor_id=actor_id,
        item_ref=item_ref,
        text=layer.text,
        reason=clean_reason,
    )
    last_row = tx.execute(
        "select max(seq) as seq from audit_event where project_id = %s",
        (project_id,),
    ).fetchone()
    last_seq = int(last_row["seq"]) if last_row and last_row["seq"] is not None else event.seq
    receipts.save(
        tx,
        Receipt(
            command_id=command_id,
            project_id=project_id,
            type=FULL_TEXT_REPLACED,
            accepted_at=event.recorded_at,
            event_seqs=tuple(range(event.seq, last_seq + 1)),
        ),
    )
    tx.execute(
        "insert into full_text_replacement (id, project_id, item_ref, previous_document_id,"
        " document_id, layer_id, page_count, artifact_hash, licence, requested_licence, reason,"
        " stages_affected, decisions_voided, conflicts_withdrawn, actor_id, command_id, event_id,"
        " recorded_at) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s)",
        (
            new_id(),
            project_id,
            item_ref,
            old.document_id,
            document.id,
            layer.id,
            document.page_count,
            document.artifact_hash,
            effective_licence,
            licence,
            clean_reason,
            reset.stages_affected,
            reset.decisions_voided,
            reset.conflicts_withdrawn,
            actor_id,
            command_id,
            event.event_id,
            event.recorded_at,
        ),
    )
    updated = FullText(
        item_ref=item_ref,
        document_id=document.id,
        layer_id=layer.id,
        page_count=document.page_count,
        licence=effective_licence,
    )
    return ReplacedFullText(
        full_text=updated,
        previous_document_id=old.document_id,
        stages_affected=reset.stages_affected,
        decisions_voided=reset.decisions_voided,
        conflicts_withdrawn=reset.conflicts_withdrawn,
        recorded_at=event.recorded_at,
    )


__all__ = [
    "FULL_TEXT_DETACHED",
    "FULL_TEXT_REPLACED",
    "MAX_MENTIONS",
    "AssignmentFullText",
    "ConflictFullText",
    "CriterionMentions",
    "ReplacedFullText",
    "WrongDocument",
    "ai_quote",
    "ai_quotes",
    "mark_wrong_document",
    "mentions",
    "replace_full_text",
    "terms",
]
