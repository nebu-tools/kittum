"""Regression tests for persisted open-access fetch attempts."""

from datetime import UTC, datetime

from kittum.app.open_access import _attempt
from kittum.documents import AcquisitionAttempt


def test_persisted_acquisition_attempt_with_attempted_at_roundtrips_through_reader() -> None:
    """Persisted fetch attempts include attempted_at alongside AcquisitionAttempt fields; reading
    them back through _attempt() must not fail on extra inputs."""
    now = datetime(2026, 11, 13, 8, 30, tzinfo=UTC)
    saved = AcquisitionAttempt(
        source="unpaywall",
        url="https://example.org/paper.pdf",
        status=503,
        outcome="http_error",
        licence=None,
        error="HTTP 503",
    ).model_dump(mode="json") | {"attempted_at": now.isoformat()}
    view = _attempt(saved, fallback_at=None)
    assert view.source == "unpaywall"
    assert view.outcome == "http_error"
    assert view.status == 503
    assert view.attempted_at == now
