"""RIS exports: every search undeduplicated, the deduplicated corpus, and each scope's lists.

Each entry carries the provider's record ID as `AN`, registry IDs and decisions as `N1` notes,
and Kittum's identities as custom tags (`C1` occurrence, `C2` report, `C3` study), so a reference
manager keeps them and a file traces back to the bundle. The search module's RIS import reads
these files back. RIS has no line breaks inside a field, so each field is written on one line
(a structured abstract's sections run on); the bundle's database keeps the exact text.
"""

import re
from typing import TYPE_CHECKING, Any

import pinakes

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kittum.core import Id
    from kittum.search import SourceRecord


_BREAK = re.compile(r"[ \t]*[\r\n]+[ \t]*")


def one_line(text: str) -> str:
    """A field value without line breaks, as RIS can carry it."""
    return _BREAK.sub(" ", text).strip()


def ris_entry(
    record: SourceRecord,
    *,
    registry: bool = False,
    report_id: Id | None = None,
    study_id: Id | None = None,
    notes: Iterable[str] = (),
) -> dict[str, Any]:
    source_fields: list[dict[str, str]] = [
        {"format": "ris", "name": "C1", "value": f"kittum:occurrence:{record.occurrence_id}"}
    ]
    if report_id is not None:
        source_fields.append({"format": "ris", "name": "C2", "value": f"kittum:report:{report_id}"})
    if study_id is not None:
        source_fields.append({"format": "ris", "name": "C3", "value": f"kittum:study:{study_id}"})
    note_lines = [*record.registry_ids, *notes]
    if record.pmid:
        note_lines.append(f"PMID: {record.pmid}")
    for line in note_lines:
        source_fields.append({"format": "ris", "name": "N1", "value": one_line(line)})

    custom: dict[str, Any] = {
        "accession-number": record.provider_record_id,
        "source-fields": source_fields,
    }
    out: dict[str, Any] = {
        "id": record.provider_record_id,
        "type": "dataset" if registry else "article-journal",
        "title": one_line(record.title),
        "custom": custom,
    }
    if record.authors:
        out["author"] = [{"literal": one_line(a)} for a in record.authors]
    if record.year is not None:
        out["issued"] = {"date-parts": [[record.year]]}
    if record.journal:
        out["container-title"] = one_line(record.journal)
    if record.doi:
        out["DOI"] = record.doi
    if record.abstract:
        out["abstract"] = one_line(record.abstract)
    if record.pmid:
        out["PMID"] = record.pmid
        out["URL"] = f"https://pubmed.ncbi.nlm.nih.gov/{record.pmid}/"
    return out


def ris_dumps(entries: Sequence[dict[str, Any]]) -> bytes:
    if not entries:
        return b""
    return pinakes.write(list(entries), "ris")["text"].encode("utf-8")
