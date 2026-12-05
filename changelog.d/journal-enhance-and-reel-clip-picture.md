### Added

- A journal day's photos are developed (measured denoise, exposure, contrast, white balance, colour, sharpening) before they are scored and picked; the website and Instagram picks, the drafting model and the photo reel all use that one developed file, cached under `<out>/enhanced/`. A photo that cannot be developed blocks the day, naming it.
- Phone clips in day reels are stabilised (vidstab, kept only when it measurably steadied the clip) and given the measured grade in its video mode before the privacy render; the text is burned after. What both did is in the reel evidence's `picture`. An ffmpeg without libvidstab holds the reel, and `gomoveshift doctor` fails `day_reel_picture` on such a host.
