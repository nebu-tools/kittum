"""The PRISMA 2020 flow per scope, from a frozen identity revision and the screening decisions.

Every count is the length of a list of item references (`PrismaFlow.members`), so a number in
the flow traces to the reports behind it and, through the bundle, to their decisions, events,
and reviewers. `checks` states the sums that must hold; a broken one is reported, not hidden.

The diagram keeps PRISMA 2020's "records marked as ineligible by automation tools" line, which
always says zero: no screening mode lets the AI exclude a record that no human saw. What the AI
did contribute is counted separately: exclusions the AI also proposed,
exclusions decided after a reveal, and exclusions that stood after a blind extra screen the AI's
disagreement triggered (whether the auditor upheld them or an adjudicator decided).

The diagram is drawn to be read at the size a report page or a screen shows it: 16 px text in a
980 px wide drawing, so text stays at 14 px or more down to 860 px of width.
"""

import re
import textwrap
from collections import Counter
from html import escape
from typing import TYPE_CHECKING
from uuid import UUID

from kittum.core import Id, Record

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kittum.report.review import ItemResult, Review, StageResult


class SourceCount(Record):
    source: str  # the protocol source ID, or the search's own source name
    name: str
    kind: str  # bibliographic, registry, website, other
    records: int


class ReasonCount(Record):
    criterion_id: str
    reports: int


class AiInvolvement(Record):
    """Human exclusions the AI took part in. The AI alone never excludes."""

    excluded_with_ai_proposal: int
    """The humans excluded, and the AI's verified reading also excluded."""
    excluded_after_ai_reveal: int
    """A screener saw the AI's reading before the final decision."""
    excluded_after_ai_rescreen: int
    """The AI's disagreement sent the record to the auditor's blind extra screen, and it was still
    excluded."""
    excluded_with_ai_involvement: int
    """Any of the three; each record counts once."""


class Check(Record):
    name: str
    expected: int
    actual: int
    holds: bool


class PrismaFlow(Record):
    topic_id: str
    scope_id: str
    identity_revision_id: Id | None
    cutoff_seq: int
    identified_by_source: tuple[SourceCount, ...]
    records_identified: int
    identified_from_databases: int
    identified_from_registers: int
    identified_from_other_sources: int
    duplicates_removed: int
    records_outside_identity: int
    """Records of the topic's searches that the identity revision does not hold yet (a search run
    after it was frozen). They are in no other count."""
    records_screened: int
    """Decided by every screener, and by the auditor if the AI sent it to an extra screen."""
    records_awaiting_screening: int
    records_excluded: int
    records_unresolved: int  # screened, but in conflict at title and abstract
    ai_title_abstract: AiInvolvement
    reports_sought: int
    """Records included at title and abstract. Records excluded there are not sought."""
    reports_not_retrieved: int
    """Reports sought with no full text attached at this ledger event."""
    reports_not_retrieved_registry: int
    """Of those, trial registry records (`registry_records`): there is no article to retrieve."""
    reports_assessed: int
    """Reports with a full text attached that every full-text screener has decided."""
    reports_awaiting_assessment: int
    """Reports with a full text attached and no full-text decision yet, whether or not the
    full-text stage is open."""
    reports_excluded: int
    exclusion_reasons: tuple[ReasonCount, ...]
    reports_awaiting_classification: int  # insufficient information at full text
    reports_unresolved: int  # assessed, but in conflict at full text
    ai_full_text: AiInvolvement
    reports_included: int
    studies_included: int
    members: dict[str, tuple[str, ...]]
    """The item references (corpus report IDs, or occurrence IDs for identification) behind each
    count, keyed by the count's field name."""
    checks: tuple[Check, ...]


def _ai(excluded: list[ItemResult]) -> tuple[AiInvolvement, dict[str, tuple[str, ...]]]:
    proposal = [i.item_ref for i in excluded if i.ai_excludes]
    reveal = [i.item_ref for i in excluded if i.ai_revealed]
    rescreened = [i.item_ref for i in excluded if i.ai_rescreened]
    union = sorted(set(proposal) | set(reveal) | set(rescreened))
    return (
        AiInvolvement(
            excluded_with_ai_proposal=len(proposal),
            excluded_after_ai_reveal=len(reveal),
            excluded_after_ai_rescreen=len(rescreened),
            excluded_with_ai_involvement=len(union),
        ),
        {
            "excluded_with_ai_proposal": tuple(sorted(proposal)),
            "excluded_after_ai_reveal": tuple(sorted(reveal)),
            "excluded_after_ai_rescreen": tuple(sorted(rescreened)),
            "excluded_with_ai_involvement": tuple(union),
        },
    )


