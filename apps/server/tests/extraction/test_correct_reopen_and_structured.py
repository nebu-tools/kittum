"""Correct and Reopen for accepted extraction values, acceptance history, and structured
adjustment/interval fields and export."""

import csv
import io
import json
from typing import TYPE_CHECKING

import pytest
import yaml

from kittum.cli import main
from kittum.core import new_id
from kittum.ledger import SigningKey
from kittum.protocol import compile, publish
from kittum.report import seal_bundle
from tests.extraction.support import RECIPE_ID, recorded
from tests.extraction.test_review import _accept, _fields, _run
from tests.report.support import EXAMPLES, OverHttp

if TYPE_CHECKING:
    from pathlib import Path

    from tests.extraction.conftest import Env

pytestmark = pytest.mark.postgres


def test_correct_reopen_acceptance_history_and_structured_export(env: Env, tmp_path: Path) -> None:
    source = yaml.safe_load((EXAMPLES / "nicotine-replacement.yaml").read_text())
    publish(env.tx, env.project_id, compile(source), env.requester, ledger=env.ledger)
    recipe = recorded("lesotho")
    from kittum.models import ModelRegistry

    server = OverHttp(
        recipe, ModelRegistry.load().get(RECIPE_ID), env.artifacts, reasoning="Table 1 first."
    )
    base = f"/api/projects/{env.project_id}"
    lead = {"X-Kittum-Reviewer": str(env.requester)}
    reviewer = {"X-Kittum-Reviewer": str(env.reviewer)}

    with env.client:
        run = _run(env, "lesotho")
        worker = env.worker(server)
        assert worker.run_once() is True
        fields = _fields(env, run["id"])
        mean = fields[("hba1c", "intervention", "mean")]
        text = env.stored["lesotho"].layer.text
        quote = "6.5% (SD 1.3) in the intervention"
        start = text.index(quote)

        # 1. Accept via edit with optional reason, structured adjustment, and structured interval.
        first_edit = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit",
            json={
                "command_id": str(new_id()),
                "reviewer_id": str(env.reviewer),
                "path": "llm",
                "source_viewed_ms": 1500,
                "value": "6.5",
                "start": start,
                "end": start + len(quote),
                "quote": quote,
                "reason": "Confirmed from results text.",
                "adjustment": "adjusted",
                "interval": {
                    "kind": "ci",
                    "level": "95%",
                    "lower": "6.1",
                    "upper": "6.9",
                },
            },
        )
        assert first_edit.status_code == 200, first_edit.text
        a1 = first_edit.json()
        assert a1["active"] is True
        assert a1["reason"] == "Confirmed from results text."
        assert a1["adjustment"] == "adjusted"
        assert a1["interval"] == {
            "kind": "ci",
            "level": "95%",
            "lower": "6.1",
            "upper": "6.9",
        }

        # 2. Correcting an already-accepted value without a reason is refused (409).
        no_reason = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit",
            json={
                "command_id": str(new_id()),
                "reviewer_id": str(env.reviewer),
                "path": "llm",
                "source_viewed_ms": 1500,
                "value": "6.5",
                "start": start,
                "end": start + len(quote),
                "quote": quote,
            },
        )
        assert no_reason.status_code == 409

        # 3. Correcting with a reason supersedes the first acceptance and keeps it in history.
        corrected = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit",
            json={
                "command_id": str(new_id()),
                "reviewer_id": str(env.reviewer),
                "path": "llm",
                "source_viewed_ms": 1800,
                "value": "6.5",
                "start": start,
                "end": start + len(quote),
                "quote": quote,
                "reason": "Updated interval bounds after re-checking table.",
                "adjustment": "unadjusted",
                "interval": {
                    "kind": "ci",
                    "level": "95%",
                    "lower": "6.0",
                    "upper": "7.0",
                },
            },
        )
        assert corrected.status_code == 200, corrected.text
        a2 = corrected.json()
        assert a2["id"] != a1["id"]
        assert a2["active"] is True
        assert a2["adjustment"] == "unadjusted"
        assert a2["interval"]["lower"] == "6.0"

        # Review returns both active acceptance and full acceptance_history (2 entries).
        rev = env.client.get(f"{base}/extraction/runs/{run['id']}/review", headers=reviewer).json()
        mean_rev = next(f for f in rev["fields"] if f["id"] == mean["id"])
        assert mean_rev["acceptance"]["id"] == a2["id"]
        assert len(mean_rev["acceptance_history"]) == 2
        assert mean_rev["acceptance_history"][0]["id"] == a1["id"]
        assert mean_rev["acceptance_history"][0]["active"] is False
        assert mean_rev["acceptance_history"][0]["superseded_seq"] == a2["event_seq"]
        assert mean_rev["acceptance_history"][1]["id"] == a2["id"]
        assert mean_rev["acceptance_history"][1]["active"] is True

        # Render extraction report and check CSV + JSON include adjustment and interval columns.
        rendered = env.client.post(
            f"{base}/reports/targets/extraction/render", json={"actor_id": str(env.requester)}
        )
        assert rendered.status_code == 200, rendered.text
        files = {
            f["path"]: env.client.get(
                f"{base}/reports/artifacts/{f['sha256']}", headers=lead
            ).content
            for f in rendered.json()["artifact"]["files"]
        }
        csv_rows = list(csv.DictReader(io.StringIO(files["extracted_values.csv"].decode())))
        assert len(csv_rows) == 1
        row = csv_rows[0]
        assert row["adjustment"] == "unadjusted"
        assert row["interval_kind"] == "ci"
        assert row["interval_level"] == "95%"
        assert row["interval_lower"] == "6.0"
        assert row["interval_upper"] == "7.0"
        json_vals = json.loads(files["extracted_values.json"])["values"]
        assert len(json_vals) == 1
        assert json_vals[0]["acceptance_id"] == a2["id"]
        assert json_vals[0]["adjustment"] == "unadjusted"
        assert json_vals[0]["interval_upper"] == "7.0"

        # 4. Reopen the accepted field with a reason.
        reopened = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/reopen",
            json={
                "command_id": str(new_id()),
                "reviewer_id": str(env.reviewer),
                "reason": "Need to verify subgroup denominator.",
            },
        )
        assert reopened.status_code == 200, reopened.text
        r_body = reopened.json()
        assert r_body["id"] == a2["id"]
        assert r_body["active"] is False
        assert r_body["reopen_reason"] == "Need to verify subgroup denominator."
        assert r_body["reopened_seq"] is not None

        # Review now shows acceptance=None, accepted=None, and both historical acceptances kept!
        rev_after = env.client.get(
            f"{base}/extraction/runs/{run['id']}/review", headers=reviewer
        ).json()
        mean_after = next(f for f in rev_after["fields"] if f["id"] == mean["id"])
        assert mean_after["acceptance"] is None
        assert mean_after["accepted"] is None
        assert len(mean_after["acceptance_history"]) == 2
        assert mean_after["acceptance_history"][1]["reopen_reason"] == (
            "Need to verify subgroup denominator."
        )

        # Assertions and freshly rendered extraction report exclude the reopened field!
        assert env.client.get(f"{base}/extraction/assertions", headers=reviewer).json() == []
        rendered2 = env.client.post(
            f"{base}/reports/targets/extraction/render", json={"actor_id": str(env.requester)}
        )
        assert rendered2.status_code == 200, rendered2.text
        files2 = {
            f["path"]: env.client.get(
                f"{base}/reports/artifacts/{f['sha256']}", headers=lead
            ).content
            for f in rendered2.json()["artifact"]["files"]
        }
        assert json.loads(files2["extracted_values.json"])["values"] == []

        # Also accept another field and verify bundle sealing + offline check passes cleanly!
        intervention = fields[("participants", "intervention", "n_analysed")]
        assert _accept(env, intervention, "janus").status_code == 200

    bundle_dir = tmp_path / "bundle"
    sealed = seal_bundle(
        env.tx,
        env.project_id,
        env.artifacts,
        bundle_dir,
        signer=SigningKey.generate(),
        actor_id=env.requester,
        ledger=env.ledger,
        clock=env.clock,
    )
    assert main(["verify", str(sealed.path)]) == 0
