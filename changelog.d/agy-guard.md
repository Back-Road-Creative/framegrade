### Added

- A passed `llm-check` prices the run's Antigravity calls at $0 in the spend ledger, and the summary says "at no charge (Antigravity plan quota)" when no Claude call ran. If the credits balance changes during the run, its Antigravity lines are marked not counted and the run reports an error.
- `journal-day` re-reads `/credits` even when the run raises, and a changed balance voids only that invocation's Antigravity ledger lines (each is stamped with a per-run check id), not earlier checked runs of the same day. The void runs under the ledger's lock, so a line appended meanwhile is kept.
