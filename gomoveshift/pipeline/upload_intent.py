"""Whether a run uploads to YouTube, read from the run state alone.

A neutral home so Phase B/C (which must not import ``title_builder``, see
``tests/test_title_kit_injection.py``) and Phase D share one predicate.
"""

from __future__ import annotations


def youtube_upload_off(state) -> bool:
    """True when this run uploads nothing to YouTube: Phase D's own gate
    (``skip_youtube_upload or not youtube_upload``), with legacy ``skip_upload``
    counted as skipping YouTube as the orchestrator does."""
    return bool(
        getattr(state, "skip_upload", False)
        or getattr(state, "skip_youtube_upload", False)
        or not getattr(state, "youtube_upload", False)
    )
