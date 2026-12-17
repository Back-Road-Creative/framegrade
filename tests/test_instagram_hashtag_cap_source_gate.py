"""Source gate: Instagram's hashtag cap lives in one place and every Instagram
caption path goes through it.

Fails when:

* a code path builds an Instagram caption (``InstagramPayload(...)``, an
  ``{"instagram": {"caption": ...}}`` literal, ``captions["instagram"] = ...`` /
  ``payloads["instagram"] = ...``, or ``_platform_hashtags("instagram", ...)``)
  in a function that does not use the shared helper
  (``gomoveshift/instagram_hashtags.py``), unless it is a listed reader below;
* an Instagram hashtag limit above ``INSTAGRAM_MAX_HASHTAGS`` appears: an
  ``instagram``/``ig`` hashtag constant, ``_MAX_HASHTAGS``, an Instagram
  ``limit=`` that is not the shared constant, a hashtag slice past five in an
  Instagram or first-comment function, or a prompt asking for more than five;
* a publish-side gate listed in ``PUBLISH_GATES`` stops calling the refusal.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from gomoveshift.instagram_hashtags import INSTAGRAM_MAX_HASHTAGS

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "gomoveshift"
SCANNED = [PACKAGE, ROOT / "tools"]

#: The shared cap itself (gomoveshift/instagram_hashtags.py and the CSV cell helper).
CORE = frozenset(
    {
        "trim_instagram_caption",
        "cap_instagram_hashtags",
        "instagram_csv_cells",
        "assert_instagram_hashtags_within_cap",
        "INSTAGRAM_MAX_HASHTAGS",
    }
)

#: Thin wrappers that must themselves call the shared cap: ``name -> where it is defined``.
WRAPPERS = {
    "instagram_csv_cells": "gomoveshift/pipeline/csv_generator.py",
    "_instagram_payload": "gomoveshift/publishing/asset_plan.py",
    "_instagram_caption": "gomoveshift/publishing/plan_builder.py",
    "instagram_hashtags": "gomoveshift/journal_day/build.py",
    "reel_caption": "gomoveshift/publishing/day_reels.py",
}

#: Names that mean "this function runs the Instagram caption through the cap".
HELPERS = CORE | frozenset(WRAPPERS)

#: Construction sites that only carry an Instagram caption another builder made
#: (already capped there, and refused again at publish): ``(path, function)``.
READERS = {
    ("gomoveshift/publishing/plan_io.py", "_payloads"): (
        "deserializes a stored plan; validate_payloads, the enqueue and delivery gates refuse"
    ),
    ("gomoveshift/publishing/plan_io.py", "_gate_view"): "reads captions for the plan gates",
    ("gomoveshift/publishing/instagram_reel_delivery.py", "_container"): (
        "passes the approved caption on; deliver() and create_container() refuse over the cap"
    ),
    ("gomoveshift/journal_day/build.py", "captions"): (
        "files caption_spec's Instagram text, which cap_instagram_hashtags capped"
    ),
    ("gomoveshift/journal_day/captions_inbox.py", "entry"): (
        "reads captions.json, which journal_day.build.captions capped"
    ),
    ("gomoveshift/publishing/anti_spam_gate.py", "_platform_texts"): "reads texts to compare",
}

#: ``(path, function)`` -> the refusal it must call before Instagram text leaves.
PUBLISH_GATES = {
    ("gomoveshift/pipeline/csv_generator.py", "build_consolidated_shorts_csv"): (
        "_assert_metricool_rows_within_instagram_hashtag_cap"
    ),
    ("gomoveshift/pipeline/csv_generator.py", "generate"): (
        "_assert_metricool_rows_within_instagram_hashtag_cap"
    ),
    (
        "gomoveshift/pipeline/csv_generator.py",
        "_assert_metricool_rows_within_instagram_hashtag_cap",
    ): ("assert_instagram_hashtags_within_cap"),
    ("gomoveshift/pipeline/photos/csv_generator.py", "generate"): (
        "_assert_metricool_rows_within_instagram_hashtag_cap"
    ),
    ("gomoveshift/publishing/models.py", "validate_payloads"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/enqueue_from_plan.py", "_enqueue_records"): (
        "_refuse_instagram_over_hashtag_cap"
    ),
    ("gomoveshift/publishing/enqueue_from_plan.py", "_refuse_instagram_over_hashtag_cap"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/instagram_adapter.py", "_refuse_over_hashtag_cap"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/instagram_adapter.py", "create_container"): (
        "_refuse_over_hashtag_cap"
    ),
    ("gomoveshift/publishing/instagram_adapter.py", "post_comment"): "_refuse_over_hashtag_cap",
    ("gomoveshift/publishing/instagram_adapter.py", "edit_comment"): "_refuse_over_hashtag_cap",
    ("gomoveshift/publishing/instagram_adapter.py", "_create_and_upload"): (
        "_refuse_over_hashtag_cap"
    ),
    ("gomoveshift/publishing/instagram_reel_delivery.py", "deliver"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/instagram_photo_client.py", "create_photo_container"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/instagram_photo_client.py", "create_carousel"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/instagram_photo_delivery.py", "deliver"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/photo_graph_client.py", "create_single_container"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/photo_graph_client.py", "create_carousel_parent_container"): (
        "assert_instagram_hashtags_within_cap"
    ),
    ("gomoveshift/publishing/photo_adapter.py", "_caption"): (
        "assert_instagram_hashtags_within_cap"
    ),
}

_IG_WORD = re.compile(r"(?i)(instagram|(?<![a-z])ig(?![a-z])|first_?comment)")
_PROMPT_COUNT = re.compile(
    r"(?i)\b(\d+)\s*(?:-|to|–)\s*(\d+)\s+(?:\w+\s+)?hashtags|\b(\d+)\s+hashtags"
)


def _sources():
    for base in SCANNED:
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel == "gomoveshift/instagram_hashtags.py":
                continue  # the one home of the number
            yield rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)


def _functions(tree):
    """``(function node, names it references)`` for every function, nested ones too."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            names |= {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
            yield node, names


