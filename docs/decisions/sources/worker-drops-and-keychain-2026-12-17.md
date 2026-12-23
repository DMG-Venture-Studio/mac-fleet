# Source: i9a drops off the network, and lanes fail on the keychain

What it is: a finding from the prove-land project, sent by another Claude session to this intake as one more item of the batch filed as `prove-land-fleet-findings-2026-12-17`; plus what `fleet doctor` said when this intake checked it.
Who wrote it: the prove-land session; the doctor output is the fleet's own.
Acted on by: the gate `worker-stays-reachable`.

Verbatim:

> From prove-land, one more for your batch. `fleet doctor` reports i9a DOWN: "Can't reach it: ssh: connect to host 100.88.8.89 port 22: Operation timed out", "10 lane(s) lost here in the window, fix: Check sleep settings and Wi-Fi vs Ethernet", and "harness auth [i9a]: Lane 1216-8454-6 failed with keychain". i9a has dropped off the tailnet at least twice tonight (about 22:50 and again about 23:20), while i9b stays up on a direct LAN path. File it as its own item, with the evidence: i9a's sleep, network and keychain settings.

Seen by this intake the same evening:

- `fleet doctor`, a few minutes later: "6 error(s), 5 warning(s), 74 note(s) · i9a up, i9b DOWN". "harness auth" errors with "keychain" on i9a (lane 1216-8454-6) and on i9b (lanes 1216-64c4-3, 1216-d026-5, 1216-f45a-2, 1216-9fb5-1). "reachable [i9b]: Can't reach it: timeout". "flapping [i9a]: Went up and down 12 times in the probe history; fix: Check sleep settings and Wi-Fi vs Ethernet". "lost lanes": 10 on i9a, 11 on i9b.
- A `fleet test` run of this repository's suite about half an hour earlier: "no worker fits (i9a: unreachable (ssh: connect to host 100.88.8.89 port 22: Operation timed out); i9b: on battery)", so the whole suite ran on the main Mac.
- Provisioning already keeps a laptop worker awake on battery as well as on its charger: `fleet.toml` sets `[laptop] lid_closed = true`, so `fleet up` runs `pmset -a disablesleep 1` after `pmset -c sleep 0`. Sleep on battery therefore does not explain the drops on its own. Provisioning also asks, as a hands-on step, for the battery manager AlDente's charge limit to be set to 60%; AlDente can run a plugged-in Mac from its battery, and fleet decides "on battery" only from `pmset -g ps`.
- The settings the sender asked for (each worker's `pmset -g`, network service order, Tailscale path, and whether `~/.fleet/secrets.env` holds the Claude token) were not read: i9a was unreachable while this was filed, and fleet does not change or inspect a worker by hand.

Fili's own words, relayed by the same prove-land session afterwards:

> they're both on, i think i9a was borking because the battery manager was set at 60 and something wonky was going on with it turning off the display, i changed that in settings

So both workers were on their chargers; i9a's battery manager (a 60% charge limit) and a display-sleep setting are Fili's suspected cause, and he changed them by hand.
