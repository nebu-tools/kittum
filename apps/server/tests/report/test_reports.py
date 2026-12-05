"""The core report targets on two screened reviews: the PRISMA flow reconciles by hand and with
screening and the corpus, at the head and at earlier cutoffs; the RIS files round-trip through
the search module's import; the search report holds every PRISMA-S field; the AI disclosure names
the models, both agreement readings, and the extra screens the AI triggered; and every metric the
report computes itself equals what screening reports."""

import json
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any

import pinakes
import pytest
import yaml

from kittum.core import new_id
from kittum.corpus import confirm, get_counts, ingest, list_proposals
from kittum.judge import USER_TEMPLATE, VERIFIER_LIMITS
from kittum.models import weights_hash
from kittum.report import flow, load_review, one_line, render, render_files
from kittum.report.prisma import RETRIEVAL_NOTE, registry_records
from kittum.report.prisma import svg as prisma_svg
from kittum.report.renderers import exclusion_reasons
from kittum.report.review import FULL_TEXT_ATTACHED
from kittum.screening import Decision
from kittum.search import SearchPlan, import_file
from tests.report.support import (
    EXAMPLES,
    FIXTURES,
    NRT_SCOPE,
    NRT_TITLES,
    RECIPE,
    TXA_SCOPE,
    TXA_TITLES,
    build,
    seed_people,
)
from tests.screening.support import (
    NON_SMOKERS,
    OFF_TOPIC,
    RELEVANT,
    SCOPE,
    STAGE,
    build_world,
    central_import,
    pubmed_search,
    recorded_backend,
    simulated_answers,
    timing,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from kittum.db import Database
    from kittum.report import PrismaFlow, Review, StageResult
    from kittum.screening import StageMetrics
    from tests.report.support import NrtSeqs, ReviewWorld

pytestmark = pytest.mark.postgres


def review_at(world: ReviewWorld, seq: int | None = None) -> Review:
    with world.db.transaction() as tx:
        return load_review(tx, world.project_id, cutoff_seq=seq)


def prisma(review: Review, scope: str = NRT_SCOPE) -> PrismaFlow:
    return flow(review, "TRIALS", scope)


def refs(world: ReviewWorld, *keys: str) -> tuple[str, ...]:
    return tuple(sorted(world.record(NRT_TITLES[k]).item_ref for k in keys))


def test_prisma_flow_reconciles_by_hand_with_screening_and_the_corpus(
    nrt: tuple[ReviewWorld, NrtSeqs],
) -> None:
    world, seqs = nrt
    review = review_at(world)
    assert review.cutoff_seq == seqs.full_text
    f = prisma(review)

    # By hand: 24 PubMed, 6 CENTRAL, 5 Embase records. Two Embase records repeat CENTRAL DOIs.
    assert {s.source: s.records for s in f.identified_by_source} == {
        "medline": 24,
        "central": 6,
        "embase": 5,
    }
    assert (f.records_identified, f.identified_from_databases, f.identified_from_registers) == (
        35,
        35,
        0,
    )
    assert (f.duplicates_removed, f.records_screened) == (2, 33)
    # 24 off-topic PubMed records, colitis, varenicline, the cohort study. The auditor's extra
    # screens upheld one PubMed exclusion; the adjudicator kept the one the auditor included.
    assert (f.records_excluded, f.records_unresolved) == (27, 0)
    assert f.members["reports_sought"] == refs(
        world, "patch", "gum", "combination", "followup", "inhaler", "spray"
    )
    # The inhaler trial's report was never obtained.
    assert f.members["reports_not_retrieved"] == refs(world, "inhaler")
    assert (f.reports_sought, f.reports_not_retrieved, f.reports_assessed) == (6, 1, 5)
    assert {r.criterion_id: r.reports for r in f.exclusion_reasons} == {
        "COMP-CONTROL": 1,
        "FOLLOWUP": 1,
    }
    assert f.members["reason:COMP-CONTROL"] == refs(world, "combination")
    assert f.members["reports_included"] == refs(world, "patch", "gum", "followup")
    # The follow-up is a second report of the patch trial: three reports, two studies.
    assert (f.reports_excluded, f.reports_included, f.studies_included) == (2, 3, 2)

    # From data: every box is the sum it must be, and every count is its list of members.
    assert all(c.holds for c in f.checks), [c for c in f.checks if not c.holds]
    assert f.records_identified - f.duplicates_removed == f.records_screened
    assert f.records_screened == f.records_excluded + f.reports_sought + f.records_unresolved
    assert f.reports_sought == f.reports_assessed + f.reports_not_retrieved
    assert f.reports_assessed == f.reports_excluded + f.reports_included
    assert f.reports_excluded == sum(r.reports for r in f.exclusion_reasons)
    for name in ("records_screened", "records_excluded", "reports_assessed", "studies_included"):
        assert len(f.members[name]) == getattr(f, name)

    # Screening and the corpus count the same records from the same rows.
    with world.db.transaction() as tx:
        counts = get_counts(tx, world.project_id, f.identity_revision_id)  # type: ignore[arg-type]
        ta = world.screening.status(
            tx, world.project_id, world.people.lead, NRT_SCOPE, "title_abstract"
        )
        ft = world.screening.status(tx, world.project_id, world.people.lead, NRT_SCOPE, "full_text")
    assert (counts.total_records_identified, counts.duplicates_removed, counts.unique_records) == (
        f.records_identified,
        f.duplicates_removed,
        f.records_screened,
    )
    assert (ta.screened, ta.remaining, ta.conflicts) == (f.records_screened, 0, 0)
    assert (ft.screened, ft.remaining, ft.conflicts) == (f.reports_assessed, 0, 0)

    # The AI removes no record; what it took part in is counted beside the human counts. It
    # proposed two of the exclusions on a verified quote: the colitis trial's non-smokers and the
    # cohort study's design.
    assert f.members["title_abstract:excluded_with_ai_proposal"] == refs(world, "colitis", "cohort")
    assert f.members["title_abstract:excluded_after_ai_rescreen"] == refs(
        world, "glpg", "predictors"
    )
    assert f.members["full_text:excluded_after_ai_rescreen"] == refs(world, "combination", "spray")
    assert refs(world, "colitis")[0] in f.members["title_abstract:excluded_after_ai_reveal"]
    assert f.ai_title_abstract.excluded_with_ai_involvement == len(
        set(f.members["title_abstract:excluded_with_ai_proposal"])
        | set(f.members["title_abstract:excluded_after_ai_reveal"])
        | set(f.members["title_abstract:excluded_after_ai_rescreen"])
    )

    # The rendered diagram shows these numbers, and the same cutoff renders the same bytes.
    with world.db.transaction() as tx:
        artifact = render(tx, "prisma", world.project_id, NRT_SCOPE, store=world.artifacts)
        again = render(tx, "prisma", world.project_id, NRT_SCOPE, store=world.artifacts)
    assert again == artifact
    files = {a.path: world.artifacts.get(a.sha256) for a in artifact.files}
    assert json.loads(files["TRIALS-nrt-vs-control.json"]) == f.model_dump(mode="json")
    svg = ET.fromstring(files["TRIALS-nrt-vs-control.svg"])
    texts = [t.text for t in svg.iter("{http://www.w3.org/2000/svg}text")]
    for line in (
        "Records screened: n = 33",
        "Records excluded: n = 27",
        "Reports not retrieved: n = 1",
        "Reports assessed for eligibility: n = 5",
        "Studies included in review: n = 2",
        "Reports of included studies: n = 3",
        "Duplicate records removed: n = 2",
    ):
        assert line in texts, line
    # Each source sits under its PRISMA 2020 category: all three are databases here.
    at = texts.index
    assert at("Databases: n = 35") < at("  MEDLINE: n = 24") < at("Registers: n = 0")
    assert at("Databases: n = 35") < at("  Embase: n = 5") < at("Other sources: n = 0")
    # A figure for publication names things in the protocol's words, never by ID: the question
    # under the title, and the criterion a report failed by its permanent number and short name.
    # Notes under it define the AI line and say what "not retrieved" means. The chain holds: no
    # warning.
    part = lambda kind: [  # noqa: E731
        " ".join((t.text or "").split())
        for t in svg.iter("{http://www.w3.org/2000/svg}text")
        if t.get("class") == kind
    ]
    assert part("title") == ["PRISMA 2020 flow diagram", "NRT versus placebo or no NRT"]
    assert part("warning") == []
    words = " ".join(" ".join((t or "").split()) for t in texts)
    topic = world.protocol.version.protocol.search_topics[0]
    assert "  Wrong comparator: n = 1" in texts
    # A criterion with its own exclusion reason prints it as a paper words it, in place of the
    # derived fallback; one with a short label derives a clean paper-ready reason from it.
    stored = review.protocol
    assert stored is not None
    own = "Follow-up shorter than six months"
    criteria = tuple(
        c.model_copy(update={"exclusion_reason": own})
        if c.id == "FOLLOWUP"
        else c.model_copy(update={"short_label": "Placebo control"})
        if c.id == "COMP-CONTROL"
        else c
        for c in topic.criteria
    )
    document = stored.version.protocol.model_copy(
        update={"search_topics": (topic.model_copy(update={"criteria": criteria}),)}
    )
    reworded = review.model_copy(
        update={
            "protocol": stored.model_copy(
                update={"version": stored.version.model_copy(update={"protocol": document})}
            )
        }
    )
    lines = prisma_svg(f, "PRISMA", reasons=exclusion_reasons(reworded, "TRIALS"))
    shown = " ".join(" ".join((t.text or "").split()) for t in ET.fromstring(lines).iter())
    assert f"{own}: n = 1" in shown
    assert "Not placebo control: n = 1" in shown
    ai = f.ai_title_abstract.excluded_with_ai_involvement
    assert f"  With AI involvement*: n = {ai}" in texts
    note_els = [t for t in svg.iter("{http://www.w3.org/2000/svg}text") if t.get("class") == "note"]
    assert note_els and all(t.get("fill") == "#1f2933" for t in note_els)
    assert all(float(t.get("x") or 0) >= 60 for t in note_els)
    notes = " ".join(part("note"))
    assert "* With AI involvement: people excluded the record, and the AI also proposed it" in notes
    assert "'" not in " ".join(t or "" for t in texts)  # typographic apostrophes in a figure
    assert " ".join(RETRIEVAL_NOTE.split()) in " ".join(notes.split())
    ids = [NRT_SCOPE, "TRIALS", *(c.id for c in world.criteria("full_text"))]
    assert not [i for i in ids if i in words], ids
    # The lines of PRISMA 2020's template stay even when they can only say zero: no screening
    # mode lets the AI mark a record ineligible without a person.
    assert "Records marked as ineligible by automation tools: n = 0" in words
    assert "Records removed for other reasons: n = 0" in words
    # Legible at the width a report page or the Reports screen gives it: shown 870 px wide, the
    # smallest text is still 14 px.
    width = float(svg.get("width") or 0)
    smallest = min(
        float(t.get("font-size") or 0) for t in svg.iter("{http://www.w3.org/2000/svg}text")
    )
    assert smallest * 870 / width >= 14, (smallest, width)
    # Every line fits its box, even in a monospaced fallback font (0.6 em a character).
    lines = [t.text for t in svg.iter("{http://www.w3.org/2000/svg}text") if not t.get("class")]
    boxes = [t for t in lines if t not in ("Identification", "Screening", "Included")]
    assert max(len(t or "") * 16 * 0.6 for t in boxes) <= 420 - 2 * 12

    # The other scope was never screened, and its checks say so.
    failing = {c.name for c in prisma(review, "combination-vs-single").checks if not c.holds}
    assert "identified minus duplicates equals screened plus awaiting screening" in failing


def test_prisma_at_earlier_cutoffs_shows_the_review_as_it_stood(
    nrt: tuple[ReviewWorld, NrtSeqs],
) -> None:
    world, seqs = nrt
    inhaler, rescreened = refs(world, "inhaler")[0], refs(world, "glpg", "predictors")
    # Right after B excluded the inhaler trial, before the undo: an open disagreement.
    before = prisma(review_at(world, seqs.inhaler_excluded))
    assert inhaler in before.members["records_unresolved"]
    assert inhaler not in before.members["reports_sought"]
    # Both screeners are done, but the AI sent two exclusions to the auditor, who has not screened
    # them yet: they still await screening, as screening counts them, and the sums hold.
    # The varenicline disagreement is screened but waits for the adjudicator.
    waiting = prisma(review_at(world, seqs.rescreens_open))
    assert waiting.members["records_awaiting_screening"] == rescreened
    assert waiting.members["records_unresolved"] == refs(world, "varenicline")
    assert (waiting.records_screened, waiting.records_excluded, waiting.records_unresolved) == (
        31,
        24,
        1,
    )
    assert all(c.holds for c in waiting.checks)
    # After title and abstract, before any full text: every sought report is not yet retrieved.
    ta = prisma(review_at(world, seqs.title_abstract))
    assert (ta.records_excluded, ta.reports_sought, ta.reports_assessed) == (27, 6, 0)
    assert ta.reports_not_retrieved == 6 and all(c.holds for c in ta.checks)
    # Before screening, nothing is screened, and the identification is already final.
    corpus = prisma(review_at(world, seqs.corpus))
    assert (corpus.records_identified, corpus.duplicates_removed, corpus.records_screened) == (
        35,
        2,
        0,
    )


def test_ris_files_round_trip_through_the_search_import(nrt: tuple[ReviewWorld, NrtSeqs]) -> None:
    world, seqs = nrt
    review = review_at(world, seqs.full_text)
    files = {f.path: f.data for f in render_files(review, "ris")}
    assert sorted(p for p in files if p.startswith("searches/")) == [
        f"searches/01_medline_{review.searches[0].execution.started_at.date()}.ris",
        f"searches/02_central_{review.searches[1].execution.started_at.date()}.ris",
        f"searches/03_embase_{review.searches[2].execution.started_at.date()}.ris",
    ]

    # Each undeduplicated file holds its search's records, and importing it gives them back.
    with world.db.transaction() as tx:
        scratch = seed_people(tx, "RIS round trip")
        for path, run in zip(
            sorted(p for p in files if p.startswith("searches/")), review.searches, strict=True
        ):
            original = sorted(run.execution.records, key=lambda r: r.ordinal)
            imported = import_file(
                tx,
                scratch.project_id,
                SearchPlan(topic_id="TRIALS", source="reimport", platform="RIS", strategy=path),
                files[path],
                "ris",
                ledger=world.ledger,
                actor_id=scratch.lead,
                artifacts=world.artifacts,
            ).records
            assert len(imported) == len(original) == run.execution.retrieved_count
            for back, rec in zip(imported, original, strict=True):
                assert (back.title, back.abstract, back.authors, back.year, back.doi) == (
                    one_line(rec.title),
                    one_line(rec.abstract) if rec.abstract else None,
                    rec.authors,
                    rec.year,
                    rec.doi,
                )
                assert back.provider_record_id == rec.provider_record_id
                assert set(rec.registry_ids) <= set(back.registry_ids)
                assert back.journal == rec.journal

    # The deduplicated file has one entry per report; the scope lists carry report and study.
    def _ris_custom(entry: dict[str, object], tag: str) -> str:
        custom = entry.get("custom")
        assert isinstance(custom, dict)
        for field in custom.get("source-fields", ()):
            if field.get("name") == tag:
                return str(field["value"])
        raise AssertionError(f"missing RIS tag {tag} in {entry!r}")

    dedup = pinakes.read(files["deduplicated.ris"], "ris")["references"]
    reports = {_ris_custom(e, "C2").removeprefix("kittum:report:") for e in dedup}
    assert len(dedup) == len(reports) == 33
    assert reports == {str(link.report_id) for link in review.identity.links}  # type: ignore[union-attr]
    included = pinakes.read(files["TRIALS-nrt-vs-control/included.ris"], "ris")["references"]
    assert tuple(
        sorted(_ris_custom(e, "C2").removeprefix("kittum:report:") for e in included)
    ) == refs(world, "patch", "gum", "followup")
    assert len({_ris_custom(e, "C3") for e in included}) == 2
    excluded_ft = pinakes.read(files["TRIALS-nrt-vs-control/excluded_full_text.ris"], "ris")[
        "references"
    ]
    assert sorted(
        line
        for e in excluded_ft
        for line in str(e.get("note") or "").splitlines()
        if line.startswith("Excluded")
    ) == [
        "Excluded at full text: COMP-CONTROL",
        "Excluded at full text: FOLLOWUP",
    ]
    assert (
        len(
            pinakes.read(files["TRIALS-nrt-vs-control/excluded_title_abstract.ris"], "ris")[
                "references"
            ]
        )
        == 27
    )


def test_search_report_records_every_prisma_s_field(nrt: tuple[ReviewWorld, NrtSeqs]) -> None:
    world, seqs = nrt
    files = {
        f.path: f.data for f in render_files(review_at(world, seqs.full_text), "search_report")
    }
    data = json.loads(files["search_report.json"])
    pubmed, central, embase = data["searches"]
    assert (pubmed["database"], pubmed["platform"], pubmed["search_type"]) == (
        "MEDLINE",
        "PubMed",
        "live_api",
    )
    assert pubmed["strategy"] == "lumacaftor[ti] AND trial[tiab]"
    assert pubmed["query_translation"]  # what PubMed made of the query, as recorded
    assert (pubmed["reported_count"], pubmed["retrieved_count"]) == (24, 24)
    assert pubmed["study_filter"] == "Cochrane highly sensitive search strategy for RCTs"
    assert pubmed["run_by"].startswith("lead@example.org")
    assert (central["search_type"], central["reported_count"]) == ("file_import", 6)
    assert embase["protocol_source_id"] == "embase" and embase["retrieved_count"] == 5
    for row in data["searches"]:
        assert row["raw_artifact_hashes"] and all(
            world.artifacts.exists(h) for h in row["raw_artifact_hashes"]
        )
    assert {u["source_id"] for u in data["planned_sources_not_searched"]} == {
        "psycinfo",
        "clinicaltrials_gov",
        "ictrp",
    }
    text = files["search_report.md"].decode()
    assert "lumacaftor[ti] AND trial[tiab]" in text
    assert pubmed["query_translation"] in text
    assert "'nicotine replacement therapy'/exp" in text


def test_prisma_counts_as_screened_only_what_screening_counts_as_screened(
    nrt: tuple[ReviewWorld, NrtSeqs], database: Database
) -> None:
    world, seqs = nrt
    # As the review ran: right after each stage opened, while the extra screens were open, and at
    # the end, the flow at that ledger position shows what the lead's status showed then.
    for seq, status in seqs.statuses:
        f = prisma(review_at(world, seq))
        if status.stage == "title_abstract":
            counts = (f.records_screened, f.records_awaiting_screening, f.records_unresolved)
        else:
            counts = (f.reports_assessed, f.reports_awaiting_assessment, f.reports_unresolved)
        assert counts == (status.screened, status.remaining, status.conflicts), (seq, status)
        assert all(c.holds for c in f.checks), (seq, [c for c in f.checks if not c.holds])
    opened, rescreens_open, *_ = seqs.statuses
    assert (opened[1].screened, opened[1].remaining) == (0, 33)
    assert (rescreens_open[1].screened, rescreens_open[1].remaining) == (31, 2)

    # M3: the humans screen in the AI's order until the stop test certifies, and stop. The rest
    # were never screened, and the flow says so for good.
    m3 = build_world(database, "M3", simulate={RELEVANT: 8, NON_SMOKERS: 30, OFF_TOPIC: 112})
    m3.open(
        auditor=m3.people.auditor,
        backend=recorded_backend(m3.records, m3.criteria(), answers=simulated_answers(m3.records)),
    )
    for reviewer in (m3.people.a, m3.people.b):
        with m3.db.transaction() as tx:
            items = m3.screening.queue(tx, m3.project_id, reviewer, SCOPE, STAGE, limit=110)
        for item in items:
            relevant = item.title.startswith(RELEVANT) or item.title.startswith("Nicotine")
            decision = (
                Decision(outcome="include")
                if relevant
                else Decision(outcome="exclude", reason_criterion_id="POP")
            )
            with m3.db.transaction() as tx:
                result = m3.screening.decide(
                    tx,
                    command_id=new_id(),
                    project_id=m3.project_id,
                    reviewer_id=reviewer,
                    assignment_id=item.assignment_id,
                    decision=decision,
                    phase="provisional",
                    expected_etag=item.etag,
                    timing=timing(0),
                )
                if result.phase == "provisional":
                    m3.screening.decide(
                        tx,
                        command_id=new_id(),
                        project_id=m3.project_id,
                        reviewer_id=reviewer,
                        assignment_id=item.assignment_id,
                        decision=decision,
                        phase="final",
                        expected_etag=result.etag,
                        timing=timing(20, revealed=True),
                    )
    with m3.db.transaction() as tx:
        status = m3.screening.status(tx, m3.project_id, m3.people.lead, SCOPE, STAGE)
        review = load_review(tx, m3.project_id)
    assert status.metrics is not None and status.metrics.stop_test is not None
    assert status.metrics.stop_test.stop
    f = flow(review, "TRIALS", SCOPE)
    assert (f.records_screened, f.records_awaiting_screening) == (status.screened, status.remaining)
    assert f.records_awaiting_screening > 0
    assert f.records_screened == f.records_excluded + f.reports_sought + f.records_unresolved
    assert all(c.holds for c in f.checks), [c for c in f.checks if not c.holds]


def test_identification_comes_from_the_frozen_revision_when_a_search_follows_it(
    database: Database,
) -> None:
    """An update search imported after the corpus was frozen is not identified yet: the flow
    counts what the selected identity revision holds, as the corpus does, and lists the rest."""
    source = yaml.safe_load((EXAMPLES / "nicotine-replacement.yaml").read_text())
    world = build(
        database,
        "Update search",
        source,
        topic="TRIALS",
        scope=NRT_SCOPE,
        config_id=f"upd-{new_id()}",
    )
    with database.transaction() as tx:
        world.executions.append(central_import(tx, world.people, world.ledger, world.artifacts))  # type: ignore[arg-type]
        world.import_file(tx, "embase", "Embase", "nicotine", FIXTURES / "nrt_embase.ris", "embase")
        frozen = ingest(
            tx, world.project_id, world.executions, actor_id=world.people.lead, ledger=world.ledger
        ).identity_revision_id
        (proposal, *_) = list_proposals(tx, world.project_id, status="pending")
        merged = confirm(
            tx, world.project_id, frozen, proposal.id, world.people.lead, ledger=world.ledger
        ).id
        # The update search: PubMed, run after the corpus was built and never ingested.
        update = pubmed_search(tx, world.people, world.ledger, world.artifacts)  # type: ignore[arg-type]

    with database.transaction() as tx:
        for revision in (frozen, merged):
            review = load_review(tx, world.project_id, identity_revision_id=revision)
            f = flow(review, "TRIALS", NRT_SCOPE)
            counts = get_counts(tx, world.project_id, revision)
            assert (f.records_identified, f.duplicates_removed) == (
                counts.total_records_identified,
                counts.duplicates_removed,
            ), revision
            assert len(f.members["unique_records"]) == counts.unique_records
            assert sum(s.records for s in f.identified_by_source) == f.records_identified == 11
            assert {s.source for s in f.identified_by_source} == {"central", "embase"}
            assert f.members["records_outside_identity"] == tuple(
                sorted(str(r.occurrence_id) for r in update.records)
            )
            assert f.records_outside_identity == 24
            # No stage is open yet, so nothing is screened or awaiting screening.
            assert f.records_awaiting_screening == 0 and f.records_screened == 0
    # Selecting the older revision undoes the lead's confirmed duplicate, and only that.
    with database.transaction() as tx:
        older = flow(
            load_review(tx, world.project_id, identity_revision_id=frozen), "TRIALS", NRT_SCOPE
        )
        newer = flow(
            load_review(tx, world.project_id, identity_revision_id=merged), "TRIALS", NRT_SCOPE
        )
    assert (older.duplicates_removed, newer.duplicates_removed) == (
        0,
        len(proposal.occurrence_ids) - 1,
    )


def test_each_topic_flow_identifies_its_own_searches_and_together_they_cover_the_revision(
    tranexamic: ReviewWorld,
) -> None:
    """Two searched topics: the RCT searches, and the indirect comparison's bridge search, which
    finds HARBOUR and ESTUARY again. Each flow stands alone, as PRISMA reports one per
    question, so both reports are identified and unique in both."""
    world = tranexamic
    review = review_at(world)
    rct, ic = flow(review, "RCT", TXA_SCOPE), flow(review, "IC", TXA_SCOPE)
    harbour = world.record(TXA_TITLES["harbour"]).item_ref
    estuary = world.record(TXA_TITLES["estuary"]).item_ref

    # By hand: RCT has 5 MEDLINE, 2 CENTRAL, and 3 CTIS records, two of them CENTRAL repeats of
    # MEDLINE; IC has the 2 CENTRAL records, both reports RCT found too.
    assert (rct.records_identified, rct.duplicates_removed, len(rct.members["unique_records"])) == (
        10,
        2,
        8,
    )
    assert (ic.records_identified, ic.duplicates_removed, ic.members["unique_records"]) == (
        2,
        0,
        tuple(sorted((harbour, estuary))),
    )
    assert {harbour, estuary} <= set(rct.members["unique_records"])

    # Each topic identifies exactly its own searches' occurrences in the revision.
    with world.db.transaction() as tx:
        per_topic = {
            r["topic_id"]: r["n"]
            for r in tx.execute(
                "select e.topic_id, count(*) as n from identity_link l"
                " join source_occurrence o on o.occurrence_id = l.occurrence_id"
                " join search_execution e on e.id = o.execution_id"
                " where l.revision_id = %s group by e.topic_id",
                (rct.identity_revision_id,),
            ).fetchall()
        }
        counts = get_counts(tx, world.project_id, rct.identity_revision_id)  # type: ignore[arg-type]
    assert per_topic == {"RCT": rct.records_identified, "IC": ic.records_identified}

    # Together the flows cover the revision: the identified records sum to the corpus's total,
    # and the union of the unique records is its reports. Neither flow alone equals get_counts.
    assert review.identity is not None
    union = set(rct.members["unique_records"]) | set(ic.members["unique_records"])
    assert union == {str(link.report_id) for link in review.identity.links}
    assert len(union) == counts.unique_records == 8
    assert rct.records_identified + ic.records_identified == counts.total_records_identified == 12
    assert counts.duplicates_removed == 4 != rct.duplicates_removed + ic.duplicates_removed


def test_ai_disclosure_names_the_models_both_readings_and_the_extra_screens(
    nrt: tuple[ReviewWorld, NrtSeqs],
) -> None:
    world, _ = nrt
    files = {f.path: f.data for f in render_files(review_at(world), "ai_disclosure")}
    d = json.loads(files["ai_disclosure.json"])
    (model,) = d["models"]
    assert (model["repository"], model["revision"], model["weights_licence"]) == (
        RECIPE.repository,
        RECIPE.revision,
        RECIPE.weights_licence,
    )
    assert model["weights_hash"] == weights_hash(RECIPE)
    assert model["reported_model_identities"] == ["Qwen/Qwen3.8-27B"]
    with world.db.transaction() as tx:
        config = tx.execute(
            "select prompt_hash, schema_hash from judge_config where id = %s", (world.config.id,)
        ).fetchone()
        verdicts = tx.execute(
            "select count(*) as n from verdict where judge_config_id = %s", (world.config.id,)
        ).fetchone()
    assert config is not None and verdicts is not None
    assert (model["prompt_hash"], model["schema_hash"]) == (
        config["prompt_hash"],
        config["schema_hash"],
    )
    assert model["verdicts"] == verdicts["n"]
    assert [t["mode"] for t in d["topics"]] == ["M1"]
    assert d["verifier_limits"] == list(VERIFIER_LIMITS)

    ta, ft = d["stages"]
    # Mode M1 never shows the AI before a decision: every first decision is blind.
    assert ta["first_decisions"]["ai_on_screen"] == 0 and ta["first_decisions"]["total"] > 0
    assert all(a["ai_on_screen"] == 0 for s in (ta, ft) for a in s["agreement"])
    # Both readings of the AI against each screener, from the blind decisions.
    assert sorted(a["kind"] for a in ta["agreement"]) == [
        "human_ai",
        "human_ai",
        "human_ai_verified",
        "human_ai_verified",
        "human_human",
    ]
    assert ta["revised_after_reveal"] == 1  # A revised the colitis trial after the reveal
    # The extra screens the AI triggered, and what came of them.
    cases = {c["item_ref"]: (c["reason"], c["result"], c["outcome"]) for c in ta["rescreen_cases"]}
    glpg, predictors = refs(world, "glpg")[0], refs(world, "predictors")[0]
    assert cases == {
        glpg: ("ai_include", "upheld", "exclude"),
        predictors: ("ai_include", "adjudicated", "exclude"),
    }
    assert ta["rescreens"] == {"triggered": 2, "pending": 0, "upheld": 1, "adjudicated": 1}
    assert {c["result"] for c in ft["rescreen_cases"]} == {"upheld"}
    assert ft["rescreens"]["triggered"] == 2
    # Nothing that cannot happen is counted: the AI never excludes on its own.
    assert "excluded_by_ai_alone" not in ta

    # Agreement covers every record both sides decided, with its 2x2 table.
    text = files["ai_disclosure.md"].decode()
    assert "AI alone" not in text and "by AI alone" not in text
    for stage in (ta, ft):
        for a in stage["agreement"]:
            cells = a["table"]
            assert sum(cells.values()) == a["items"]
            assert a["agreed"] == cells["include_include"] + cells["exclude_exclude"]
    human = next(a for a in ta["agreement"] if a["kind"] == "human_human")
    assert (
        f"Reviewer 1 and Reviewer 2 agreed on {human['agreed']} of {human['items']} records" in text
    )
    assert f"Cohen's kappa is {human['kappa']:.2f}" in text
    assert f"Both cover all {human['items']} records, agreed or not." in text
    own = next(
        a for a in ta["agreement"] if a["kind"] == "human_ai" and a["raters"][0] == "Reviewer 1"
    )
    cells = own["table"]
    assert "|  | the AI's raw reading: include | the AI's raw reading: exclude |" in text
    assert (
        f"| Reviewer 1: exclude | {cells['exclude_include']} | {cells['exclude_exclude']} |" in text
    )
    assert "the AI's raw reading" in text and "the AI's quote-checked reading" in text
    assert "Each was made blind, before Kittum showed any AI output." in text
    assert "| nrt-vs-control | Title and abstract | 2 | 1 | 1 | 0 |" in text
    assert RECIPE.repository in text
    for limit in VERIFIER_LIMITS:
        assert limit in text

    # The prompts, read back from the stored requests: one card per stage the judge read.
    with world.db.transaction() as tx:
        review = load_review(tx, world.project_id, store=world.artifacts)
    stored = {f.path: f.data for f in render_files(review, "ai_disclosure")}
    d = json.loads(stored["ai_disclosure.json"])
    cards = {card["label"]: card for card in d["prompts"]}
    assert set(cards) == {f"Title and abstract, scope {NRT_SCOPE}", f"Full text, scope {NRT_SCOPE}"}
    card = cards[f"Title and abstract, scope {NRT_SCOPE}"]
    assert card["role"] == "judge" and card["request_form"] == "built_request"
    assert card["system_prompt"].startswith("You screen records for a systematic literature")
    assert "This is title and abstract screening." in card["system_prompt"]
    assert card["user_prompt_template"] == USER_TEMPLATE
    assert card["first_user_prompt"].startswith("Stage: title and abstract screening")
    criteria = {c.id for c in world.criteria("title_abstract")}
    assert set(card["json_schema"]["properties"]) == criteria
    assert card["request_settings"]["temperature"] == 0.0
    assert card["model"]["revision"] == RECIPE.revision
    assert card["calls"] >= 33
    md = stored["ai_disclosure.md"].decode()
    assert "## 6. Prompts" in md
    assert card["system_prompt"] in md and USER_TEMPLATE in md
    assert json.dumps(card["json_schema"], indent=2) in md


# Report computes these from the replayed rows instead of calling screening, so they stay exact at
# old cutoffs. Each is compared with what screening reports at the latest cutoff, so that a change
# to screening's definitions fails here, under the metric's name.
METRICS: dict[str, Callable[[StageResult], Any]] = {
    "screened": lambda s: (s.screened, len(s.records) - s.screened, s.conflicts_open),
    "conflicts_resolved": lambda s: s.conflicts_resolved,
    "agreement": lambda s: s.agreement,
    "reveals": lambda s: (s.reveals_shown, s.revised_after_reveal),
    "audit": lambda s: s.audit,
    "rescreens": lambda s: s.rescreens,
}
FROM_STATUS: dict[str, Callable[[Any], Any]] = {
    "screened": lambda st: (st.screened, st.remaining, st.conflicts),
    "conflicts_resolved": lambda st: st.metrics.conflicts_resolved,
    "agreement": lambda st: st.metrics.agreement,
    "reveals": lambda st: (st.metrics.reveals_shown, st.metrics.revised_after_reveal),
    "audit": lambda st: st.metrics.audit,
    "rescreens": lambda st: st.metrics.rescreens,
}


@pytest.mark.parametrize("metric", sorted(METRICS))
def test_a_metric_the_report_computes_equals_what_screening_reports(
    metric: str, nrt: tuple[ReviewWorld, NrtSeqs], tranexamic: ReviewWorld
) -> None:
    compared = 0
    for world in (nrt[0], tranexamic):
        review = review_at(world)
        with world.db.transaction() as tx:
            for stage in review.stages:
                status = world.screening.status(
                    tx,
                    world.project_id,
                    world.people.lead,
                    stage.scope_id,
                    stage.stage,
                    topic_id=stage.topic_id,
                )
                metrics: StageMetrics | None = status.metrics
                assert metrics is not None
                assert METRICS[metric](stage) == FROM_STATUS[metric](status), (
                    world.protocol.version.protocol.title,
                    stage.stage,
                )
                compared += 1
    assert compared == 4


def _attachments(world: ReviewWorld) -> list[int]:
    """The ledger positions of the review's full-text attachments, in order."""
    with world.db.transaction() as tx:
        rows = tx.execute(
            "select seq from audit_event where project_id = %s and type = %s order by seq",
            (world.project_id, FULL_TEXT_ATTACHED),
        ).fetchall()
    return [r["seq"] for r in rows]


def _opened(world: ReviewWorld, stage: str) -> int:
    with world.db.transaction() as tx:
        row = tx.execute(
            "select e.seq from screening_stage s join audit_event e on e.event_id ="
            " s.opened_event_id where s.project_id = %s and s.stage = %s",
            (world.project_id, stage),
        ).fetchone()
    assert row is not None
    return row["seq"]


def _shown(review: Review) -> list[str]:
    files = {r.path: r.data for r in render_files(review, "prisma", TXA_SCOPE)}
    drawing = ET.fromstring(files[f"RCT-{TXA_SCOPE}.svg"])
    return [t.text or "" for t in drawing.iter("{http://www.w3.org/2000/svg}text")]


def test_the_flow_tells_registry_records_from_articles_still_without_a_full_text(
    tranexamic: ReviewWorld,
) -> None:
    """Before any full text is attached, every sought report is not retrieved. The figure splits
    them into articles without a full text and trial registry entries by the workbench's rule (no
    DOI, and a registry ID it knows or a registry as the journal), so Retrieval, Progress, and the
    flow count the same reports; the split leaves the PRISMA count as it is."""
    world = tranexamic
    review = review_at(world, _attachments(world)[0] - 1)
    f = flow(review, "RCT", TXA_SCOPE)
    assert (f.reports_sought, f.reports_not_retrieved, f.reports_awaiting_assessment) == (4, 4, 0)
    # HARBOUR's CTIS entry has no DOI and an EU CT number ("2023-900101-11-00").
    harbour = world.record(TXA_TITLES["ctis_harbour"]).item_ref
    assert harbour in registry_records(review)
    assert f.members["reports_not_retrieved_registry"] == (harbour,)
    assert f.reports_not_retrieved_registry == 1
    at = _shown(review).index
    assert (
        at("Reports not retrieved: n = 4")
        < at("  Article, no full text attached: n = 3")
        < at("  Registry record, no article yet: n = 1")
    )


def test_a_report_with_a_pdf_attached_awaits_assessment_whether_or_not_full_text_is_open(
    tranexamic: ReviewWorld,
) -> None:
    """One report included at title and abstract, its PDF attached, full-text screening not open:
    it is retrieved and awaits assessment, and the others are not retrieved. Opening full text
    then changes no retrieval count; only decisions move reports on to assessed."""
    world = tranexamic
    first, *_, last = _attachments(world)
    opened = _opened(world, "full_text")
    assert last < opened

    one = flow(review_at(world, first), "RCT", TXA_SCOPE)
    assert (one.reports_sought, one.reports_not_retrieved, one.reports_assessed) == (4, 3, 0)
    assert one.reports_awaiting_assessment == 1
    assert one.members["reports_awaiting_assessment"] == (
        world.record(TXA_TITLES["harbour"]).item_ref,
    )
    assert all(c.holds for c in one.checks), [c for c in one.checks if not c.holds]
    at = _shown(review_at(world, first)).index
    assert (
        at("Reports not retrieved: n = 3")
        < at("  Article, no full text attached: n = 2")
        < at("  Registry record, no article yet: n = 1")
    )

    def retrieval(seq: int | None) -> tuple[int, int, int, int]:
        f = flow(review_at(world, seq), "RCT", TXA_SCOPE)
        assert all(c.holds for c in f.checks), [c for c in f.checks if not c.holds]
        return (
            f.reports_sought,
            f.reports_not_retrieved,
            f.reports_not_retrieved_registry,
            f.reports_assessed + f.reports_awaiting_assessment,
        )

    # Every full text attached: none not retrieved, before and after the stage opens, and once
    # every report is decided.
    assert retrieval(last) == retrieval(opened - 1) == retrieval(opened) == (4, 0, 0, 4)
    assert retrieval(None) == (4, 0, 0, 4)
    head = flow(review_at(world), "RCT", TXA_SCOPE)
    assert (head.reports_assessed, head.reports_awaiting_assessment) == (4, 0)


def test_the_retrieval_note_says_what_the_boxes_count(tranexamic: ReviewWorld) -> None:
    shown = " ".join(" ".join(_shown(review_at(tranexamic))).split())
    assert " ".join(RETRIEVAL_NOTE.split()) in shown
