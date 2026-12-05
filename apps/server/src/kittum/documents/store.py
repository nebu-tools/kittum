"""Rows for documents, layers, anchors, and anchor mappings.

Every function takes the caller's transaction. Bytes go to the artifact store before a row
references them. PDF parsing, anchoring, re-anchoring, and page rendering come from `janus-pdf`.
"""

from collections import OrderedDict
from typing import TYPE_CHECKING, Any, cast

from janus_pdf.document import (
    RESOLVE_VERSION,
    Box,
    CellRef,
    DifferentDocument,
    Line,
    NotAPdf,
    Page,
    PageAgreement,
    Parser,
    ParserRecipe,
    RawLayer,
    Table,
    TableCell,
    TextQuote,
    UnreadablePdf,
    Word,
    page_count,
    recipe_hash,
    render_png,
)
from janus_pdf.document import Anchor as JanusAnchor
from janus_pdf.document import Layer as JanusLayer
from janus_pdf.document import Span as JanusSpan
from janus_pdf.document import compare_layers as janus_compare_layers
from janus_pdf.document import make_anchor as janus_make_anchor
from janus_pdf.document import page_words as janus_page_words
from janus_pdf.document import resolve as janus_resolve
from janus_pdf.document.model import ResolutionStatus
from janus_pdf.document.render import MAX_SCALE, MIN_SCALE, RENDERER
from psycopg.types.json import Jsonb

from kittum.core import (
    Id,
    KittumError,
    NotFoundError,
    Record,
    Sha256,
    Span,
    canonical_json,
    new_id,
    sha256_hex,
)

if TYPE_CHECKING:
    from kittum.db import Tx
    from kittum.storage import ArtifactStore


class Document(Record):
    id: Id
    artifact_hash: Sha256
    media_type: str
    page_count: int | None = None


class Layer(Record):
    id: Id
    document_id: Id
    document_hash: Sha256
    recipe: ParserRecipe
    recipe_hash: Sha256
    output_hash: Sha256  # SHA-256 of the stored layer JSON, which is also its artifact hash
    text: str
    words: tuple[Word, ...]
    cells: tuple[TableCell, ...] = ()
    lines: tuple[Line, ...] = ()
    pages: tuple[Page, ...] = ()
    tables: tuple[Table, ...] = ()

    def to_janus(self) -> JanusLayer:
        """This layer as a content-addressed `janus_pdf.Layer`."""
        jid = sha256_hex(f"{self.document_hash}:{self.recipe_hash}:{self.output_hash}".encode())
        return JanusLayer(
            id=jid,
            document_hash=self.document_hash,
            recipe=self.recipe,
            text=self.text,
            words=self.words,
            cells=self.cells,
            lines=self.lines,
            pages=self.pages,
            tables=self.tables,
        )


class Anchor(Record):
    id: Id
    layer_id: Id
    document_id: Id
    quote: TextQuote
    text_hash: Sha256  # SHA-256 of the exact quote, UTF-8
    start: int
    end: int
    boxes: tuple[Box, ...]  # one per printed line the quote touches
    cells: tuple[CellRef, ...] = ()


class Resolution(Record):
    status: ResolutionStatus
    anchor: Anchor | None
    method: str  # "same_layer", "quote", "quote_in_region", "fuzzy", "none"
    method_version: str
    alternatives: tuple[Anchor, ...] = ()  # every match, when the status is "ambiguous"


def _document(row: dict[str, Any]) -> Document:
    return Document(
        id=row["id"],
        artifact_hash=row["artifact_hash"],
        media_type=row["media_type"],
        page_count=row["page_count"],
    )


