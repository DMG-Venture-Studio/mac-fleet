# here-shards-port-ranges

Local shards on the main Mac, from `--here` or from the fallback when no worker can take the run, get no port range.

Recommendation: Leave them out of this gate, which is about lanes; the `fleet-offload` skill tells callers a missing `FLEET_PORT_BASE` means "pick your own ports".

Taken at approval of lane-env-hygiene under the standing order to build until exec-anywhere, on its recommendation; the owner has not answered it.
