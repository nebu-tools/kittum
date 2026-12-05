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


def test_reopen_in_earlier_run_preserves_other_run_acceptance_and_bundle_verifies(
    env: Env, tmp_path: Path
) -> None:
    """Finding 4: Reopening a field in run A must not hide run B's active acceptance of the same
    semantic key in assertions, extracted reports, or check_bundle ledger replay."""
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
        run_a = _run(env, "lesotho")
        run_b = _run(env, "lesotho")
        worker = env.worker(server)
        assert worker.run_once() is True
        assert worker.run_once() is True

        fields_a = _fields(env, run_a["id"])
        fields_b = _fields(env, run_b["id"])
        key = ("participants", "intervention", "n_analysed")
        fa = fields_a[key]
        fb = fields_b[key]

        acc_a = _accept(env, fa, "janus")
        assert acc_a.status_code == 200, acc_a.text
        acc_b = _accept(env, fb, "janus")
        assert acc_b.status_code == 200, acc_b.text
        b_id = acc_b.json()["id"]

        # Reopen run A's field; run B's acceptance of the same semantic key remains active.
        reopened = env.client.post(
            f"{base}/extraction/fields/{fa['id']}/reopen",
            json={
                "command_id": str(new_id()),
                "reviewer_id": str(env.reviewer),
                "reason": "Superseding with run B.",
            },
        )
        assert reopened.status_code == 200, reopened.text

        # Assertions and freshly rendered extracted report still include run B's value.
        active_assertions = env.client.get(f"{base}/extraction/assertions", headers=reviewer).json()
        assert len(active_assertions) == 1
        assert active_assertions[0]["acceptance_id"] == b_id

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
        vals = json.loads(files["extracted_values.json"])["values"]
        assert len(vals) == 1
        assert vals[0]["acceptance_id"] == b_id

    bundle_dir = tmp_path / "bundle_multi_run"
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


def test_extraction_accept_reopen_correct_retries_return_original_results(env: Env) -> None:
    """Finding 5: Retrying accept (X) or reopen (Y) after later reopen/correction commands must
    return the exact acceptance row affected by that command receipt, never 404 or later state."""
    recipe = recorded("lesotho")
    from kittum.models import ModelRegistry

    server = OverHttp(
        recipe, ModelRegistry.load().get(RECIPE_ID), env.artifacts, reasoning="Table 1 first."
    )
    base = f"/api/projects/{env.project_id}"

    with env.client:
        run = _run(env, "lesotho")
        worker = env.worker(server)
        assert worker.run_once() is True
        fields = _fields(env, run["id"])
        mean = fields[("hba1c", "intervention", "mean")]
        text = env.stored["lesotho"].layer.text
        quote = "6.5% (SD 1.3) in the intervention"
        start = text.index(quote)

        cmd_x = str(new_id())
        accept_payload = {
            "command_id": cmd_x,
            "reviewer_id": str(env.reviewer),
            "path": "llm",
            "source_viewed_ms": 1500,
            "value": "6.5",
            "start": start,
            "end": start + len(quote),
            "quote": quote,
        }
        res_x = env.client.post(f"{base}/extraction/fields/{mean['id']}/edit", json=accept_payload)
        assert res_x.status_code == 200, res_x.text
        a_x = res_x.json()

        cmd_y = str(new_id())
        reopen_payload = {
            "command_id": cmd_y,
            "reviewer_id": str(env.reviewer),
            "reason": "Need to double check.",
        }
        res_y = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/reopen", json=reopen_payload
        )
        assert res_y.status_code == 200, res_y.text
        r_y = res_y.json()
        assert r_y["id"] == a_x["id"]
        assert r_y["reopened_seq"] is not None

        # Retry X while field has no active acceptance -> must NOT 404; returns X's exact row!
        retry_x_while_open = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit", json=accept_payload
        )
        assert retry_x_while_open.status_code == 200, retry_x_while_open.text
        assert retry_x_while_open.json()["id"] == a_x["id"]
        assert retry_x_while_open.json()["event_seq"] == a_x["event_seq"]

        # Correct/re-accept with command Z.
        cmd_z = str(new_id())
        res_z = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit",
            json={
                "command_id": cmd_z,
                "reviewer_id": str(env.reviewer),
                "path": "llm",
                "source_viewed_ms": 1600,
                "value": "6.5",
                "start": start,
                "end": start + len(quote),
                "quote": quote,
                "reason": "Re-accepted after verification.",
            },
        )
        assert res_z.status_code == 200, res_z.text
        a_z = res_z.json()
        assert a_z["id"] != a_x["id"]

        # Retry X after Z -> still returns X's acceptance, NOT Z!
        retry_x_after_z = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit", json=accept_payload
        )
        assert retry_x_after_z.status_code == 200, retry_x_after_z.text
        assert retry_x_after_z.json()["id"] == a_x["id"]
        assert retry_x_after_z.json()["event_seq"] == a_x["event_seq"]

        # Reopen Z with command W, then retry Y -> still returns Y's reopened row, NOT W's!
        res_w = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/reopen",
            json={
                "command_id": str(new_id()),
                "reviewer_id": str(env.reviewer),
                "reason": "Second reopen.",
            },
        )
        assert res_w.status_code == 200, res_w.text
        assert res_w.json()["id"] == a_z["id"]

        retry_y = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/reopen", json=reopen_payload
        )
        assert retry_y.status_code == 200, retry_y.text
        assert retry_y.json()["id"] == r_y["id"]
        assert retry_y.json()["reopened_seq"] == r_y["reopened_seq"]


