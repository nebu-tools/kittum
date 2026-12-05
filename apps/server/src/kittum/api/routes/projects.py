"""Project routes: projects and their people, full texts (the lead's upload queue, record full
texts, and full-text sentinels), and progress.

Until the API has authentication, the caller of a read that depends on who asks names themselves
in `X-Kittum-Reviewer`, as in the screening routes. It is a stand-in, not a security boundary.
"""

from contextlib import contextmanager
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from starlette.concurrency import run_in_threadpool

from kittum.api import AppContext, Context  # noqa: TC001 - FastAPI resolves it at runtime
from kittum.app import (
    FullText,
    LifecycleError,
    Member,
    MemberRole,
    NotLead,
    Progress,
    ProjectSummary,
    ReplacedFullText,
    RetrievalItem,
    add_member,
    attach_full_text,
    attach_sentinel_full_text,
    create_project,
    list_projects,
    progress,
    project_summary,
    replace_full_text,
    require_lead,
    require_project_lead,
    retrieval,
)
from kittum.core import Id, NotFoundError, Record
from kittum.documents import NotAPdf
from kittum.runs import CommandIdReused
from kittum.screening import NotAssigned

if TYPE_CHECKING:
    from collections.abc import Generator

router = APIRouter(prefix="/api/projects", tags=["projects"])

_PDF_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
    }
}

Viewer = Annotated[
    Id,
    Header(
        alias="X-Kittum-Reviewer",
        description="The caller's actor ID. A stand-in until the API has authentication.",
    ),
]


class CreateProjectRequest(Record):
    name: str
    lead_name: str


class AddMemberRequest(Record):
    display_name: str
    roles: tuple[MemberRole, ...]
    added_by: Id


@contextmanager
def _errors() -> Generator[None]:
    try:
        yield
    except (NotFoundError, NotAssigned) as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from e
    except NotLead as e:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(e)) from e
    except (LifecycleError, CommandIdReused) as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e


@router.get("", operation_id="listProjects")
def list_projects_route(ctx: Context) -> list[ProjectSummary]:
    with ctx.db.transaction() as tx:
        return list_projects(tx, ctx.screening())


@router.post("", operation_id="createProject", status_code=status.HTTP_201_CREATED)
def create_project_route(body: CreateProjectRequest, ctx: Context) -> ProjectSummary:
    """A project and its methods lead, who adds the other people."""
    with ctx.db.transaction() as tx:
        project_id, _ = create_project(
            tx, name=body.name, lead_name=body.lead_name, ledger=ctx.require_ledger()
        )
        return project_summary(tx, project_id, ctx.screening())


@router.get("/{project_id}", operation_id="getProject")
def get_project(project_id: Id, ctx: Context) -> ProjectSummary:
    with _errors(), ctx.db.transaction() as tx:
        return project_summary(tx, project_id, ctx.screening())


@router.post("/{project_id}/members", operation_id="addProjectMember", status_code=201)
def add_member_route(project_id: Id, body: AddMemberRequest, ctx: Context) -> Member:
    with _errors(), ctx.db.transaction() as tx:
        require_project_lead(tx, project_id, body.added_by)
        return add_member(
            tx,
            project_id,
            display_name=body.display_name,
            roles=body.roles,
            added_by=body.added_by,
            ledger=ctx.require_ledger(),
        )


def _check_lead(ctx: AppContext, project_id: Id, actor_id: Id) -> None:
    with _errors(), ctx.db.transaction() as tx:
        # The lead's upload queue names every record; whoever uploads works from it.
        require_lead(tx, project_id, actor_id)


async def read_upload(request: Request, limit: int) -> bytes:
    """Read a request body up to `limit` bytes, returning 413 before the rest is read."""
    too_big = HTTPException(
        status.HTTP_413_CONTENT_TOO_LARGE,
        f"the file is larger than the {limit:,} bytes an upload may have",
    )
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise too_big
    parts: list[bytes] = []
    size = 0
    async for part in request.stream():
        size += len(part)
        if size > limit:
            raise too_big
        parts.append(part)
    return b"".join(parts)


async def lead_pdf(request: Request, ctx: AppContext, project_id: Id, actor_id: Id) -> bytes:
    """The PDF a lead uploads, read only once the caller is the project's lead (403 otherwise),
    and only up to `Settings.upload_max_bytes` (413 beyond it, before the rest is read)."""
    await run_in_threadpool(_check_lead, ctx, project_id, actor_id)
    return await read_upload(request, ctx.settings.upload_max_bytes)


def _attach(
    ctx: AppContext, project_id: Id, item_ref: str, pdf: bytes, actor_id: Id, licence: str | None
) -> FullText:
    with ctx.db.transaction() as tx:
        # The lead's upload queue names every record; whoever uploads works from it.
        require_lead(tx, project_id, actor_id)
        return attach_full_text(
            tx,
            project_id,
            item_ref,
            pdf,
            actor_id=actor_id,
            artifacts=ctx.artifacts,
            ledger=ctx.require_ledger(),
            licence=licence,
        )