def _as_id(ref: str) -> UUID | None:
    """A corpus report ID, or None for an item that is not one (a sentinel)."""
    try:
        return UUID(ref)
    except ValueError:
        return None


def _records(stage: StageResult | None) -> list[ItemResult]:
    return list(stage.records) if stage else []


REGISTRY_ID = re.compile(
    r"^(NCT\d{8}|ISRCTN\d+|DRKS\d+|ACTRN\d+|ChiCTR[\w-]+|CTRI/[\d/]+|jRCT\w+|IRCT\w+|KCT\d+"
    r"|PACTR\d+|TCTR\d+|UMIN\d+|NTR\d+|EUCTR[\w-]+|\d{4}-\d{6}-\d{2}(?:-\d{2})?)$",
    re.IGNORECASE,
)
"""Trial registry IDs Kittum knows, as the workbench's `registryUrl` knows them."""
REGISTRY_JOURNAL = re.compile(
    r"clinicaltrials\.gov|isrctn|trial regist|clinical trials regist", re.IGNORECASE
)


def registry_records(review: Review) -> set[str]:
    """The reports that are trial registry entries, not articles: no occurrence has a DOI, and
    one has a registry ID Kittum knows or names a registry where the journal would be. This is
    the workbench's `isRegistryOnly`, so Retrieval, Progress, and the PRISMA flow count the same
    reports: there is no article to retrieve until the trial's results are published."""
    if review.identity is None:
        return set()
    by_occurrence = review.records_by_occurrence()
    with_doi: set[str] = set()
    registry: set[str] = set()
    for link in review.identity.links:
        found = by_occurrence.get(link.occurrence_id)
        if found is None:
            continue
        record, report = found[1], str(link.report_id)
        if record.doi:
            with_doi.add(report)
        if any(REGISTRY_ID.match(i.strip()) for i in record.registry_ids) or (
            REGISTRY_JOURNAL.search(record.journal or "")
        ):
            registry.add(report)
    return registry - with_doi


