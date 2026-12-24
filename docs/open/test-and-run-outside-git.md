# test-and-run-outside-git

Should `fleet test` (a pytest suite split across the worker Macs) and `fleet run --wait` (run a job file and wait for it) also work in a folder that is not a git repository? Today both need one, because git is how fleet packs up a folder to send it. The gate `exec-anywhere` changes only `fleet exec` (run one command on a worker). It matters because a session that reaches for `fleet test` in such a folder still gets "could not start" (exit 125) and has to run pytest itself.

Recommendation: not in `exec-anywhere`, whose order brief names `fleet exec` only. A session told that the fleet failed already runs the work locally, so nothing is blocked. File a gate if a real project without a repository asks for it.
