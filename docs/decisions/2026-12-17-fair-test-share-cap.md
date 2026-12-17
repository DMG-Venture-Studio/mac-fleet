# Fair share of the fleet between test runs: max-min, not half the pool

Date: 2026-12-17. Decided under the owner's standing order to build until exec-anywhere ships, on the recommendation of the open question `fair-share-cap-measurement`; the owner has not answered it. Measurements: `fair-test-share-cap-measurements` under decision sources.

## Decided

**Each run's share is max-min over the runs counted.** A run that wants less than an equal split keeps what it wants and the rest is split equally. It holds for any number of runs, and a lone run still takes everything.

**It meets the criterion on the real fleet, three times each.** Criterion: a run finishes within its time alone times the runs it overlapped, plus 20 s, and the small run within its time alone plus 30 s.

- Small run planned first, large run (4 times the fleet) 1 s later: the small run took 18.0 to 28.1 s against a limit of 48.8 s; the large run took 51.1 to 63.5 s against a limit of 114 s.
- Three equal runs in the same second: 33.4 to 40.1 s each against a limit of 142.7 s, each with a share of 7 shards.

**What it costs.** A small run that starts after a large one has already placed gets no shards until the large one's shards end: it took 51.4 to 55.1 s against a limit of 48.8 s, so that order fails the small-run criterion. Waiting for a lane is the right outcome there (the run still finishes, and nothing falls back to this Mac), but the criterion does not hold for it, and no cap option fixes it: a run not yet recorded cannot be counted.

## Rejected

- Half the pool per run: it is the same as max-min for two runs and gives a large run half the pool whatever the others want, so a third run, or a small one, gets less than it can use. It was not measured: with an unplanned run counting as an equal split the two give the same numbers.
- No cap: the baseline, never chosen. A run placed first takes the whole fleet and everyone else waits.

## Reopens if

Small runs started just after a large one must also finish in time: then a placed run would have to give lanes back as others arrive (a structural change to what a run holds), or a run would have to place only after a short settling pause.
