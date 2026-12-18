# main-mac-shard-cores

How many of the main Mac's cores may `fleet test` shards use when `speed-aware-sharding` sends it plain tests? It matters because the main Mac is where Fili's sessions run: too many and their commands slow down, too few and the main Mac's speed is wasted.

Recommendation: 4 of the main Mac's 8 cores (a setting under `[test]` in `fleet.toml`), taken only while the main Mac's load is under the limit `driver-load-guard` set, because that leaves half the Mac for Fili's sessions and the load limit already stops a busy Mac from taking more.
