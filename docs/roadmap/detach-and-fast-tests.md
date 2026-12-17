# detach-and-fast-tests

Builds: `fleet exec --detach`, which returns a handle at once, and `fleet wait --any`, which returns as soon as the first of several handles finishes; and a `fleet test` whose fixed start-up cost is cut by caching the collected test list.

Demo: An agent launches three detached jobs of different lengths and sees `fleet wait --any` return the shortest first; then runs the same `fleet test` twice and sees the second start faster, with the cache hit named in its summary. Break it: wait on a made-up handle beside a real one, and confirm only the made-up one is refused, by name.

Depends on: none.

Decided: The fleet stays optional: a detached job with no worker runs locally and still returns a handle (see `project-scope`).

Decide by proof: none.

Open: none.

QA: The suite passes on the fleet; `fleet exec --detach` and `fleet wait --any` have tests; a second `fleet test` run reports a collection-cache hit.

Tried to break: Made-up and finished handles, waiting on the same handle twice, a worker dropping mid-job, a stale collection cache after a test file changes, and running with no worker reachable.

Acceptance: Three detached jobs come back in the order they finish, and a repeated test run starts faster: "Sessions launch work on the fleet and keep going."
