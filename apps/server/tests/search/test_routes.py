import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from kittum.api import AppContext, create_app
from kittum.core import new_id, sha256_hex
from kittum.db import Database
from kittum.db.testing import null_tx
from kittum.gateway import (
    Credentials,
    HttpRequest,
    HttpResponse,
    RecordedTransport,
    SourceGateway,
)
from kittum.gateway.testing import FakeTransport, PassThroughGateway
from kittum.ledger.testing import InMemoryLedger
from kittum.settings import Settings
from kittum.storage import MemoryStore

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.postgres

FIXTURES = Path(__file__).parent / "fixtures"

STRATEGY = "lumacaftor[ti] AND trial[tiab]"
ESEARCH_URL = (
    "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
    "db=pubmed&term=lumacaftor%5Bti%5D%20AND%20trial%5Btiab%5D&usehistory=y&retmode=xml&tool=kittum"
)
EFETCH_URL = (
    "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?"
    "db=pubmed&query_key=1&WebEnv=MCID_6ae14800045d3e9e3004e3fd&retstart=0&retmax=24&retmode=xml&tool=kittum"
)
PUBMED_PLAN = {
    "topic_id": "topic-api",
    "source": "pubmed",
    "platform": "PubMed",
    "strategy": STRATEGY,
    "limits": [],
}
CENTRAL_PLAN = {
    "topic_id": "topic-api",
    "source": "central",
    "platform": "Cochrane",
    "strategy": "my-strategy",
    "limits": [],
}


def _insert(url: str, sql: str) -> str:
    with psycopg.Connection.connect(url, row_factory=dict_row) as conn:
        row = conn.execute(sql).fetchone()
        conn.commit()
    assert row
    return str(row["id"])


@pytest.fixture
def url() -> str:
    if not os.environ.get("KITTUM_DATABASE_URL"):
        pytest.skip("KITTUM_DATABASE_URL is not set")
    return os.environ["KITTUM_DATABASE_URL"]


@pytest.fixture
def actor_id(url: str) -> str:
    return _insert(
        url,
        f"insert into actor (identity_ref, kind) values ('api-{new_id()}', 'human') returning id",
    )


def _lead(url: str, project_id: str, actor_id: str) -> None:
    """Make the actor the project's methods lead, who alone reads its records."""
    _insert(
        url,
        "insert into project_member (project_id, actor_id, role, display_name, event_id)"
        f" values ('{project_id}', '{actor_id}', 'lead', 'Lead', uuidv7()) returning actor_id as id",
    )


def _project(url: str) -> str:
    return _insert(
        url, "insert into project (name, policy_version) values ('api-test', 'v1') returning id"
    )


@pytest.fixture
def context(url: str) -> Iterator[AppContext]:
    transport = FakeTransport(
        {
            ESEARCH_URL: (FIXTURES / "pubmed_esearch.xml").read_bytes(),
            EFETCH_URL: (FIXTURES / "pubmed_efetch.xml").read_bytes(),
        }
    )
    db = Database(url)
    yield AppContext(
        settings=Settings(database_url=url, artifact_dir=Path("/tmp/artifacts")),
        db=db,
        artifacts=MemoryStore(),
        gateway=PassThroughGateway(transport),
        ledger=InMemoryLedger(),
    )
    db.close()


