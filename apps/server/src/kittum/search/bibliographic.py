"""Parsers for bibliographic database exports: RIS, PubMed's MEDLINE format (NBIB), Web of Science
(plain text and tab-delimited), BibTeX, CSL-JSON (all via Pinakes), Scopus CSV, and a team's own
list of records as CSV or XLSX.

Every parser takes the decoded file and returns `SourceRecord`s in file order, with the
database's own accession (PMID, Scopus EID, Web of Science UT) as the provider record ID. A file
that is not in the format it was imported as is an error, never an empty search.
"""

import csv
import io
import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import pinakes

from kittum.core import new_id
from kittum.search.models import SourceRecord

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

NCT_PATTERN = re.compile(r"(?i)\b(NCT\d{8})\b")
EUDRACT_PATTERN = re.compile(r"\b(\d{4}-\d{6}-\d{2}(?:-\d{2})?)\b")
YEAR_PATTERN = re.compile(r"\b(1[89]\d\d|20\d\d)\b")


def registry_ids(*texts: str | None) -> tuple[str, ...]:
    """NCT and EudraCT numbers named anywhere in `texts`, in order, without repeats."""
    combined = " ".join(t for t in texts if t)
    found = [n.upper() for n in NCT_PATTERN.findall(combined)]
    found += EUDRACT_PATTERN.findall(combined)
    return tuple(dict.fromkeys(found))


def parse_year(text: object) -> int | None:
    if text is None:
        return None
    if isinstance(text, (date, datetime)):
        return text.year
    m = YEAR_PATTERN.search(str(text))
    return int(m.group(1)) if m else None


_DOI_PREFIX = re.compile(r"^\s*(?:https?://)?(?:(?:dx\.|www\.)?doi\.org/|doi:\s*)", re.I)


def bare_doi(value: str | None) -> str | None:
    """A DOI without a resolver prefix (`https://doi.org/`, `doi:`), in the case the file gives;
    comparisons go through `canonical_doi`."""
    if not value:
        return None
    return _DOI_PREFIX.sub("", value).strip() or None


def _record(
    *,
    source: str,
    provider_record_id: str,
    ordinal: int,
    title: str,
    abstract: str | None,
    authors: Iterable[str],
    year: int | None,
    journal: str | None,
    doi: str | None,
    pmid: str | None,
    publication_types: Iterable[str],
    raw_hash: str,
    pmcid: str | None = None,
    extra_registry_text: Iterable[str] = (),
) -> SourceRecord:
    return SourceRecord(
        occurrence_id=new_id(),
        source=source,
        provider_record_id=provider_record_id,
        ordinal=ordinal,
        title=title,
        abstract=abstract or None,
        authors=tuple(a for a in authors if a),
        year=year,
        journal=journal or None,
        doi=bare_doi(doi),
        pmid=pmid or None,
        pmcid=pmcid or None,
        registry_ids=registry_ids(title, abstract, *extra_registry_text),
        publication_types=tuple(dict.fromkeys(t for t in publication_types if t)),
        raw_hash=raw_hash,
    )


def format_csl_author(author: Mapping[str, Any]) -> str:
    """Format a CSL-JSON name object as a single display string."""
    literal = author.get("literal")
    if isinstance(literal, str) and literal.strip():
        return literal.strip()
    family_parts = [
        str(author[k]).strip() for k in ("non-dropping-particle", "family") if author.get(k)
    ]
    family = " ".join(p for p in family_parts if p)
    if suffix := author.get("suffix"):
        family = f"{family} {str(suffix).strip()}".strip()
    given_parts = [str(author[k]).strip() for k in ("given", "dropping-particle") if author.get(k)]
    given = " ".join(p for p in given_parts if p)
    if family and given:
        return f"{family}, {given}"
    return family or given


def csl_year(item: Mapping[str, Any]) -> int | None:
    """Extract a 4-digit publication year from a CSL-JSON `issued` date."""
    issued = item.get("issued")
    if not isinstance(issued, Mapping):
        return None
    date_parts = issued.get("date-parts")
    if (
        isinstance(date_parts, list)
        and date_parts
        and isinstance(date_parts[0], list)
        and date_parts[0]
    ):
        year = parse_year(date_parts[0][0])
        if year is not None:
            return year
    return parse_year(issued.get("raw") or issued.get("literal"))


