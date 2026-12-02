### Fixed

- `queue attest-bracket-place --apply` refused with `[Errno 1] Operation not permitted` on
  the output drive and wrote nothing. That drive is a drvfs mount where every file shows the
  pipeline user as owner, and the `.pre-attest` backup used `copy2`, which also copies the
  file's mode and times, which only the owner may do. The backup now copies the contents only.
