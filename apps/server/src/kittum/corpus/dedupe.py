"""Deduplication and proposal generation rules for corpus.

Rules:
1. Record deduplication (same_record and same_report) uses Pinakes for report identifier
   normalization (DOI, PMID, PMCID) and candidate duplicate detection (exact identifiers, fuzzy
   title/year/first-author matching, and duplicate vs version/notice relations), guarded by
   Kittum's clinical-trial conflict checks.
   Trial identifiers (NCT, EudraCT, CTIS numbers) must NEVER merge records or reports.
2. Trial identifiers drive only `same_study` proposals.

A proposal's evidence is what the lead reads beside it: "Same PMID 38354139", "Same NCT ID
NCT03589989", "Titles 96% alike, same year 2024". A same_record proposal is `exact` when only
report identifiers joined its records.
"""

import re
import unicodedata
from collections import defaultdict
from typing import TYPE_CHECKING, Any

import pinakes

from kittum.core import Id, new_id
from kittum.corpus.models import LinkProposal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from kittum.search import SourceRecord

_ROMAN_TO_NUM = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}


def normalize_doi(doi: str | None) -> str | None:
    if not doi or not doi.strip():
        return None
    try:
        return pinakes.normalise_id("doi", doi)
    except ValueError:
        return None


def normalize_pmid(pmid: str | None) -> str | None:
    if not pmid or not pmid.strip():
        return None
    try:
        return pinakes.normalise_id("pmid", pmid)
    except ValueError:
        return None


def normalize_pmcid(pmcid: str | None) -> str | None:
    if not pmcid or not pmcid.strip():
        return None
    cleaned = pmcid.strip()
    if cleaned.isdigit():
        cleaned = f"PMC{cleaned}"
    try:
        return pinakes.normalise_id("pmcid", cleaned)
    except ValueError:
        return None


_IDENTIFIER_EVIDENCE = ("Same DOI ", "Same PMID ", "Same PMCID ")
_NCT = re.compile(r"NCT\d{8}")


def normalize_registry_id(reg: str) -> str:
    return reg.strip().upper()


def registry_evidence(reg_id: str) -> str:
    """What a shared registry ID says about two records, for the lead."""
    return f"Same NCT ID {reg_id}" if _NCT.fullmatch(reg_id) else f"Same registry ID {reg_id}"


def extract_first_author_family(authors: tuple[str, ...]) -> str | None:
    family = first_author_family(authors)
    return family.lower() if family else None


def first_author_family(authors: tuple[str, ...]) -> str | None:
    """The first author's family name as the record spells it (McDonald, vanDellen)."""
    if not authors:
        return None
    first = authors[0].strip()
    if not first:
        return None
    if "," in first:
        family = first.split(",")[0].strip()
    else:
        parts = first.split()
        if len(parts) > 1 and len(parts[-1]) <= 2:
            family = parts[0]
        elif len(parts) > 1 and len(parts[0]) <= 2:
            family = parts[-1]
        else:
            family = parts[0]
    clean = re.sub(r"[^\w]", "", family)
    return clean or None


def normalize_title(title: str) -> str:
    t = unicodedata.normalize("NFC", title).lower()
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


