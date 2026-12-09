### Fixed

- Every refusal and hold now reaches the owner's phone. `queue_check_failed` alerts are pushed;
  `day-reels --apply` pushes a refusal it wrote even if the run then died, and pushes a Drive or
  inbox read error or a crash; a missing push address is retried every cycle, reported on the run
  (`DAY_REELS N alert(s) not pushed`, exit 1) and counted by `/healthz`, and a send that answers
  nothing is no longer recorded as delivered. One test walks every alert kind and request state.