def flow(review: Review, topic_id: str, scope_id: str) -> PrismaFlow:
    """The flow of one scope of one search topic.

    A flow is self-contained, as PRISMA reports one per review question: it identifies the
    occurrences of its own topic's searches that the identity revision holds, and deduplicates
    them among themselves. A report that several topics' searches found is identified, and
    unique, in each of their flows. So `corpus.get_counts`, which counts the whole revision,
    equals a flow's identification only when one topic was searched; with several, the topics'
    identified records sum to its total and the union of their unique records is its reports.
    """
    identity = review.identity
    report_of = identity.report_of() if identity else {}
    study_of = identity.study_of() if identity else {}

    # Identification: the occurrences of the topic's searches that the frozen identity revision
    # holds, deduplicated by its reports. Records of searches run after it are listed apart.
    by_source: dict[str, SourceCount] = {}
    occurrences: list[str] = []
    unique_reports: set[str] = set()
    kinds: Counter[str] = Counter()
    by_occurrence = review.records_by_occurrence()
    for link in identity.links if identity else ():
        found = by_occurrence.get(link.occurrence_id)
        if found is None or found[0].execution.plan.topic_id != topic_id:
            continue
        run = found[0]
        key = run.source.id if run.source else run.execution.plan.source
        name = run.source.name if run.source else run.execution.plan.platform
        known = by_source.get(key)
        by_source[key] = SourceCount(
            source=key, name=name, kind=run.source_kind, records=(known.records if known else 0) + 1
        )
        kinds[run.source_kind] += 1
        occurrences.append(str(link.occurrence_id))
        unique_reports.add(str(link.report_id))
    unique = sorted(unique_reports)
    outside = sorted(
        str(r.occurrence_id)
        for run in review.searches
        if run.execution.plan.topic_id == topic_id
        for r in run.execution.records
        if r.occurrence_id not in report_of
    )

    # Screening: a record counts as screened once every screener (and the auditor of an extra
    # screen) has decided it, as screening counts it; the rest await screening.
    ta = review.stage(scope_id, "title_abstract", topic_id)
    ft = review.stage(scope_id, "full_text", topic_id)
    stage_records = _records(ta)
    screened = [i for i in stage_records if i.screened]
    awaiting = [i for i in stage_records if not i.screened]
    excluded = [i for i in screened if i.outcome == "exclude"]
    sought = [i for i in screened if i.outcome == "include"]
    unresolved = [i for i in screened if i.outcome in ("pending", "conflict")]
    # Retrieval: a sought report is retrieved when a full text is attached to it at this ledger
    # event, and only then. Opening or closing the full-text stage changes no retrieval count.
    sought_refs = {i.item_ref for i in sought}
    attached = review.attached_full_texts
    retrieved = sorted(sought_refs & attached)
    not_retrieved = sorted(sought_refs - attached)
    not_retrieved_registry = sorted(set(not_retrieved) & registry_records(review))
    full_text = {i.item_ref: i for i in _records(ft)}
    not_sought = sorted(r for r in full_text if r not in sought_refs)
    assessed = [full_text[r] for r in retrieved if r in full_text and full_text[r].screened]
    assessed_refs = {i.item_ref for i in assessed}
    awaiting_assessment = [r for r in retrieved if r not in assessed_refs]
    # A report decided at full text whose full text was detached by this event is not retrieved,
    # and not assessed; the check below names it.
    decided_unattached = sorted(
        r for r, i in full_text.items() if i.screened and r in sought_refs and r not in attached
    )
    ft_excluded = [i for i in assessed if i.outcome == "exclude"]
    awaiting_classification = [i for i in assessed if i.outcome == "insufficient_information"]
    ft_unresolved = [i for i in assessed if i.outcome in ("pending", "conflict")]
    included = [i for i in assessed if i.outcome == "include"]
    reasons: Counter[str] = Counter()
    by_reason: dict[str, list[str]] = {}
    for i in ft_excluded:
        # One reason per report, so the reasons sum to the exclusions. Usually there is only
        # one: the adjudicated reason, or the screeners' shared one (screeners who exclude on
        # different criteria open an exclusion_reason conflict). If several survive, e.g. an
        # extra screen whose auditor excluded on another criterion, this takes the first by
        # criterion ID. Anhang 4-C and 4-D list every reason.
        reason = i.reason_criterion_ids[0] if i.reason_criterion_ids else "unstated"
        reasons[reason] += 1
        by_reason.setdefault(f"reason:{reason}", []).append(i.item_ref)
    studies = sorted(
        {str(study) for i in included if (study := study_of.get(_as_id(i.item_ref))) is not None}
    )
    ai_ta, ai_ta_members = _ai(excluded)
    ai_ft, ai_ft_members = _ai(ft_excluded)

    def refs(items: list[ItemResult]) -> tuple[str, ...]:
        return tuple(sorted(i.item_ref for i in items))

    members: dict[str, tuple[str, ...]] = {
        "records_identified": tuple(sorted(occurrences)),
        "unique_records": tuple(unique),
        "records_outside_identity": tuple(outside),
        "records_screened": refs(screened),
        "records_awaiting_screening": refs(awaiting),
        "records_excluded": refs(excluded),
        "records_unresolved": refs(unresolved),
        "reports_sought": refs(sought),
        "reports_not_retrieved": tuple(not_retrieved),
        "reports_not_retrieved_registry": tuple(not_retrieved_registry),
        "reports_assessed": refs(assessed),
        "reports_awaiting_assessment": tuple(awaiting_assessment),
        "full_texts_decided_unattached": tuple(decided_unattached),
        "full_texts_not_sought": tuple(not_sought),
        "reports_excluded": refs(ft_excluded),
        "reports_awaiting_classification": refs(awaiting_classification),
        "reports_unresolved": refs(ft_unresolved),
        "reports_included": refs(included),
        "studies_included": tuple(studies),
        **{f"title_abstract:{k}": v for k, v in ai_ta_members.items()},
        **{f"full_text:{k}": v for k, v in ai_ft_members.items()},
        **{k: tuple(sorted(v)) for k, v in by_reason.items()},
    }
    stage_refs = {i.item_ref for i in stage_records}

    def check(name: str, expected: int, actual: int) -> Check:
        return Check(name=name, expected=expected, actual=actual, holds=expected == actual)

    checks = (
        check(
            "identified minus duplicates equals screened plus awaiting screening",
            len(unique),
            len(screened) + len(awaiting),
        ),
        check(
            "every unique record is in the screening stage",
            len(unique),
            len(set(unique) & stage_refs),
        ),
        check(
            "screened equals excluded plus sought plus unresolved",
            len(screened),
            len(excluded) + len(sought) + len(unresolved),
        ),
        check(
            "sought equals assessed plus awaiting assessment plus not retrieved",
            len(sought),
            len(assessed) + len(awaiting_assessment) + len(not_retrieved),
        ),
        check("every full text assessed was sought", 0, len(not_sought)),
        check(
            "every report decided at full text has a full text attached", 0, len(decided_unattached)
        ),
        check(
            "assessed equals excluded plus included plus awaiting plus unresolved",
            len(assessed),
            len(ft_excluded) + len(included) + len(awaiting_classification) + len(ft_unresolved),
        ),
        check(
            "excluded full texts equal the sum over reasons",
            len(ft_excluded),
            sum(reasons.values()),
        ),
        check(
            "every included report belongs to a study",
            len(included),
            sum(1 for i in included if _as_id(i.item_ref) in study_of),
        ),
    )
    return PrismaFlow(
        topic_id=topic_id,
        scope_id=scope_id,
        identity_revision_id=identity.revision_id if identity else None,
        cutoff_seq=review.cutoff_seq,
        identified_by_source=tuple(by_source[k] for k in sorted(by_source)),
        records_identified=len(occurrences),
        identified_from_databases=kinds["bibliographic"],
        identified_from_registers=kinds["registry"],
        identified_from_other_sources=kinds["website"] + kinds["other"],
        duplicates_removed=len(occurrences) - len(unique),
        records_outside_identity=len(outside),
        records_screened=len(screened),
        records_awaiting_screening=len(awaiting),
        records_excluded=len(excluded),
        records_unresolved=len(unresolved),
        ai_title_abstract=ai_ta,
        reports_sought=len(sought),
        reports_not_retrieved=len(not_retrieved),
        reports_not_retrieved_registry=len(not_retrieved_registry),
        reports_assessed=len(assessed),
        reports_awaiting_assessment=len(awaiting_assessment),
        reports_excluded=len(ft_excluded),
        exclusion_reasons=tuple(
            ReasonCount(criterion_id=c, reports=n) for c, n in sorted(reasons.items())
        ),
        reports_awaiting_classification=len(awaiting_classification),
        reports_unresolved=len(ft_unresolved),
        ai_full_text=ai_ft,
        reports_included=len(included),
        studies_included=len(studies),
        members=members,
        checks=checks,
    )