# Typed tokens that tell trials and reports apart. Two titles conflict only when both have
# tokens of one kind and the values differ; a token on one side only (a citation's volume, page,
# or year, say) never blocks a match, and other numbers are ignored.
_RANGE_TAIL = r"(?:\s*[-\u2013/]\s*(?P<b>\d+(?:\.\d+)?))?"
_PHASE = re.compile(
    r"\bphase\s*(?P<a>(?:iv|v|i{1,3}|\d+)[a-c]?)(?:\s*[-\u2013/]\s*(?P<b>(?:iv|v|i{1,3}|\d+)[a-c]?))?\b",
    re.I,
)
_FOLLOW_UP = (
    re.compile(
        rf"\b(?P<a>\d+(?:\.\d+)?){_RANGE_TAIL}[\s-]*(?P<unit>year|yr|month|week|day)s?\b", re.I
    ),
    re.compile(rf"\b(?P<unit>year|month|week|day)s?\s+(?P<a>\d+){_RANGE_TAIL}\b", re.I),
)
_STUDY = re.compile(rf"\b(?:study|trial)\s*(?:no\.?|number|#)?\s*(?P<a>\d+){_RANGE_TAIL}\b", re.I)
# A trial name is a word with two capitals right before a number (KEYNOTE 024, IMpower150).
# Once either title writes it that way, the word counts as a trial name in any case. A word that
# both titles put right before a number is a trial name too, if it has two letters (not the L of
# PD-L1) and is not one of these.
_TRIAL_NAME = re.compile(r"\b([A-Za-z]*[A-Z][A-Za-z]*[A-Z][A-Za-z]*)[\s_-]?\d")
_NAMED_NUMBER = re.compile(r"\b(?P<w>[A-Za-z]+)[\s_-]?(?P<n>\d+)")
_NOT_TRIAL_NAMES = frozenset(
    {
        "phase", "week", "weeks", "month", "months", "year", "years", "study", "trial", "part",
        "cohort", "arm", "day", "days", "stage", "grade", "type", "version", "volume", "vol",
        "no", "number",
    }
)  # fmt: skip
_KINDS = ("trial", "phase", "follow_up", "study")


def _number(token: str) -> str:
    """Normalize a number token: roman numerals, leading zeros, decimals, and a phase letter."""
    m = re.fullmatch(r"(?P<base>iv|v|i{1,3}|\d+(?:\.\d+)?)(?P<suffix>[a-c]?)", token.lower())
    if m is None:
        return token.lower()
    base = m["base"]
    if base in _ROMAN_TO_NUM:
        value = _ROMAN_TO_NUM[base]
    elif "." in base:
        value = format(float(base), "g")
    else:
        value = str(int(base))
    return value + m["suffix"]


def _ends(m: re.Match[str]) -> list[str]:
    return [_number(m[g]) for g in ("a", "b") if m[g]]


_DASHES = re.compile(r"[\u2010-\u2015\u2212]")


def _prepare(title: str) -> str:
    """NFC, every dash as "-", and runs of whitespace as one space, before reading tokens."""
    text = _DASHES.sub("-", unicodedata.normalize("NFC", title))
    return re.sub(r"\s+", " ", text)


def _trial_names(title: str) -> set[str]:
    return {name.lower() for name in _TRIAL_NAME.findall(_prepare(title))}


def _words_before_numbers(title: str) -> set[str]:
    text = _prepare(title)
    words = {m["w"].lower() for m in _NAMED_NUMBER.finditer(text) if len(m["w"]) > 1}
    return words - _NOT_TRIAL_NAMES


def extract_distinguishing_tokens(
    title: str, trial_names: Iterable[str] = ()
) -> dict[str, set[str]]:
    """Trial, phase, follow-up, and study tokens of a title, by kind.

    A trial token is a trial name (from `trial_names` or written with two capitals) and the
    digits right after it, so `CheckMate 067(2016)` gives `checkmate 67`. Ranges such as
    `phase 1-2` or `12-24 months` give both ends.
    """
    text = _prepare(title)
    names = set(trial_names) | _trial_names(text)
    tokens: dict[str, set[str]] = {kind: set() for kind in _KINDS}
    for m in _NAMED_NUMBER.finditer(text):
        if m["w"].lower() in names:
            tokens["trial"].add(f"{m['w'].lower()} {_number(m['n'])}")
    for m in _PHASE.finditer(text):
        tokens["phase"].update(_ends(m))
    for pattern in _FOLLOW_UP:
        for m in pattern.finditer(text):
            unit = "year" if m["unit"].lower() == "yr" else m["unit"].lower()
            tokens["follow_up"].update(f"{unit} {n}" for n in _ends(m))
    for m in _STUDY.finditer(text):
        tokens["study"].update(_ends(m))
    return tokens


def distinguishing_tokens_conflict(title_a: str, title_b: str) -> bool:
    """Whether both titles name a trial, phase, follow-up, or study number, and they differ."""
    names = (
        _trial_names(title_a)
        | _trial_names(title_b)
        | (_words_before_numbers(title_a) & _words_before_numbers(title_b))
    )
    tokens_a = extract_distinguishing_tokens(title_a, names)
    tokens_b = extract_distinguishing_tokens(title_b, names)
    return any(
        tokens_a[kind] and tokens_b[kind] and tokens_a[kind] != tokens_b[kind] for kind in _KINDS
    )


