"""The judge's filter on real model answers for the demo review, against the screeners' decisions.

`fixtures/demo_gold.json` holds the demo's 30 title and abstract items, what both screeners
decided for each (the end-to-end test's plan), and two models' recorded answers. A `not_met` is
correct if it is on the criterion the screeners excluded on. A verified `not_met` on a record they
passed, or on another criterion, is an exclusion they contradict.
"""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from kittum.judge import JUDGE_V2, CriterionVerdict, JudgeConfig, ScreeningItem, judge
from kittum.models.testing import RecordedBackend
from kittum.protocol import Criterion

GOLD = json.loads((Path(__file__).parent / "fixtures" / "demo_gold.json").read_text())
PROTOCOL = yaml.safe_load((Path(__file__).parents[4] / GOLD["protocol"]).read_text())
(TOPIC,) = (t for t in PROTOCOL["search_topics"] if t["id"] == GOLD["scope"])
CRITERIA = tuple(Criterion.model_validate(c) for c in TOPIC["criteria"])
# judge.v2: the recorded answers are the models' answers to the judge.v2 prompt.
CONFIG = JudgeConfig(id="gold", model_id="gold", prompt_version=JUDGE_V2)
GLM, QWEN = "glm-5.3-flash", "qwen3.5:4b"


def _record(prefix: str) -> dict[str, Any]:
    (record,) = (r for r in GOLD["records"] if r["title"].startswith(prefix))
    return record


def _title(prefix: str) -> str:
    return _record(prefix)["title"]


TRANSDERMAL = _title("Transdermal nicotine for active ulcerative colitis")
COHORT = _title("Use of nicotine replacement therapy and quit success")
COMBACAL = _title("Community-Based Chronic Disease Care in Rural Lesotho")

# Verified exclusions: (criterion, title). Before the negation and design checks read the
# criterion, the filter verified none of GLM's and only qwen's POP quote "did not smoke tobacco".
VERIFIED = {
    GLM: {("POP", TRANSDERMAL), ("DESIGN", COHORT)},
    QWEN: {("POP", TRANSDERMAL), ("DESIGN", COHORT)},
}
# Correct not_met readings the filter still turns unclear, and why. A quote that names another
# intervention ("received varenicline") does not show that no arm got NRT, so it stays unclear.
STILL_UNCLEAR = {
    GLM: {
        # "This ComBaCaL cohort study": the record also says that "nested trials" will follow,
        # and a record that names the required design anywhere is not read.
        ("DESIGN", COMBACAL, "polarity"),
        ("INT", _title("Electronic Nicotine-Delivery Systems"), "language_unverifiable"),
        ("INT", _title("Varenicline versus placebo for smoking cessation"), "polarity"),
    },
    QWEN: {
        ("POP", _title("Assessing acute nicotine impact"), "no_quote"),
        ("DESIGN", _title("Co-action and changes in alcohol use"), "no_quote"),
        ("DESIGN", _title("Economic Evaluation of Enhanced vs Standard"), "no_quote"),
    },
}

# not_met readings on a record the screeners passed, or on a criterion they did not name.
OTHER = {
    GLM: {
        # The sentence names the design the criterion requires: "In a randomized
        # double-blinded prospective cross-sectional study".
        ("DESIGN", _title("Assessing acute nicotine impact"), "polarity"),
        # One arm got varenicline with an NRT patch.
        ("INT", _title("Economic Evaluation of Enhanced vs Standard"), "language_unverifiable"),
        # The trial behind the study also had a nicotine patch arm.
        ("INT", _title("Genetic Prediction of Smoking Cessation"), "polarity"),
    },
    QWEN: {
        ("POP", _title("Community health worker-led"), "no_quote"),
        ("DESIGN", _title("Assessing acute nicotine impact"), "no_quote"),
        ("INT", _title("Smoking Cessation Pharmacotherapy Efficacy"), "language_unverifiable"),
    },
}


def _readings(
    record: dict[str, Any], model: str, title: str | None = None, text: str | None = None
) -> tuple[CriterionVerdict, ...]:
    item = ScreeningItem(
        item_ref="gold",
        stage="title_abstract",
        title=record["title"] if title is None else title,
        text=record["text"] if text is None else text,
    )
    backend = RecordedBackend(default=record["answers"][model])
    return judge(item, GOLD["scope"], CRITERIA, CONFIG, backend).criteria