def test_search_routes_end_to_end(url: str, actor_id: str, context: AppContext) -> None:
    project_id = _project(url)
    assert context.ledger is not None

    with TestClient(create_app(context)) as client:
        # 0. Only the project's lead adds searches: an execution comes back with every record.
        for path, body in (
            ("run", {"plan": PUBMED_PLAN, "actor_id": actor_id}),
            ("import", {"plan": CENTRAL_PLAN, "data": "", "format": "ris", "actor_id": actor_id}),
        ):
            refused = client.post(f"/api/projects/{project_id}/search/{path}", json=body)
            assert refused.status_code == 403, path
        _lead(url, project_id, actor_id)

        # 1. Run a live PubMed search via the API
        run_resp = client.post(
            f"/api/projects/{project_id}/search/run",
            json={"plan": PUBMED_PLAN, "actor_id": actor_id},
        )
        assert run_resp.status_code == 200, run_resp.text
        run_data = run_resp.json()
        exec_id = run_data["id"]
        assert run_data["reported_count"] == 24
        assert run_data["retrieved_count"] == 24
        assert len(run_data["records"]) == 24
        for raw_hash in run_data["raw_artifact_hashes"]:
            assert context.artifacts.exists(raw_hash)

        # 2. Import file via API; the file is stored as the execution's raw artifact
        ris_bytes = (FIXTURES / "central_export.ris").read_bytes()
        import_resp = client.post(
            f"/api/projects/{project_id}/search/import",
            json={
                "plan": CENTRAL_PLAN,
                "data": ris_bytes.decode(),
                "format": "central",
                "actor_id": actor_id,
            },
        )
        assert import_resp.status_code == 200, import_resp.text
        import_data = import_resp.json()
        assert import_data["reported_count"] == 2
        assert import_data["raw_artifact_hashes"] == [sha256_hex(ris_bytes)]
        assert context.artifacts.exists(sha256_hex(ris_bytes))

        # 3. Both executions are in the ledger, by the requesting actor
        events = context.ledger.events(null_tx(), uuid.UUID(project_id))
        assert [e.payload["execution_id"] for e in events] == [exec_id, import_data["id"]]
        assert {str(e.actor_id) for e in events} == {actor_id}

        # 4. List executions: the records are the lead's alone, so a reviewer cannot tell the
        # sentinels in their queue by their absence from the catalogue.
        executions = f"/api/projects/{project_id}/search/executions"
        stranger = _insert(
            url,
            f"insert into actor (identity_ref, kind) values ('api-{new_id()}', 'human') returning id",
        )
        assert client.get(executions, headers={"X-Kittum-Reviewer": stranger}).status_code == 403
        reviewer = {"X-Kittum-Reviewer": actor_id}
        list_resp = client.get(executions, headers=reviewer)
        assert list_resp.status_code == 200
        assert {e["id"] for e in list_resp.json()} == {exec_id, import_data["id"]}

        # 5. Get specific execution
        get_resp = client.get(f"{executions}/{exec_id}", headers=reviewer)
        assert get_resp.status_code == 200
        get_data = get_resp.json()
        assert get_data["id"] == exec_id
        assert [r["occurrence_id"] for r in get_data["records"]] == [
            r["occurrence_id"] for r in run_data["records"]
        ]

        # 6. Non-existent execution returns 404
        not_found_resp = client.get(
            f"{executions}/00000000-0000-0000-0000-000000000000", headers=reviewer
        )
        assert not_found_resp.status_code == 404

        # 7. An unknown import format is a 400 that names the supported ones
        bad_resp = client.post(
            f"/api/projects/{project_id}/search/import",
            json={"plan": CENTRAL_PLAN, "data": "x", "format": "endnote", "actor_id": actor_id},
        )
        assert bad_resp.status_code == 400
        assert "supported:" in bad_resp.json()["detail"]
        assert "central" in bad_resp.json()["detail"]


def test_one_project_cannot_read_another_projects_execution(
    url: str, actor_id: str, context: AppContext
) -> None:
    owner, other = _project(url), _project(url)
    _lead(url, owner, actor_id)

    with TestClient(create_app(context)) as client:
        resp = client.post(
            f"/api/projects/{owner}/search/import",
            json={
                "plan": CENTRAL_PLAN,
                "data": (FIXTURES / "central_export.ris").read_text(),
                "format": "central",
                "actor_id": actor_id,
            },
        )
        assert resp.status_code == 200, resp.text
        exec_id = resp.json()["id"]

        _lead(url, other, actor_id)
        reviewer = {"X-Kittum-Reviewer": actor_id}
        path = f"search/executions/{exec_id}"
        assert client.get(f"/api/projects/{owner}/{path}", headers=reviewer).status_code == 200
        assert client.get(f"/api/projects/{other}/{path}", headers=reviewer).status_code == 404
        listed = client.get(f"/api/projects/{other}/search/executions", headers=reviewer)
        assert listed.json() == []


def test_search_routes_refuse_to_write_without_a_ledger_or_gateway(
    url: str, actor_id: str, context: AppContext
) -> None:
    project_id = _project(url)
    _lead(url, project_id, actor_id)
    import_body = {
        "plan": CENTRAL_PLAN,
        "data": (FIXTURES / "central_export.ris").read_text(),
        "format": "central",
        "actor_id": actor_id,
    }

    context.ledger = None
    with TestClient(create_app(context)) as client:
        for path, body in (
            ("run", {"plan": PUBMED_PLAN, "actor_id": actor_id}),
            ("import", import_body),
        ):
            resp = client.post(f"/api/projects/{project_id}/search/{path}", json=body)
            assert resp.status_code == 503
            assert "ledger" in resp.json()["detail"]

    context.ledger = InMemoryLedger()
    context.gateway = None
    with TestClient(create_app(context)) as client:
        resp = client.post(
            f"/api/projects/{project_id}/search/run",
            json={"plan": PUBMED_PLAN, "actor_id": actor_id},
        )
        assert resp.status_code == 503
        assert "gateway" in resp.json()["detail"]
        listed = client.get(
            f"/api/projects/{project_id}/search/executions",
            headers={"X-Kittum-Reviewer": actor_id},
        )
        assert listed.json() == []


