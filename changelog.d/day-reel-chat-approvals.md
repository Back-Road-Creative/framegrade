### Added

- A day reel the owner approved in a chat is recorded once, verbatim (`chat message <id> by owner at <ISO time>: "<words>"`) and bound to its render, in the same write as its queued rows: `queue add --approved-in-chat`, `journal-day --reel-approved-in-chat`, the request's `approved_in_chat`, or `day-reels record-approval --evidence`. It then posts in its slot without asking again; a line in any other form is refused and nothing is queued. Alerts and feeds name `chat` as its approval source.