def flows(review: Review, scope_id: str | None = None) -> list[PrismaFlow]:
    return [flow(review, t, s) for t, s in review.scopes() if scope_id in (None, s)]


# The diagram: PRISMA 2020's flow for new reviews of databases and registers.

_W, _GAP, _LINE, _PAD, _BAND = 420, 60, 22, 12, 40
_FAMILY = "font-family='IBM Plex Sans, Helvetica, Arial, sans-serif'"
_FONT = f"{_FAMILY} font-size='16'"


# Characters per line of a box. A viewer without IBM Plex Sans falls back to a wider font, up to
# a monospaced one at 0.6 em a character, so lines wrap where even that still fits.
_CHARS = int((_W - 2 * _PAD) / (16 * 0.6))


def _wrap(line: str) -> list[str]:
    """A line as it fits a box, continuation lines indented under it."""
    indent = " " * (len(line) - len(line.lstrip()))
    # A count ("n = 3") never breaks: its spaces are no-break spaces while wrapping.
    kept = line.replace(" = ", "\u00a0=\u00a0")
    wrapped = textwrap.wrap(
        kept, _CHARS, subsequent_indent=indent + "  ", break_on_hyphens=False
    ) or [kept]
    return [part.replace("\u00a0", " ") for part in wrapped]


_APOSTROPHE = re.compile(r"(?<=[A-Za-z])'(?=[A-Za-z])")


def _text(line: str) -> str:
    """A line as the figure prints it: typographic apostrophes (the figure goes into papers),
    escaped for SVG."""
    return escape(_APOSTROPHE.sub("\u2019", line))


def _box(
    x: int, y: int, given: list[str], *, bold_first: bool = True, min_height: int = 0
) -> tuple[str, int]:
    lines = [part for line in given for part in _wrap(line)]
    first = len(_wrap(given[0])) if given else 0  # the heading line, wrapped, stays bold
    height = max(_PAD * 2 + _LINE * len(lines), min_height)
    parts = [
        f"<rect x='{x}' y='{y}' width='{_W}' height='{height}' rx='4' fill='#ffffff' "
        "stroke='#1f2933' stroke-width='1.2'/>"
    ]
    for n, line in enumerate(lines):
        weight = " font-weight='600'" if bold_first and n < first else ""
        # SVG drops leading spaces, so a line's indent is its position: 8 px a space.
        indent = 8 * (len(line) - len(line.lstrip(" ")))
        parts.append(
            f"<text x='{x + _PAD + indent}' y='{y + _PAD + _LINE * (n + 1) - 4}' {_FONT}{weight}>"
            f"{_text(line)}</text>"
        )
    return "".join(parts), height


