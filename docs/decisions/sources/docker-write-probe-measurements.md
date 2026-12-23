# Measurements for `docker-write-probe`

Both workers, 2026-12-23, through `fleet exec --host <w>`: `lane docker-check --refresh` (the lane runner's write check: list volumes, create one, remove it, through the engine's socket) timed ten times back to back, the state file removed before each. Both workers were running other sessions' containers (i9a 10, i9b 6) and were loaded (load1 about 7 on i9a, 20 on i9b). Endpoint on both: the OrbStack socket. No probe volume was left behind. Output, seconds:

    i9a  0.215 0.227 0.208 0.213 0.243 0.220 0.226 0.237 0.274 0.268   (median 0.227)
    i9b  0.470 0.460 0.438 0.398 0.383 0.403 0.390 0.363 0.375 0.386   (median 0.394)

Idle measurement: not taken as planned. OrbStack on neither worker could be idle, because other sessions' containers were running and may not be stopped, so whether a check every 300 s keeps an otherwise idle engine awake is not shown either way.
