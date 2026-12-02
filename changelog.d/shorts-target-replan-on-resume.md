### Fixed

- A resume with a new `--shorts-target` kept the Shorts a day had already planned: the
  flag only acts while the day plans its Shorts, and a resumed drive skips that step.
  Galley Head planned 2 Shorts under the one-per-drive cap and a resume with
  `--shorts-target 7` ended with 2 again. A finished day now records the flag it planned
  under, and a resume whose flag differs plans that day's Shorts again
  (`SHORTS-TARGET-CHANGED`), reusing the day master and the long-forms.
