# load-unreadable-lets-runs-go

When fleet cannot read the main Mac's load (the read fails, or gives a negative or not-a-number value), should a run that fleet would start on the main Mac go ahead, or wait as if the Mac were busy? `driver-load-guard` lets it go with one line saying the load could not be read, and `fleet status --can-start` exits 2.

It matters because waiting on a broken reading would block work on the main Mac for no measured reason, while letting it go can start a run on a Mac that is in fact full.

Recommendation: let it go; the fleet never blocks work on a broken reading (decision `project-scope`).
