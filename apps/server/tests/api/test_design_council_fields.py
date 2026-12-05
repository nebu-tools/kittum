"""Unit tests for the server fields supporting Search, Studies, Retrieval, and Risk of bias."""

import json
from datetime import UTC, datetime

from kittum.api.routes.appraisal import AppraisableReport, AppraisalScreen, AppraisalSummary
from kittum.api.routes.enrichment import (
    CorrectIdentifiersRequest,
    RetrievalStatusRequest,
    StartOpenAccessRequest,
)
from kittum.api.routes.extraction import _enrich_report_info
from kittum.api.routes.search import ImportSearchRequest
from kittum.app import (
    AttemptView,
    RecordFlag,
    ReportRetrieval,
    RetrievalItem,
    RetrievalStatusNote,
    SourceFailureView,
)
from kittum.core import new_id, sha256_hex
from kittum.corpus import CorpusSearch, IdentityRevision
from kittum.enrich import SourceFailure, lookup
from kittum.extraction import ReportInfo, ReviewLayer
from kittum.gateway import HttpRequest, HttpResponse
from kittum.gateway.testing import PassThroughGateway
from kittum.search import SearchExecution, SearchPlan, SourceRecord


def test_search_execution_and_corpus_search_carry_file_name() -> None:
    now = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
    plan = SearchPlan(
        topic_id="T1",
        source="medline",
        platform="PubMed",
        strategy="nicotine[tiab]",
        limits=("Published 2020-2025",),
    )
    execution = SearchExecution(
        id=new_id(),
        plan=plan,
        kind="file_import",
        started_at=now,
        ended_at=now,
        query_translation=None,
        reported_count=0,
        retrieved_count=0,
        raw_artifact_hashes=(),
        records=(),
        file_name="pubmed-export.nbib",
    )
    assert execution.file_name == "pubmed-export.nbib"
    assert execution.model_dump()["file_name"] == "pubmed-export.nbib"

    req = ImportSearchRequest(
        plan=plan,
        data="TY  - JOUR\nER  -",
        format="ris",
        file_name="central.ris",
        actor_id=new_id(),
    )
    assert req.file_name == "central.ris"

    cs = CorpusSearch(
        id=execution.id,
        source="medline",
        platform="PubMed",
        kind="file_import",
        started_at=now,
        retrieved_count=10,
        file_name="pubmed-export.nbib",
    )
    assert cs.file_name == "pubmed-export.nbib"


def test_identity_revision_has_created_at_and_record_flag_has_failures() -> None:
    now = datetime(2026, 11, 8, 12, 5, tzinfo=UTC)
    rev = IdentityRevision(
        id=new_id(),
        project_id=new_id(),
        event_seq=4,
        created_at=now,
    )
    assert rev.created_at == now

    failure = SourceFailureView(
        source="openalex",
        reason="answered for DOI 10.1/other, not 10.1/mine",
        kind="other_work",
        returned_title="Other paper",
        returned_doi="10.1/other",
        returned_pmid="99999999",
    )
    flag = RecordFlag(
        occurrence_id=new_id(),
        retracted=False,
        updates=(),
        sources=("crossref",),
        open_access=False,
        failures=(failure,),
    )
    assert flag.failures[0].returned_title == "Other paper"
    assert flag.failures[0].returned_doi == "10.1/other"

    correct = CorrectIdentifiersRequest(
        actor_id=new_id(),
        doi="10.1/fixed",
        pmid=None,
        pmcid=None,
        reason="Export typo",
    )
    assert correct.doi == "10.1/fixed"


def test_enrichment_conflict_records_what_source_returned() -> None:
    """When OpenAlex returns a work with a conflicting DOI, SourceFailure captures the returned
    work's title and identifiers."""
    record = SourceRecord(
        occurrence_id=new_id(),
        source="medline",
        provider_record_id="38000001",
        ordinal=0,
        title="Original smoking cessation trial",
        doi="10.1000/original",
        pmid="38000001",
        raw_hash="0" * 64,
    )
    openalex_body = json.dumps(
        {
            "results": [
                {
                    "id": "https://openalex.org/W1",
                    "doi": "https://doi.org/10.1000/different-work",
                    "display_name": "A completely different cardiology study",
                    "ids": {"pmid": "https://pubmed.ncbi.nlm.nih.gov/38000001"},
                    "is_retracted": False,
                    "locations": [],
                }
            ]
        }
    ).encode("utf-8")

    class _Transport:
        def send(self, request: HttpRequest) -> HttpResponse:
            if "openalex.org" in request.url:
                return HttpResponse(
                    status=200,
                    headers=(("content-type", "application/json"),),
                    body=openalex_body,
                    body_hash=sha256_hex(openalex_body),
                    url=request.url,
                )
            empty = b"{}"
            return HttpResponse(
                status=404,
                headers=(("content-type", "application/json"),),
                body=empty,
                body_hash=sha256_hex(empty),
                url=request.url,
            )

    gateway = PassThroughGateway(_Transport())
    result = lookup((record,), gateway)
    enriched = result.records[0]
    other = [f for f in enriched.failures if f.kind == "other_work"]
    assert len(other) == 1
    assert isinstance(other[0], SourceFailure)
    assert other[0].returned_title == "A completely different cardiology study"
    assert other[0].returned_doi == "10.1000/different-work"
    assert other[0].returned_pmid == "38000001"


