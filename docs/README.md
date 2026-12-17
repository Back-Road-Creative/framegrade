# Documentation index

Start with [install.md](install.md), then the [project README](../README.md)
for the command and environment reference. Pages are grouped by what they
cover. The numbered notes in [pipeline/](pipeline/) are the per-feature design
and behaviour records; [pipeline/_preamble.md](pipeline/_preamble.md) says how
to read them.

## Install and operate

- [install.md](install.md): local install, CPU-only install, Docker console.
- [gpu-checks.md](gpu-checks.md): what hosted CI cannot prove about GPU paths, and the checks to run on a GPU host.
- [host-worker.md](host-worker.md): the host GPU worker that runs requests the console container spools.
- [outbound.md](outbound.md): every outbound host the code names, and why.
- [console-inventory.md](console-inventory.md): what each console page and action does and what backs it.

## Pipeline reference

- [pipeline-internals.md](pipeline-internals.md): implementation reference for debugging a stage.
- [pipeline-graph.md](pipeline-graph.md): the generated stage and phase graph.
- [unattended-cadence.md](unattended-cadence.md): where publish slots come from.
- [w9c2-final-text-bind.md](w9c2-final-text-bind.md): the final-text byte-bind on publication.
- [w9c3-short-tags.md](w9c3-short-tags.md): which tags a Short may carry.
- [pipeline/](pipeline/): the numbered feature notes, from location labels (01) to the Shorts interactive family and per-short OST skip (181) to the dropped long-form title-segment burn (182), the queued-Shorts text sync (183), `health publish` (184), replacing scheduled uploads after a re-render (185), the weekly growth review (186), owner lines on posts (187), the licensed-music test on Facebook and Instagram Shorts (188), a heal resume taking the backlog row's GPX when the recipe's is gone (189), `health backlog` (190), a running render holding back only what conflicts with it (191) the used-media ledger that keeps posted photos out of new picks (192), the reel sound check (193) photos enhanced before the pick, phone clips stabilised and graded (194), the route-story plan and pathway checks (195) the trail film keeping every photo with place names (196) road privacy zones with fast driving (197) the shared place resolver (198), `narrate`, the owner-voice voice-over (199) and heavy side jobs yielding to renders (200). Each number is used once; the GPU grade chain spike (159) and the blur composite ablation (154) are the measured spikes.

## Route Story

- [route-story-sources.md](route-story-sources.md): free public map source fetchers and their licences.
- [route-story-bundle.md](route-story-bundle.md): the offline map asset bundle.
- [route-story-planner.md](route-story-planner.md): the renderer-independent shot planner.
- [route-story-scene.md](route-story-scene.md): the scene page and capture harness.

## Photos

- [astro-quality-contract.md](astro-quality-contract.md): measure astro quality on a synthetic product, not by eye.
- [astro-natural-recipe.md](astro-natural-recipe.md): the Natural, Accent and Bold presets.
- [style-groundtruth.md](style-groundtruth.md): how the photo style picker is scored.
- [night-projects.md](night-projects.md): private night projects.
- [night-render.md](night-render.md): rendering a verified linear stack.
- [night-storage.md](night-storage.md): read-only night project storage.
- [night-library.md](night-library.md): night projects in the media library.
- [night-job-evidence.md](night-job-evidence.md): night worker outcome evidence.

## Social publishing

- [journal-day.md](journal-day.md): a journal day from photos and notes (free ranking, one small AI call, checks).
- [day-reel-rules.md](day-reel-rules.md): the owner's day-reel rules (R11 3 h after the photo post, R2 2 h between reels, and the rest).
- [social-publishing-status.md](social-publishing-status.md): what works today, per platform.
- [social-publishing-plan-contract.md](social-publishing-plan-contract.md): the publish-plan records.
- [social-publishing-plan-builder.md](social-publishing-plan-builder.md): building a plan from Phase D inputs.
- [social-publishing-payload-mapping.md](social-publishing-payload-mapping.md): CSV row to platform payload.
- [social-publishing-queue.md](social-publishing-queue.md): the durable delivery queue.
- [social-publishing-dispatch.md](social-publishing-dispatch.md): the drain loop.
- [rehearsal.md](rehearsal.md): `gomoveshift rehearse` and `gomoveshift drill`, the dry-run rehearsal of a day reel on a copy of the posting machine's data, and the runbook.
- [social-publishing-youtube.md](social-publishing-youtube.md): YouTube Shorts adapter.
- [social-publishing-meta.md](social-publishing-meta.md): Meta credentials and publishing.
- [social-publishing-facebook.md](social-publishing-facebook.md): Facebook Reels adapter.
- [facebook-queued-intent.md](facebook-queued-intent.md): publication intent, timing and uncertain-upload recovery.
- [facebook-page-photo-client.md](facebook-page-photo-client.md): unwired private-byte Page photo transport and qualification limits.
- [facebook-page-photo-delivery.md](facebook-page-photo-delivery.md): durable photo attempts, trusted authority and read-only recovery.
- [facebook-page-photo-set-delivery.md](facebook-page-photo-set-delivery.md): one Page post with 2-10 approved photos, unpublished uploads then one feed write, held on any lost answer.
- [instagram-photo-delivery.md](instagram-photo-delivery.md): one Instagram photo or carousel post; each image URL must serve the approved bytes, publish checkpointed and never repeated.
- [facebook-reel-delivery.md](facebook-reel-delivery.md): exact approved video delivery, execution windows and durable uncertain-write recovery.
- [social-publishing-tiktok.md](social-publishing-tiktok.md): TikTok Direct Post adapter.

## Social metrics

- [social-metrics-observations.md](social-metrics-observations.md): comparable metrics versus honestly missing ones.
- [social-metrics-long-form.md](social-metrics-long-form.md): long-form tracking.
- [social-metrics-volume.md](social-metrics-volume.md): volume and cadence are decided by Waypost.
- [seo-feedback-stale.md](seo-feedback-stale.md): the `seo_feedback_stale` health rule and `shorts_arm_decisions.json`.
- [social-metrics-best-times.md](social-metrics-best-times.md): the best-time table.
- [social-metrics-decline.md](social-metrics-decline.md): platform decline detection.
- [social-metrics-anomaly.md](social-metrics-anomaly.md): post-level anomaly detection.
- [facebook-metrics.md](facebook-metrics.md): Facebook Reel plays and watch time, kept apart from video views.
