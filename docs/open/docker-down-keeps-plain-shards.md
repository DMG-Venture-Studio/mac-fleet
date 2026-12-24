# docker-down-keeps-plain-shards

The roadmap says a worker whose engine refuses writes "is not given Docker work or test shards", which could mean no shards at all.

Recommendation: Refuse only jobs and shards that need Docker (`needs.docker`, `--docker`, a repository's `test_needs`); a suite with no Docker tests would otherwise lose a worker for nothing. Cost: a repository whose suite dials Docker without declaring `test_needs = {docker = true}` can still get a shard there and fail, as it can today on a worker with no Docker; `fleet doctor`'s warning names the declaration.

Taken at approval of lane-env-hygiene under the standing order to build until exec-anywhere, on its recommendation; the owner has not answered it.