def source_fields(item: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    custom = item.get("custom")
    if not isinstance(custom, Mapping):
        return []
    fields = custom.get("source-fields")
    if not isinstance(fields, list):
        return []
    return [f for f in fields if isinstance(f, Mapping)]


def csl_to_source_record(
    item: Mapping[str, Any],
    *,
    ordinal: int,
    raw_hash: str,
    source: str,
    provider_record_id: str | None = None,
    default_pub_types: tuple[str, ...] = (),
    extra_registry_text: Iterable[str] = (),
    include_database_as_journal: bool = False,
) -> SourceRecord:
    """Convert a Pinakes CSL-JSON reference dict into a Kittum `SourceRecord`."""
    custom = item.get("custom") if isinstance(item.get("custom"), Mapping) else {}
    accession = custom.get("accession-number") if isinstance(custom, Mapping) else None
    doi = item.get("DOI") if isinstance(item.get("DOI"), str) else None
    pmid = item.get("PMID") if isinstance(item.get("PMID"), str) else None
    pmcid = item.get("PMCID") if isinstance(item.get("PMCID"), str) else None
    item_id = item.get("id") if isinstance(item.get("id"), str) else None

    resolved_id = (
        provider_record_id
        or (str(accession).strip() if accession else None)
        or (item_id.strip() if item_id else None)
        or pmid
        or doi
        or f"{source}-{ordinal}"
    )

    raw_authors = item.get("author")
    authors = (
        [format_csl_author(a) for a in raw_authors if isinstance(a, Mapping)]
        if isinstance(raw_authors, list)
        else []
    )

    journal = item.get("container-title") or item.get("container-title-short")
    if not journal and include_database_as_journal and isinstance(custom, Mapping):
        journal = custom.get("database")

    pub_types_raw = custom.get("publication-type") if isinstance(custom, Mapping) else None
    if isinstance(pub_types_raw, list) and pub_types_raw:
        pub_types: list[str] = [str(t).strip() for t in pub_types_raw if str(t).strip()]
    elif default_pub_types:
        pub_types = list(default_pub_types)
    else:
        csl_type = item.get("type")
        pub_types = [str(csl_type)] if isinstance(csl_type, str) and csl_type else []

    note = item.get("note") if isinstance(item.get("note"), str) else None
    extra_texts = list(extra_registry_text)
    if note:
        extra_texts.append(note)
    extra_texts.append(resolved_id)

    return _record(
        source=source,
        provider_record_id=resolved_id,
        ordinal=ordinal,
        title=str(item.get("title") or "").strip(),
        abstract=str(item["abstract"]).strip() if item.get("abstract") else None,
        authors=authors,
        year=csl_year(item),
        journal=str(journal).strip() if journal else None,
        doi=doi,
        pmid=pmid,
        pmcid=pmcid,
        publication_types=pub_types,
        raw_hash=raw_hash,
        extra_registry_text=extra_texts,
    )


def _check_pinakes_errors(
    result: Mapping[str, Any],
    *,
    format_label: str,
    text: str,
    reject_codes: frozenset[str] = frozenset(),
) -> list[Mapping[str, Any]]:
    diagnostics = result.get("diagnostics") or []
    for diag in diagnostics:
        code = diag.get("code", "")
        severity = diag.get("severity", "")
        if severity == "error" or code in reject_codes:
            msg = diag.get("message") or f"invalid {format_label} input"
            raise ValueError(f"{format_label}: {msg}")
    refs = result.get("references") or []
    if not refs and text.strip():
        raise ValueError(f"{format_label}: input has no readable records")
    return refs


def parse_nbib(text: str, raw_hash: str, source: str) -> list[SourceRecord]:
    """PubMed MEDLINE format (.nbib): one record per PMID, parsed via Pinakes."""
    if not text.strip():
        return []
    result = pinakes.read(text, "medline")
    refs = _check_pinakes_errors(
        result,
        format_label="NBIB",
        text=text,
        reject_codes=frozenset({"medline.bad-line", "medline.no-pmid"}),
    )
    records: list[SourceRecord] = []
    for ordinal, item in enumerate(refs):
        pmid = str(item.get("PMID") or item.get("id") or "").strip()
        if not pmid.isdigit():
            raise ValueError(f"NBIB record {ordinal + 1} has PMID {pmid!r}, not a number")
        si_values = [
            str(f.get("value", ""))
            for f in source_fields(item)
            if f.get("name") == "SI" and f.get("value")
        ]
        records.append(
            csl_to_source_record(
                item,
                ordinal=ordinal,
                raw_hash=raw_hash,
                source=source,
                provider_record_id=pmid,
                extra_registry_text=si_values,
            )
        )
    return records


def parse_wos(text: str, raw_hash: str, source: str) -> list[SourceRecord]:
    """Web of Science, plain text ("FN Clarivate ...") or tab-delimited (a header of field tags),
    parsed via Pinakes."""
    first = text.lstrip().split("\n", 1)[0]
    if first.startswith("FN "):
        fmt = "wos"
        reject_codes = frozenset({"wos.missing-ef", "wos.missing-er", "wos.bad-line", "wos.no-ut"})
    elif "\t" in first and {"UT", "TI"} <= {c.strip() for c in first.split("\t")}:
        fmt = "wos-tab"
        reject_codes = frozenset({"wos.bad-line", "wos.no-ut"})
    else:
        raise ValueError(
            "not a Web of Science export: a plain-text file starts with FN, and a tab-delimited "
            "file starts with a header of field tags that has UT and TI"
        )
    result = pinakes.read(text, fmt)
    refs = _check_pinakes_errors(
        result, format_label="Web of Science", text=text, reject_codes=reject_codes
    )
    records: list[SourceRecord] = []
    for ordinal, item in enumerate(refs):
        custom = item.get("custom")
        accession = (
            str(custom.get("accession-number") or "").strip() if isinstance(custom, Mapping) else ""
        )
        title = str(item.get("title") or "").strip()
        if not accession:
            raise ValueError(f"Web of Science record {ordinal + 1} has no accession number (UT)")
        if not title:
            raise ValueError(f"Web of Science record {accession} has no title (TI)")
        records.append(
            csl_to_source_record(
                item,
                ordinal=ordinal,
                raw_hash=raw_hash,
                source=source,
                provider_record_id=accession,
            )
        )
    return records


def parse_bibtex(text: str, raw_hash: str, source: str) -> list[SourceRecord]:
    """BibTeX / BibLaTeX (.bib) export, parsed via Pinakes."""
    if not text.strip():
        return []
    result = pinakes.read(text, "bibtex")
    refs = _check_pinakes_errors(result, format_label="BibTeX", text=text)
    return [
        csl_to_source_record(item, ordinal=ordinal, raw_hash=raw_hash, source=source)
        for ordinal, item in enumerate(refs)
    ]


def parse_csl_json(text: str, raw_hash: str, source: str) -> list[SourceRecord]:
    """CSL-JSON (.json) export, parsed via Pinakes."""
    if not text.strip():
        return []
    result = pinakes.read(text, "csl-json")
    refs = _check_pinakes_errors(result, format_label="CSL-JSON", text=text)
    return [
        csl_to_source_record(item, ordinal=ordinal, raw_hash=raw_hash, source=source)
        for ordinal, item in enumerate(refs)
    ]


# A table of records, as a CSV or a spreadsheet's first sheet. The first non-empty row names the
# columns; names are matched without case, spaces, or punctuation.
def _column_key(name: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").casefold())


_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "articletitle", "documenttitle", "primarytitle", "ti"),
    "abstract": ("abstract", "ab", "summary"),
    "doi": ("doi", "di", "digitalobjectidentifier"),
    "pmid": ("pmid", "pubmedid", "pubmed", "pm"),
    "authors": ("authors", "author", "authorss", "au", "authornames"),
    "journal": (
        "journal",
        "journaltitle",
        "sourcetitle",
        "source",
        "publication",
        "jt",
        "so",
    ),
    "year": ("year", "publicationyear", "py", "pubyear", "date", "publicationdate", "dp"),
    "types": ("publicationtype", "publicationtypes", "documenttype", "type", "pt", "dt"),
    "id": ("id", "recordid", "accessionnumber", "refid", "eid", "ut"),
}