def test_an_offline_search_with_no_recording_is_an_unreachable_source(
    url: str, actor_id: str, context: AppContext, tmp_path: Path
) -> None:
    """Offline, the gateway answers from recordings; a search nobody recorded is a 502 that names
    its request, for PubMed and ClinicalTrials.gov alike, and nothing is stored."""
    project_id = _project(url)
    _lead(url, project_id, actor_id)
    (tmp_path / "manifest.json").write_text("{}")
    context.gateway = SourceGateway(
        database=context.db,
        transport=RecordedTransport(tmp_path),
        artifacts=context.artifacts,
        buckets="memory",
        cache="memory",
    )
    ctgov_plan = {**PUBMED_PLAN, "source": "ctgov", "platform": "ClinicalTrials.gov"}
    with TestClient(create_app(context)) as client:
        for plan, source, host in (
            (PUBMED_PLAN, "PubMed", "https://eutils.ncbi.nlm.nih.gov/"),
            (ctgov_plan, "ClinicalTrials.gov", "https://clinicaltrials.gov/"),
        ):
            resp = client.post(
                f"/api/projects/{project_id}/search/run",
                json={"plan": plan, "actor_id": actor_id},
            )
            assert resp.status_code == 502, resp.text
            assert resp.json()["detail"].startswith(
                f"Kittum could not reach {source}. No recorded response for {host}"
            )
        listed = client.get(
            f"/api/projects/{project_id}/search/executions",
            headers={"X-Kittum-Reviewer": actor_id},
        )
        assert listed.json() == []


class _Down:
    """A network on which PubMed refuses the connection and ClinicalTrials.gov never answers,
    as httpx2 raises it from a live transport, and PubMed answers HTTP 400 to a query it rejects."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        wire = request.on_the_wire()
        self.sent.append(f"{wire.url}?{urlencode(wire.params)}")
        if "rejected" in request.url:
            return HttpResponse(status=400, headers=(), body=b"", body_hash=sha256_hex(b""))
        if "eutils.ncbi.nlm.nih.gov" in request.url:
            raise httpx2.ConnectError("[Errno 111] Connection refused")
        raise httpx2.ReadTimeout("The read operation timed out")


def test_a_source_the_network_cannot_reach_is_a_502_that_says_why_for_counts_and_searches(
    url: str, actor_id: str, context: AppContext
) -> None:
    """A live search and a hit count whose connection fails or times out answer 502 with the
    reason in plain words, as an unreachable source does, never a 500; the lead's next try asks
    the source again, and nothing is stored."""
    project_id = _project(url)
    _lead(url, project_id, actor_id)
    down = _Down()
    context.gateway = SourceGateway(
        database=context.db,
        transport=down,
        credentials=Credentials.of(contact_email="lead@example.org", ncbi_api_key="ncbi-secret"),
        artifacts=context.artifacts,
        buckets="memory",
        cache="memory",
    )
    ctgov_plan = {**PUBMED_PLAN, "source": "ctgov", "platform": "ClinicalTrials.gov"}
    lead = {"X-Kittum-Reviewer": actor_id}
    pubmed = "Kittum could not reach PubMed. The connection failed (ConnectError)."
    ctgov = "Kittum could not reach ClinicalTrials.gov. It did not answer in time (ReadTimeout)."
    with TestClient(create_app(context), raise_server_exceptions=False) as client:
        for plan, detail in ((PUBMED_PLAN, pubmed), (ctgov_plan, ctgov)):
            resp = client.post(
                f"/api/projects/{project_id}/search/run",
                json={"plan": plan, "actor_id": actor_id},
            )
            assert (resp.status_code, resp.json()["detail"]) == (502, detail)
        for dialect, detail in (("pubmed", pubmed), ("ctgov", ctgov)):
            for _ in range(2):  # a retry asks the source again rather than repeat an answer
                resp = client.post(
                    f"/api/projects/{project_id}/assist/count",
                    json={"dialect": dialect, "strategy": STRATEGY},
                    headers=lead,
                )
                assert (resp.status_code, resp.json()["detail"]) == (502, detail)
        assert len(down.sent) == 6
        # A query PubMed rejects names the request Kittum built, without the contact address and
        # the NCBI key the gateway attached for the send.
        resp = client.post(
            f"/api/projects/{project_id}/search/run",
            json={"plan": {**PUBMED_PLAN, "strategy": "rejected"}, "actor_id": actor_id},
        )
        assert (
            "email=lead%40example.org" in down.sent[-1] and "api_key=ncbi-secret" in down.sent[-1]
        )
        detail = resp.json()["detail"]
        assert resp.status_code == 502
        assert detail.startswith(
            "PubMed returned HTTP 400 for https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
        )
        assert "lead" not in detail and "ncbi-secret" not in detail
        listed = client.get(f"/api/projects/{project_id}/search/executions", headers=lead)
        assert listed.json() == []
