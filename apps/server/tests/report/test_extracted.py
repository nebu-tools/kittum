"""The accepted extraction values leave Kittum as data: CSV and JSON, one row per study and field.

The Lesotho trial is extracted through the API and the worker, its LLM path served over HTTP as a
live model server would. A reviewer accepts the Janus value of the intervention arm's analysed
participants and edits the 12-month HbA1c from a span on page 5. The lead renders the
`extraction` target and downloads both files: each row names the study, the report, the field,
the value and unit, the path that produced it, the page and quote it came from, and who accepted
it when. The sealed bundle carries the same files and every LLM call's request and response,
and `kittum verify` checks the files against the ledger's acceptances: a bundle whose values
file says something the ledger does not fails, even with every hash and the signature intact.
"""

import csv
import io
import json
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from kittum.cli import main
from kittum.ledger import SigningKey
from kittum.models import ModelRegistry
from kittum.protocol import compile, publish
from kittum.report import CORE_RENDERERS, RenderedFile, seal_bundle
from tests.extraction.support import RECIPE_ID, recorded
from tests.extraction.test_review import _accept, _fields, _run
from tests.report.support import EXAMPLES, OverHttp

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kittum.report import Review
    from tests.extraction.conftest import Env

pytestmark = pytest.mark.postgres

VALUES = "reports/extraction/extracted_values"


