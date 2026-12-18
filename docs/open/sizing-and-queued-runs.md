# sizing-and-queued-runs

The roadmap's sizing command for `driver-load-guard` and the queued big run that fleet starts itself (with that gate's first QA line) are needed by neither the gate's demo nor its acceptance sentence, and keeping them pushes the gate's plan past the ledger's 15000-byte limit. Should they leave `driver-load-guard` for a gate of their own?

It matters because Fili asked for the capacity view and queued starts when answering `fair-test-share-cap` (and they answer that decision's cost: a small run started after a large one waits for the large one's shards), so moving them must not lose them.

Recommendation: intake files them as the gate `sizing-and-queued-runs` right after `driver-load-guard`, before `exec-anywhere`, with a dated record that the capacity view and queued starts Fili asked for in `fair-test-share-cap` (and its small-run-after-large-run cost) moved there; `driver-load-guard` builds the lane figure (how many lanes a new caller may take) only.
