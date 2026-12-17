# wait-structural-misfit

When every reachable worker is a misfit for a `fleet test` run (missing a tool, Docker or the arch it needs, on battery, or smaller than the job), should the run go here or be refused? It matters because waiting cannot help in that case, and the roadmap said a run goes here only when no worker is reachable or it is asked to.

Recommendation: run here, split across local processes, with the first stderr line naming the misfit, because waiting cannot help and the local run is split, bounded by this Mac's threads and announced. It widens the roadmap's "runs here only when no worker is reachable or asked".

Taken at approval of fair-test-placement under the standing order to build until exec-anywhere, on its recommendation; the owner has not answered it.
