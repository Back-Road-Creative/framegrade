## Narration (`gomoveshift narrate`)

Turns a short script into a voice-over in the owner's cloned voice with the
VoxCPM2 model. Code: `gomoveshift/narration.py`, CLI
`gomoveshift/cli/handlers/narrate.py`.

```
gomoveshift narrate SCRIPT.txt --out VOICE.wav --reference REF.wav \
    [--model PATH] [--say-as FILE.json] [--video IN.mp4 --mux OUT.mp4] [--dry-run]
```

`--model` defaults to the `GOMOVESHIFT_VOICE_MODEL` environment variable; one
of the two is required (for example a local copy of VoxCPM2 on the D: drive).
Install the model's libraries with `pip install 'gomoveshift[voice]'`; torch is
huge, so the extra is optional and imported only when a model is loaded.

## Approved settings

The owner approved these by ear on 2026-12-08 after two test rounds.

- Each sentence is spoken on its own (split after `.`, `!` or `?`) and joined
  with 0.7 s of silence.
- Every sentence is prefixed with `(relaxed, warm storyteller, unhurried, with feeling)`.
- `inference_timesteps=6`, `cfg_value=2.0`, `retry_badcase=False`, with the
  owner's reference wav.
- Say-as respellings run on the script before speaking, whole word and case
  sensitive. Built in: `Donegal` -> `Dunnygawl`. `Errigal` stays as spelled.

## Adding a respelling

Write a JSON object of word to respelling and pass it with `--say-as`; it is
merged over the built-ins:

```json
{"Sligo": "Slygo", "Donegal": "Dunnygawl"}
```

## CPU only

`CUDA_VISIBLE_DEVICES=""` is set before torch is imported, the run refuses if
torch still reports CUDA, and torch uses 4 threads. The run also refuses to
start when `/proc/meminfo` `MemAvailable` is under 12 GB.

## Measured cost

About 16x slower than real time on this PC: 62 s of voice took 17 minutes, with
11.1 GB peak memory. `--dry-run` prints the respelled sentences, the settings
and a rough estimate, and loads no model.

## Cache and receipt

Each sentence is saved as `VOICE.lines/<sha>.wav`, keyed on the sentence text,
style, settings, reference file hash and model path. Editing one sentence and
rerunning remakes only that one. `VOICE.receipt.json` records the settings, the
say-as map used, each sentence (spoken text, cache key, seconds, made or reused),
total audio seconds, generation seconds and peak memory.

## Mux

`--video IN.mp4 --mux OUT.mp4` mixes the voice over the video's own sound, with
the original ducked under the voice (`sidechaincompress`), and copies the video
stream. It refuses when the voice is longer than the video.
The output keeps the video's full length: the voice and the ducked sound are
padded with silence and the output is cut at the video's duration, so a voice
shorter than the clip never shortens it (`test_mux_keeps_the_whole_video_when_the_voice_is_shorter`,
real ffmpeg). A video with no sound track is not supported.

Checked by hand on 2026-12-08 against the real model and ffmpeg: a two-sentence
script made 7.6 s of voice in 282 s while a GPU render was running (model load
included); a rerun reused both lines in 0 s; the 62 s approved narration mixed
over the 98.6 s Day 21 reel kept 98.6 s of picture and sound.
