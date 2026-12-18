# Fleet's bulky folders end in `.noindex` so Spotlight skips them

Date: 2026-12-18. Decided by the builder of `driver-load-guard` from a measurement; no open question.

## Decided

**A folder name ending in `.noindex` is what keeps Spotlight out.** Measured on the main Mac (macOS, `mdfind` after 20 s): a unique word written into a plain folder under `~/Documents`, into an `x.noindex` folder under it, and into a folder holding a `.metadata_never_index` file. `mdfind` returned the plain file and the file under the `.metadata_never_index` folder; it did not return the file under `x.noindex`. So the first kind Spotlight skips is the `.noindex` ending; a `.metadata_never_index` file in a subfolder does nothing there.

Fleet gives that ending to the bulky folders it writes on the main Mac: a detached job's checkout (`tree.noindex`), a test run's folder (shard logs and junit), the collected-test cache, and the snapshot and hand-off temporary folders. The state root and its small records (leases, active test-run records, detached records, keys) keep their names.

What it buys: less Spotlight CPU while shards stream logs and checkouts appear and vanish. What it costs: a test run's folder is `<run>.noindex`, so a tool that guessed the old name needs the printed path; the collect cache starts empty once.

## Rejected

- A `.metadata_never_index` file in each bulky folder: measured to have no effect below a volume root.
- Changing a system Spotlight setting: outside what fleet may touch.

## Reopens if

A macOS release stops honouring the `.noindex` ending.
