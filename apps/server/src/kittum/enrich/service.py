"""Enrichment with a "first healthy source" policy.

Each field tries its sources in order. A source that errors, is out of budget, or has no record is
skipped, and the next one answers, so one failing provider never blocks a review. The sources that
did answer are recorded per field; the sources asked and the ones that failed are recorded per
record. An answer whose identifiers contradict the record's (another DOI, PMID, or PMCID) is a
failure of that source for that record, and none of it is used.

`lookup` asks the sources and touches no database, so a caller can do the network work outside a
transaction and `store` the result in one; `enrich` does both. A retry passes the failures each
record's last enrichment ended with (`carried`): a source that answered for another work is not
asked about that record again, and its failure stays on the record.
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kittum.core import canonical_doi
from kittum.enrich import crossref, europepmc, openalex, pubtator, unpaywall
from kittum.enrich._http import SourceUnavailable
from kittum.enrich.store import store
from kittum.enrich.types import (
    Enrichment,
    EnrichmentConfig,
    EntityTag,
    FieldSource,
    OaLocation,
    RecordEnrichment,
    SourceFailure,
    WorkUpdate,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kittum.core import Id
    from kittum.db import Tx
    from kittum.gateway import Gateway
    from kittum.search import SourceRecord


def _plain(value: str | None) -> str | None:
    """A PMID or PMCID as compared: trimmed and case-folded."""
    return value.strip().casefold() or None if value else None


@dataclass
class _State:
    record: SourceRecord
    doi: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    abstract: str | None = None
    retracted: bool = False
    retraction_notice_doi: str | None = None
    openalex_retracted: bool = False
    oa_locations: list[OaLocation] = field(default_factory=list)
    entities: list[EntityTag] = field(default_factory=list)
    updates: list[WorkUpdate] = field(default_factory=list)
    clinical_trial_numbers: list[str] = field(default_factory=list)
    field_sources: dict[tuple[str, str], FieldSource] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    failures: list[SourceFailure] = field(default_factory=list)
    skip: set[str] = field(default_factory=set)
    """Sources not to ask: they answered for another work before."""

    @classmethod
    def start(cls, record: SourceRecord, carried: tuple[SourceFailure, ...] = ()) -> _State:
        kept = [f for f in carried if f.kind == "other_work"]
        state = cls(
            record=record,
            doi=canonical_doi(record.doi),
            pmid=record.pmid,
            abstract=record.abstract,
            failures=kept,
            skip={f.source for f in kept},
        )
        if record.doi:
            state.note("doi", record.source)
        if record.pmid:
            state.note("pmid", record.source)
        if record.abstract:
            state.note("abstract", record.source)
        return state

    def ask(self, source: str) -> None:
        if source not in self.asked:
            self.asked.append(source)

    def fail(
        self,
        source: str,
        error: SourceUnavailable | str,
        *,
        returned_title: str | None = None,
        returned_doi: str | None = None,
        returned_pmid: str | None = None,
        returned_pmcid: str | None = None,
    ) -> None:
        failure = (
            SourceFailure(
                source=source,
                reason=error,
                kind="other_work",
                returned_title=returned_title,
                returned_doi=returned_doi,
                returned_pmid=returned_pmid,
                returned_pmcid=returned_pmcid,
            )
            if isinstance(error, str)
            else SourceFailure(
                source=source,
                reason=error.reason,
                kind=error.kind,
                status=error.status,
                message=error.message,
            )
        )
        if failure not in self.failures:
            self.failures.append(failure)

    def conflict(
        self,
        source: str,
        *,
        doi: str | None = None,
        pmid: str | None = None,
        pmcid: str | None = None,
        title: str | None = None,
    ) -> bool:
        """Record a failure and return True when an answer names another work than this one."""
        canon_doi = canonical_doi(doi)
        for name, mine, theirs in (
            ("DOI", self.doi, canon_doi),
            ("PMID", _plain(self.pmid), _plain(pmid)),
            ("PMCID", _plain(self.pmcid), _plain(pmcid)),
        ):
            if mine and theirs and mine != theirs:
                self.fail(
                    source,
                    f"answered for {name} {theirs}, not {mine}",
                    returned_title=title,
                    returned_doi=canon_doi,
                    returned_pmid=pmid,
                    returned_pmcid=pmcid,
                )
                return True
        return False

    def note(self, name: str, source: str) -> None:
        self.field_sources.setdefault((name, source), FieldSource(field=name, source=source))

    def identity(self, doi: str | None, pmid: str | None, source: str) -> None:
        doi = canonical_doi(doi)
        if doi and not self.doi:
            self.doi = doi
            self.note("doi", source)
        if pmid and not self.pmid:
            self.pmid = pmid
            self.note("pmid", source)

    def add_locations(self, locations: tuple[OaLocation, ...], source: str) -> None:
        if not locations:
            return
        known = {location.url for location in self.oa_locations}
        self.oa_locations.extend(location for location in locations if location.url not in known)
        # The source answered for this field even when its URL duplicates an earlier one.
        self.note("oa_locations", source)

    def add_entities(self, entities: tuple[EntityTag, ...]) -> None:
        known = {(entity.start, entity.end, entity.label) for entity in self.entities}
        added = [
            entity for entity in entities if (entity.start, entity.end, entity.label) not in known
        ]
        if added:
            self.entities.extend(added)
            self.note("entities", pubtator.SOURCE)

    def finish(self) -> RecordEnrichment:
        sources_used = tuple(dict.fromkeys(item.source for item in self.field_sources.values()))
        return RecordEnrichment(
            occurrence_id=self.record.occurrence_id,
            provider_record_id=self.record.provider_record_id,
            doi=self.doi,
            pmid=self.pmid,
            pmcid=self.pmcid,
            abstract=self.abstract,
            retracted=self.retracted,
            retraction_notice_doi=self.retraction_notice_doi,
            oa_locations=tuple(self.oa_locations),
            entities=tuple(self.entities),
            updates=tuple(self.updates),
            clinical_trial_numbers=tuple(self.clinical_trial_numbers),
            field_sources=tuple(self.field_sources.values()),
            sources_used=sources_used,
            sources_asked=tuple(self.asked),
            failures=tuple(self.failures),
        )


SOURCES = (openalex.SOURCE, europepmc.SOURCE, crossref.SOURCE, unpaywall.SOURCE, pubtator.SOURCE)
"""Every source `enrich` asks, in the order it asks them."""


def lookup(
    records: tuple[SourceRecord, ...],
    gateway: Gateway,
    *,
    config: EnrichmentConfig | None = None,
    carried: Mapping[Id, tuple[SourceFailure, ...]] | None = None,
) -> Enrichment:
    """Ask the sources about `records`. Network only: nothing is stored. `carried` holds each
    record's failures from before, by occurrence; a source that answered for another work is
    skipped for that record."""
    if not records:
        return Enrichment(records=())
    config = config or EnrichmentConfig()
    carried = carried or {}
    states = [_State.start(r, carried.get(r.occurrence_id, ())) for r in records]
    _from_openalex(states, gateway, config)
    _from_europepmc(states, gateway, config)
    _from_crossref(states, gateway)
    _from_unpaywall(states, gateway)
    _from_pubtator(states, gateway, config)
    failures: list[SourceFailure] = []
    for state in states:
        failures += [f for f in state.failures if f not in failures]
    return Enrichment(
        records=tuple(state.finish() for state in states),
        failures=tuple(failures),
    )


def enrich(
    tx: Tx,
    project_id: Id,
    records: tuple[SourceRecord, ...],
    gateway: Gateway,
    *,
    config: EnrichmentConfig | None = None,
) -> Enrichment:
    """Fill identifiers, abstracts, OA locations, retractions, and entities for `records`.

    Writes one `record_enrichment` row per occurrence in the caller's transaction, replacing an
    earlier row for the same occurrence, and returns the same values.
    """
    enrichment = lookup(records, gateway, config=config)
    store(tx, project_id, enrichment.records)
    return enrichment


def _batch_failed(states: list[_State], source: str, error: SourceUnavailable) -> None:
    for state in states:
        state.fail(source, error)


def _from_openalex(states: list[_State], gateway: Gateway, config: EnrichmentConfig) -> None:
    asked = [s for s in states if (s.doi or s.pmid) and openalex.SOURCE not in s.skip]
    dois = [state.doi for state in asked if state.doi]
    pmids = [state.pmid for state in asked if state.pmid]
    if not asked:
        return
    for state in asked:
        state.ask(openalex.SOURCE)
    try:
        works = openalex.works(
            gateway,
            dois=dois,
            pmids=pmids,
            batch_size=config.batch_size,
        )
    except SourceUnavailable as error:
        _batch_failed(asked, openalex.SOURCE, error)
        return
    by_doi = {work.doi: work for work in works if work.doi}
    by_pmid = {work.pmid: work for work in works if work.pmid}
    for state in asked:
        work = (by_doi.get(state.doi) if state.doi else None) or (
            by_pmid.get(state.pmid) if state.pmid else None
        )
        if work is None or state.conflict(
            openalex.SOURCE, doi=work.doi, pmid=work.pmid, title=work.title
        ):
            continue
        state.identity(work.doi, work.pmid, openalex.SOURCE)
        if not state.abstract and work.abstract:
            state.abstract = work.abstract
            state.note("abstract", openalex.SOURCE)
        state.add_locations(work.oa_locations, openalex.SOURCE)
        state.openalex_retracted = work.is_retracted


def _from_europepmc(states: list[_State], gateway: Gateway, config: EnrichmentConfig) -> None:
    asked = [s for s in states if (s.doi or s.pmid) and europepmc.SOURCE not in s.skip]
    dois = [state.doi for state in asked if state.doi]
    pmids = [state.pmid for state in asked if state.pmid]
    if not asked:
        return
    for state in asked:
        state.ask(europepmc.SOURCE)
    try:
        works = europepmc.works(gateway, dois=dois, pmids=pmids, batch_size=config.batch_size)
    except SourceUnavailable as error:
        _batch_failed(asked, europepmc.SOURCE, error)
        return
    by_doi = {work.doi: work for work in works if work.doi}
    by_pmid = {work.pmid: work for work in works if work.pmid}
    for state in asked:
        work = (by_doi.get(state.doi) if state.doi else None) or (
            by_pmid.get(state.pmid) if state.pmid else None
        )
        if work is None or state.conflict(
            europepmc.SOURCE, doi=work.doi, pmid=work.pmid, pmcid=work.pmcid, title=work.title
        ):
            continue
        state.identity(work.doi, work.pmid, europepmc.SOURCE)
        if work.pmcid and not state.pmcid:
            state.pmcid = work.pmcid
            state.note("pmcid", europepmc.SOURCE)
        if not state.abstract and work.abstract:
            state.abstract = work.abstract
            state.note("abstract", europepmc.SOURCE)
        state.add_locations(work.oa_locations, europepmc.SOURCE)


def _from_crossref(states: list[_State], gateway: Gateway) -> None:
    works: dict[str, crossref.Work | SourceUnavailable | None] = {}
    for state in states:
        if not state.doi or crossref.SOURCE in state.skip:
            continue
        state.ask(crossref.SOURCE)
        if state.doi not in works:
            try:
                works[state.doi] = crossref.work(gateway, state.doi)
            except SourceUnavailable as error:
                works[state.doi] = error
        work = works[state.doi]
        if isinstance(work, SourceUnavailable):
            state.fail(crossref.SOURCE, work)
            continue
        if work is None:
            continue
        if not state.abstract and work.abstract:
            state.abstract = work.abstract
            state.note("abstract", crossref.SOURCE)
        if work.updates:
            state.updates.extend(work.updates)
        state.add_locations(work.pdf_links, crossref.SOURCE)
        if work.clinical_trial_numbers:
            state.clinical_trial_numbers.extend(work.clinical_trial_numbers)
            state.note("clinical_trial_numbers", crossref.SOURCE)
        notice = crossref.retraction_notice(work)
        if notice:
            state.retracted = True
            state.retraction_notice_doi = notice
            state.note("retraction", crossref.SOURCE)

    for state in states:
        if state.openalex_retracted:
            state.retracted = True
            if state.retraction_notice_doi is None:
                state.note("retraction", openalex.SOURCE)


def _from_unpaywall(states: list[_State], gateway: Gateway) -> None:
    if not gateway.configured(unpaywall.SOURCE):
        return
    seen: dict[str, OaLocation | SourceUnavailable | None] = {}
    for state in states:
        if not state.doi or unpaywall.SOURCE in state.skip:
            continue
        state.ask(unpaywall.SOURCE)
        if state.doi not in seen:
            try:
                seen[state.doi] = unpaywall.best_oa_location(gateway, state.doi)
            except SourceUnavailable as error:
                seen[state.doi] = error
        location = seen[state.doi]
        if isinstance(location, SourceUnavailable):
            state.fail(unpaywall.SOURCE, location)
        elif location is not None:
            state.add_locations((location,), unpaywall.SOURCE)


def _from_pubtator(states: list[_State], gateway: Gateway, config: EnrichmentConfig) -> None:
    asked = [s for s in states if s.pmid and pubtator.SOURCE not in s.skip]
    if not asked:
        return
    for state in asked:
        state.ask(pubtator.SOURCE)
    pmids = [state.pmid for state in asked if state.pmid]
    try:
        annotations = pubtator.annotations(gateway, pmids, batch_size=config.batch_size)
    except SourceUnavailable as error:
        _batch_failed(asked, pubtator.SOURCE, error)
        return
    for state in asked:
        if not state.pmid:
            continue
        entities = _entities(state, annotations.get(state.pmid, ()))
        state.add_entities(entities)


def _entities(state: _State, annotations: tuple[pubtator.Annotation, ...]) -> tuple[EntityTag, ...]:
    """Re-anchor PubTator's passage offsets in Kittum's title-plus-abstract text.

    PubTator's passage text can differ from Kittum's (section markup, spacing, or a different
    abstract source). The annotation's own offset is used when the text there still matches;
    otherwise the annotation maps to the same occurrence number of its text within the passage.
    Either way the mapped span is checked against the annotation text, and one span is used once,
    so repeated mentions stay distinct.
    """
    passages = {"title": state.record.title, "abstract": state.abstract}
    title_length = len(state.record.title)
    ranks: dict[tuple[str, str], int] = {}
    used: dict[tuple[str, str], set[int]] = {}
    found = []
    ordered = sorted(annotations, key=lambda a: (a.passage != "title", a.offset))
    for annotation in ordered:
        passage = passages.get(annotation.passage)
        if passage is None:
            continue
        key = (annotation.passage, annotation.text)
        rank = ranks.get(key, 0)
        spans = used.setdefault(key, set())
        start = _passage_offset(passage, annotation, rank, spans)
        if start is None:
            continue
        if passage[start : start + len(annotation.text)] != annotation.text:
            continue
        ranks[key] = rank + 1
        spans.add(start)
        base = 0 if annotation.passage == "title" else title_length + 1
        found.append(
            EntityTag(
                start=base + start,
                end=base + start + len(annotation.text),
                label=annotation.label,
                normalized_id=annotation.normalized_id,
                tagger=pubtator.SOURCE,
            )
        )
    return tuple(found)


def _passage_offset(
    passage: str, annotation: pubtator.Annotation, rank: int, used: set[int]
) -> int | None:
    """Where one annotation sits in Kittum's version of its passage, or `None` if it is absent."""
    positions = _word_positions(passage, annotation.text)
    if annotation.offset in positions and annotation.offset not in used:
        return annotation.offset
    index = rank
    while index < len(positions) and positions[index] in used:
        index += 1
    return positions[index] if index < len(positions) else None


def _word_positions(passage: str, text: str) -> list[int]:
    """Offsets of whole-word occurrences, so `chloroquine` never matches inside another word."""
    positions = []
    position = passage.find(text)
    while position >= 0:
        end = position + len(text)
        before = passage[position - 1] if position else ""
        after = passage[end] if end < len(passage) else ""
        if not _is_word_char(before) and not _is_word_char(after):
            positions.append(position)
        position = passage.find(text, position + 1)
    return positions


def _is_word_char(value: str) -> bool:
    return bool(value) and (value.isalnum() or value == "_")
