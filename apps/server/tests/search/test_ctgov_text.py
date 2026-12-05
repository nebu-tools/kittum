import json

from kittum.core import find_quote
from kittum.gateway.testing import FakeTransport, PassThroughGateway
from kittum.search import CtgovSource, SearchPlan
from kittum.storage import MemoryStore

# The registry writes its text fields as markdown: brackets, asterisks, and angle brackets in a
# summary arrive with a backslash before them.
SUMMARY = (
    "Participants are randomised to mindfulness training \\[MT: Headspace\\] or to usual care"
    " \\[UC\\]. The primary outcome is abstinence at 6 months (\\>= 7 days, p \\< 0.05 \\*)."
)


def test_a_registry_summary_is_stored_as_people_read_it_and_quotes_match_it() -> None:
    url = (
        "https://clinicaltrials.gov/api/v2/studies?"
        "query.term=mindfulness%20AND%20smoking&pageSize=100&countTotal=true"
    )
    study = {
        "protocolSection": {
            "identificationModule": {
                "nctId": "NCT01234567",
                "briefTitle": "Mindfulness Training \\[MT\\] for Smoking Cessation",
            },
            "descriptionModule": {"briefSummary": SUMMARY},
        }
    }
    body = json.dumps({"totalCount": 1, "studies": [study]}).encode()
    source = CtgovSource(PassThroughGateway(FakeTransport({url: body})), MemoryStore())

    execution = source.run(
        SearchPlan(
            topic_id="smoking",
            source="ctgov",
            platform="ClinicalTrials.gov",
            strategy="mindfulness AND smoking",
        )
    )

    (record,) = execution.records
    assert record.title == "Mindfulness Training [MT] for Smoking Cessation"
    assert record.abstract is not None
    assert "\\" not in record.abstract
    assert record.abstract.endswith("(>= 7 days, p < 0.05 *).")
    # The quote a reader or the judge copies from the text on screen is found in the stored text,
    # at offsets that give the same words back.
    quote = "mindfulness training [MT: Headspace] or to usual care [UC]"
    (span,) = find_quote(quote, record.abstract)
    assert record.abstract[span.start : span.end] == quote


def test_code_spans_keep_backslashes_literal_while_outside_escapes_unescape() -> None:
    from kittum.search.ctgov import _plain

    assert _plain(r"`\[literal\]` and \[outside\]") == r"`\[literal\]` and [outside]"
    assert _plain(r"``code with ` and \[literal\]`` and \*end\*") == (
        r"``code with ` and \[literal\]`` and *end*"
    )
    assert _plain(r"\`\[escaped\]\`") == "`[escaped]`"
    assert _plain(r"unmatched ` backtick \[still unescaped\]") == (
        "unmatched ` backtick [still unescaped]"
    )
    assert _plain(r"\\`\[literal\]`") == r"\`\[literal\]`"