def _innermost(tree):
    """Map every node to its innermost enclosing function (``None`` at module level)."""
    owner = {}

    def visit(node, fn):
        for child in ast.iter_child_nodes(node):
            inner = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            owner[child] = fn if inner is child else inner
            visit(child, inner)

    visit(tree, None)
    return owner


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def _builds_ig_caption(node) -> str:
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name == "InstagramPayload":
            return "InstagramPayload(...)"
        if (
            name == "_platform_hashtags"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "instagram"
        ):
            return '_platform_hashtags("instagram", ...)'
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if (
                isinstance(key, ast.Constant)
                and key.value == "instagram"
                and isinstance(value, ast.Dict)
                and any(isinstance(k, ast.Constant) and k.value == "caption" for k in value.keys)
            ):
                return '{"instagram": {"caption": ...}}'
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
                and target.slice.value == "instagram"
                and isinstance(target.value, ast.Name)
                and re.search(r"caption|payload|text", target.value.id)
            ):
                return f'{target.value.id}["instagram"] = ...'
    return ""


def test_every_instagram_caption_path_uses_the_shared_helper():
    offenders, seen_readers = [], set()
    for rel, tree in _sources():
        owner = _innermost(tree)
        names_of = {fn: names for fn, names in _functions(tree)}
        for node in ast.walk(tree):
            what = _builds_ig_caption(node)
            if not what:
                continue
            fn = owner.get(node)
            fname = fn.name if fn is not None else "<module>"
            if (rel, fname) in READERS:
                seen_readers.add((rel, fname))
                continue
            if fn is None or not (names_of[fn] & HELPERS):
                offenders.append(f"{rel}:{node.lineno} {fname}: {what}")
    assert not offenders, (
        "These build an Instagram caption without the shared cap "
        "(gomoveshift/instagram_hashtags.py: trim_instagram_caption / "
        "cap_instagram_hashtags). Run the text through it, or, for a pure reader, list it "
        "in READERS with why:\n" + "\n".join(offenders)
    )
    stale = sorted(set(READERS) - seen_readers)
    assert not stale, f"READERS entries no longer build anything; remove them: {stale}"


