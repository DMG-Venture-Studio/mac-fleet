# Measurements for `fair-test-share-cap`

Real fleet (two workers, 32 CPU threads, about 23 lanes free), `fleet test --cpus 1`, a throwaway suite of 4-second sleep tests, each run its own checkout. The fleet had about 20 shards of room. Output of the measurement script, verbatim: wall seconds, the run's share in shards, where it ran.

Time alone: the large run (80 tests, 80 shards asked) 47.0 s, share 21; the small run (5 tests) 18.8 s; one equal run (20 tests) 40.9 s.

Large run first, small run 1 s later (the small run's record did not exist yet when the large run placed):

    #1 large 49.3 s share 21   small 51.4 s share 5
    #2 large 48.7 s share 21   small 51.8 s share 5
    #3 large 49.3 s share 21   small 55.1 s share 5

Small run first, large run 1 s later (the small run planned first):

    #1 small 28.1 s share 5   large 59.0 s share 12
    #2 small 18.0 s share 5   large 63.5 s share 8
    #3 small 27.9 s share 5   large 51.1 s share 13

Three equal runs in the same second (each 20 tests):

    #1 33.4 s, 35.9 s, 37.7 s   share 7 each
    #2 40.1 s, 36.6 s, 38.2 s   share 7 each
    #3 37.3 s, 36.0 s, 37.6 s   share 7 each
