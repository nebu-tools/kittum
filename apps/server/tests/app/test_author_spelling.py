"""A report found by two searches, one of which dropped the accents from its authors' names.

The export with the longer abstract gives the stage its title and text; it is also the one that
wrote "Lopez-Duran". The stage's snapshot and the screening table still name the authors as the
other export spells them, "López-Durán".
"""

from typing import TYPE_CHECKING, Any

import pytest
import yaml
from fastapi.testclient import TestClient

from kittum.api import AppContext, create_app
from kittum.app import corpus_records
from kittum.app.demo import PROTOCOL, SENTINELS, demo_judge
from kittum.ledger import PostgresLedger
from kittum.models import ModelRegistry
from kittum.settings import Settings
from kittum.storage import MemoryStore
from tests.protocol.support import publish_through_api

if TYPE_CHECKING:
    from pathlib import Path

    from kittum.db import Database

pytestmark = pytest.mark.postgres

TITLE = "Nicotine patch with behavioural support in adult smokers: a randomised trial"
DOI = "10.1000/nrt.2025.042"

ACCENTED = f"""TY  - JOUR
ID  - CN-ACCENT-1
TI  - {TITLE}
AU  - López-Durán, Ana
AU  - Martínez-Vispo, Carmela
AU  - Becoña, Elisardo
AB  - A randomised trial of the nicotine patch in adult smokers.
PY  - 2025
DO  - {DOI}
JO  - Addiction Research
ER  -
"""

# The same report from a database that writes ASCII names and initials, with the full abstract.
UNACCENTED = f"""TY  - JOUR
ID  - 2-s2.0-ACCENT-1
TI  - {TITLE}
AU  - Lopez-Duran A
AU  - Martinez-Vispo C
AU  - Becona E
AB  - BACKGROUND: Transdermal nicotine is widely used. METHODS: In this randomised trial, 310 adults who smoked daily were assigned to a nicotine patch or to no nicotine replacement, both with behavioural support, for 12 weeks. RESULTS: Abstinence at 6 months was higher with the patch. CONCLUSIONS: The nicotine patch increased abstinence in adult smokers.
PY  - 2025
DO  - {DOI}
JO  - Addiction Research
ER  -
"""


def test_the_stage_keeps_the_accented_authors_of_a_report_two_searches_found(
    database: Database, tmp_path: Path
) -> None:
    ctx = AppContext(
        settings=Settings(database_url="postgresql://unused", artifact_dir=tmp_path),
        db=database,
        artifacts=MemoryStore(),
        ledger=PostgresLedger(),
        judge=demo_judge(ModelRegistry.load()),
    )
    client = TestClient(create_app(ctx))

    def ok(response: Any, status: int = 200) -> Any:
        assert response.status_code == status, response.text
        return response.json()

    project = ok(
        client.post("/api/projects", json={"name": "Accents", "lead_name": "Morgan Lee"}), 201
    )
    pid = project["id"]
    (lead,) = [m["actor_id"] for m in project["members"] if m["roles"] == ["lead"]]
    for name, roles in (
        ("Sam Okafor", ["reviewer"]),
        ("Jun Park", ["reviewer"]),
        ("Rita Nunes", ["auditor"]),
        ("Elena Weiss", ["adjudicator"]),
    ):
        body = {"display_name": name, "roles": roles, "added_by": lead}
        ok(client.post(f"/api/projects/{pid}/members", json=body), 201)
    publish_through_api(client, pid, yaml.safe_load(PROTOCOL.read_text()), lead)
    for source, platform, data in (
        ("central", "Cochrane Library (Wiley)", ACCENTED),
        ("scopus", "Scopus", UNACCENTED),
    ):
        plan = {"topic_id": "TRIALS", "source": source, "platform": platform, "strategy": "x"}
        body = {"plan": plan, "data": data, "format": "ris", "actor_id": lead}
        ok(client.post(f"/api/projects/{pid}/search/import", json=body))
    ok(client.post(f"/api/projects/{pid}/corpus/ingest", json={"actor_id": lead}), 201)
    # The two exports share a DOI: the lead confirms them as one report.
    as_lead = {"X-Kittum-Reviewer": lead}
    view = ok(client.get(f"/api/projects/{pid}/corpus/revisions/latest", headers=as_lead))
    confirmation = {"revision_id": view["revision"]["id"], "actor_id": lead}
    ok(client.post(f"/api/projects/{pid}/corpus/confirm-exact", json=confirmation))

    accented = ("López-Durán, Ana", "Martínez-Vispo, Carmela", "Becoña, Elisardo")
    with database.transaction() as tx:
        (record,) = corpus_records(tx, pid)
    # One report: the longer abstract's text, the accented export's authors.
    assert record.text.startswith("BACKGROUND: Transdermal nicotine")
    assert record.facts.authors == accented

    stage = {"scope_id": "nrt-vs-control", "stage": "title_abstract", "actor_id": lead}
    sentinels = [s.model_dump(mode="json") for s in SENTINELS]
    ok(
        client.post(f"/api/projects/{pid}/screening/stages", json=stage | {"sentinels": sentinels}),
        201,
    )
    table = ok(
        client.get(
            f"/api/projects/{pid}/screening/table",
            params={"scope_id": "nrt-vs-control", "stage": "title_abstract"},
            headers=as_lead,
        )
    )
    (row,) = [r for r in table["rows"] if r["title"] == TITLE]
    assert tuple(row["authors"]) == accented