@pytest.mark.parametrize("model", [GLM, QWEN])
def test_verified_exclusions_on_real_answers_are_the_screeners_own(model: str) -> None:
    verified, unclear, other = set(), set(), []
    for record in GOLD["records"]:
        for c in _readings(record, model):
            if (c.downgraded_from or c.status) != "not_met":
                continue
            if c.status == "not_met":
                assert c.quote_verified
                # None on a record the screeners passed, none on another criterion than theirs.
                assert record["reviewers"] == c.criterion_id, (record["title"], c)
                verified.add((c.criterion_id, record["title"]))
            elif record["reviewers"] == c.criterion_id:
                unclear.add((c.criterion_id, record["title"], c.failed_check))
            else:
                other.append((c.criterion_id, record["title"], c.failed_check))

    assert verified == VERIFIED[model]
    assert unclear == STILL_UNCLEAR[model]
    # Recall of correct not_met readings: 2 of 5 for GLM (was 0), 2 of 5 for qwen (was 1).
    assert (len(verified), len(verified) + len(unclear)) == {GLM: (2, 5), QWEN: (2, 5)}[model]
    # Readings the screeners contradict, or on a criterion they did not name, all stay unclear.
    assert set(other) == OTHER[model]


# The same real records, edited so that the quote, still verbatim, no longer shows what the model
# claims: (title, text to replace, replacement, the check that must now fail).
EDITS = [
    # The negation now says who was left out, not who took part.
    (TRANSDERMAL, "We enrolled 64 adults", "We excluded 64 adults", "negation"),
    # The sentence also enrolled smokers: the quote is about one cohort only.
    (
        TRANSDERMAL,
        "who did not smoke tobacco.",
        "who did not smoke tobacco and 58 adults who smoke tobacco.",
        "negation",
    ),
    # The negation is about smoking history, not about smoking now.
    (
        TRANSDERMAL,
        "who did not smoke tobacco.",
        "who did not smoke tobacco before age 18.",
        "negation",
    ),
    # The cohort is part of a randomised trial: the sentence names the required design too.
    (COHORT, "cohort study", "cohort study in a randomised trial", "polarity"),
    # Another sentence of the record says it is randomised.
    (COHORT, "We followed", "Within a randomised trial, we followed", "polarity"),
    # A negation outside the quote reverses it.
    (COHORT, ": a prospective", ": not a prospective", "negation"),
]


@pytest.mark.parametrize(
    ("model", "criterion", "title", "old", "new", "check"),
    [
        pytest.param(model, criterion, title, old, new, check, id=f"{model}-{new}")
        for model, exclusions in VERIFIED.items()
        for criterion, title in sorted(exclusions)
        for edited, old, new, check in EDITS
        if edited == title
    ],
)
def test_an_edit_that_changes_what_the_quote_shows_turns_it_unclear(
    model: str, criterion: str, title: str, old: str, new: str, check: str
) -> None:
    record = _record(title)
    assert (old in record["title"]) != (old in record["text"])
    (c,) = (
        c
        for c in _readings(
            record,
            model,
            title=record["title"].replace(old, new, 1),
            text=record["text"].replace(old, new, 1),
        )
        if c.criterion_id == criterion
    )
    assert c.quote_verified  # the quote is still in the record, but no longer excludes
    assert (c.status, c.downgraded_from, c.failed_check) == ("unclear", "not_met", check)


# Additional realistic nicotine-replacement screening cases for the criterion-aware off-criterion
# check: legitimate not_met readings that previously hit off_criterion (and now verify), plus
# off-criterion and adversarial readings on the same protocol that must stay unclear.