_ID_LABELS = {"doi": "DOI", "pmid": "PMID", "pmcid": "PMCID"}


def _to_pinakes_ref(rec: SourceRecord) -> dict[str, Any]:
    """Build a Pinakes CSL-JSON reference dict carrying only report-level fields (never trial IDs)."""
    ref: dict[str, Any] = {
        "id": str(rec.occurrence_id),
        "title": rec.title,
    }
    if doi := normalize_doi(rec.doi):
        ref["DOI"] = doi
    if pmid := normalize_pmid(rec.pmid):
        ref["PMID"] = pmid
    if pmcid := normalize_pmcid(rec.pmcid):
        ref["PMCID"] = pmcid
    if rec.year is not None:
        ref["issued"] = {"date-parts": [[rec.year]]}
    if family := first_author_family(rec.authors):
        ref["author"] = [{"family": family}]
    pub_types = list(rec.publication_types)
    if rec.provider_record_id.upper().startswith("PPR:") and "preprint" not in (
        t.casefold() for t in pub_types
    ):
        pub_types.append("preprint")
    if pub_types:
        ref["custom"] = {"publication-type": pub_types}
    return ref


def _pair_evidence(pair: Mapping[str, Any], rec_a: SourceRecord, rec_b: SourceRecord) -> str | None:
    """Format a Pinakes duplicate pair into Kittum's lead-facing evidence string, enforcing
    Kittum's clinical-trial conflict guards."""
    reasons = pair.get("reasons") or []
    if not reasons:
        return None

    id_reason = next((r for r in reasons if r.get("kind") == "identifier"), None)
    if id_reason is not None:
        label = _ID_LABELS.get(str(id_reason.get("identifier", "")).lower())
        value = str(id_reason.get("value", ""))
        if not label or not value:
            return None
        relation = str(pair.get("relation") or "duplicate")
        if relation == "notice":
            return f"A correction or retraction notice and another record share {label} {value}"
        if relation == "version":
            return f"A preprint and a journal version share {label} {value}"
        if relation != "duplicate":
            return f"A {relation} and another record share {label} {value}"
        return f"Same {label} {value}"

    # Fuzzy match: enforce Kittum's clinical-trial distinguishing token guard.
    if distinguishing_tokens_conflict(rec_a.title, rec_b.title):
        return None
    parts = [str(r["text"]) for r in reasons if r.get("text")]
    return ", ".join(parts) if parts else None


def check_same_record(rec_a: SourceRecord, rec_b: SourceRecord) -> tuple[bool, str | None]:
    """Check if two records represent the same bibliographic record across databases.

    Trial identifiers must NEVER merge records or reports.
    """
    result = pinakes.find_duplicates([_to_pinakes_ref(rec_a), _to_pinakes_ref(rec_b)])
    pairs = result.get("pairs") or []
    if not pairs:
        return False, None
    ev = _pair_evidence(pairs[0], rec_a, rec_b)
    return (True, ev) if ev else (False, None)


class _DisjointSet:
    """Groups of occurrences that never hold two different DOIs, PMIDs, or PMCIDs."""

    def __init__(self) -> None:
        self.parent: dict[Id, Id] = {}
        self.ids: dict[Id, dict[str, set[str]]] = defaultdict(
            lambda: {"doi": set(), "pmid": set(), "pmcid": set()}
        )

    def add(self, rec: SourceRecord) -> None:
        root = self.find(rec.occurrence_id)
        for kind, value in (
            ("doi", normalize_doi(rec.doi)),
            ("pmid", normalize_pmid(rec.pmid)),
            ("pmcid", normalize_pmcid(rec.pmcid)),
        ):
            if value:
                self.ids[root][kind].add(value)

    def find(self, item: Id) -> Id:
        if item not in self.parent:
            self.parent[item] = item
            return item
        if self.parent[item] != item:
            self.parent[item] = self.find(self.parent[item])
        return self.parent[item]

    def union(self, a: Id, b: Id) -> bool:
        """Join the groups of `a` and `b` unless the joined group would hold conflicting IDs."""
        root_a = self.find(a)
        root_b = self.find(b)
        if root_a == root_b:
            return True
        joined = {
            kind: self.ids[root_a][kind] | self.ids[root_b][kind] for kind in self.ids[root_a]
        }
        if any(len(values) > 1 for values in joined.values()):
            return False
        self.parent[root_b] = root_a
        self.ids[root_a] = joined
        return True