def test_correcting_estimate_reinfers_or_clears_interval_never_copies_stale_proposal(
    env: Env,
) -> None:
    """Finding 7: Correcting an estimate without explicit interval metadata re-infers the interval
    from the corrected quote (or sets None if absent), never copying the old proposal's interval."""
    import pymupdf

    from kittum.documents import PyMuPDFParser, derive, ingest
    from kittum.extraction import (
        AcceptRequest,
        Edit,
        Extraction,
        Proposal,
        ProposalSet,
        RunRequest,
        ValueInterval,
        accept,
        load_schema,
        reconcile_all,
        request_run,
    )
    from kittum.extraction.store import record_proposals
    from kittum.runs import Commands, PostgresReceipts

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "Primary HR 1.42 (95% CI 1.10-1.83).")
    page.insert_text((72, 100), "Adjusted sensitivity HR 0.74 (95% CI 0.52-0.95).")
    page.insert_text((72, 128), "Bare estimate 0.74 without interval.")
    doc = ingest(env.tx, env.artifacts, pdf_doc.tobytes())
    layer = derive(env.tx, doc, PyMuPDFParser(), artifacts=env.artifacts)

    schema_yaml = """
schema_version: 1
name: hr-test
arms:
  - id: active
    label: Active
  - id: placebo
    label: Placebo
comparisons:
  - id: active_vs_placebo
    label: Active vs placebo
    intervention: active
    comparator: placebo
endpoints:
  - id: mortality
    label: Mortality
    timepoints:
      - id: m12
        label: 12 months
    quantities:
      - quantity: hazard_ratio
        comparisons: [active_vs_placebo]
        description: Hazard ratio
"""
    schema = load_schema(schema_yaml)
    study_id = new_id()
    report_id = new_id()
    commands = Commands(env.ledger, env.queue, PostgresReceipts(), env.clock)
    run = request_run(
        env.tx,
        commands,
        RunRequest(
            command_id=new_id(),
            project_id=env.project_id,
            layer_id=layer.id,
            study_id=study_id,
            report_id=report_id,
            extraction_schema=schema,
            actor_id=env.requester,
        ),
        clock=env.clock,
    )
    schema_fields = schema.fields(study_id, report_id)
    hr_field = schema_fields[0]
    from kittum.core import Span
    from kittum.documents import make_anchor

    q1 = "Primary HR 1.42 (95% CI 1.10-1.83)"
    s1 = layer.text.index(q1)
    a1_anchor = make_anchor(layer, Span(s1, s1 + len(q1)))
    proposal = Proposal(
        key=hr_field.key,
        value="1.42",
        unit=None,
        status="extracted",
        path="llm",
        anchor_ids=(a1_anchor.id,),
        quote=q1,
        interval=ValueInterval(kind="ci", level="95%", lower="1.10", upper="1.83"),
    )
    extraction = Extraction(
        proposals=ProposalSet(layer_id=layer.id, proposals=(proposal,)),
        anchors={str(a1_anchor.id): a1_anchor},
        reconciliations=reconcile_all(schema_fields, [proposal]),
        fields=schema_fields,
    )
    record_proposals(
        env.tx,
        commands,
        run.id,
        extraction,
        output_hash="a" * 64,
        transcript_hash=None,
        clock=env.clock,
    )
    saved_fields = _fields(env, str(run.id))
    hr_id = saved_fields[("mortality", "active_vs_placebo", "hazard_ratio")]["id"]

    # 1. Accept original proposal 1.42 with interval 1.10-1.83.
    first = accept(
        env.tx,
        commands,
        AcceptRequest(
            command_id=new_id(),
            project_id=env.project_id,
            field_id=hr_id,
            reviewer_id=env.reviewer,
            path="llm",
            source_viewed_ms=1500,
        ),
        artifacts=env.artifacts,
        clock=env.clock,
    )
    assert first.value == "1.42"
    assert first.interval == ValueInterval(kind="ci", level="95%", lower="1.10", upper="1.83")

    # 2. Correct to 0.74 with quote containing 95% CI 0.52-0.95 (no explicit interval passed).
    q2 = "0.74 (95% CI 0.52-0.95)"
    s2 = layer.text.index(q2)
    second = accept(
        env.tx,
        commands,
        AcceptRequest(
            command_id=new_id(),
            project_id=env.project_id,
            field_id=hr_id,
            reviewer_id=env.reviewer,
            path="llm",
            source_viewed_ms=1500,
            edit=Edit(
                value="0.74",
                start=s2,
                end=s2 + len(q2),
                quote=q2,
                reason="Pick sensitivity estimate.",
            ),
        ),
        artifacts=env.artifacts,
        clock=env.clock,
    )
    assert second.value == "0.74"
    assert second.interval == ValueInterval(kind="ci", level="95%", lower="0.52", upper="0.95")

    # 3. Correct to bare "0.74" with no interval in quote -> interval MUST be None!
    q3 = "Bare estimate 0.74 without interval."
    s3 = layer.text.index(q3)
    third = accept(
        env.tx,
        commands,
        AcceptRequest(
            command_id=new_id(),
            project_id=env.project_id,
            field_id=hr_id,
            reviewer_id=env.reviewer,
            path="llm",
            source_viewed_ms=1500,
            edit=Edit(
                value="0.74",
                start=s3,
                end=s3 + len(q3),
                quote=q3,
                reason="Interval not reported for this row.",
            ),
        ),
        artifacts=env.artifacts,
        clock=env.clock,
    )
    assert third.value == "0.74"
    assert third.interval is None
