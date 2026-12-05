"""Rehearse a real day's post end to end before its slot, and drill known failures.

``gomoveshift rehearse`` runs a day reel through the code that will post it (queueing,
the queue-time checks, the owner's approval, the scheduler's slot, the drain at a
simulated clock, the story step, the first comments) against a COPY of the posting
machine's data. Every platform is answered by a recording fake at its network
call (:mod:`.fakes`), every other outbound connection is refused
(:mod:`.sandbox`), and the report says what each platform would have received.

``gomoveshift drill`` injects one known failure into a rehearsal and checks that it
is either recovered from or alerted on before the slot (:mod:`.drills`).
"""