def _judge_nrt(
    title: str,
    text: str,
    criterion_id: str,
    quote: str,
    *,
    stage: str = "title_abstract",
) -> CriterionVerdict:
    item = ScreeningItem(
        item_ref="gold-ext",
        stage=stage,  # ty: ignore[invalid-argument-type]
        title=title,
        text=text,
    )
    applicable_ids = [
        c.id for c in CRITERIA if stage in c.decidable_at and GOLD["scope"] in c.applies_to
    ]
    payload = {
        cid: (
            {"quote": quote, "rationale": "Contradicts the criterion.", "status": "not_met"}
            if cid == criterion_id
            else {"quote": "", "rationale": "Not reported.", "status": "unclear"}
        )
        for cid in applicable_ids
    }
    verdict = judge(
        item, GOLD["scope"], CRITERIA, CONFIG, RecordedBackend(default=json.dumps(payload))
    )
    return next(c for c in verdict.criteria if c.criterion_id == criterion_id)


EXTENDED_VERIFIED: list[tuple[str, str, str, str, str]] = [
    # POP: inflected smoking verbs and agent nouns in English and German.
    (
        "POP",
        "title_abstract",
        "Transdermal nicotine for ulcerative colitis in never-smokers",
        "METHODS: We enrolled 64 adults with active ulcerative colitis who never smoked.",
        "adults with active ulcerative colitis who never smoked",
    ),
    (
        "POP",
        "title_abstract",
        "Nicotine patch in healthy volunteers",
        "METHODS: We enrolled 48 adults who were not smoking.",
        "adults who were not smoking",
    ),
    (
        "POP",
        "title_abstract",
        "Nicotine gum and cognitive performance",
        "METHODS: Participants were adults who were not smokers.",
        "adults who were not smokers",
    ),
    (
        "POP",
        "title_abstract",
        "Nikotinpflaster bei Colitis ulcerosa",
        "METHODEN: Eingeschlossen wurden Erwachsene mit Colitis, die nicht rauchten.",
        "Erwachsene mit Colitis, die nicht rauchten",
    ),
    # DESIGN: unambiguous non-RCT designs not listed in DESIGN.keywords, "In this ..." framing,
    # and direct negation of the required design.
    (
        "DESIGN",
        "title_abstract",
        "Nicotine replacement therapy prescribing in primary care",
        "METHODS: This was a retrospective study of 1,420 adult smokers in primary care.",
        "a retrospective study",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Experiences of nicotine patch use among adult smokers",
        "METHODS: We conducted a qualitative study with 32 adult smokers.",
        "a qualitative study",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Nicotine lozenge toxicity after accidental overdose",
        "METHODS: This was a case report of an adult smoker presenting to emergency care.",
        "a case report",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Adverse skin reactions to transdermal nicotine patches",
        "METHODS: This was a case series of 14 adult smokers.",
        "a case series",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Nicotine replacement therapy for smoking cessation: a meta-analysis",
        "METHODS: We pooled data from published studies of adult smokers using nicotine patches.",
        "a meta-analysis",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Cost-effectiveness of subsidised nicotine patches",
        "METHODS: This was an economic evaluation of national nicotine patch subsidies.",
        "an economic evaluation",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Open-label nicotine inhaler adherence in hospital outpatients",
        "METHODS: This was a single-arm study of 85 adult smokers.",
        "a single-arm study",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Over-the-counter nicotine patch use in community pharmacies",
        "METHODS: This was a non-randomized study of 310 adult smokers.",
        "a non-randomized study",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Nicotine replacement therapy and quit rates in community clinics",
        "METHODS: In this prospective cohort study, we followed 1,800 adult smokers for one year.",
        "In this prospective cohort study",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Community smoking cessation service evaluation",
        "METHODS: This study was not a randomized controlled trial.",
        "not a randomized controlled trial",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Community nicotine patch distribution programme",
        "METHODS: Participants were not randomised.",
        "Participants were not randomised",
    ),
    # FOLLOWUP (full_text): inflected reporting verb ("reported" vs "Reports").
    (
        "FOLLOWUP",
        "full_text",
        "Short-term nicotine gum trial in primary care",
        "RESULTS: Smoking status was not reported.",
        "Smoking status was not reported",
    ),
]


