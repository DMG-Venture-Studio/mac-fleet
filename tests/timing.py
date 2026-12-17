"""The one allowed form of a wall-clock bound in a test: a measured time against the limit the product
promises, with the slack a fully loaded worker needs kept here and nowhere else."""

SLACK_FACTOR = 2
SLACK_SECONDS = 3.0


def within(seconds: float, limit: float, why: str) -> None:
    """Fail unless `seconds` stays under `limit` plus load headroom; `why` names the promise the limit is."""
    allowed = limit * SLACK_FACTOR + SLACK_SECONDS
    assert seconds < allowed, f"{why}: took {seconds:.2f}s, limit {limit}s (allowed {allowed:.1f}s under load)"