def test_accepted_values_download_as_csv_and_json_and_verify_against_the_ledger(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = yaml.safe_load((EXAMPLES / "nicotine-replacement.yaml").read_text())
    publish(env.tx, env.project_id, compile(source), env.requester, ledger=env.ledger)
    recipe = ModelRegistry.load().get(RECIPE_ID)
    server = OverHttp(recorded("lesotho"), recipe, env.artifacts, reasoning="Table 1 first.")
    base = f"/api/projects/{env.project_id}"
    lead = {"X-Kittum-Reviewer": str(env.requester)}

    with env.client:
        run = _run(env, "lesotho")
        worker = env.worker(server)
        assert worker.run_once() is True
        fields = _fields(env, run["id"])
        intervention = fields[("participants", "intervention", "n_analysed")]
        assert _accept(env, intervention, "janus").status_code == 200
        mean = fields[("hba1c", "intervention", "mean")]
        text = env.stored["lesotho"].layer.text
        quote = "6.5% (SD 1.3) in the intervention"
        start = text.index(quote)
        edited = env.client.post(
            f"{base}/extraction/fields/{mean['id']}/edit",
            json={
                "command_id": "019a3c10-0000-7000-8000-0000000000e1",
                "reviewer_id": str(env.reviewer),
                "path": "llm",
                "source_viewed_ms": 2200,
                "value": "6.5",
                "start": start,
                "end": start + len(quote),
                "quote": quote,
            },
        )
        assert edited.status_code == 200, edited.text

        # The lead renders the values and downloads both files.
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

        # The LLM path's calls open from the ledger like the judge's, request and response.
        page = env.client.get(
            f"{base}/audit/events",
            params={"type": "extraction.proposals_recorded"},
            headers=lead,
        ).json()
        (proposals,) = page["events"]
        calls = proposals["model_calls"]
        assert len(calls) == len(server.seen) > 0
        assert all(c["request"]["form"] == "http_body" and c["request"]["stored"] for c in calls)
        first = env.client.get(
            f"{base}/audit/artifacts/{calls[0]['request']['sha256']}", headers=lead
        )
        assert first.content == server.seen[0].content
        assert json.loads(first.content)["reasoning_effort"] == "none"

        # The AI disclosure records the extraction LLM recipe's revision.
        disclosure = env.client.post(
            f"{base}/reports/targets/ai_disclosure/render",
            json={"actor_id": str(env.requester)},
        )
        assert disclosure.status_code == 200, disclosure.text
        disclosure_files = {
            f["path"]: env.client.get(
                f"{base}/reports/artifacts/{f['sha256']}", headers=lead
            ).content
            for f in disclosure.json()["artifact"]["files"]
        }
        (extraction_card,) = [
            c
            for c in json.loads(disclosure_files["ai_disclosure.json"])["prompts"]
            if c["role"] == "extraction"
        ]
        assert extraction_card["model"]["revision"] == recipe.revision
        disclosure_md = disclosure_files["ai_disclosure.md"].decode()
        assert f"Revision: {recipe.revision}" in disclosure_md
        assert "Not recorded for this role" not in disclosure_md

    rows = list(csv.DictReader(io.StringIO(files["extracted_values.csv"].decode())))
    data = json.loads(files["extracted_values.json"])
    assert [v["acceptance_id"] for v in data["values"]] == [r["acceptance_id"] for r in rows]
    by_quantity = {(r["endpoint"], r["quantity"]): r for r in rows}
    janus = by_quantity[("Participants", "n_analysed")]
    assert (janus["study"], janus["report"], janus["arm"]) == (
        "lesotho",
        "The lesotho trial",
        "CHW-led care",
    )
    assert (janus["value"], janus["produced_by"], janus["accepted_by"]) == (
        "52",
        "janus",
        "Reviewer",
    )
    assert janus["unit"] == "participants" and janus["pages"] and janus["quote"]
    assert janus["accepted_at"].startswith("2026-10-29T09:00:00")
    hba1c = next(r for r in rows if r["quantity"] == "mean")
    assert (hba1c["value"], hba1c["produced_by"], hba1c["pages"], hba1c["quote"]) == (
        "6.5",
        "manual_edit",
        "5",
        quote,
    )
    assert data["values"][rows.index(hba1c)]["proposal_path"] == "llm"

    # The sealed bundle carries the same files, and `kittum verify` checks them, from a folder
    # whose name a file URI would misread.
    key = SigningKey.generate()
    sealed = seal_bundle(
        env.tx,
        env.project_id,
        env.artifacts,
        tmp_path / "review #1?" / "bundle",
        signer=key,
        actor_id=env.requester,
        ledger=env.ledger,
        clock=env.clock,
    )
    assert (sealed.path / f"{VALUES}.csv").read_bytes() == files["extracted_values.csv"]
    bundled = json.loads((sealed.path / f"{VALUES}.json").read_text())
    assert bundled["values"] == data["values"]
    assert bundled["cutoff_seq"] == sealed.cutoff_seq > data["cutoff_seq"]
    for c in calls:
        for part in (c["request"], c["response"]):
            assert (sealed.path / "artifacts" / part["sha256"]).is_file()
    assert main(["verify", str(sealed.path)]) == 0
    # The reviewer joined this project without a ledger event naming them, so their name is the
    # one column verify cannot check; it says so without failing the bundle.
    assert (
        f"NOTE {VALUES}.json: accepted_by of actor {env.reviewer} cannot be checked"
        in capsys.readouterr().out
    )

    # Every forged file below is sealed into a bundle whose hashes and signature all check out;
    # `kittum verify` must still catch that the file disagrees with the ledger.
    honest = CORE_RENDERERS["extraction"]
    forgeries = 0

    def verify_forged(forge: Callable[[str, bytes], bytes | None]) -> str:
        nonlocal forgeries
        forgeries += 1

        def forged(review: Review, scope_id: str | None) -> list[RenderedFile]:
            return [
                f.model_copy(update={"data": data})
                for f in honest(review, scope_id)
                if (data := forge(f.path, f.data)) is not None
            ]

        monkeypatch.setitem(CORE_RENDERERS, "extraction", forged)
        bundle = seal_bundle(
            env.tx,
            env.project_id,
            env.artifacts,
            tmp_path / f"forged-{forgeries}",
            signer=key,
            actor_id=env.requester,
            ledger=env.ledger,
            clock=env.clock,
        )
        assert main(["verify", str(bundle.path)]) == 1
        return capsys.readouterr().out

    # A value that says 53 where the ledger says 52.
    out = verify_forged(lambda _, data: data.replace(b'"value": "52"', b'"value": "53"'))
    assert f"FAIL {VALUES}.json: " in out
    assert "has value '53', ledger event" in out and "has '52'" in out
    assert f"FAIL {VALUES}.csv: " in out

    # An empty file that claims to show the ledger before anything was accepted.
    out = verify_forged(
        lambda path, data: (
            b'{"cutoff_seq": 0, "values": []}\n'
            if path.endswith(".json")
            else data.split(b"\n")[0] + b"\n"
        )
    )
    assert "says it shows the ledger at event 0, but the bundle's ledger ends at event" in out
    assert out.count("leaves out the value") == 2

    # The right value, unit, anchor, and reviewer, claimed for another study and quantity, the
    # same in both files.
    def other_study(_: str, data: bytes) -> bytes:
        return data.replace(b"lesotho", b"vitamin_c").replace(b"n_analysed", b"n_randomized")

    out = verify_forged(other_study)
    assert "has study 'vitamin_c', ledger event" in out
    assert "has quantity 'n_randomized', ledger event" in out
    assert f"{VALUES}.csv: " not in out  # the CSV says what the JSON says

    # A CSV that differs from the JSON in a column other than value and unit.
    out = verify_forged(
        lambda path, data: (
            data.replace(b",Reviewer,", b",Somebody,") if path.endswith(".csv") else data
        )
    )
    assert f"FAIL {VALUES}.csv: accepted_by of " in out
    assert f"FAIL {VALUES}.json" not in out

    def json_rows(change: Callable[[list[dict[str, Any]]], None]) -> Callable[[str, bytes], bytes]:
        """A forgery of the JSON's rows, leaving the CSV as rendered."""

        def forge(path: str, data: bytes) -> bytes:
            if not path.endswith(".json"):
                return data
            document = json.loads(data)
            change(document["values"])
            return json.dumps(document).encode()

        return forge

    # A forged row placed before the honest one with the same acceptance ID.
    def duplicate(rows: list[dict[str, Any]]) -> None:
        rows.insert(0, {**rows[0], "value": "53" if rows[0]["value"] == "52" else "52"})

    out = verify_forged(json_rows(duplicate))
    assert "more than once" in out and "has value " in out

    # Either file left out of a bundle whose ledger accepted values.
    for left_out in ("json", "csv"):
        out = verify_forged(
            lambda path, data, left_out=left_out: None if path.endswith(left_out) else data
        )
        assert f"FAIL {VALUES}.{left_out} is missing, though the ledger accepted" in out

    # A row with a column no value has, another policy, a moved time, and no time at all.
    def tampered(rows: list[dict[str, Any]]) -> None:
        rows[0]["confidence"] = "high"
        rows[0]["policy"] = "descriptive"
        rows[1]["accepted_at"] = "2026-10-29T09:00:01Z"

    out = verify_forged(json_rows(tampered))
    assert "has columns no value has: confidence" in out
    assert "has policy 'descriptive', ledger event" in out
    assert "has accepted_at '2026-10-29T09:00:01Z', ledger event" in out

    def timeless(rows: list[dict[str, Any]]) -> None:
        for row in rows:
            row["accepted_at"] = "yesterday"

    out = verify_forged(json_rows(timeless))
    assert out.count("has accepted_at 'yesterday', ledger event") == 2


@pytest.mark.postgres
def test_ai_disclosure_preserves_multiple_model_revisions(pg: Any) -> None:
    """When assistant calls span multiple model revisions, every revision appears in disclosure."""
    from kittum.core import new_id
    from kittum.ledger import EventDraft, PostgresLedger
    from kittum.report import prompt_cards
    from kittum.storage import MemoryStore

    project_id = new_id()
    actor_id = new_id()
    pg.execute(
        "insert into project (id, name, policy_version) values (%s, %s, %s)",
        (project_id, "Rev test", "1.0"),
    )
    pg.execute(
        "insert into actor (id, identity_ref, kind) values (%s, %s, 'human')",
        (actor_id, f"lead-{actor_id}"),
    )
    ledger = PostgresLedger()
    store = MemoryStore()
    for rev in ("2026-10-01", "2026-11-15"):
        ledger.append(
            pg,
            EventDraft(
                project_id=project_id,
                type="protocol.assist",
                schema_version=1,
                actor_id=actor_id,
                payload={
                    "purpose": "draft",
                    "recipe_id": "demo-assistant",
                    "model_revision": rev,
                    "model_identity": f"demo-model@{rev}",
                    "endpoint": "https://api.example.invalid/v1",
                    "prompt_version": "v1",
                    "prompt_hash": "0" * 64,
                    "attempts": [],
                },
            ),
        )
    events = ledger.events(pg, project_id)
    cards = prompt_cards(pg, project_id, events, {}, store)
    assist_cards = [c for c in cards if c.role == "assistant"]
    assert [c.model["revision"] for c in assist_cards] == ["2026-10-01", "2026-11-15"]
