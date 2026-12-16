# Runs in the lane's checkout after the command, whatever happened: success, failure, Ctrl-C on the
# driver, `fleet stop`. Ctrl-C and hang-ups are ignored while it runs, and `fleet stop` waits up to two
# minutes for it. FLEET_RC is the command's exit code.

[ -f compose.yaml ] || exit 0

if [ -n "${FLEET_SLOT:-}" ] && [ "${STACK_KEEP_WARM:-1}" = 1 ]; then
  # A warm slot: keep the stack up for the next lane in this slot. `fleet gc` never removes it while
  # the slot exists; delete the slot (or set STACK_KEEP_WARM=0) to have it torn down.
  exit 0
fi

# A fresh worktree (slots full or turned off) is removed after the lane, so its stack must go too,
# volumes included. Anything left behind anyway is what `fleet gc` finds.
python3 tools/stacks.py down
