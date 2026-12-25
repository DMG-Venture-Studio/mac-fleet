# lane-stop-unknown-id

Should `lane stop <id>`, run by hand on a worker, say so when the worker has no such lane? `lane` is the runner script on each worker that starts and stops jobs. Today a mistyped id prints `stopped <id>` and exits 0, so the person believes a job ended that may still be running. From reading the code, not from a run: with no time given, the worker also refuses every new job with that id for an hour, because the stop leaves a mark meant for a start that has yet to arrive.

It matters little: fleet itself always sends the time, and nobody is meant to work on the workers directly. Recommendation: with no time given, answer "no such lane", exit with an error and leave no mark; fleet's own stops keep the mark. Settle it after the choice about interrupted starts in `driver-load-guard`, which may remove the mark altogether. It came from the last attack run on that gate.
