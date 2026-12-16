# Runs in the lane's checkout before the command (fleet's lane runner sources it in a login shell).
# FLEET_SLOT is the slot number (empty in a fresh worktree), FLEET_LANE the lane id, FLEET_CPUS the
# CPU threads the job holds. A non-zero exit skips the command; .fleet/lane-post.sh still runs.

# Dependencies: in a warm slot .venv is still here from the last lane, so this is a quick no-op.
uv sync --frozen -q || exit $?

# The stack: same path, same project name and ports, so the stack the last lane in this slot left
# running is reused. `up --wait` only starts what isn't running and returns once it's healthy.
if [ -f compose.yaml ]; then
  python3 tools/stacks.py up || exit $?
fi
