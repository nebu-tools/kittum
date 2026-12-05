"""What the methods lead is told when the seal scan refuses a bundle file, and what they can do.

The scan (`kittum.ledger.scan`) refuses a file that holds a private value or that it cannot read
through. The rule stays; this names the file in the lead's terms (what the audit trail calls it,
and the event that brought it in) and says the way on. An artifact may leave the bundle as its
hash with the lead's reason, as DESIGN.md allows for restricted artifacts. A file Kittum writes
itself (the ledger copy, a report) cannot be left out.
"""

from typing import TYPE_CHECKING

from kittum.core import Record
from kittum.report import artifact_origin

if TYPE_CHECKING:
    from kittum.core import Id
    from kittum.db import Tx
    from kittum.ledger import Ledger, SealRefused


class SealRefusal(Record):
    """Why a bundle was not sealed, for the lead."""

    message: str
    """The whole of it in one paragraph: the file, what it is, the reason, and the way on."""
    file: str
    """The file's path in the bundle."""
    reason: str
    """What the scan found, as it says it."""
    artifact: str | None
    """The artifact's hash when the file is one; it can then be left out of the bundle."""
    about: str | None
    """What the artifact is in the review, from the first ledger event that names it."""


def explain_seal_refusal(
    tx: Tx, project_id: Id, refused: SealRefused, *, ledger: Ledger | None = None
) -> SealRefusal:
    """The refusal as the lead reads it."""
    file = refused.file
    artifact = file.removeprefix("artifacts/") if file.startswith("artifacts/") else None
    about = artifact_origin(tx, project_id, artifact, ledger=ledger) if artifact else None
    named = f"{refused.file} ({about})" if about else refused.file
    if artifact:
        way = (
            "Kittum keeps every file the ledger names as it came, so it cannot be replaced. To"
            " seal without it, seal again and leave this file out with a reason: the bundle then"
            " lists it by its hash and your reason, without the file."
        )
    else:
        way = (
            "Kittum writes this file from the review's records, so it cannot be left out."
            " Remove the value where it was entered, then seal again."
        )
    return SealRefusal(
        message=f"The bundle was not sealed. The file {named} {refused.reason}. {way}",
        file=refused.file,
        reason=refused.reason,
        artifact=artifact,
        about=about,
    )


__all__ = ["SealRefusal", "explain_seal_refusal"]
