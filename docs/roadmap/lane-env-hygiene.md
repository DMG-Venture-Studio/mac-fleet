# lane-env-hygiene

Builds: three fixes to what a test lane sees. Lanes reach the worker's working Docker: the lane exports DOCKER_HOST from the worker's active Docker context, so tests that dial the default socket path work on a worker that moved from Docker Desktop to OrbStack, where that path still points at Docker Desktop. Each shard gets its own range of network ports in an environment variable, so shards on one worker stop clashing over fixed ports. Past test times are kept per repository rather than per checkout folder, so a second checkout or a worktree of the same repository splits its suite by real times instead of guesses. A worker's Docker counts as up only when its engine can write: the probe makes a small write to the engine (a volume created and removed, or a container started) rather than only finding the socket, and a worker whose engine refuses writes is shown as Docker down with the reason and is not given Docker work or test shards. (On 2026-12-17 i9a's OrbStack data disk was forced read-only after an I/O error at 02:28; `fleet status` still read Docker up, and every prove-land whole-suite run lost i9a's shards.)

Demo: An agent runs a test that dials the default Docker socket in a lane on a worker whose context is OrbStack and sees it reach Docker; runs two shards on one worker that each print their port range and sees the ranges differ; runs a suite from a second checkout of a repository that already has test times and sees the summary report almost no guessed durations. Break it: a worker with no Docker at all still fails the Docker test with a message naming the missing engine, not a wrong socket path.

Depends on: fair-test-placement.

Decided: The fleet stays optional (see `project-scope`).

Decide by proof: none.

Open: none.

QA: A probe against an engine that refuses writes reads Docker down with the reason, and no Docker job or test shard is placed there. Tests for the DOCKER_HOST export from a context, the per-shard port range, and the duration store keyed by repository identity with a migration from the old per-folder files. The suite passes on the fleet.

Tried to break: a context whose socket is missing; two runs on one worker at once using port ranges; a repository with no remote; two different repositories with the same folder name; an old per-folder duration file left behind.

Acceptance: A second checkout's test run splits evenly on real times and its Docker tests pass in lanes: "Test lanes see the same world CI does."
