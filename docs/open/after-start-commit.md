# after-start-commit

When one queued job waits for another, which commit should the waiting job start from: the repository's own commit, as every job does today, or the branch the first job produced?

Why it matters: fleet never merges, so overnight the first job's work sits on its own branch. A second job that needs that work cannot see it from the repository's commit and would fail or redo it. Starting from the branch means building on work nobody has reviewed: rejecting the first branch then throws away the second too.

Recommendation: the repository's commit by default; a job may ask to start from the branch of the job it waits for, accepted only when there is exactly one such job and it is in the same repository, and `fleet digest` says which branch it was built on. The gate `race-and-night-shift` builds that unless the owner answers otherwise.
