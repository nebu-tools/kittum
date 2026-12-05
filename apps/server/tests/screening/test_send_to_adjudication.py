"""Lead-only "Send to adjudication" from the screening table."""

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from kittum.api import AppContext, create_app
from kittum.core import new_id
from kittum.screening import StageSpec
from kittum.settings import Settings
from kittum.storage import MemoryStore
from tests.screening.support import CONFIG, SCOPE, STAGE, build_world, register_judge, timing

if TYPE_CHECKING:
    from pathlib import Path

    from kittum.db import Database

pytestmark = pytest.mark.postgres


def test_lead_sends_record_to_adjudication_and_adjudicator_resolves_it(
    database: Database, tmp_path: Path
) -> None:
    db = database
    world = build_world(db, mode="M1")
    stage = world.open(reveal="never")
    lead = world.people.lead
    screeners = (world.people.a, world.people.b)
    adjudicator = world.people.adjudicator
    ctx = AppContext(
        settings=Settings(database_url="postgresql://unused", artifact_dir=tmp_path),
        db=db,
        artifacts=MemoryStore(),
        ledger=world.ledger,
        judge=None,
    )
    client = TestClient(create_app(ctx))
    base = f"/api/projects/{world.project_id}/screening"
    stage_id = stage.stage_id
    patch_ref = world.record("Nicotine patch versus placebo").item_ref

    # Non-lead is refused with 403.
    forbidden = client.post(
        f"{base}/stages/{stage_id}/send-to-adjudication",
        json={
            "command_id": str(new_id()),
            "actor_id": str(screeners[0]),
            "item_refs": [patch_ref],
        },
    )
    assert forbidden.status_code == 403

    # Both screeners agree to include "patch" — no automatic conflict.
    for reviewer in screeners:
        q = client.get(
            f"{base}/queue",
            params={"scope_id": SCOPE, "stage": STAGE, "limit": 50},
            headers={"X-Kittum-Reviewer": str(reviewer)},
        ).json()
        item = next(i for i in q if i["title"].startswith("Nicotine patch"))
        res = client.post(
            f"{base}/assignments/{item['assignment_id']}/decide",
            headers={"X-Kittum-Reviewer": str(reviewer)},
            json={
                "command_id": str(new_id()),
                "decision": {"outcome": "include"},
                "phase": "provisional",
                "expected_etag": item["etag"],
                "timing": timing(3).model_dump(mode="json"),
            },
        )
        assert res.status_code == 200, res.text

    # Before referral, adjudicator has no open conflicts for "patch".
    adj_headers = {"X-Kittum-Reviewer": str(adjudicator)}
    before = client.get(
        f"{base}/adjudications",
        params={"scope_id": SCOPE, "stage": STAGE},
        headers=adj_headers,
    ).json()
    assert not any(c["title"].startswith("Nicotine patch") for c in before)

    # Lead sends "patch" to adjudication.
    sent = client.post(
        f"{base}/stages/{stage_id}/send-to-adjudication",
        json={
            "command_id": str(new_id()),
            "actor_id": str(lead),
            "item_refs": [patch_ref],
            "reason": "Spot check of borderline inclusion.",
        },
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["sent"] == 1
    assert sent.json()["already_open"] == 0

    # Sending the same record again counts as already_open and does not duplicate.
    again = client.post(
        f"{base}/stages/{stage_id}/send-to-adjudication",
        json={
            "command_id": str(new_id()),
            "actor_id": str(lead),
            "item_refs": [patch_ref],
        },
    )
    assert again.status_code == 200, again.text
    assert again.json()["sent"] == 0
    assert again.json()["already_open"] == 1

    # Record appears in adjudicator's queue with both screeners' columns.
    after = client.get(
        f"{base}/adjudications",
        params={"scope_id": SCOPE, "stage": STAGE},
        headers=adj_headers,
    ).json()
    conflict = next(c for c in after if c["title"].startswith("Nicotine patch"))
    assert len(conflict["columns"]) == 2

    # Lead's screening table shows outcome as "conflict".
    table = client.get(
        f"{base}/table",
        params={"scope_id": SCOPE, "stage": STAGE},
        headers={"X-Kittum-Reviewer": str(lead)},
    ).json()
    patch_row = next(r for r in table["rows"] if r["ref"] == patch_ref)
    assert patch_row["outcome"] == "conflict"

    # Adjudicator resolves it.
    resolved = client.post(
        f"{base}/adjudications/{conflict['conflict_id']}/decide",
        headers=adj_headers,
        json={
            "command_id": str(new_id()),
            "expected_etag": conflict["etag"],
            "adopted": "A",
            "timing": timing(3).model_dump(mode="json"),
        },
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["outcome"] == "include"

    # Sentinels cannot be sent to adjudication.
    sentinel_ref = next(r["ref"] for r in table["rows"] if "sentinel" in r["flags"])
    bad_sentinel = client.post(
        f"{base}/stages/{stage_id}/send-to-adjudication",
        json={
            "command_id": str(new_id()),
            "actor_id": str(lead),
            "item_refs": [sentinel_ref],
        },
    )
    assert bad_sentinel.status_code == 422


def test_send_to_adjudication_refused_in_mode_s(database: Database, tmp_path: Path) -> None:
    db = database
    world = build_world(db, mode="S")
    lead = world.people.lead
    patch_ref = world.record("Nicotine patch versus placebo").item_ref
    with db.transaction() as tx:
        register_judge(tx)
        stage = world.screening.open_stage(
            tx,
            command_id=new_id(),
            project_id=world.project_id,
            actor_id=lead,
            spec=StageSpec(
                protocol_version_id=world.protocol.id,
                scope_id=SCOPE,
                stage=STAGE,
                records=tuple(world.records),
                screeners=(world.people.a, world.people.b),
                auditor_id=None,
                adjudicators=(),
                sentinels=(),
                reveal="before",
                judge_config_id=CONFIG.id,
            ),
        )
    ctx = AppContext(
        settings=Settings(database_url="postgresql://unused", artifact_dir=tmp_path),
        db=db,
        artifacts=MemoryStore(),
        ledger=world.ledger,
        judge=None,
    )
    client = TestClient(create_app(ctx))
    res = client.post(
        f"/api/projects/{world.project_id}/screening/stages/{stage.stage_id}/send-to-adjudication",
        json={
            "command_id": str(new_id()),
            "actor_id": str(lead),
            "item_refs": [patch_ref],
        },
    )
    assert res.status_code == 422