@pytest.mark.parametrize(
    ("criterion_id", "stage", "title", "text", "quote"),
    EXTENDED_VERIFIED,
    ids=[f"{cid}-{quote}" for cid, _, _, _, quote in EXTENDED_VERIFIED],
)
def test_extended_gold_correct_not_met_readings_verify(
    criterion_id: str, stage: str, title: str, text: str, quote: str
) -> None:
    c = _judge_nrt(title, text, criterion_id, quote, stage=stage)
    assert (c.status, c.downgraded_from, c.failed_check, c.quote_verified) == (
        "not_met",
        None,
        None,
        True,
    )


EXTENDED_UNCLEAR: list[tuple[str, str, str, str, str, str]] = [
    # Wrong criterion's fact quoted.
    (
        "POP",
        "title_abstract",
        "Nicotine patch in community clinics: a prospective cohort study",
        "METHODS: This was a prospective cohort study of 300 adult smokers.",
        "a prospective cohort study",
        "off_criterion",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Transdermal nicotine for ulcerative colitis",
        "METHODS: We enrolled 64 adults who did not smoke tobacco.",
        "adults who did not smoke tobacco",
        "off_criterion",
    ),
    # Irrelevant background or generic modifier negation on DESIGN.
    (
        "DESIGN",
        "title_abstract",
        "Nicotine patch in hypertensive smokers",
        "METHODS: We enrolled smokers whose blood pressure was not controlled.",
        "was not controlled",
        "off_criterion",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Pilot nicotine patch intervention",
        "METHODS: This was a pilot study of 40 adult smokers.",
        "a pilot study",
        "off_criterion",
    ),
    # Value contradiction on POP without a key term (still left to humans).
    (
        "POP",
        "title_abstract",
        "Nicotine gum in young adults",
        "METHODS: We enrolled 20 healthy young individuals.",
        "healthy young individuals",
        "off_criterion",
    ),
    # Non-RCT design in a record that also mentions randomization.
    (
        "DESIGN",
        "title_abstract",
        "Retrospective analysis of smoking cessation",
        "METHODS: This was a retrospective study of participants randomized in an earlier trial.",
        "a retrospective study",
        "polarity",
    ),
    (
        "DESIGN",
        "title_abstract",
        "Economic evaluation of smoking cessation",
        "METHODS: This was an economic evaluation. Participants were randomly assigned to patches.",
        "an economic evaluation",
        "polarity",
    ),
    # Other design is about another study, not the record's own.
    (
        "DESIGN",
        "title_abstract",
        "Nicotine patch for smoking cessation",
        "METHODS: Unlike an earlier retrospective study, we enrolled 200 adult smokers.",
        "an earlier retrospective study",
        "polarity",
    ),
    # Negated other design says nothing about whether the study is an RCT.
    (
        "DESIGN",
        "title_abstract",
        "Nicotine patch for smoking cessation",
        "METHODS: This was not a retrospective study.",
        "not a retrospective study",
        "polarity",
    ),
    # Qualified or excluded negation on an inflected POP verb must still downgrade.
    (
        "POP",
        "title_abstract",
        "Nicotine patch for smoking cessation",
        "METHODS: We enrolled adults who never smoked before age 18.",
        "adults who never smoked before age 18",
        "negation",
    ),
    (
        "POP",
        "title_abstract",
        "Nicotine patch for smoking cessation",
        "METHODS: We excluded adults who never smoked.",
        "adults who never smoked",
        "negation",
    ),
    (
        "POP",
        "title_abstract",
        "Nicotine patch for smoking cessation",
        "METHODS: We enrolled adults who never smoked and adults who smoke tobacco.",
        "adults who never smoked",
        "negation",
    ),
]


@pytest.mark.parametrize(
    ("criterion_id", "stage", "title", "text", "quote", "check"),
    EXTENDED_UNCLEAR,
    ids=[f"{cid}-{check}-{quote}" for cid, _, _, _, quote, check in EXTENDED_UNCLEAR],
)
def test_extended_gold_off_criterion_and_adversarial_readings_stay_unclear(
    criterion_id: str, stage: str, title: str, text: str, quote: str, check: str
) -> None:
    c = _judge_nrt(title, text, criterion_id, quote, stage=stage)
    assert c.quote_verified
    assert (c.status, c.downgraded_from, c.failed_check) == ("unclear", "not_met", check)
