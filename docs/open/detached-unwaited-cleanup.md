# detached-unwaited-cleanup

A detached lane nobody waits on keeps its warm slot and its directory on the worker, and a local one its unpacked tree, until `fleet collect --clean` or `fleet gc`. It matters because forgotten handles make the next exec of that repository colder.

Recommendation: leave it to `fleet gc` and `fleet collect --clean` as for any lane, rather than adding a reaper the stage does not need.

Taken at approval of detach-and-fast-tests under the standing order to build until exec-anywhere, on its recommendation; the owner has not answered it.