def _columns(header: Sequence[object]) -> dict[str, int]:
    """Each known field's column: the first header that is one of its names."""
    keys = [_column_key(h) for h in header]
    found: dict[str, int] = {}
    for field, names in _ALIASES.items():
        for name in names:
            if name in keys:
                found[field] = keys.index(name)
                break
    return found


# "Smith J, Doe AB" (Vancouver style) splits on commas; "Smith, John" is one author.
_VANCOUVER = re.compile(r"^[^,]+ [A-Z][A-Z.\-]*(?:, [^,]+ [A-Z][A-Z.\-]*)+$")


def split_authors(cell: str | None) -> list[str]:
    if not cell or cell.strip().startswith("[No author"):
        return []
    text = cell.strip()
    if ";" in text or "\n" in text:
        parts = re.split(r"[;\n]", text)
    elif _VANCOUVER.match(text):
        parts = text.split(",")
    else:
        parts = [text]
    return [p.strip() for p in parts if p.strip()]


def _cell(row: Sequence[object], index: int | None) -> str | None:
    if index is None or index >= len(row):
        return None
    value = row[index]
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def _rows(reader: Iterable[Sequence[object]]) -> list[list[object]]:
    try:
        rows = [list(r) for r in reader if any(str(c or "").strip() for c in r)]
    except csv.Error as exc:
        raise ValueError(f"the file is malformed: {exc}") from exc
    if not rows:
        raise ValueError("the file has no header row")
    return rows


