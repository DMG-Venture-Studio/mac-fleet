#!/usr/bin/env bash
# Prepare a Mac to join the fleet. Run once, in Terminal on the new Mac:
#
#   bash bootstrap.sh i9c
#
# It names the Mac fleet-<name>, installs Homebrew and Tailscale, turns on SSH,
# fixes PATH for non-interactive SSH, and allows passwordless pmset (nothing else).
# Then run `./fleet up` on your main Mac.
set -euo pipefail

PREFIX="${FLEET_PREFIX:-fleet-}"
NAME="${1:-}"

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || die "this script is for macOS"
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "usage: bash bootstrap.sh <name>   (lowercase letters, digits, dashes)"
[[ $EUID -ne 0 ]] || die "run as your normal user, not with sudo"
HOST="${PREFIX}${NAME}"

say "Asking for your password once (sudo)"
sudo -v
while true; do sudo -n true; sleep 50; kill -0 "$$" || exit; done 2>/dev/null &

say "Naming this Mac ${HOST}"
sudo scutil --set ComputerName "$HOST"
sudo scutil --set LocalHostName "$HOST"
sudo scutil --set HostName "$HOST"

say "Homebrew"
BREW=""
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && BREW="$b" && break; done
if [[ -z "$BREW" ]]; then
  NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && BREW="$b" && break; done
fi
[[ -n "$BREW" ]] || die "Homebrew install failed"
eval "$("$BREW" shellenv)"

say "PATH for non-interactive SSH"
mkdir -p "$HOME/.fleet"
cat > "$HOME/.fleet/env" <<'EOF'
# Managed by fleet. Puts Homebrew and OrbStack on PATH for every shell, including non-interactive SSH.
for d in /opt/homebrew/bin /usr/local/bin "$HOME/.orbstack/bin" "$HOME/.local/bin" "$HOME/.fleet/bin"; do
  case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
done
export PATH
EOF
grep -qxF 'source ~/.fleet/env' "$HOME/.zshenv" 2>/dev/null || echo 'source ~/.fleet/env' >> "$HOME/.zshenv"

say "Tailscale"
if [[ -d /Applications/Tailscale.app ]]; then
  TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
  echo "The Tailscale app is installed; keeping it. Note: the app only runs after someone logs in."
  echo "For a headless machine, quit and delete Tailscale.app, then rerun this script to use the boot-time daemon."
  "$TS" set --hostname="$HOST" || true
  "$TS" status >/dev/null 2>&1 || "$TS" up
  TS_IP="$("$TS" ip -4 | head -n 1)"
else
  brew list tailscale >/dev/null 2>&1 || brew install tailscale
  sudo brew services start tailscale >/dev/null
  TS="$(brew --prefix)/bin/tailscale"
  for _ in $(seq 1 30); do [[ -S /var/run/tailscaled.socket ]] && break; sleep 1; done
  if sudo "$TS" status >/dev/null 2>&1; then
    sudo "$TS" set --hostname="$HOST"
  else
    echo "Open the login link below to add this Mac to your tailnet."
    sudo "$TS" up --hostname="$HOST"
  fi
  TS_IP="$(sudo "$TS" ip -4 | head -n 1)"
fi

say "Remote Login (SSH)"
if ! nc -z 127.0.0.1 22 2>/dev/null; then
  sudo systemsetup -setremotelogin on >/dev/null 2>&1 \
    || sudo launchctl load -w /System/Library/LaunchDaemons/ssh.plist >/dev/null 2>&1 \
    || true
  sleep 2
fi
if ! nc -z 127.0.0.1 22 2>/dev/null; then
  die "couldn't turn on SSH from the command line. Turn on System Settings > General > Sharing > Remote Login, then rerun."
fi
echo "SSH is on."

say "Passwordless pmset (and nothing else)"
TMP_SUDOERS="$(mktemp)"
echo "$(id -un) ALL=(root) NOPASSWD: /usr/bin/pmset" > "$TMP_SUDOERS"
if sudo visudo -cf "$TMP_SUDOERS" >/dev/null; then
  sudo install -m 0440 -o root -g wheel "$TMP_SUDOERS" /etc/sudoers.d/fleet-pmset
else
  die "sudoers rule failed validation; nothing was installed"
fi
rm -f "$TMP_SUDOERS"

say "Checks"
MEM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
echo "Machine:  $(sysctl -n hw.model), $(sysctl -n machdep.cpu.brand_string), ${MEM_GB} GB, $(uname -m)"
echo "macOS:    $(sw_vers -productVersion)"
echo "Account:  $(id -un)"
echo "Tailnet:  ${HOST} ${TS_IP:-unknown}"
if fdesetup status 2>/dev/null | grep -q "is On"; then
  echo "Warning:  FileVault is on. After a reboot this Mac waits at the unlock screen and nothing runs"
  echo "          until someone types the password. Use 'sudo fdesetup authrestart' for planned reboots."
fi

say "Done. On your main Mac, run:  ./fleet up"
