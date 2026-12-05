"""ClinicalTrials.gov API v2 source adapter (DESIGN.md, "Search"; docs/sources.md).

Queries using Essie syntax via `query.term`, paginates through `nextPageToken`,
and maps studies to SourceRecord models.
"""

import json
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from kittum.core import Clock, Sha256, SystemClock, new_id
from kittum.gateway import HttpRequest
from kittum.search.models import SearchExecution, SearchPlan, SourceError, SourceRecord

if TYPE_CHECKING:
    from kittum.gateway import Gateway
    from kittum.storage import ArtifactStore

CTGOV_BASE = "https://clinicaltrials.gov/api/v2/studies"
YEAR_PATTERN = re.compile(r"\b(19\d\d|20\d\d)\b")
# ASCII punctuation characters that may be backslash-escaped in CommonMark ("Backslash escapes").
ASCII_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def _plain(text: str) -> str:
    """ClinicalTrials.gov serves its text fields as markdown, with punctuation escaped
    ("\\[MT: Headspace\\]"). The record keeps the text a person reads ("[MT: Headspace]"), so
    reviewers, the judge, and `find_quote` all see the same characters at the same offsets.
    CommonMark code spans keep backslashes literal."""
    out: list[str] = []
    failed_ticks: set[int] = set()
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            ticks = j - i
            close_end = -1
            if ticks not in failed_ticks:
                k = j
                while k < n:
                    if text[k] == "`":
                        m = k
                        while m < n and text[m] == "`":
                            m += 1
                        if m - k == ticks:
                            close_end = m
                            break
                        k = m
                    else:
                        k += 1
                if close_end == -1:
                    failed_ticks.add(ticks)
            if close_end != -1:
                out.append(text[i:close_end])
                i = close_end
                continue
            out.append(text[i:j])
            i = j
            continue
        if ch == "\\" and i + 1 < n and text[i + 1] in ASCII_PUNCT:
            out.append(text[i + 1])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_study(study: dict[str, Any], raw_hash: Sha256, ordinal: int) -> SourceRecord:
    proto = study.get("protocolSection", {})
    ident = proto.get("identificationModule", {})
    nct_id = ident.get("nctId", "")

    title = _plain(ident.get("briefTitle") or ident.get("officialTitle") or "")
    desc = proto.get("descriptionModule", {})
    summary = desc.get("briefSummary")
    abstract = _plain(summary) if summary is not None else None

    status_mod = proto.get("statusModule", {})
    overall_status = status_mod.get("overallStatus")

    year: int | None = None
    start_date = status_mod.get("startDateStruct", {}).get("date")
    if start_date:
        m = YEAR_PATTERN.search(start_date)
        if m:
            year = int(m.group(1))

    sponsors = proto.get("sponsorCollaboratorsModule", {})
    lead_sponsor = sponsors.get("leadSponsor", {}).get("name")
    authors = (lead_sponsor,) if lead_sponsor else ()
    journal = lead_sponsor

    design = proto.get("designModule", {})
    phases = design.get("phases", [])

    pub_types: list[str] = []
    for ph in phases:
        pub_types.append(f"Phase: {ph}" if not ph.startswith("Phase") else ph)
    if overall_status:
        pub_types.append(f"Status: {overall_status}")
    if not pub_types:
        pub_types.append("Clinical Trial")

    registry_ids: list[str] = []
    if nct_id:
        registry_ids.append(nct_id)

    org_id = ident.get("orgStudyIdInfo", {}).get("id")
    if org_id:
        registry_ids.append(org_id)

    for sec in ident.get("secondaryIdInfos", []):
        sid = sec.get("id")
        if sid:
            registry_ids.append(sid)

    unique_reg_ids = tuple(dict.fromkeys(registry_ids))

    pub_pmids: list[str] = []
    for ref in proto.get("referencesModule", {}).get("references", []):
        if ref.get("type") in ("RESULT", "DERIVED"):
            ref_pmid = (ref.get("pmid") or "").strip()
            if ref_pmid:
                pub_pmids.append(ref_pmid)
    unique_pub_pmids = tuple(dict.fromkeys(pub_pmids))

    return SourceRecord(
        occurrence_id=new_id(),
        source="ctgov",
        provider_record_id=nct_id,
        ordinal=ordinal,
        title=title,
        abstract=abstract,
        authors=authors,
        year=year,
        journal=journal,
        doi=None,
        pmid=None,
        registry_ids=unique_reg_ids,
        publication_pmids=unique_pub_pmids,
        publication_types=tuple(pub_types),
        raw_hash=raw_hash,
    )


class CtgovSource:
    """Live API source adapter for ClinicalTrials.gov API v2."""

    name: str = "ctgov"

    def __init__(
        self,
        gateway: Gateway,
        artifacts: ArtifactStore,
        *,
        clock: Clock | None = None,
        page_size: int = 100,
    ) -> None:
        self._gateway = gateway
        self._artifacts = artifacts
        self._clock = clock or SystemClock()
        self._page_size = page_size

    def _build_url(self, strategy: str, page_token: str | None = None) -> str:
        # `countTotal` makes the first page carry `totalCount`, the platform's reported count.
        params = {"query.term": strategy, "pageSize": str(self._page_size), "countTotal": "true"}
        if page_token:
            params["pageToken"] = page_token
        return f"{CTGOV_BASE}?{urlencode(params, quote_via=quote)}"

    def run(self, plan: SearchPlan) -> SearchExecution:
        started_at = self._clock.now()
        raw_hashes: list[Sha256] = []
        all_records: list[SourceRecord] = []
        reported_count: int | None = None
        next_token: str | None = None

        while True:
            url = self._build_url(plan.strategy, next_token)
            resp = self._gateway.fetch("clinicaltrials", HttpRequest(url=url))
            if not 200 <= resp.status < 300:
                raise SourceError(f"ClinicalTrials.gov returned HTTP {resp.status} for {url}")
            body_hash = self._artifacts.put(resp.body)
            raw_hashes.append(body_hash)

            data = json.loads(resp.body)
            if reported_count is None:
                if "totalCount" not in data:
                    raise SourceError("ClinicalTrials.gov did not report totalCount")
                reported_count = int(data["totalCount"])

            for study in data.get("studies", []):
                all_records.append(_parse_study(study, body_hash, len(all_records)))

            next_token = data.get("nextPageToken")
            if not next_token:
                break

        return SearchExecution(
            id=new_id(),
            plan=plan,
            kind="live_api",
            started_at=started_at,
            ended_at=self._clock.now(),
            query_translation=None,
            reported_count=reported_count,
            retrieved_count=len(all_records),
            raw_artifact_hashes=tuple(raw_hashes),
            records=tuple(all_records),
        )