def generate_link_proposals(records: list[SourceRecord]) -> list[LinkProposal]:
    """Generate link proposals over a set of SourceRecords."""
    proposals: list[LinkProposal] = []

    # 1. same_record proposals (report dedupe via Pinakes + clinical-trial conflict guards)
    dset = _DisjointSet()
    for rec in records:
        dset.add(rec)
    evidence_map: dict[Id, list[str]] = defaultdict(list)

    if len(records) >= 2:
        dup_result = pinakes.find_duplicates([_to_pinakes_ref(rec) for rec in records])
        for pair in dup_result.get("pairs") or ():
            rec_a = records[pair["a"]]
            rec_b = records[pair["b"]]
            ev = _pair_evidence(pair, rec_a, rec_b)
            if ev and dset.union(rec_a.occurrence_id, rec_b.occurrence_id):
                evidence_map[rec_a.occurrence_id].append(ev)
                evidence_map[rec_b.occurrence_id].append(ev)

    record_groups: dict[Id, list[Id]] = defaultdict(list)
    for rec in records:
        root = dset.find(rec.occurrence_id)
        record_groups[root].append(rec.occurrence_id)

    for group in record_groups.values():
        if len(group) >= 2:
            all_ev: list[str] = []
            for oid in group:
                all_ev.extend(evidence_map.get(oid, []))
            deduped_ev = tuple(sorted(set(all_ev)))
            proposals.append(
                LinkProposal(
                    id=new_id(),
                    occurrence_ids=tuple(sorted(group)),
                    relation="same_record",
                    evidence=deduped_ev,
                    exact=all(e.startswith(_IDENTIFIER_EVIDENCE) for e in deduped_ev),
                )
            )

    # 2. same_study proposals (trial identifiers)
    registry_to_records: dict[str, list[Id]] = defaultdict(list)
    for rec in records:
        seen_regs: set[str] = set()
        for reg in rec.registry_ids:
            norm_reg = normalize_registry_id(reg)
            if norm_reg and norm_reg not in seen_regs:
                seen_regs.add(norm_reg)
                registry_to_records[norm_reg].append(rec.occurrence_id)
        if rec.source == "ctgov" or rec.provider_record_id.upper().startswith("NCT"):
            norm_pr = normalize_registry_id(rec.provider_record_id)
            if norm_pr and norm_pr not in seen_regs:
                seen_regs.add(norm_pr)
                registry_to_records[norm_pr].append(rec.occurrence_id)

    # One proposal per set of records, with every registry ID they share; none for copies of
    # one record, which the same_record proposal joins already.
    shared: dict[tuple[Id, ...], list[str]] = defaultdict(list)
    for reg_id, occ_ids in sorted(registry_to_records.items()):
        unique_occ_ids = tuple(sorted(set(occ_ids)))
        if len({dset.find(oid) for oid in unique_occ_ids}) >= 2:
            shared[unique_occ_ids].append(registry_evidence(reg_id))

    # ClinicalTrials.gov records list publication PMIDs (RESULT / DERIVED references): propose
    # a same_study link between the trial record and any record with a matching PMID.
    pmid_to_records: dict[str, list[Id]] = defaultdict(list)
    for rec in records:
        if norm_pmid := normalize_pmid(rec.pmid):
            pmid_to_records[norm_pmid].append(rec.occurrence_id)
    for rec in records:
        for pub_pmid in rec.publication_pmids:
            norm_pub = normalize_pmid(pub_pmid)
            if not norm_pub or norm_pub not in pmid_to_records:
                continue
            unique_occ_ids = tuple(sorted({rec.occurrence_id, *pmid_to_records[norm_pub]}))
            if len({dset.find(oid) for oid in unique_occ_ids}) >= 2:
                ev = f"Trial registry lists publication PMID {norm_pub}"
                if ev not in shared[unique_occ_ids]:
                    shared[unique_occ_ids].append(ev)

    for occ_ids, evidence in shared.items():
        proposals.append(
            LinkProposal(
                id=new_id(),
                occurrence_ids=occ_ids,
                relation="same_study",
                evidence=tuple(evidence),
            )
        )

    return proposals


