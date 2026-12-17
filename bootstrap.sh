#!/usr/bin/env bash
# Prepare a Mac to join the fleet. Run once, in Terminal on the new Mac:
#
#   bash bootstrap.sh i9c
#
# It names the Mac fleet-<name>, installs a package manager and Tailscale, turns on SSH,
# fixes PATH for non-interactive SSH, and allows passwordless pmset (nothing else).
# Then run `./fleet up` on your main Mac.
#
# Package manager: MacPorts on Intel Macs (Homebrew moved Intel to Tier 3 in Sept 2026 and
# stops running there in Sept 2027), Homebrew on Apple Silicon. Override with
# FLEET_PACKAGE_MANAGER=brew|macports. On MacPorts, the base ports are installed here, while
# you're at the keyboard, because installing ports needs your password:
# FLEET_PORTS="git tmux uv gh jq iperf3" (the default) changes the list.
set -euo pipefail

PREFIX="${FLEET_PREFIX:-fleet-}"
NAME="${1:-}"

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || die "this script is for macOS"
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "usage: bash bootstrap.sh <name>   (lowercase letters, digits, dashes)"
[[ $EUID -ne 0 ]] || die "run as your normal user, not with sudo"
HOST="${PREFIX}${NAME}"
ARCH="$(uname -m)"
PM="${FLEET_PACKAGE_MANAGER:-auto}"
if [[ "$PM" == auto ]]; then if [[ "$ARCH" == x86_64 ]]; then PM=macports; else PM=brew; fi; fi
[[ "$PM" == brew || "$PM" == macports ]] || die "FLEET_PACKAGE_MANAGER must be brew or macports"
PORTS="${FLEET_PORTS:-git tmux uv gh jq iperf3}"
PORT=/opt/local/bin/port

say "Asking for your password once (sudo)"
sudo -v
while true; do sudo -n true; sleep 50; kill -0 "$$" || exit; done 2>/dev/null &

say "Naming this Mac ${HOST}"
sudo scutil --set ComputerName "$HOST"
sudo scutil --set LocalHostName "$HOST"
sudo scutil --set HostName "$HOST"

install_clt() {
  xcode-select -p >/dev/null 2>&1 && return 0
  say "Xcode Command Line Tools"
  local flag=/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress label
  sudo touch "$flag"
  label="$(softwareupdate -l 2>/dev/null | grep -B 1 -E 'Command Line Tools' | awk -F'*' '/^ *\*/ {print $2}' \
    | sed -e 's/^ *Label: //' -e 's/^ *//' | sort -V | tail -n 1)"
  if [[ -n "$label" ]]; then sudo softwareupdate -i "$label" || true; fi
  sudo rm -f "$flag"
  if ! xcode-select -p >/dev/null 2>&1; then
    xcode-select --install 2>/dev/null || true
    die "finish installing the Command Line Tools from the dialog, then rerun"
  fi
}

if [[ "$PM" == macports ]]; then
  say "MacPorts (Intel: Homebrew is Tier 3 here)"
  install_clt
  if [[ ! -x "$PORT" ]]; then
    case "$(sw_vers -productVersion | cut -d. -f1)" in
      13) OS=13-Ventura ;; 14) OS=14-Sonoma ;; 15) OS=15-Sequoia ;; 26) OS=26-Tahoe ;; 27) OS=27-GoldenGate ;;
      *) die "no MacPorts installer mapped for macOS $(sw_vers -productVersion); install it from https://www.macports.org/install.php and rerun" ;;
    esac
    VER="$(curl -fsSL https://api.github.com/repos/macports/macports-base/releases/latest \
      | sed -n 's/.*"tag_name": *"v\{0,1\}\([^"]*\)".*/\1/p' | head -n 1)"
    [[ -n "$VER" ]] || die "couldn't look up the latest MacPorts release"
    PKG_DIR="$(mktemp -d)"
    PKG="$PKG_DIR/MacPorts-${VER}-${OS}.pkg"
    curl -fsSL -o "$PKG" "https://github.com/macports/macports-base/releases/download/v${VER}/MacPorts-${VER}-${OS}.pkg"
    spctl --assess --type install "$PKG" 2>/dev/null || die "the MacPorts installer didn't pass Gatekeeper; not installing it"
    sudo installer -pkg "$PKG" -target / >/dev/null
    rm -rf "$PKG_DIR"
  fi
  [[ -x "$PORT" ]] || die "MacPorts install failed"
  export PATH="/opt/local/bin:/opt/local/sbin:$PATH"
  sudo "$PORT" -N selfupdate >/dev/null
  # shellcheck disable=SC2086  # PORTS is a space-separated list
  sudo "$PORT" -N install $PORTS tailscale
  if [[ -x /usr/local/bin/brew ]]; then
    echo "Note: Homebrew is also installed. fleet leaves it alone and puts MacPorts first on PATH."
  fi
else
  say "Homebrew"
  BREW=""
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && BREW="$b" && break; done
  if [[ -z "$BREW" ]]; then
    NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x "$b" ]] && BREW="$b" && break; done
  fi
  [[ -n "$BREW" ]] || die "Homebrew install failed"
  eval "$("$BREW" shellenv)"
fi

say "PATH for non-interactive SSH"
mkdir -p "$HOME/.fleet"
cat > "$HOME/.fleet/env" <<'EOF'
# Managed by fleet. Puts Homebrew or MacPorts, and OrbStack, on PATH for every shell, including non-interactive SSH.
for d in /opt/homebrew/bin /usr/local/bin /opt/local/sbin /opt/local/bin "$HOME/.orbstack/bin" "$HOME/.local/bin" "$HOME/.fleet/bin"; do
  case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
done
export PATH
# Secrets for lanes: `export NAME=value` lines (for example DOPPLER_TOKEN) in ~/.fleet/secrets.env, mode 600.
# You write that file; fleet never writes it or reads its values, it only checks which names are set.
# Agent lanes set FLEET_SECRETS_SCOPED: the lane runner gives them only the names their job lists.
if [ -z "${FLEET_SECRETS_SCOPED:-}" ] && [ -f "$HOME/.fleet/secrets.env" ]; then . "$HOME/.fleet/secrets.env"; fi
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
  if [[ "$PM" == macports ]]; then
    sudo "$PORT" load tailscale >/dev/null 2>&1 || true  # boot-time tailscaled via launchd
    TS=/opt/local/bin/tailscale
  else
    brew list tailscale >/dev/null 2>&1 || brew install tailscale
    sudo brew services start tailscale >/dev/null
    TS="$(brew --prefix)/bin/tailscale"
  fi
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
echo "Packages: $([[ "$PM" == macports ]] && echo "MacPorts $("$PORT" version 2>/dev/null | awk '{print $2}')" || echo Homebrew)"
echo "Account:  $(id -un)"
echo "Tailnet:  ${HOST} ${TS_IP:-unknown}"
if grep -q "is On" <<<"$(fdesetup status 2>/dev/null)"; then
  echo "Warning:  FileVault is on. After a reboot this Mac waits at the unlock screen and nothing runs"
  echo "          until someone types the password. Use 'sudo fdesetup authrestart' for planned reboots."
fi

say "Done. On your main Mac, run:  ./fleet up"