def _arrow(x1: int, y1: int, x2: int, y2: int) -> str:
    return (
        f"<line x1='{x1}' y1='{y1}' x2='{x2}' y2='{y2}' stroke='#1f2933' stroke-width='1.2' "
        "marker-end='url(#arrow)'/>"
    )


def retrieval_lines(f: PrismaFlow) -> list[tuple[str, int]]:
    """The "Reports not retrieved" box's sub-lines, when registry records are among them."""
    if not f.reports_not_retrieved_registry:
        return []
    articles = f.reports_not_retrieved - f.reports_not_retrieved_registry
    given = [
        ("Article, no full text attached", articles),
        ("Registry record, no article yet", f.reports_not_retrieved_registry),
    ]
    return [(label, n) for label, n in given if n]


RETRIEVAL_NOTE = (
    "Reports sought for retrieval: records included at title and abstract. Reports not"
    " retrieved: reports sought with no full text attached at this ledger event. Reports assessed"
    " for eligibility: reports with a full text attached that every full-text screener has"
    " decided; the rest with a full text attached are not yet assessed, whether or not full-text"
    " screening is open."
)
"""What the retrieval boxes count, under every diagram."""


AI_LINE = "With AI involvement*"
AI_NOTE = (
    "* With AI involvement: people excluded the record, and the AI also proposed it with a quote"
    " Kittum found, or a person saw the AI's reading first, or the AI's disagreement sent it to a"
    " blind extra screen. Counted once per record; the AI-use disclosure has the details."
)

# Characters per line of the subtitle across the drawing, again in a monospaced fallback.
_TITLE_CHARS = int((2 * _W + _GAP) / (16 * 0.6))


