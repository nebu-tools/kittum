"""Lead replaces a wrong PDF after someone has decided the report (Issue #8).

Replaces the active full text, records a ledger event naming old and new documents, actor, and
reason, voids decisions made on the old PDF in every affected full-text stage, returns the report
to reviewers' queues, and keeps PRISMA counts consistent as of each cutoff.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from kittum.api import AppContext, create_app
from kittum.app import FULL_TEXT_REPLACED, job_handlers
from kittum.app.demo import DATA, PDFS, PROTOCOL, demo_judge
from kittum.core import new_id
from kittum.ledger import PostgresLedger
from kittum.models import ModelRegistry
from kittum.runs import CommandRejected, PostgresJobQueue, PostgresReceipts, Worker
from kittum.settings import Settings
from kittum.storage import MemoryStore
from tests.documents.conftest import savepoint_db
from tests.protocol.support import publish_through_api

if TYPE_CHECKING:
    from kittum.db import Tx

pytestmark = pytest.mark.postgres

SENTINELS = PROTOCOL.parents[1] / "sentinels" / "nicotine-replacement.yaml"
LESOTHO = PDFS / "gerber2026-lesotho-t2d-crct.pdf"
VITAMIN_C = PDFS / "li2026-vitamin-c-kidney-biopsy-rct.pdf"
TRIAL = "Community health worker-led"
SCOPE = "nrt-vs-control"


def _make_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    return doc.tobytes()


def test_lead_replaces_wrong_pdf_after_full_text_decisions_and_prisma_stays_consistent(
    pg: Tx,
) -> None:
    queue = PostgresJobQueue()
    ctx = AppContext(
        settings=Settings(
            database_url="postgresql://unused",
            artifact_dir=Path("unused"),
            upload_max_bytes=2_000_000,
        ),
        db=savepoint_db(pg),
        artifacts=MemoryStore(),
        ledger=PostgresLedger(),
        judge=demo_judge(ModelRegistry.load()),
        queue=queue,
        receipts=PostgresReceipts(),
    )
    client = TestClient(create_app(ctx))
    worker = Worker(
        ctx.db, queue, job_handlers(ctx), name="ft-replace", lease=timedelta(minutes=30)
    )

    def ok(response: Any, status: int = 200) -> Any:
        assert response.status_code == status, response.text
        return response.json()

    def work() -> None:
        while worker.run_once():
            pass

    def now_timing() -> dict[str, str]:
        now = datetime.now(UTC)
        return {
            "shown_at": (now - timedelta(seconds=3)).isoformat(),
            "decided_at": now.isoformat(),
        }

    project = ok(client.post("/api/projects", json={"name": "NRT", "lead_name": "Morgan"}), 201)
    pid = project["id"]
    lead = project["members"][0]["actor_id"]
    people = {"Morgan": lead}
    for name, role in (
        ("Sam", "reviewer"),
        ("Jun", "reviewer"),
        ("Rita", "auditor"),
        ("Elena", "adjudicator"),
    ):
        body = {"display_name": name, "roles": [role], "added_by": lead}
        people[name] = ok(client.post(f"/api/projects/{pid}/members", json=body), 201)["actor_id"]

    source = ok(client.post("/api/protocol/parse", json={"text": PROTOCOL.read_text()}))["source"]
    publish_through_api(client, pid, source, lead)
    # Import search and build corpus.
    ok(
        client.post(
            f"/api/projects/{pid}/search/import",
            json={
                "actor_id": lead,
                "plan": {
                    "topic_id": "TRIALS",
                    "source": "citation_search",
                    "platform": "Lists",
                    "strategy": "x",
                },
                "format": "ris",
                "data": (DATA / "citation_search.ris").read_text(),
            },
        ),
    )
    ok(client.post(f"/api/projects/{pid}/corpus/ingest", json={"actor_id": lead}), 201)

    # Open title_abstract stage and include TRIAL by both screeners.
    sentinels = ok(
        client.post(
            f"/api/projects/{pid}/screening/sentinels/parse",
            json={"text": SENTINELS.read_text()},
        )
    )
    ok(
        client.post(
            f"/api/projects/{pid}/screening/stages",
            json={
                "scope_id": SCOPE,
                "stage": "title_abstract",
                "actor_id": lead,
                "reveal": "never",
                "sentinels": sentinels,
            },
        ),
        201,
    )
    work()

    for name in ("Sam", "Jun"):
        hdr = {"X-Kittum-Reviewer": people[name]}
        q = ok(
            client.get(
                f"/api/projects/{pid}/screening/queue",
                params={"scope_id": SCOPE, "stage": "title_abstract", "limit": 50},
                headers=hdr,
            )
        )
        for item in q:
            outcome = "include" if item["title"].startswith(TRIAL) else "exclude"
            decision: dict[str, Any] = {"outcome": outcome}
            if outcome == "exclude":
                decision["reason_criterion_id"] = "INT"
            ok(
                client.post(
                    f"/api/projects/{pid}/screening/assignments/{item['assignment_id']}/decide",
                    headers=hdr,
                    json={
                        "command_id": str(new_id()),
                        "decision": decision,
                        "phase": "provisional",
                        "expected_etag": item["etag"],
                        "timing": now_timing(),
                    },
                )
            )

    # Attach initial (wrong) PDF to TRIAL and a sentinel PDF, then open full_text stage.
    lead_hdr = {"X-Kittum-Reviewer": lead}
    retrieval = ok(client.get(f"/api/projects/{pid}/full-texts", headers=lead_hdr))
    trial_item = next(r for r in retrieval if r["title"].startswith(TRIAL))
    ref = trial_item["item_ref"]

    wrong_pdf = _make_pdf("Wrong document: conference abstract only, not the full trial report.")
    old_ft = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}",
            params={"actor_id": lead},
            content=wrong_pdf,
            headers={"Content-Type": "application/pdf"},
        ),
        201,
    )
    ok(
        client.post(
            f"/api/projects/{pid}/full-text-sentinels",
            params={"actor_id": lead, "title": "Sentinel trial", "expected_outcome": "include"},
            content=VITAMIN_C.read_bytes(),
            headers={"Content-Type": "application/pdf"},
        ),
        201,
    )
    ok(
        client.post(
            f"/api/projects/{pid}/screening/stages",
            json={"scope_id": SCOPE, "stage": "full_text", "actor_id": lead, "reveal": "never"},
        ),
        201,
    )
    work()

    # Both screeners decide the TRIAL report on the wrong PDF (include).
    for name in ("Sam", "Jun"):
        hdr = {"X-Kittum-Reviewer": people[name]}
        q = ok(
            client.get(
                f"/api/projects/{pid}/screening/queue",
                params={"scope_id": SCOPE, "stage": "full_text", "limit": 20},
                headers=hdr,
            )
        )
        item = next(i for i in q if i["title"].startswith(TRIAL))
        ok(
            client.post(
                f"/api/projects/{pid}/screening/assignments/{item['assignment_id']}/decide",
                headers=hdr,
                json={
                    "command_id": str(new_id()),
                    "decision": {"outcome": "include"},
                    "phase": "provisional",
                    "expected_etag": item["etag"],
                    "timing": now_timing(),
                },
            )
        )

    # Record cutoff before replacement and verify PRISMA shows 1 assessed, 1 included.
    cutoff_before = ok(client.get(f"/api/projects/{pid}/audit/as-of", headers=lead_hdr))[
        "cutoff_seq"
    ]
    prisma_before = ok(
        client.get(
            f"/api/projects/{pid}/audit/as-of",
            params={"cutoff_seq": cutoff_before},
            headers=lead_hdr,
        )
    )["flows"][0]
    assert prisma_before["reports_assessed"] == 1
    assert prisma_before["reports_included"] == 1
    assert prisma_before["reports_awaiting_assessment"] == 0

    # Non-lead is forbidden (403).
    forbidden = client.post(
        f"/api/projects/{pid}/full-texts/{ref}/replace",
        params={
            "actor_id": people["Sam"],
            "command_id": str(new_id()),
            "reason": "Wrong PDF",
        },
        content=LESOTHO.read_bytes(),
        headers={"Content-Type": "application/pdf"},
    )
    assert forbidden.status_code == 403

    # Non-PDF is rejected (415).
    not_pdf = client.post(
        f"/api/projects/{pid}/full-texts/{ref}/replace",
        params={"actor_id": lead, "command_id": str(new_id()), "reason": "Wrong PDF"},
        content=b"not a pdf at all",
        headers={"Content-Type": "application/pdf"},
    )
    assert not_pdf.status_code == 415

    # Oversized upload is rejected (413).
    too_big = client.post(
        f"/api/projects/{pid}/full-texts/{ref}/replace",
        params={"actor_id": lead, "command_id": str(new_id()), "reason": "Wrong PDF"},
        content=b"%PDF-1.4\n" + b"0" * 2_100_000,
        headers={"Content-Type": "application/pdf"},
    )
    assert too_big.status_code == 413

    # Lead replaces the wrong PDF with the real trial PDF.
    replaced = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}/replace",
            params={
                "actor_id": lead,
                "command_id": str(new_id()),
                "reason": "Earlier upload was only the conference abstract.",
                "licence": "CC BY 4.0",
            },
            content=LESOTHO.read_bytes(),
            headers={"Content-Type": "application/pdf"},
        )
    )
    assert replaced["previous_document_id"] == old_ft["document_id"]
    assert replaced["full_text"]["document_id"] != old_ft["document_id"]
    assert replaced["stages_affected"] == 1
    assert replaced["decisions_voided"] == 2

    # Ledger records the replacement event with old/new document IDs and reason.
    events = ok(
        client.get(
            f"/api/projects/{pid}/audit/events",
            params={"type": FULL_TEXT_REPLACED},
            headers=lead_hdr,
        )
    )["events"]
    assert len(events) == 1
    payload = events[0]["payload"]
    assert payload["old_document_id"] == old_ft["document_id"]
    assert payload["document_id"] == replaced["full_text"]["document_id"]
    assert payload["reason"] == "Earlier upload was only the conference abstract."

    # PRISMA at the earlier cutoff is unchanged; at the head cutoff, the report awaits assessment.
    prisma_old_cutoff = ok(
        client.get(
            f"/api/projects/{pid}/audit/as-of",
            params={"cutoff_seq": cutoff_before},
            headers=lead_hdr,
        )
    )["flows"][0]
    assert prisma_old_cutoff["reports_assessed"] == 1
    assert prisma_old_cutoff["reports_included"] == 1

    prisma_after = ok(client.get(f"/api/projects/{pid}/audit/as-of", headers=lead_hdr))["flows"][0]
    assert prisma_after["reports_assessed"] == 0
    assert prisma_after["reports_included"] == 0
    assert prisma_after["reports_awaiting_assessment"] == 1
    assert prisma_after["reports_not_retrieved"] == 0

    # After the worker re-judges the new PDF, the report is back in both reviewers' queues!
    work()
    for name in ("Sam", "Jun"):
        hdr = {"X-Kittum-Reviewer": people[name]}
        q = ok(
            client.get(
                f"/api/projects/{pid}/screening/queue",
                params={"scope_id": SCOPE, "stage": "full_text", "limit": 20},
                headers=hdr,
            )
        )
        assert any(i["title"].startswith(TRIAL) for i in q)


def _setup_full_text_project(pg: Tx, initial_pdf: bytes) -> dict[str, Any]:
    """Build a project with one report included at title/abstract and full_text with `initial_pdf`."""
    queue = PostgresJobQueue()
    ctx = AppContext(
        settings=Settings(
            database_url="postgresql://unused",
            artifact_dir=Path("unused"),
            upload_max_bytes=2_000_000,
        ),
        db=savepoint_db(pg),
        artifacts=MemoryStore(),
        ledger=PostgresLedger(),
        judge=demo_judge(ModelRegistry.load()),
        queue=queue,
        receipts=PostgresReceipts(),
    )
    client = TestClient(create_app(ctx))
    worker = Worker(
        ctx.db, queue, job_handlers(ctx), name="ft-replace-reg", lease=timedelta(minutes=30)
    )

    def ok(response: Any, status: int = 200) -> Any:
        assert response.status_code == status, response.text
        return response.json()

    def work() -> None:
        while worker.run_once():
            pass

    def now_timing() -> dict[str, str]:
        now = datetime.now(UTC)
        return {
            "shown_at": (now - timedelta(seconds=3)).isoformat(),
            "decided_at": now.isoformat(),
        }

    project = ok(client.post("/api/projects", json={"name": "NRT", "lead_name": "Morgan"}), 201)
    pid = project["id"]
    lead = project["members"][0]["actor_id"]
    people = {"Morgan": lead}
    for name, role in (
        ("Sam", "reviewer"),
        ("Jun", "reviewer"),
        ("Rita", "auditor"),
        ("Elena", "adjudicator"),
    ):
        body = {"display_name": name, "roles": [role], "added_by": lead}
        people[name] = ok(client.post(f"/api/projects/{pid}/members", json=body), 201)["actor_id"]

    source = ok(client.post("/api/protocol/parse", json={"text": PROTOCOL.read_text()}))["source"]
    publish_through_api(client, pid, source, lead)
    ok(
        client.post(
            f"/api/projects/{pid}/search/import",
            json={
                "actor_id": lead,
                "plan": {
                    "topic_id": "TRIALS",
                    "source": "citation_search",
                    "platform": "Lists",
                    "strategy": "x",
                },
                "format": "ris",
                "data": (DATA / "citation_search.ris").read_text(),
            },
        ),
    )
    ok(client.post(f"/api/projects/{pid}/corpus/ingest", json={"actor_id": lead}), 201)

    sentinels = ok(
        client.post(
            f"/api/projects/{pid}/screening/sentinels/parse",
            json={"text": SENTINELS.read_text()},
        )
    )
    ok(
        client.post(
            f"/api/projects/{pid}/screening/stages",
            json={
                "scope_id": SCOPE,
                "stage": "title_abstract",
                "actor_id": lead,
                "reveal": "never",
                "sentinels": sentinels,
            },
        ),
        201,
    )
    work()
    for name in ("Sam", "Jun"):
        hdr = {"X-Kittum-Reviewer": people[name]}
        q = ok(
            client.get(
                f"/api/projects/{pid}/screening/queue",
                params={"scope_id": SCOPE, "stage": "title_abstract", "limit": 50},
                headers=hdr,
            )
        )
        for item in q:
            outcome = "include" if item["title"].startswith(TRIAL) else "exclude"
            decision: dict[str, Any] = {"outcome": outcome}
            if outcome == "exclude":
                decision["reason_criterion_id"] = "INT"
            ok(
                client.post(
                    f"/api/projects/{pid}/screening/assignments/{item['assignment_id']}/decide",
                    headers=hdr,
                    json={
                        "command_id": str(new_id()),
                        "decision": decision,
                        "phase": "provisional",
                        "expected_etag": item["etag"],
                        "timing": now_timing(),
                    },
                )
            )

    lead_hdr = {"X-Kittum-Reviewer": lead}
    retrieval = ok(client.get(f"/api/projects/{pid}/full-texts", headers=lead_hdr))
    trial_item = next(r for r in retrieval if r["title"].startswith(TRIAL))
    ref = trial_item["item_ref"]

    old_ft = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}",
            params={"actor_id": lead},
            content=initial_pdf,
            headers={"Content-Type": "application/pdf"},
        ),
        201,
    )
    ok(
        client.post(
            f"/api/projects/{pid}/full-text-sentinels",
            params={"actor_id": lead, "title": "Sentinel trial", "expected_outcome": "include"},
            content=VITAMIN_C.read_bytes(),
            headers={"Content-Type": "application/pdf"},
        ),
        201,
    )
    ft_stage = ok(
        client.post(
            f"/api/projects/{pid}/screening/stages",
            json={"scope_id": SCOPE, "stage": "full_text", "actor_id": lead, "reveal": "never"},
        ),
        201,
    )
    work()

    def decide_full_text_include() -> None:
        for name in ("Sam", "Jun"):
            hdr = {"X-Kittum-Reviewer": people[name]}
            q = ok(
                client.get(
                    f"/api/projects/{pid}/screening/queue",
                    params={"scope_id": SCOPE, "stage": "full_text", "limit": 20},
                    headers=hdr,
                )
            )
            item = next(i for i in q if i["title"].startswith(TRIAL))
            ok(
                client.post(
                    f"/api/projects/{pid}/screening/assignments/{item['assignment_id']}/decide",
                    headers=hdr,
                    json={
                        "command_id": str(new_id()),
                        "decision": {"outcome": "include"},
                        "phase": "provisional",
                        "expected_etag": item["etag"],
                        "timing": now_timing(),
                    },
                )
            )

    decide_full_text_include()
    return {
        "ctx": ctx,
        "client": client,
        "worker": worker,
        "work": work,
        "ok": ok,
        "pid": pid,
        "lead": lead,
        "lead_hdr": lead_hdr,
        "people": people,
        "ref": ref,
        "study_id": trial_item["study_id"],
        "stage_id": ft_stage["stage_id"],
        "old_ft": old_ft,
        "decide_full_text_include": decide_full_text_include,
    }


def test_replace_full_text_retry_is_idempotent_and_rejects_mismatched_payload(pg: Tx) -> None:
    """Finding 1: Replace A->B with X, replace B->C with Y, retry X -> active PDF stays C,
    screening stays for C, retry X returns X's original recorded result, and mismatched reuse of X
    returns 409."""
    pdf_a = _make_pdf("PDF A: wrong abstract.")
    pdf_b = _make_pdf("PDF B: intermediate draft.")
    pdf_c = _make_pdf("PDF C: final published trial report.")
    env = _setup_full_text_project(pg, pdf_a)
    client = env["client"]
    ok = env["ok"]
    pid = env["pid"]
    lead = env["lead"]
    lead_hdr = env["lead_hdr"]
    ref = env["ref"]

    cmd_x = str(new_id())
    res_x = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}/replace",
            params={"actor_id": lead, "command_id": cmd_x, "reason": "Replace A with B"},
            content=pdf_b,
            headers={"Content-Type": "application/pdf"},
        )
    )
    doc_b = res_x["full_text"]["document_id"]
    assert res_x["previous_document_id"] == env["old_ft"]["document_id"]
    assert res_x["decisions_voided"] == 2

    cmd_y = str(new_id())
    res_y = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}/replace",
            params={"actor_id": lead, "command_id": cmd_y, "reason": "Replace B with C"},
            content=pdf_c,
            headers={"Content-Type": "application/pdf"},
        )
    )
    doc_c = res_y["full_text"]["document_id"]
    assert res_y["previous_document_id"] == doc_b

    # Re-judge C and have reviewers decide C so screening holds C's state.
    env["work"]()
    env["decide_full_text_include"]()

    # Retry X with identical payload -> returns X's original recorded result without mutating C!
    retry_x = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}/replace",
            params={"actor_id": lead, "command_id": cmd_x, "reason": "Replace A with B"},
            content=pdf_b,
            headers={"Content-Type": "application/pdf"},
        )
    )
    assert retry_x == res_x

    # Active PDF is still C, screening item text is still C, and only 2 replacement events exist.
    retrieval = ok(client.get(f"/api/projects/{pid}/full-texts", headers=lead_hdr))
    trial_now = next(r for r in retrieval if r["item_ref"] == ref)
    assert trial_now["full_text"]["document_id"] == doc_c

    prisma = ok(client.get(f"/api/projects/{pid}/audit/as-of", headers=lead_hdr))["flows"][0]
    assert prisma["reports_included"] == 1

    events = ok(
        client.get(
            f"/api/projects/{pid}/audit/events",
            params={"type": FULL_TEXT_REPLACED},
            headers=lead_hdr,
        )
    )["events"]
    assert len(events) == 2

    # Reusing command X with a different payload (different PDF or reason) is rejected with 409.
    mismatched_pdf = client.post(
        f"/api/projects/{pid}/full-texts/{ref}/replace",
        params={"actor_id": lead, "command_id": cmd_x, "reason": "Replace A with B"},
        content=pdf_c,
        headers={"Content-Type": "application/pdf"},
    )
    assert mismatched_pdf.status_code == 409

    mismatched_reason = client.post(
        f"/api/projects/{pid}/full-texts/{ref}/replace",
        params={"actor_id": lead, "command_id": cmd_x, "reason": "Different reason"},
        content=pdf_b,
        headers={"Content-Type": "application/pdf"},
    )
    assert mismatched_reason.status_code == 409


def test_in_flight_judge_for_old_pdf_cannot_overwrite_replaced_pdf_reading(pg: Tx) -> None:
    """Finding 2: Start judging PDF A, replace A->B, publish A's stale verdict, then publish B's
    verdict -> A's verdict is dropped and B's verdict attaches cleanly."""
    from uuid import UUID

    from kittum.judge import CriterionVerdict, Verdict

    pdf_a = _make_pdf("PDF A: wrong paper about dogs.")
    pdf_b = _make_pdf("PDF B: randomized trial of nicotine replacement therapy.")
    env = _setup_full_text_project(pg, pdf_a)
    ctx = env["ctx"]
    client = env["client"]
    ok = env["ok"]
    pid = UUID(env["pid"])
    stage_id = UUID(env["stage_id"])
    lead = UUID(env["lead"])
    ref = env["ref"]

    # Capture judge work for PDF A (generation 1) before replacement.
    with ctx.db.transaction() as tx:
        work_a = ctx.screening().judge_items(tx, pid, stage_id, [ref])
    assert work_a.text_generations[ref] == 1

    verdict_a = Verdict(
        item_ref=ref,
        scope_id=work_a.info.scope_id,
        judge_config_id=work_a.info.judge_config_id,
        criteria=(
            CriterionVerdict(
                criterion_id=work_a.criteria[0].id,
                status="not_met",
                rationale="Old PDF A",
                quote="wrong paper",
                quote_verified=True,
            ),
        ),
        flags=(),
        raw_output_hash="a" * 64,
    )

    # Capture cutoff before replacement (after A has been judged once).
    cutoff_before = ok(client.get(f"/api/projects/{pid}/audit/as-of", headers=env["lead_hdr"]))[
        "cutoff_seq"
    ]

    # Replace A -> B (bumps text_generation to 2 and clears current AI reading).
    ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}/replace",
            params={"actor_id": str(lead), "command_id": str(new_id()), "reason": "Wrong PDF"},
            content=pdf_b,
            headers={"Content-Type": "application/pdf"},
        )
    )

    # Publish A's stale verdict (generation 1) -> must be dropped!
    with ctx.db.transaction() as tx:
        ctx.screening().attach_verdicts(
            tx,
            command_id=new_id(),
            project_id=pid,
            actor_id=lead,
            stage_id=stage_id,
            verdicts=[verdict_a],
            protocol_hash=work_a.protocol_hash,
            text_generations=work_a.text_generations,
        )
        reading_after_stale = tx.execute(
            "select * from screening_ai_reading where stage_id = %s and item_ref = %s",
            (stage_id, ref),
        ).fetchone()
    assert reading_after_stale is None

    # Between replacement and re-judging, report replay clears the item's AI reading while
    # preserving the earlier cutoff's reading.
    from kittum.report import load_review

    with ctx.db.transaction() as tx:
        rev_before = load_review(tx, pid, cutoff_seq=cutoff_before, store=ctx.artifacts)
        item_before = next(
            i for s in rev_before.stages if s.id == stage_id for i in s.items if i.item_ref == ref
        )
        assert item_before.ai_reading_event_id is not None

        rev_between = load_review(tx, pid, store=ctx.artifacts)
        item_between = next(
            i for s in rev_between.stages if s.id == stage_id for i in s.items if i.item_ref == ref
        )
        assert item_between.ai_excludes is None
        assert item_between.ai_reading_event_id is None
        assert item_between.ai_raw_output_hash is None

    # Now judge PDF B (generation 2) and publish B's verdict -> attaches cleanly!
    with ctx.db.transaction() as tx:
        work_b = ctx.screening().judge_items(tx, pid, stage_id, [ref])
    assert work_b.text_generations[ref] == 2

    verdict_b = Verdict(
        item_ref=ref,
        scope_id=work_b.info.scope_id,
        judge_config_id=work_b.info.judge_config_id,
        criteria=(
            CriterionVerdict(
                criterion_id=work_b.criteria[0].id,
                status="met",
                rationale="New PDF B matches",
                quote="nicotine replacement therapy",
                quote_verified=True,
            ),
        ),
        flags=(),
        raw_output_hash="b" * 64,
    )
    with ctx.db.transaction() as tx:
        ctx.screening().attach_verdicts(
            tx,
            command_id=new_id(),
            project_id=pid,
            actor_id=lead,
            stage_id=stage_id,
            verdicts=[verdict_b],
            protocol_hash=work_b.protocol_hash,
            text_generations=work_b.text_generations,
        )
        reading_after_b = tx.execute(
            "select excludes, raw_output_hash, text_generation from screening_ai_reading"
            " where stage_id = %s and item_ref = %s",
            (stage_id, ref),
        ).fetchone()
    assert reading_after_b is not None
    assert reading_after_b["excludes"] is False
    assert reading_after_b["raw_output_hash"].strip() == "b" * 64
    assert reading_after_b["text_generation"] == 2

    with ctx.db.transaction() as tx:
        rev_after = load_review(tx, pid, store=ctx.artifacts)
        item_after = next(
            i for s in rev_after.stages if s.id == stage_id for i in s.items if i.item_ref == ref
        )
        assert item_after.ai_excludes is False
        assert (item_after.ai_raw_output_hash or "").strip() == "b" * 64


def test_replace_full_text_invalidates_extraction_and_appraisals_and_bundle_verifies(
    pg: Tx, tmp_path: Path
) -> None:
    """Finding 3: Replacing A->B invalidates active extraction acceptances and voids appraisals
    on A (preserving history), passes check_bundle, and allows starting a fresh appraisal for the
    same (instrument, result) on B after re-screening."""
    import json
    from uuid import UUID

    from kittum.appraisal import appraisals as list_appraisals
    from kittum.cli import main
    from kittum.extraction import (
        AcceptRequest,
        Edit,
        RunRequest,
        accept,
        assertions,
        load_schema,
        request_run,
        review,
    )
    from kittum.ledger import SigningKey
    from kittum.report import seal_bundle
    from kittum.runs import Commands

    pdf_a = _make_pdf("PDF A trial: 120 participants randomized; randomization was concealed.")
    pdf_b = _make_pdf(
        "PDF B trial: 150 participants randomized; allocation sequence was concealed."
    )
    env = _setup_full_text_project(pg, pdf_a)
    ctx = env["ctx"]
    client = env["client"]
    ok = env["ok"]
    pid = UUID(env["pid"])
    lead = UUID(env["lead"])
    lead_hdr = env["lead_hdr"]
    ref = env["ref"]
    report_id = UUID(ref)
    study_id = UUID(env["study_id"])
    old_layer_id = UUID(env["old_ft"]["layer_id"])

    # 1. Run extraction on PDF A and accept one value.
    schema = load_schema(
        """
