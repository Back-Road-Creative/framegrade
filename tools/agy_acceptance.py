"""Live acceptance for Antigravity (agy) as the journal-day writer. Not run by pytest.

Sends the real research, draft and sentence-rewrite prompts (synthetic notes, drawn
photos) through ``llm_cli.run_prompt`` and checks that each reply fits its answer
format, that research sources are real https pages, that the work directory is left
empty of new files, and that no conversation is left behind in ``agy``. Prints the
``agy --version`` it passed on; exits non-zero on any failure.

    python tools/agy_acceptance.py

Needs a signed-in ``agy`` on PATH. Runs on the plan (no paid credits); the spend
ledger goes to a temp file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from gomoveshift import llm_cli
from gomoveshift.journal_day import ai, research
from gomoveshift.journal_day import photos as ph

NOTES = """# Timoleague and the bay
We drove from Clonakilty to Timoleague in the morning. It was about 9 km. The friary
sits right on the water and the tide was out. We walked around the old stone walls for
a while. After that we had lunch by the harbour and watched a red boat come in. Then we
drove the coast road back. It rained a little near the end.
"""
FACTS = "Timoleague Friary was founded in 1240."
SENTENCES = ["So yeah we kinda drove over there.", "Then we had us some lunch."]
GPS = [(51.6417, -8.7667)]
_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f-]{27}$")


def _agy(*args) -> str:
    done = subprocess.run(  # noqa: S603
        ["agy", *args],  # noqa: S607 - the signed-in agy
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return done.stdout


def parse_ids(listing: str) -> set[str]:
    """The conversation ids in ``agy conversations list``: a ``Saved conversations: N`` line,
    a header row, then one row per conversation starting with its id."""
    return {w for line in listing.splitlines() for w in line.split()[:1] if _ID.match(w)}


def conversation_ids() -> set[str]:
    return parse_ids(_agy("conversations", "list"))


CLEAN = ["agy", "conversations", "clean", "-y"]


class Recorder:
    """A ``run`` that passes every call through and records each model call and each
    ``conversations clean -y <id>`` the code under test makes."""

    def __init__(self, run=subprocess.run):
        self._run = run
        self.model_calls = 0
        self.cleaned: list[str] = []

    def __call__(self, cmd, **kw):
        if list(cmd[:4]) == CLEAN:
            self.cleaned.append(cmd[4] if len(cmd) > 4 else "")
        elif cmd and cmd[0] == "agy" and "--print" in cmd:
            self.model_calls += 1
        return self._run(cmd, **kw)


def clean_problems(model_calls: int, cleaned: list[str], after: set[str]) -> list[str]:
    """What is wrong with the cleanup: no model call at all (an empty pass), not exactly
    one clean per call, an empty id, or a cleaned id still in a later list."""
    out = []
    if model_calls == 0:
        out.append("no model call was recorded")
    if len(cleaned) != model_calls:
        out.append(f"{len(cleaned)} cleans for {model_calls} model calls")
    if not all(cleaned) or any(not c.strip() for c in cleaned):
        out.append("a clean ran with an empty id")
    out += [f"conversation {c} is still listed after its clean" for c in cleaned if c in after]
    return out


def draw_photos(folder: Path) -> list:
    scenes = [
        ((120, 170, 220), (90, 140, 90)),
        ((150, 150, 150), (110, 110, 100)),
        ((120, 180, 230), (200, 40, 40)),
        ((130, 130, 140), (70, 110, 80)),
    ]
    out = []
    for i, (sky, ground) in enumerate(scenes):
        im = Image.new("RGB", (800, 600), sky)
        d = ImageDraw.Draw(im)
        d.rectangle([0, 380, 800, 600], fill=ground)
        if i == 1:
            d.rectangle([250, 180, 550, 420], fill=(95, 95, 90))
        if i == 2:
            d.polygon([(250, 400), (550, 400), (500, 460), (300, 460)], fill=(200, 30, 30))
        path = folder / f"IMG_{i}.jpg"
        im.save(path, "JPEG", quality=85)
        out.append(ph.Photo(path=path, width=800, height=600))
    return out


def main() -> int:
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    version = _agy("--version").strip()
    before = conversation_ids()
    with tempfile.TemporaryDirectory(prefix="agy-acceptance-") as tmp:
        os.environ[llm_cli.spend.LEDGER_ENV] = str(Path(tmp) / "spend.jsonl")
        work = Path(tmp) / "work"
        work.mkdir()
        cands = draw_photos(work)
        sheet = work / "photos.jpg"
        ai.contact_sheet(cands).save(sheet, "JPEG", quality=85)
        given = {p.name for p in work.iterdir()}

        rec = Recorder()

        def call(step, prompt, schema, **kw):
            return llm_cli.run_prompt(
                step, prompt, "antigravity", run=rec, cwd=str(work), schema=schema, **kw
            )

        # research: web on, the same 15-minute limit as journal-day
        reply = call(
            "journal_research",
            research.prompt(NOTES, GPS, ["Timoleague"]),
            research._SCHEMA,
            web=True,
            timeout=900,
        )
        data = json.loads(reply.text)
        check(not ai.schema_problems(data, research._SCHEMA, "research"), "research fits format")
        facts = research.parse(reply.text)
        sourced = [f for f in facts if f.source_url]
        check(bool(sourced), f"research has sourced facts ({len(sourced)})")
        check(
            all(ai._is_https_page(f.source_url) for f in sourced),
            "research sources are https pages",
        )
        check(reply.usage and reply.usage.get("plan") == "antigravity", "usage is on the plan")

        # draft: the contact sheet rides along
        prompt = (
            ai.SYSTEM
            + f"\n\nThe photos are one contact sheet at {sheet}; each tile is labelled P1, P2, "
            "... top-left. Read it, then answer.\n\nThe JSON object has exactly these keys: "
            + json.dumps(ai.SCHEMA["properties"])
            + "\n\n"
            + ai.brief(NOTES, cands, FACTS, None)
        )
        reply = call("journal_draft", prompt, ai.SCHEMA, images=[sheet], timeout=600)
        parsed, problems = ai._parsed(reply.text)
        check(parsed is not None and not problems, f"draft fits format {problems[:3]}")

        # the kept-draft sentence rewrite
        reply = call(
            "journal_draft",
            ai._rewrite_prompt(SENTENCES, NOTES, FACTS),
            ai.SENTENCES_SCHEMA,
            timeout=600,
        )
        data = json.loads(reply.text)
        check(
            not ai.schema_problems(data, ai.SENTENCES_SCHEMA, "rewrite") and data["sentences"],
            "rewrite fits format",
        )

        check({p.name for p in work.iterdir()} == given, "no files left in the work dir")
    after = conversation_ids()
    left = after - before
    check(not left, f"conversations cleaned (left behind: {sorted(left)})")
    problems = clean_problems(rec.model_calls, rec.cleaned, after)
    check(not problems, f"one clean per model call, each id gone ({problems})")
    print(f"agy {version}: {'FAILED' if failures else 'PASSED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