def test_every_wrapper_calls_the_shared_cap():
    defined = {}
    for rel, tree in _sources():
        for fn, names in _functions(tree):
            if fn.name in WRAPPERS and rel == WRAPPERS[fn.name]:
                defined[fn.name] = names - {fn.name}
    missing = sorted(set(WRAPPERS) - set(defined))
    assert not missing, f"wrappers gone (renamed? update WRAPPERS): {missing}"
    bypass = sorted(name for name, names in defined.items() if not (names & CORE))
    assert not bypass, f"these no longer run the text through the shared cap: {bypass}"


def test_no_instagram_hashtag_limit_above_the_cap():
    offenders = []
    for rel, tree in _sources():
        for node in ast.walk(tree):
            # NAME = <int>: an Instagram hashtag constant, or the photo captions' cap.
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    name = t.id if isinstance(t, ast.Name) else getattr(t, "attr", "")
                    if not re.search(r"(?i)hashtag", name):
                        continue
                    if not (_IG_WORD.search(name) or name == "_MAX_HASHTAGS"):
                        continue
                    value = node.value
                    if not (isinstance(value, ast.Name) and value.id == "INSTAGRAM_MAX_HASHTAGS"):
                        offenders.append(
                            f"{rel}:{node.lineno} {name} must be INSTAGRAM_MAX_HASHTAGS"
                        )
            # _platform_hashtags("instagram", ..., limit=X): X must be the shared constant.
            if isinstance(node, ast.Call) and _builds_ig_caption(node).startswith("_platform"):
                for kw in node.keywords:
                    if kw.arg == "limit" and not (
                        isinstance(kw.value, ast.Name) and kw.value.id == "INSTAGRAM_MAX_HASHTAGS"
                    ):
                        offenders.append(f"{rel}:{node.lineno} Instagram limit= is not the cap")
        # A hashtag slice past five inside an Instagram / first-comment function.
        for fn, _ in _functions(tree):
            if not _IG_WORD.search(fn.name):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Subscript)
                    and isinstance(node.slice, ast.Slice)
                    and isinstance(node.slice.upper, ast.Constant)
                    and isinstance(node.slice.upper.value, int)
                    and node.slice.upper.value > INSTAGRAM_MAX_HASHTAGS
                    and re.search(r"(?i)hashtag|tags", ast.unparse(node.value))
                ):
                    offenders.append(
                        f"{rel}:{node.lineno} {fn.name}: {ast.unparse(node)} passes the cap"
                    )
    assert not offenders, "\n".join(offenders)


def test_no_prompt_or_text_asks_for_more_than_five_hashtags():
    offenders = []
    for rel, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for m in _PROMPT_COUNT.finditer(node.value):
                    counts = [int(g) for g in m.groups() if g]
                    if any(c > INSTAGRAM_MAX_HASHTAGS for c in counts):
                        offenders.append(f"{rel}:{node.lineno}: {m.group()!r}")
    assert not offenders, (
        "Text asking for more hashtags than Instagram takes "
        f"(INSTAGRAM_MAX_HASHTAGS={INSTAGRAM_MAX_HASHTAGS}):\n" + "\n".join(offenders)
    )


def test_every_publish_gate_still_refuses():
    found = {}
    for rel, tree in _sources():
        for fn, names in _functions(tree):
            key = (rel, fn.name)
            if key in PUBLISH_GATES:
                found.setdefault(key, set()).update(names)
    missing = sorted(k for k in PUBLISH_GATES if k not in found)
    assert not missing, f"publish gates gone (renamed? update PUBLISH_GATES): {missing}"
    broken = sorted(
        f"{rel}:{fn} no longer calls {PUBLISH_GATES[(rel, fn)]}"
        for (rel, fn), names in found.items()
        if PUBLISH_GATES[(rel, fn)] not in names
    )
    assert not broken, "\n".join(broken)


def test_the_cap_is_defined_once():
    hits = []
    for rel, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "INSTAGRAM_MAX_HASHTAGS" for t in node.targets
            ):
                hits.append(rel)
    assert not hits, f"INSTAGRAM_MAX_HASHTAGS is redefined outside instagram_hashtags.py: {hits}"
    assert INSTAGRAM_MAX_HASHTAGS == 5
