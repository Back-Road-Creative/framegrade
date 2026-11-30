### Fixed

- The cleanliness check's maintenance test now compares a PR against its merge base, so a PR that is only behind a `tools/` or `ci/` change on main no longer waits on an enforcement approval it never asked for.
