# collect-cache-outside-key

A test parametrized from data outside any `.py` file that holds tests (a data file, a list in a source module) can gain a case the collection cache misses, which would then not run; a removed case hits the `not found` fallback. It matters because a cached collection could silently skip a new test case.

Recommendation: accept it for this gate, because keying on every file's content throws the cache away on every edit; `--recollect` forces a fresh collection and CI's full run never uses the cache. Revisit in affected-tests, which records each test's inputs.

Taken at approval of detach-and-fast-tests under the standing order to build until exec-anywhere, on its recommendation; the owner has not answered it.