def ingest(tx: Tx, artifacts: ArtifactStore, pdf: bytes) -> Document:
    """Store a PDF once by its SHA-256. Identical bytes give the same document.

    PyMuPDF repairs what it can, so a cut-off download still opens. A PDF without pages, or
    without an end-of-file marker in its last 2 KiB, is refused as truncated.
    """
    if b"%PDF-" not in pdf[:1024]:
        raise NotAPdf("no PDF header")
    if b"%%EOF" not in pdf[-2048:]:
        raise NotAPdf("no end-of-file marker; the file looks truncated")
    try:
        pages = page_count(pdf)
    except UnreadablePdf as e:
        raise NotAPdf(str(e)) from e
    digest = artifacts.put(pdf)
    tx.execute(
        """insert into document (id, artifact_hash, media_type, byte_size, page_count)
           values (%s, %s, 'application/pdf', %s, %s)
           on conflict (artifact_hash) do nothing""",
        (new_id(), digest, len(pdf), pages),
    )
    row = tx.execute("select * from document where artifact_hash = %s", (digest,)).fetchone()
    assert row is not None
    return _document(row)


def get_document(tx: Tx, document_id: Id) -> Document:
    row = tx.execute("select * from document where id = %s", (document_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"document {document_id}")
    return _document(row)


_LAYER_CACHE: OrderedDict[str, RawLayer] = OrderedDict()
_LAYER_CACHE_SIZE = 8


class LayerArtifactMissing(KittumError):
    """A stored layer's JSON is not in the artifact store and cannot be rebuilt."""


def _raw_layer(artifacts: ArtifactStore, output_hash: str) -> RawLayer:
    """Layers are immutable, so the parsed JSON of recent ones is kept in memory."""
    raw = _LAYER_CACHE.get(output_hash)
    if raw is None:
        raw = RawLayer.model_validate_json(artifacts.get(output_hash))
    _remember(output_hash, raw)
    return raw


def _remember(output_hash: str, raw: RawLayer) -> None:
    _LAYER_CACHE[output_hash] = raw
    _LAYER_CACHE.move_to_end(output_hash)
    while len(_LAYER_CACHE) > _LAYER_CACHE_SIZE:
        _LAYER_CACHE.popitem(last=False)


def _layer(row: dict[str, Any], document_hash: Sha256, raw: RawLayer) -> Layer:
    return Layer(
        id=row["id"],
        document_id=row["document_id"],
        document_hash=document_hash,
        recipe=ParserRecipe.model_validate(row["recipe"]),
        recipe_hash=row["recipe_hash"],
        output_hash=row["output_hash"],
        **{name: getattr(raw, name) for name in RawLayer.model_fields},
    )


def derive(tx: Tx, document: Document, parser: Parser, *, artifacts: ArtifactStore) -> Layer:
    """Parse a document with one recipe and store the layer. Idempotent per recipe: a second call
    returns the stored layer without parsing again."""
    r_hash = recipe_hash(parser.recipe)
    row = tx.execute(
        "select * from layer where document_id = %s and recipe_hash = %s", (document.id, r_hash)
    ).fetchone()
    if row is not None:
        if not artifacts.exists(row["output_hash"]):
            _restore(row, parser, document, artifacts)
        return _layer(row, document.artifact_hash, _raw_layer(artifacts, row["output_hash"]))
    raw = parser.parse(artifacts.get(document.artifact_hash))
    body = canonical_json(raw)
    output_hash = artifacts.put(body)
    _remember(output_hash, raw)
    tx.execute(
        """insert into layer (id, document_id, recipe_hash, recipe, output_hash, text_hash, page_count)
           values (%s, %s, %s, %s, %s, %s, %s)
           on conflict (document_id, recipe_hash) do nothing""",
        (
            new_id(),
            document.id,
            r_hash,
            Jsonb(parser.recipe.model_dump(mode="json")),
            output_hash,
            sha256_hex(raw.text.encode()),
            len(raw.pages),
        ),
    )
    row = tx.execute(
        "select * from layer where document_id = %s and recipe_hash = %s", (document.id, r_hash)
    ).fetchone()
    assert row is not None
    return _layer(row, document.artifact_hash, _raw_layer(artifacts, row["output_hash"]))


def _restore(
    row: dict[str, Any], parser: Parser, document: Document, artifacts: ArtifactStore
) -> None:
    """Put a layer that the database records but this store lacks back, by parsing again.

    The layer this process parsed earlier serves if it is still cached. Otherwise the recipe
    pins the parser, so parsing again must give the recorded output. Either way the bytes must
    hash to the recorded value; anything else is a different layer and is refused rather than
    stored under the old one's name.
    """
    raw = _LAYER_CACHE.get(row["output_hash"]) or parser.parse(
        artifacts.get(document.artifact_hash)
    )
    body = canonical_json(raw)
    if sha256_hex(body) != row["output_hash"]:
        raise LayerArtifactMissing(
            f"layer {row['id']} is not in the artifact store, and parsing again gives other output"
        )
    artifacts.put(body)
    _remember(row["output_hash"], raw)


def get_layer(tx: Tx, layer_id: Id, *, artifacts: ArtifactStore) -> Layer:
    row = tx.execute(
        """select l.*, d.artifact_hash as document_hash
           from layer l
           join document d on d.id = l.document_id
           where l.id = %s""",
        (layer_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"layer {layer_id}")
    return _layer(row, row["document_hash"], _raw_layer(artifacts, row["output_hash"]))


def list_layers(tx: Tx, document_id: Id) -> list[tuple[Id, ParserRecipe]]:
    """The document's layers, oldest first, without loading their text."""
    rows = tx.execute(
        "select id, recipe from layer where document_id = %s order by created_at, id",
        (document_id,),
    ).fetchall()
    return [(r["id"], ParserRecipe.model_validate(r["recipe"])) for r in rows]


def _from_janus_anchor(ja: JanusAnchor, layer: Layer) -> Anchor:
    return Anchor(
        id=new_id(),
        layer_id=layer.id,
        document_id=layer.document_id,
        quote=ja.quote,
        text_hash=sha256_hex(ja.quote.exact.encode()),
        start=ja.start,
        end=ja.end,
        boxes=ja.boxes,
        cells=ja.cells,
    )


def make_anchor(layer: Layer, span: Span | JanusSpan) -> Anchor:
    """An anchor for a `find_quote` span of `layer.text`."""
    ja = janus_make_anchor(layer.to_janus(), JanusSpan(span.start, span.end))
    return _from_janus_anchor(ja, layer)


def resolve(anchor: Anchor, layer: Layer) -> Resolution:
    """Map an anchor from an older layer onto `layer` via `janus_pdf`."""
    if anchor.document_id != layer.document_id:
        raise DifferentDocument(
            f"anchor belongs to document {anchor.document_id}, not {layer.document_id}"
        )
    if anchor.layer_id == layer.id:
        return Resolution(
            status="exact",
            anchor=anchor,
            method="same_layer",
            method_version=RESOLVE_VERSION,
        )
    jl = layer.to_janus()
    ja = JanusAnchor(
        layer="0" * 64,
        document=jl.document_hash,
        quote=anchor.quote,
        start=anchor.start,
        end=anchor.end,
        boxes=anchor.boxes,
        cells=anchor.cells,
    )
    res = janus_resolve(ja, jl)
    return Resolution(
        status=res.status,
        anchor=_from_janus_anchor(res.anchor, layer) if res.anchor is not None else None,
        method=res.method,
        method_version=res.method_version,
        alternatives=tuple(_from_janus_anchor(a, layer) for a in res.alternatives),
    )


def compare_layers(a: Layer, b: Layer) -> tuple[PageAgreement, ...]:
    """Word-level text similarity and box IoU between two layers of the same document."""
    return janus_compare_layers(a.to_janus(), b.to_janus())


def page_words(layer: Layer, page: int) -> list[tuple[Word, str]]:
    """Every word on `page` (1-based) with its text slice, in reading order."""
    return janus_page_words(layer.to_janus(), page)


def _anchor(row: dict[str, Any]) -> Anchor:
    return Anchor(
        id=row["id"],
        layer_id=row["layer_id"],
        document_id=row["document_id"],
        quote=TextQuote.model_validate(row["quote"]),
        text_hash=row["text_hash"],
        start=row["start_offset"],
        end=row["end_offset"],
        boxes=tuple(Box.model_validate(b) for b in row["boxes"]),
        cells=tuple(CellRef.model_validate(c) for c in row["cells"]),
    )


def save_anchor(tx: Tx, anchor: Anchor) -> Anchor:
    tx.execute(
        """insert into anchor (id, layer_id, document_id, quote, text_hash, start_offset,
                               end_offset, boxes, cells)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
           on conflict (id) do nothing""",
        (
            anchor.id,
            anchor.layer_id,
            anchor.document_id,
            Jsonb(anchor.quote.model_dump(mode="json")),
            anchor.text_hash,
            anchor.start,
            anchor.end,
            Jsonb([b.model_dump(mode="json") for b in anchor.boxes]),
            Jsonb([c.model_dump(mode="json") for c in anchor.cells]),
        ),
    )
    return anchor


def get_anchor(tx: Tx, anchor_id: Id) -> Anchor:
    row = tx.execute("select * from anchor where id = %s", (anchor_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"anchor {anchor_id}")
    return _anchor(row)


def remap(tx: Tx, anchor: Anchor, layer: Layer) -> Resolution:
    """Resolve a stored anchor onto another layer and record the mapping. A second call for the
    same anchor, layer, and method version returns the recorded mapping."""
    row = tx.execute(
        """select * from anchor_mapping
           where old_anchor_id = %s and layer_id = %s and method_version = %s""",
        (anchor.id, layer.id, RESOLVE_VERSION),
    ).fetchone()
    if row is not None:
        alternatives = tuple(get_anchor(tx, a) for a in row["alternative_anchor_ids"])
        return Resolution(
            status=row["status"],
            anchor=get_anchor(tx, row["new_anchor_id"]) if row["new_anchor_id"] else None,
            method=row["method"],
            method_version=row["method_version"],
            alternatives=alternatives,
        )
    resolution = resolve(anchor, layer)
    if resolution.anchor is not None and resolution.anchor.id != anchor.id:
        save_anchor(tx, resolution.anchor)
    for alternative in resolution.alternatives:
        save_anchor(tx, alternative)
    tx.execute(
        """insert into anchor_mapping (id, old_anchor_id, layer_id, new_anchor_id, status, method,
                                       method_version, alternative_anchor_ids)
           values (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            new_id(),
            anchor.id,
            layer.id,
            resolution.anchor.id if resolution.anchor else None,
            resolution.status,
            resolution.method,
            resolution.method_version,
            [a.id for a in resolution.alternatives],
        ),
    )
    return resolution


def cached_render(tx: Tx, document_id: Id, page: int, scale: float, renderer: str) -> str | None:
    row = tx.execute(
        """select artifact_hash from page_render
           where document_id = %s and page = %s and scale = %s and renderer = %s""",
        (document_id, page, scale, renderer),
    ).fetchone()
    return cast("str", row["artifact_hash"]) if row else None


def record_render(
    tx: Tx, document_id: Id, page: int, scale: float, renderer: str, artifact_hash: str
) -> None:
    tx.execute(
        """insert into page_render (document_id, page, scale, renderer, artifact_hash)
           values (%s, %s, %s, %s, %s) on conflict do nothing""",
        (document_id, page, scale, renderer, artifact_hash),
    )


def render_page(
    tx: Tx, artifacts: ArtifactStore, document: Document, page: int, scale: float
) -> bytes:
    """A PNG of one page at `scale` pixels per PDF point, rendered once and then served from the
    artifact store."""
    scale = round(scale, 2)
    if not MIN_SCALE <= scale <= MAX_SCALE:
        raise ValueError(f"scale must be between {MIN_SCALE} and {MAX_SCALE}")
    if document.page_count is not None and not 1 <= page <= document.page_count:
        raise NotFoundError(f"page {page}")
    cached = cached_render(tx, document.id, page, scale, RENDERER)
    if cached is not None and artifacts.exists(cached):
        return artifacts.get(cached)
    try:
        png = render_png(artifacts.get(document.artifact_hash), page, scale)
    except IndexError as e:
        raise NotFoundError(f"page {page}") from e
    record_render(tx, document.id, page, scale, RENDERER, artifacts.put(png))
    return png
