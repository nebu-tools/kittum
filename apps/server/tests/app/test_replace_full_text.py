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
from kittum.runs import PostgresJobQueue, PostgresReceipts, Worker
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
