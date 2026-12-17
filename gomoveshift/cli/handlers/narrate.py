"""``gomoveshift narrate SCRIPT --out VOICE.wav --reference REF.wav``: voice-over in the owner's voice."""

from __future__ import annotations

import os
from pathlib import Path

from ... import narration

__all__ = ["cmd_narrate"]

MODEL_ENV = "GOMOVESHIFT_VOICE_MODEL"


def cmd_narrate(args, config=None, model_factory=None) -> int:
    model = args.model or os.environ.get(MODEL_ENV)
    if not model and not args.dry_run:
        print(f"narrate: pass --model PATH or set {MODEL_ENV}")
        return 2
    if bool(args.video) != bool(args.mux):
        print("narrate: --video and --mux go together")
        return 2
    try:
        say_as = narration.load_say_as(args.say_as)
        text = Path(args.script).read_text(encoding="utf-8")
        if args.dry_run:
            sentences = [narration.apply_say_as(s, say_as) for s in narration.split_sentences(text)]
            print(f"{len(sentences)} sentences:")
            for s in sentences:
                print(f"  {s}")
            for k, v in narration.settings().items():
                print(f"  {k}: {v}")
            print(f"  say_as: {say_as}")
            print(
                f"estimated time: about {narration.estimate_seconds(sentences) / 60:.0f} min (16x real time)"
            )
            return 0
        kwargs = {"model_factory": model_factory} if model_factory else {}
        receipt = narration.narrate(
            text, out=args.out, reference=args.reference, model_path=model, say_as=say_as, **kwargs
        )
        print(f"voice: {args.out}  ({receipt['total_audio_seconds']} s audio, "
              f"{receipt['generation_seconds']} s to make)")  # fmt: skip
        if args.video:
            narration.mux_voice(args.out, args.video, args.mux)
            print(f"muxed: {args.mux}")
    except (narration.NarrationError, OSError, ValueError) as exc:
        print(f"narrate: {exc}")
        return 1
    return 0
