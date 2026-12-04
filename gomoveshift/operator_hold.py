"""The operator's hold: the one check every path that publishes asks before anything leaves the box.

Two plain files hold a publish; an operator creates one to stop and deletes it to go on:

- **one drive**: ``no-auto-resume`` beside the drive's ``resume.json`` (``health.resume.HOLD_NAME``),
  the hold ``health heal`` and ``health backlog`` already honour. It now also stops every upload of
  that drive's videos: its long-forms (Phase D), its queued Shorts and anything dispatched for it.
- **everything**: ``publish-hold`` in the GMS config home (``paths.gms_config_home()``). Every
  process that can publish reads its platform credentials from that home, so every such process
  sees this file, whatever its working directory or data root.

A hold is never a failure: a held row stays queued, a held drive stays where it is, and nothing is
retried or counted. The gates (``PUBLISH_GATES`` in ``tests/test_operator_hold_everywhere.py``):
``dispatch.drain_queue`` (every queued social post, every platform), ``YouTubeUploader.upload_video``
(every YouTube insert), Phase D's ``_upload_lfs_to_youtube``, ``journal_git_ops.commit_paths``'s
push (the website), ``day_reels.process_requests`` and ``health publish``.

Changes to posts already live are held the same way (``LIVE_EDIT_GATES`` in the same test): the
YouTube and Meta first-comment drains and their stale-comment corrections, ``edit_facebook_caption``,
``tools/retitle_apply.py``'s title sync and ``library-hygiene``, and the ``publishAt`` writes on
private scheduled long-forms: ``lf_schedule_guard.enforce_scheduled`` (Phase D's read-back and
health rule 18) and ``replace_scheduled.advance``. A held one leaves ``publishAt`` as it is and
reports it held.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence

#: The file that holds every publish at once, in the GMS config home.
GLOBAL_HOLD_NAME = "publish-hold"
#: The stage-roots parent ``health backlog`` stages drives under (the health cron's own env).
STAGES_ROOT_ENV = "GMS_STAGES_ROOT"


class PublishHeldError(RuntimeError):
    """An operator hold refused a publish. Not a failure of the item: nothing was sent."""


def global_hold_path() -> Path:
    from .paths import gms_config_home

    return gms_config_home() / GLOBAL_HOLD_NAME


def hold_roots(stages_root: Optional[Path] = None, extra_roots: Iterable[Path] = ()) -> List[Path]:
    """Every root a drive's stage dirs (and so its hold) may sit under: ``stages_root`` (else
    ``$GMS_STAGES_ROOT``), any ``extra_roots`` (a config's ``intermediate_folder``), then the cache
    home and ``GMS_INTERMEDIATE_DIR`` base (``health.resume.recipe_roots``' own two). Each once."""
    from .paths import gms_cache_home, gms_intermediate_base

    first = stages_root or (os.environ.get(STAGES_ROOT_ENV, "").strip() or None)
    roots: List[Path] = []
    for root in (first, *extra_roots, gms_cache_home(), gms_intermediate_base()):
        if root and Path(root) not in roots:
            roots.append(Path(root))
    return roots


def drive_hold(
    project: str,
    *,
    stages_root: Optional[Path] = None,
    stages_dirs: Sequence[Path] = (),
    extra_roots: Iterable[Path] = (),
) -> Optional[Path]:
    """The ``no-auto-resume`` marker holding ``project``, else ``None``: in one of its own
    ``stages_dirs`` first, then ``<root>/<project>/**/_stages/`` under every :func:`hold_roots`
    root (the glob ``health backlog`` uses), never one set aside under ``_superseded``."""
    from .health import resume

    for stages in stages_dirs:
        if stages and os.path.isfile(Path(stages) / resume.HOLD_NAME):
            return Path(stages) / resume.HOLD_NAME
    if not project:
        return None
    pattern = f"{glob.escape(project)}/**/_stages/{resume.HOLD_NAME}"
    for root in hold_roots(stages_root, extra_roots):
        for marker in sorted(Path(root).glob(pattern)):
            if resume.SUPERSEDED_DIR not in marker.relative_to(root).parts:
                return marker
    return None


def publish_hold(
    project: Optional[str] = None,
    *,
    stages_root: Optional[Path] = None,
    stages_dirs: Sequence[Path] = (),
    extra_roots: Iterable[Path] = (),
) -> Optional[str]:
    """Why nothing may be published (for ``project``, when given) right now, else ``None``. An
    unreadable root is no hold (it is not a file an operator wrote)."""
    try:
        everything = global_hold_path()
        if os.path.isfile(everything):  # os.stat directly: a test's Path.stat patch can't fool it
            return f"operator hold: {everything}"
        marker = drive_hold(
            project or "", stages_root=stages_root, stages_dirs=stages_dirs,
            extra_roots=extra_roots,
        )  # fmt: skip
    except OSError:
        return None
    return f"operator hold: {marker}" if marker else None


def hold_lookup(extra_roots: Iterable[Path] = ()) -> Callable[[Optional[str]], Optional[str]]:
    """``lookup(project)`` -> :func:`publish_hold` for that project, each drive looked up once per
    lookup (one pass over many rows); the global file is read on every call, so a hold that
    appears mid-pass is seen at once."""
    drives: Dict[str, Optional[str]] = {}
    roots = list(extra_roots)

    def lookup(project: Optional[str] = None) -> Optional[str]:
        everything = publish_hold()
        if everything or not project:
            return everything
        if project not in drives:
            drives[project] = publish_hold(project, extra_roots=roots)
        return drives[project]

    return lookup


def refuse_if_held(project: Optional[str] = None, **kwargs) -> None:
    """Raise :class:`PublishHeldError` when :func:`publish_hold` names a hold."""
    reason = publish_hold(project, **kwargs)
    if reason:
        raise PublishHeldError(reason)
