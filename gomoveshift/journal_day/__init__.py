"""``gomoveshift journal-day``: turn a day's photos and the owner's notes into a
ready "<YYYY-MM-DD> post picks" folder, captions and a review page, with one small AI
call at most.

Free, deterministic steps pick and rank the photos (sharpness, exposure, colour,
near-duplicates, EXIF GPS matched to the places named in the notes). One small
model call tidies the notes and places the photos in the story. Deterministic
checks then refuse added numbers, a missing unit, a bad photo marker or a photo
the model saw a face in, before anything is written for publishing.

This package imports only numpy, OpenCV and Pillow so it runs without the video
pipeline's heavy imports. See ``docs/journal-day.md``.
"""