@router.post(
    "/{project_id}/full-texts/{item_ref}",
    operation_id="attachFullText",
    status_code=201,
    openapi_extra=_PDF_BODY,
)
async def attach_full_text_route(
    project_id: Id,
    item_ref: str,
    request: Request,
    ctx: Context,
    actor_id: Annotated[Id, Query()],
    licence: Annotated[str | None, Query()] = None,
) -> FullText:
    """Upload a record's full text (the human end of the full-text waterfall)."""
    pdf = await lead_pdf(request, ctx, project_id, actor_id)
    try:
        with _errors():
            return await run_in_threadpool(
                _attach, ctx, project_id, item_ref, pdf, actor_id, licence
            )
    except NotAPdf as e:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"not a PDF: {e}") from e


def _replace_full_text(
    ctx: AppContext,
    project_id: Id,
    item_ref: str,
    pdf: bytes,
    command_id: Id,
    actor_id: Id,
    reason: str,
    licence: str | None,
) -> ReplacedFullText:
    with ctx.db.transaction() as tx:
        require_lead(tx, project_id, actor_id)
        return replace_full_text(
            tx,
            ctx,
            project_id,
            item_ref,
            pdf,
            command_id=command_id,
            actor_id=actor_id,
            reason=reason,
            licence=licence,
        )


@router.post(
    "/{project_id}/full-texts/{item_ref}/replace",
    operation_id="replaceFullText",
    openapi_extra=_PDF_BODY,
)
async def replace_full_text_route(
    project_id: Id,
    item_ref: str,
    request: Request,
    ctx: Context,
    actor_id: Annotated[Id, Query()],
    command_id: Annotated[Id, Query()],
    reason: Annotated[str, Query(min_length=1, max_length=2000)],
    licence: Annotated[str | None, Query()] = None,
) -> ReplacedFullText:
    """Replace a report's full-text PDF with a new one (methods lead only). Records a ledger
    event, voids decisions made on the old PDF in every affected full-text stage, and returns
    the report to reviewers' queues. 415 for a non-PDF, 413 if larger than
    `KITTUM_UPLOAD_MAX_BYTES`."""
    pdf = await lead_pdf(request, ctx, project_id, actor_id)
    try:
        with _errors():
            return await run_in_threadpool(
                _replace_full_text,
                ctx,
                project_id,
                item_ref,
                pdf,
                command_id,
                actor_id,
                reason,
                licence,
            )
    except NotAPdf as e:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"not a PDF: {e}") from e


@router.get("/{project_id}/full-texts", operation_id="listFullTexts")
def list_full_texts(project_id: Id, viewer: Viewer, ctx: Context) -> list[RetrievalItem]:
    """Every report of the corpus with its screening outcomes and its full text, for the methods
    lead only (403 otherwise): the upload queue of the full-text waterfall."""
    with _errors(), ctx.db.transaction() as tx:
        require_lead(tx, project_id, viewer)
        return retrieval(tx, project_id, ctx.screening())


def _attach_sentinel(
    ctx: AppContext,
    project_id: Id,
    title: str,
    outcome: Literal["include", "exclude"],
    pdf: bytes,
    actor_id: Id,
    licence: str | None,
) -> FullText:
    with ctx.db.transaction() as tx:
        # Whoever knows the sentinels could tell them in a queue: only a lead who screens nothing.
        require_lead(tx, project_id, actor_id)
        return attach_sentinel_full_text(
            tx,
            project_id,
            title,
            pdf,
            outcome,
            actor_id=actor_id,
            artifacts=ctx.artifacts,
            ledger=ctx.require_ledger(),
            licence=licence,
        )


@router.post(
    "/{project_id}/full-text-sentinels",
    operation_id="attachFullTextSentinel",
    status_code=201,
    openapi_extra=_PDF_BODY,
)
async def attach_sentinel_route(
    project_id: Id,
    request: Request,
    ctx: Context,
    actor_id: Annotated[Id, Query()],
    title: Annotated[str, Query(min_length=1)],
    expected_outcome: Annotated[Literal["include", "exclude"], Query()],
    licence: Annotated[str | None, Query()] = None,
) -> FullText:
    """Upload a report with a known outcome; full-text stages seed it into every queue."""
    pdf = await lead_pdf(request, ctx, project_id, actor_id)
    try:
        with _errors():
            return await run_in_threadpool(
                _attach_sentinel, ctx, project_id, title, expected_outcome, pdf, actor_id, licence
            )
    except NotAPdf as e:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"not a PDF: {e}") from e


@router.get("/{project_id}/progress", operation_id="getProjectProgress")
def get_progress(project_id: Id, viewer: Viewer, ctx: Context) -> Progress:
    """Identification counts and every stage as the viewer may see it: a screener their own
    counts, an adjudicator the progress and their conflicts, the methods lead everything."""
    with _errors(), ctx.db.transaction() as tx:
        return progress(tx, project_id, viewer, ctx.screening())