def parse_record_rows(
    rows: Sequence[Sequence[object]], raw_hash: str, source: str
) -> list[SourceRecord]:
    """A team's list of records: a Title column, and optionally Abstract, DOI, PMID, Authors,
    Journal, Year, Publication type, and an ID, under common names."""
    # The header is the first row with a title column; rows above it (a sheet's own title, a
    # note) are not records.
    start = next((i for i, row in enumerate(rows[:10]) if "title" in _columns(row)), None)
    if start is None:
        named = ", ".join(str(h) for h in rows[0] if str(h or "").strip())
        raise ValueError(f"the list needs a Title column; its first row is {named}")
    header, body = rows[start], rows[start + 1 :]
    cols = _columns(header)
    records = []
    for ordinal, row in enumerate(body):
        title = _cell(row, cols.get("title"))
        if not title:
            raise ValueError(f"row {start + ordinal + 2} has no title")
        doi = _cell(row, cols.get("doi"))
        pmid = _cell(row, cols.get("pmid"))
        if pmid and not pmid.isdigit():
            raise ValueError(f"row {start + ordinal + 2} has PMID {pmid!r}, not a number")
        year_cell = row[cols["year"]] if "year" in cols and cols["year"] < len(row) else None
        provider_id = _cell(row, cols.get("id")) or bare_doi(doi) or pmid
        records.append(
            _record(
                source=source,
                provider_record_id=provider_id or f"{source}-{ordinal + 1}",
                ordinal=ordinal,
                title=title,
                abstract=_cell(row, cols.get("abstract")),
                authors=split_authors(_cell(row, cols.get("authors"))),
                year=parse_year(year_cell),
                journal=_cell(row, cols.get("journal")),
                doi=doi,
                pmid=pmid,
                publication_types=[
                    t.strip() for t in (_cell(row, cols.get("types")) or "").split(";")
                ],
                raw_hash=raw_hash,
            )
        )
    return records


def parse_records_csv(text: str, raw_hash: str, source: str) -> list[SourceRecord]:
    """A list of records saved as CSV, with commas, semicolons (as Excel saves CSV in many
    locales), or tabs between fields."""
    first = text.split("\n", 1)[0]
    delimiter = max((",", ";", "\t"), key=first.count)
    return parse_record_rows(
        _rows(csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)), raw_hash, source
    )


def parse_records_xlsx(data: bytes, raw_hash: str, source: str) -> list[SourceRecord]:
    """A list of records in the first sheet of an Excel workbook."""
    from zipfile import BadZipFile

    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (BadZipFile, KeyError, OSError) as exc:
        raise ValueError(f"not an Excel workbook (.xlsx): {exc}") from exc
    try:
        sheet = workbook.worksheets[0]
        rows = _rows(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    return parse_record_rows(rows, raw_hash, source)


# Scopus's CSV export (https://service.elsevier.com/app/answers/detail/a_id/11236/supporthub/
# scopus/): a header of field names, a UTF-8 byte order mark, one row per document, and the EID
# (the Scopus accession, "2-s2.0-...") in the EID column. Newer exports separate authors with
# "; ", older ones with ", ".
_SCOPUS_NO_ABSTRACT = "[No abstract available]"


def parse_scopus_csv(text: str, raw_hash: str, source: str) -> list[SourceRecord]:
    """Scopus CSV export: one record per EID."""
    rows = _rows(csv.reader(io.StringIO(text), strict=True))
    header, *body = rows
    keys = [str(h).strip() for h in header]
    if "EID" not in keys or "Title" not in keys:
        raise ValueError("not a Scopus CSV export: the header needs EID and Title columns")
    col = {k: i for i, k in enumerate(keys)}
    records = []
    for ordinal, row in enumerate(body):
        if len(row) != len(keys):
            raise ValueError(
                f"Scopus record {ordinal + 1} has {len(row)} fields; the header has {len(keys)}"
            )

        def get(name: str, row: Sequence[object] = row) -> str | None:
            return _cell(row, col.get(name))

        eid = get("EID")
        title = get("Title")
        if not eid or not title:
            raise ValueError(f"Scopus record {ordinal + 1} has no EID or no title")
        abstract = get("Abstract")
        authors_cell = get("Authors") or ""
        authors = (
            split_authors(authors_cell)
            if ";" in authors_cell
            else [a.strip() for a in authors_cell.split(",")]
        )
        if authors_cell.startswith("[No author"):
            authors = []
        records.append(
            _record(
                source=source,
                provider_record_id=eid,
                ordinal=ordinal,
                title=title,
                abstract=None if abstract == _SCOPUS_NO_ABSTRACT else abstract,
                authors=authors,
                year=parse_year(get("Year")),
                journal=get("Source title"),
                doi=get("DOI"),
                pmid=get("PubMed ID"),
                publication_types=[get("Document Type") or ""],
                raw_hash=raw_hash,
            )
        )
    return records
