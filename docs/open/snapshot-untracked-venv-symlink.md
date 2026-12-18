# snapshot-untracked-venv-symlink

A user's repository whose `.venv` is an untracked symlink (a worktree tool links it, and `.venv/` in `.gitignore` matches only a folder) has the link sent in the snapshot, and every `fleet exec` or `fleet test` that creates a virtual environment on a worker fails with `File exists`. It matters because the session reads that as its own command failing.

Recommendation: in lane-env-hygiene, have the snapshot leave out an untracked symlink that points outside the repository, with one stderr line naming it, because such a link can never resolve on a worker; this gate fixes only this repository's `.gitignore`.

Taken at approval of detach-and-fast-tests under the standing order to build until exec-anywhere, on its recommendation; the owner has not answered it.
