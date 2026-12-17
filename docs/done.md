# Done

Role: shipped gates, each with the proof that it still works. A gate enters this file only after
Fili ran its demo and said its acceptance sentence (or, for a gate whose approved plan
says `Demo by: agent`, after every command in its Proof block passed), and only through the plugin's
ship-gate script, which refuses while the red lane's record is not clear or a proof fails; "is it
still done" is then a command, not a negotiation. The handoff re-runs every Proof block, and a failure moves the gate
back to the roadmap as a regression gate. This is the only progress tracking in the docs.

Format: a heading per gate slug; a Date: line; Proof: followed by an indented command block, or
Manual: followed by the steps, for what no command can show; Tried to break: what the red lane
attempted, with each red finding's slug and the proof command that now guards it (a finding
whose own test the suite runs is named without one); and Accepted: Fili's words after
running the demo, verbatim, or, for a `Demo by: agent` gate, the script's words saying it was
accepted on its proofs and that no demo was run. The last gate of a stage carries "Stage demo
owed:", and Fili's demo of that stage is an entry of its own, "Stage demo:".
