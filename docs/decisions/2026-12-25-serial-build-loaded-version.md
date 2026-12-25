# Fleet's restart line covers the fleet plugin only

Date: 2026-12-25. Fili, asked "Do you approve the fleet-stays-current plan with all three recommendations?", this being the second of them, answered, verbatim: "yes i do". Source: `fleet-stays-current-approval-2026-12-25`. Built in the gate `fleet-stays-current`.

## Decided

**At session start, fleet says "restart to pick up fleet <version>" for its own plugin, and says nothing of the kind for serial-build.** A session-start hook learns only its own plugin's folder, so fleet cannot tell which serial-build version a session loaded. `fleet doctor` still lists serial-build's installed and latest versions. This narrows the gate's roadmap text, which had the line cover both plugins.

**Serial-build is asked to add its own restart line.** The request belongs to the serial-build project and is filed there, not built here. Until that project adds it, a session on an older serial-build is not told to restart.

## Rejected

- Reading serial-build's private files to find out: they change without notice, and fleet would break with them.

## Reopens if

Claude Code tells a hook which versions of other plugins the session loaded.