schema_version: 1
name: simple-n
arms:
  - id: active
    label: Active
endpoints:
  - id: baseline
    label: Baseline
    role: baseline
    timepoints:
      - id: t0
        label: Baseline
    quantities:
      - quantity: n_randomized
        arms: [active]
        description: Number randomized
"""
    )
    commands = Commands(ctx.require_ledger(), ctx.queue, ctx.receipts, ctx.clock)
    with ctx.db.transaction() as tx:
        run = request_run(
            tx,
            commands,
            RunRequest(
                command_id=new_id(),
                project_id=pid,
                layer_id=old_layer_id,
                study_id=study_id,
                report_id=report_id,
                extraction_schema=schema,
                actor_id=lead,
            ),
            clock=ctx.clock,
        )
    env["work"]()
    with ctx.db.transaction() as tx:
        rev_a = review(tx, pid, run.id, artifacts=ctx.artifacts)
        field_a = rev_a.fields[0]
        quote_a = "120 participants randomized"
        start_a = rev_a.layer.text.index(quote_a)
        acc_a_cmd = new_id()
        acc_a_req = AcceptRequest(
            command_id=acc_a_cmd,
            project_id=pid,
            field_id=field_a.id,
            reviewer_id=lead,
            path="janus",
            source_viewed_ms=1500,
            edit=Edit(value="120", start=start_a, end=start_a + len(quote_a), quote=quote_a),
        )
        acc_a = accept(
            tx,
            commands,
            acc_a_req,
            artifacts=ctx.artifacts,
            clock=ctx.clock,
        )
        assert acc_a.active is True
        assert len(assertions(tx, pid)) == 1

    # 2. Start a RoB 2 appraisal on PDF A.
    app_a = ok(
        client.post(
            f"/api/projects/{pid}/appraisal/appraisals",
            headers=lead_hdr,
            json={
                "command_id": str(new_id()),
                "report_id": ref,
                "instrument": "rob2",
                "result": "Primary outcome",
            },
        ),
        201,
    )
    assert app_a["document_id"] == env["old_ft"]["document_id"]

    cutoff_before = ok(client.get(f"/api/projects/{pid}/audit/as-of", headers=lead_hdr))[
        "cutoff_seq"
    ]

    # 3. Replace PDF A -> B.
    replaced = ok(
        client.post(
            f"/api/projects/{pid}/full-texts/{ref}/replace",
            params={"actor_id": str(lead), "command_id": str(new_id()), "reason": "Wrong PDF"},
            content=pdf_b,
            headers={"Content-Type": "application/pdf"},
        )
    )
    new_doc_id = replaced["full_text"]["document_id"]

    # Old extraction acceptance is no longer active in assertions/exports, while history is kept.
    # A new accept on the replaced PDF's obsolete run is rejected, while retrying the original
    # receipt still returns the original recorded acceptance without side effects.
    with ctx.db.transaction() as tx:
        assert assertions(tx, pid) == []
        rev_after = review(tx, pid, run.id, artifacts=ctx.artifacts)
        assert rev_after.fields[0].acceptance is None
        assert len(rev_after.fields[0].acceptance_history) == 1
        assert rev_after.fields[0].acceptance_history[0].active is False
        assert "Wrong PDF" in (rev_after.fields[0].acceptance_history[0].reopen_reason or "")
        with pytest.raises(CommandRejected, match="replaced or detached PDF"):
            accept(
                tx,
                commands,
                AcceptRequest(
                    command_id=new_id(),
                    project_id=pid,
                    field_id=field_a.id,
                    reviewer_id=lead,
                    path="janus",
                    source_viewed_ms=1500,
                    edit=Edit(
                        value="120",
                        start=start_a,
                        end=start_a + len(quote_a),
                        quote=quote_a,
                    ),
                ),
                artifacts=ctx.artifacts,
                clock=ctx.clock,
            )
        retried_a = accept(
            tx,
            commands,
            acc_a_req,
            artifacts=ctx.artifacts,
            clock=ctx.clock,
        )
        assert retried_a.id == acc_a.id
        assert assertions(tx, pid) == []
        # Active appraisals are empty now, while cutoff_before still sees A's appraisal!
        assert list_appraisals(tx, pid) == []
        assert len(list_appraisals(tx, pid, cutoff_seq=cutoff_before)) == 1

    rendered = ok(
        client.post(
            f"/api/projects/{pid}/reports/targets/extraction/render",
            json={"actor_id": str(lead)},
        )
    )
    files = {
        f["path"]: client.get(
            f"/api/projects/{pid}/reports/artifacts/{f['sha256']}", headers=lead_hdr
        ).content
        for f in rendered["artifact"]["files"]
    }
    assert json.loads(files["extracted_values.json"])["values"] == []

    # Bundle sealing and offline check_bundle pass 100%!
    with ctx.db.transaction() as tx:
        sealed = seal_bundle(
            tx,
            pid,
            ctx.artifacts,
            tmp_path / "bundle_after_replace",
            signer=SigningKey.generate(),
            actor_id=lead,
            ledger=ctx.require_ledger(),
            clock=ctx.clock,
        )
    assert main(["verify", str(sealed.path)]) == 0

    # 4. Re-judge and re-screen B to include it, then start a fresh RoB 2 appraisal for the SAME
    # (instrument, result) on B -> succeeds (201) and attaches to B's document_id!
    env["work"]()
    env["decide_full_text_include"]()
    app_b = ok(
        client.post(
            f"/api/projects/{pid}/appraisal/appraisals",
            headers=lead_hdr,
            json={
                "command_id": str(new_id()),
                "report_id": ref,
                "instrument": "rob2",
                "result": "Primary outcome",
            },
        ),
        201,
    )
    assert app_b["id"] != app_a["id"]
    assert app_b["document_id"] == new_doc_id