def svg(
    f: PrismaFlow,
    title: str,
    *,
    subtitle: Sequence[str] = (),
    reasons: Mapping[str, str] | None = None,
    notes: Sequence[str] = (),
    warning: str | None = None,
) -> str:
    """The flow as a standalone SVG: `title` in bold, then each `subtitle` line wrapped under it
    (the review question the flow answers), and `warning` in red under that (an unverified
    ledger). `reasons` names the exclusion reasons by criterion ID: a figure for publication
    shows a short name, never the ID, and `notes` under the diagram give the full wording and
    define the AI line, so the exported file explains itself."""
    left, right = _BAND + 20, _BAND + 20 + _W + _GAP

    def sources(*kinds: str) -> list[str]:
        """The sources of a PRISMA 2020 category, each under it with its own count."""
        return [f"  {s.name}: n = {s.records}" for s in f.identified_by_source if s.kind in kinds]

    named = reasons or {}
    reason_lines = [
        f"  {named.get(r.criterion_id, r.criterion_id)}: n = {r.reports}"
        for r in f.exclusion_reasons
    ]
    rows: list[tuple[str, list[str], list[str]]] = [
        (
            "Identification",
            [
                "Records identified from:",
                f"Databases: n = {f.identified_from_databases}",
                *sources("bibliographic"),
                f"Registers: n = {f.identified_from_registers}",
                *sources("registry"),
                f"Other sources: n = {f.identified_from_other_sources}",
                *sources("website", "other"),
            ],
            [
                "Records removed before screening:",
                f"Duplicate records removed: n = {f.duplicates_removed}",
                # PRISMA 2020's template lines. No screening mode lets the AI exclude a record
                # that no person saw, so automation tools mark none ineligible.
                "Records marked as ineligible by automation tools: n = 0",
                "Records removed for other reasons: n = 0",
                *(
                    [f"Found after the corpus was built: n = {f.records_outside_identity}"]
                    if f.records_outside_identity
                    else []
                ),
            ],
        ),
        (
            "Screening",
            [
                f"Records screened: n = {f.records_screened}",
                *(
                    [f"Not yet screened: n = {f.records_awaiting_screening}"]
                    if f.records_awaiting_screening
                    else []
                ),
            ],
            [
                f"Records excluded: n = {f.records_excluded}",
                f"  {AI_LINE}: n = {f.ai_title_abstract.excluded_with_ai_involvement}",
                *([f"In conflict: n = {f.records_unresolved}"] if f.records_unresolved else []),
            ],
        ),
        (
            "",
            [f"Reports sought for retrieval: n = {f.reports_sought}"],
            [
                f"Reports not retrieved: n = {f.reports_not_retrieved}",
                *(f"  {label}: n = {n}" for label, n in retrieval_lines(f)),
            ],
        ),
        (
            "",
            [
                f"Reports assessed for eligibility: n = {f.reports_assessed}",
                *(
                    [f"Not yet assessed: n = {f.reports_awaiting_assessment}"]
                    if f.reports_awaiting_assessment
                    else []
                ),
            ],
            [
                f"Reports excluded: n = {f.reports_excluded}",
                *reason_lines,
                f"  {AI_LINE}: n = {f.ai_full_text.excluded_with_ai_involvement}",
                *(
                    [f"Insufficient information: n = {f.reports_awaiting_classification}"]
                    if f.reports_awaiting_classification
                    else []
                ),
                *([f"In conflict: n = {f.reports_unresolved}"] if f.reports_unresolved else []),
            ],
        ),
        (
            "Included",
            [
                f"Studies included in review: n = {f.studies_included}",
                f"Reports of included studies: n = {f.reports_included}",
            ],
            [],
        ),
    ]
    body: list[str] = [
        f"<text class='title' x='{left}' y='30' {_FAMILY} font-size='19' font-weight='600'>"
        f"{_text(title)}</text>"
    ]
    y = 30
    for line in (part for given in subtitle for part in textwrap.wrap(given, _TITLE_CHARS)):
        y += _LINE
        body.append(f"<text class='title' x='{left}' y='{y}' {_FONT}>{_text(line)}</text>")
    for line in textwrap.wrap(warning or "", _TITLE_CHARS):
        y += _LINE
        body.append(
            f"<text class='warning' x='{left}' y='{y}' {_FONT} font-weight='600' "
            f"fill='#b42318'>{_text(line)}</text>"
        )
    y += 22
    spans: list[tuple[str, int, int]] = []  # (band, top, bottom)
    previous_bottom: int | None = None
    for band, main, side in rows:
        # A band's rotated label needs the height of its word: "Included" spans one short box.
        main_svg, main_h = _box(left, y, main, min_height=96 if band == "Included" else 0)
        side_svg, side_h = _box(right, y, side) if side else ("", 0)
        height = max(main_h, side_h)
        body += [main_svg, side_svg]
        if side:
            body.append(_arrow(left + _W, y + main_h // 2, right - 2, y + main_h // 2))
        if previous_bottom is not None:
            body.append(_arrow(left + _W // 2, previous_bottom, left + _W // 2, y - 2))
        if band or not spans:
            spans.append((band, y, y + height))
        else:
            spans[-1] = (spans[-1][0], spans[-1][1], y + height)
        previous_bottom = y + main_h
        y += height + 36
    for band, top, bottom in spans:
        body.append(
            f"<rect x='8' y='{top}' width='{_BAND}' height='{bottom - top}' rx='4' "
            "fill='#dbe7f3' stroke='#1f2933' stroke-width='1'/>"
        )
        cx, cy = 8 + _BAND // 2, (top + bottom) // 2
        body.append(
            f"<text x='{cx}' y='{cy}' {_FONT} font-weight='600' text-anchor='middle' "
            f"transform='rotate(-90 {cx} {cy})'>{band}</text>"
        )
    if notes:
        y += 4
        note_chars = int((2 * _W + _GAP - 16) / (16 * 0.6))
        for note in notes:
            for line in textwrap.wrap(note, note_chars, subsequent_indent="  "):
                indent = 8 * (len(line) - len(line.lstrip(" ")))
                y += _LINE
                body.append(
                    f"<text class='note' x='{left + indent}' y='{y - 4}' {_FONT} fill='#1f2933'>"
                    f"{_text(line.strip())}</text>"
                )
            y += 6
        y += 16
    width = right + _W + 20
    label = ". ".join([title, *subtitle, *([warning] if warning else [])])
    return (
        f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{y}' "
        f"viewBox='0 0 {width} {y}' role='img' aria-label='{_text(label)}'>"
        "<defs><marker id='arrow' markerWidth='8' markerHeight='8' refX='7' refY='4' "
        "orient='auto'><path d='M0,0 L8,4 L0,8 z' fill='#1f2933'/></marker></defs>"
        f"<rect width='{width}' height='{y}' fill='#ffffff'/>{''.join(body)}</svg>\n"
    )
