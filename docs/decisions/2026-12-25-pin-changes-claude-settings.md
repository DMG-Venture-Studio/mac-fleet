# A pin may turn automatic updates off on a worker, and nowhere else

Date: 2026-12-25. Fili, asked "Do you approve the fleet-stays-current plan with all three recommendations?", this being the third of them, answered, verbatim: "yes i do". Source: `fleet-stays-current-approval-2026-12-25`. Built in the gate `fleet-stays-current`.

## Decided

**On a worker, `fleet doctor --pin` may turn automatic updates off for the pinned item, and prints the change and its undo.** Claude Code and serial-build update themselves, so without this a pinned old version would not last.

**On the main Mac, and in any project's committed settings, `--pin` changes nothing: it names the setting and refuses the pin.** To hold a version there, Fili changes the setting by hand first.

This narrows one point of `sandboxed-fleet-refuses`, "Fleet never changes a user's settings", for automatic updates on workers only. Everywhere else that rule stands.

## Rejected

- Changing the setting on the main Mac too: Fili works there, and a tool should not change those settings.
- Never changing it: no pin of Claude Code or serial-build would hold on a worker.

## Reopens if

Claude Code gains a way to hold one version that needs no settings change, or a worker is found with automatic updates off and no pin on it.