def late_identifier_proposals(
    records_by_id: dict[Id, SourceRecord],
    report_of: dict[Id, Id],
    study_of: dict[Id, Id],
    late_ids: dict[Id, dict[str, str | None]],
    *,
    existing_same_record: list[set[Id]],
    existing_same_study: list[set[Id]],
    pending_same_record: list[set[Id]] | None = None,
    pending_same_study: list[set[Id]] | None = None,
    rejected_same_record: list[set[Id]] | None = None,
    rejected_same_study: list[set[Id]] | None = None,
    found_by: str,
) -> list[LinkProposal]:
    """Generate `same_record` and `same_study` proposals unlocked by late identifiers (DOI, PMID,
    or PMCID filled in by enrichment or lead correction after initial corpus ingestion).

    Never alters existing records or links; skips groups already covered by an earlier proposal
    and never puts a previously rejected group together inside an expanded proposal."""
    effective: dict[Id, SourceRecord] = {}
    for oid, rec in records_by_id.items():
        extra = late_ids.get(oid)
        if extra:
            effective[oid] = rec.model_copy(
                update={
                    "doi": rec.doi or extra.get("doi"),
                    "pmid": rec.pmid or extra.get("pmid"),
                    "pmcid": rec.pmcid or extra.get("pmcid"),
                }
            )
        else:
            effective[oid] = rec

    proposals: list[LinkProposal] = []

    # 1. Late same_record proposals: records in different reports that now share a DOI/PMID/PMCID.
    buckets: dict[tuple[str, str], list[Id]] = defaultdict(list)
    for oid, rec in effective.items():
        for kind, val in (
            ("doi", normalize_doi(rec.doi)),
            ("pmid", normalize_pmid(rec.pmid)),
            ("pmcid", normalize_pmcid(rec.pmcid)),
        ):
            if val:
                buckets[(kind, val)].append(oid)

    def _make_entity_tracker(
        pending_groups: list[set[Id]] | None,
    ) -> tuple[dict[Id, Id], dict[Id, set[Id]]]:
        parent: dict[Id, Id] = {}
        members: dict[Id, set[Id]] = {}

        def _find(x: Id) -> Id:
            if x not in parent:
                parent[x] = x
                members[x] = {x}
                return x
            root = x
            while parent[root] != root:
                root = parent[root]
            while parent[x] != root:
                nxt = parent[x]
                parent[x] = root
                x = nxt
            return root

        for grp in pending_groups or ():
            it = iter(grp)
            first = next(it, None)
            if first is None:
                continue
            r0 = _find(first)
            for other in it:
                r1 = _find(other)
                if r0 != r1:
                    parent[r1] = r0
                    members[r0] |= members.pop(r1)
        return parent, members

    def _find_ent(parent: dict[Id, Id], members: dict[Id, set[Id]], x: Id) -> Id:
        if x not in parent:
            parent[x] = x
            members[x] = {x}
            return x
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            nxt = parent[x]
            parent[x] = root
            x = nxt
        return root

    def _can_merge_ent(
        parent: dict[Id, Id],
        members: dict[Id, set[Id]],
        x: Id,
        y: Id,
        rejected: list[set[Id]],
    ) -> bool:
        rx = _find_ent(parent, members, x)
        ry = _find_ent(parent, members, y)
        if rx == ry:
            return True
        merged = members[rx] | members[ry]
        return not any(rej <= merged for rej in rejected)

    def _merge_ent(parent: dict[Id, Id], members: dict[Id, set[Id]], x: Id, y: Id) -> None:
        rx = _find_ent(parent, members, x)
        ry = _find_ent(parent, members, y)
        if rx != ry:
            parent[ry] = rx
            members[rx] |= members.pop(ry)

    dset = _DisjointSet()
    rep_parent, rep_members = _make_entity_tracker(pending_same_record)
    evidence_map: dict[Id, list[str]] = defaultdict(list)
    touched: set[Id] = set()
    rejected_rec = [r for r in (rejected_same_record or ()) if len(r) >= 2]
    rejected_st = [r for r in (rejected_same_study or ()) if len(r) >= 2]
    for (_kind, _val), oids in sorted(buckets.items()):
        if len(oids) < 2:
            continue
        if not any(oid in late_ids for oid in oids):
            continue
        if len({report_of[oid] for oid in oids}) < 2:
            continue
        for oid in oids:
            dset.add(effective[oid])
        for i in range(len(oids)):
            for j in range(i + 1, len(oids)):
                a, b = oids[i], oids[j]
                if dset.find(a) == dset.find(b):
                    continue
                if not _can_merge_ent(
                    rep_parent, rep_members, report_of[a], report_of[b], rejected_rec
                ):
                    continue
                is_match, ev = check_same_record(effective[a], effective[b])
                if is_match and ev and dset.union(a, b):
                    _merge_ent(rep_parent, rep_members, report_of[a], report_of[b])
                    annotated = f"{ev} (from {found_by})"
                    evidence_map[a].append(annotated)
                    evidence_map[b].append(annotated)
                    touched.add(a)
                    touched.add(b)

    groups: dict[Id, list[Id]] = defaultdict(list)
    for oid in touched:
        groups[dset.find(oid)].append(oid)

    for group in groups.values():
        group_reports = {report_of[oid] for oid in group}
        if len(group_reports) < 2:
            continue
        if any(group_reports <= k for k in existing_same_record):
            continue
        if any(rej <= group_reports for rej in rejected_rec):
            continue
        all_ev: list[str] = []
        for oid in group:
            all_ev.extend(evidence_map.get(oid, []))
        deduped_ev = tuple(sorted(set(all_ev)))
        proposals.append(
            LinkProposal(
                id=new_id(),
                occurrence_ids=tuple(sorted(group)),
                relation="same_record",
                evidence=deduped_ev,
                exact=all(e.startswith(_IDENTIFIER_EVIDENCE) for e in deduped_ev),
            )
        )

    # 2. Late same_study proposals: CT.gov publication PMIDs matched against late PMIDs.
    by_pmid: dict[str, list[Id]] = defaultdict(list)
    for oid, rec in effective.items():
        if norm_pmid := normalize_pmid(rec.pmid):
            by_pmid[norm_pmid].append(oid)

    st_parent, st_members = _make_entity_tracker(pending_same_study)
    shared_study: dict[tuple[Id, ...], list[str]] = defaultdict(list)
    for reg_oid, rec in sorted(effective.items()):
        for pub_pmid in rec.publication_pmids:
            norm_pub = normalize_pmid(pub_pmid)
            if not norm_pub or norm_pub not in by_pmid:
                continue
            candidates = sorted(o for o in by_pmid[norm_pub] if o != reg_oid)
            if not candidates:
                continue
            if reg_oid not in late_ids and not any(o in late_ids for o in candidates):
                continue
            # Enforce rejection constraints transitively across existing pending and emitted links.
            trial_parent = dict(st_parent)
            trial_members = {k: set(v) for k, v in st_members.items()}
            accepted: list[Id] = []
            for o in candidates:
                if _can_merge_ent(
                    trial_parent, trial_members, study_of[reg_oid], study_of[o], rejected_st
                ):
                    _merge_ent(trial_parent, trial_members, study_of[reg_oid], study_of[o])
                    accepted.append(o)
            if not accepted:
                continue
            oids = tuple(sorted({reg_oid, *accepted}))
            studies = {study_of[o] for o in oids}
            if len(studies) < 2 or any(studies <= k for k in existing_same_study):
                continue
            if any(rej <= studies for rej in rejected_st):
                continue
            st_parent, st_members = trial_parent, trial_members
            ev = f"Trial registry lists publication PMID {norm_pub} (from {found_by})"
            if ev not in shared_study[oids]:
                shared_study[oids].append(ev)

    for oids, ev_list in shared_study.items():
        proposals.append(
            LinkProposal(
                id=new_id(),
                occurrence_ids=oids,
                relation="same_study",
                evidence=tuple(ev_list),
            )
        )

    return proposals
