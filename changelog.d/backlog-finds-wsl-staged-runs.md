### Fixed

- The hourly backlog now publishes, heals and holds a drive from its newest `resume.json` under the stages root or the cache home. Before, a re-run staged inside WSL with `GMS_INTERMEDIATE_DIR` because C: was short was invisible to it, and the publish retry refused the old `/mnt/c` copy as stale (issue 697). A refusal now names every root it searched.
