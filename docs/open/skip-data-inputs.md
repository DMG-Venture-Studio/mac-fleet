# skip-data-inputs

Do data files (fixtures kept as JSON, CSV, SQL and the like) count among the things a test depends on when deciding whether it can be skipped? It matters because a changed data file can fail a test whose code did not change, so leaving data out would hide that failure, while counting a large data folder makes more tests run after any edit to it.

Recommendation: yes: every file a test is seen to read, and every file in the data folders a repository names in `fleet.toml`, for the reads the recording cannot see.