def test_retrieval_item_statuses_attempt_dates_and_open_access_report_ids() -> None:
    now = datetime(2026, 11, 10, 9, 30, tzinfo=UTC)
    actor = new_id()
    report_id = new_id()
    status_note = RetrievalStatusNote(
        status="requested",
        note="Requested via interlibrary loan",
        actor_id=actor,
        recorded_at=now,
    )
    item = RetrievalItem(
        item_ref=str(report_id),
        report_id=report_id,
        study_id=new_id(),
        title="Nicotine patch trial",
        authors=("Free C", "Knight R"),
        year=2025,
        journal="BMJ",
        doi="10.1136/bmj-2025-1",
        pmid="39000001",
        registry_ids=(),
        outcomes={},
        full_text=None,
        retrieval_status=status_note,
    )
    assert item.authors == ("Free C", "Knight R")
    assert item.pmid == "39000001"
    assert item.retrieval_status is not None
    assert item.retrieval_status.status == "requested"

    attempt = AttemptView(
        kind="fetch",
        source="europepmc",
        url="https://europepmc.org/pdf/1",
        host="europepmc.org",
        status=403,
        outcome="http_error",
        licence="cc-by",
        attempted_at=now,
    )
    rr = ReportRetrieval(
        report_id=report_id,
        title="Nicotine patch trial",
        outcome="not_acquired",
        attempts=(attempt,),
        last_attempted_at=now,
    )
    assert rr.last_attempted_at == now
    assert rr.attempts[0].attempted_at == now

    oa_req = StartOpenAccessRequest(actor_id=actor, report_ids=(report_id,))
    assert oa_req.report_ids == (report_id,)

    st_req = RetrievalStatusRequest(actor_id=actor, status="unavailable", note="Out of print")
    assert st_req.status == "unavailable"


def test_appraisal_and_extraction_report_carry_authors_year_and_appraiser_metadata() -> None:
    now = datetime(2026, 11, 12, 14, 0, tzinfo=UTC)
    actor = new_id()
    summary = AppraisalSummary(
        id=new_id(),
        instrument="rob2",
        result="HbA1c at 12 months",
        judgement="low",
        overridden=False,
        domains=[],
        answered=14,
        open=0,
        created_by=actor,
        created_at=now,
        updated_at=now,
    )
    rep = AppraisableReport(
        report_id=new_id(),
        study_id=new_id(),
        study_label="10.1/trial",
        title="Cluster trial",
        authors=("Gerber F", "Lejone TI"),
        year=2026,
        journal="BMC Medicine",
        appraisals=[summary],
    )
    assert rep.authors == ("Gerber F", "Lejone TI")
    assert rep.appraisals[0].created_by == actor
    assert rep.appraisals[0].updated_at == now

    info = ReportInfo(
        study_label="10.1/trial",
        title="Cluster trial",
        authors=("Gerber F",),
        year=2026,
    )
    assert info.authors == ("Gerber F",)
    assert info.year == 2026

    # AppraisalScreen exposes authors and year directly on its model fields.
    assert "authors" in AppraisalScreen.model_fields
    assert "year" in AppraisalScreen.model_fields
    assert ReviewLayer is not None


def test_extraction_enrich_report_info_populates_authors_and_year() -> None:
    item = RetrievalItem(
        item_ref="report:1",
        report_id=new_id(),
        study_id=new_id(),
        title="Cluster trial",
        authors=("Gerber F", "Lejone TI"),
        journal="BMC Medicine",
        year=2026,
        doi="10.1/trial",
        pmid="39000123",
        registry_ids=(),
        outcomes={"main": {"full_text": "include"}},
        full_text=None,
    )
    enriched = _enrich_report_info(ReportInfo(study_label="10.1/trial"), item)
    assert enriched.title == "Cluster trial"
    assert enriched.authors == ("Gerber F", "Lejone TI")
    assert enriched.year == 2026
