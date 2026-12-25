# mcp-tools-on-the-main-mac

May the fleet's MCP tools (the typed tools a Claude session calls directly, built in the gate `fleet-mcp-server`) run a command on the main Mac when no worker can take it, or bring a worker's file changes back into the checkout there?

Why it matters: Claude Code can put a sandbox around a session's shell commands, which limits what they can read, write and reach. It does not put one around MCP servers. A tool that ran a command here, or wrote a worker's changes here, would let a sandboxed session do both outside its sandbox, after one approval of the tool. Refusing means that with no worker reachable the session makes a second call, in the shell, and that bringing changes back stays a shell command (`fleet exec --pull`).

Recommendation: no. The tools use workers only, and answer with the shell command to run otherwise. The fleet stays optional either way, since the session carries on in the shell.
