"""Mac apps (OrbStack, AlDente, ...) on Macs that don't use Homebrew.

Homebrew moved Intel Macs to Tier 3 in September 2026: no new bottles, no CI, and it stops
running on Intel in September 2027. Intel workers use MacPorts for command-line packages,
but MacPorts has no casks. For apps, fleet keeps the cask names in fleet.toml and installs
the same signed DMG that the cask would, from the cask's public metadata
(formulae.brew.sh/api/cask/<name>.json), checked against the cask's SHA-256.

Pin an app (or replace the metadata if it stops listing Intel builds) in fleet.toml:

    [apps.orbstack]
    url = "https://.../OrbStack_amd64.dmg"
    sha256 = "..."
    app = "OrbStack.app"
"""

from __future__ import annotations

import json
import shlex
import urllib.request

CASK_API = "https://formulae.brew.sh/api/cask/{name}.json"

# Known apps, so an installed one can be checked without going to the network.
APP_NAMES = {"orbstack": "OrbStack.app", "aldente": "AlDente.app", "tailscale-app": "Tailscale.app"}

# Homebrew keys cask variations by macOS codename; an unprefixed key is the Intel build.
CODENAMES = {"11": "big_sur", "12": "monterey", "13": "ventura", "14": "sonoma", "15": "sequoia",
             "26": "tahoe", "27": "golden_gate"}


class AppError(Exception):
    pass


def codename(macos: str) -> str:
    return CODENAMES.get((macos or "").split(".")[0], "")


def app_name(cask: str, override: dict | None = None) -> str | None:
    return (override or {}).get("app") or APP_NAMES.get(cask)


def pick(meta: dict, arch: str, macos: str) -> dict:
    """The url, sha256 and .app name a cask installs on this arch and macOS version."""
    url, sha = meta.get("url"), meta.get("sha256")
    cn = codename(macos)
    key = cn if arch == "x86_64" else f"arm64_{cn}"
    var = (meta.get("variations") or {}).get(key) or {}
    url, sha = var.get("url", url), var.get("sha256", sha)
    if arch == "x86_64" and url and "arm64" in url and not var:
        raise AppError(f"{meta.get('token')}: no Intel build listed for macOS {macos or '?'}")
    app = None
    for art in meta.get("artifacts") or []:
        if isinstance(art, dict) and art.get("app"):
            first = art["app"][0]
            app = first if isinstance(first, str) else None
            break
    if not app:
        raise AppError(f"{meta.get('token')}: the cask doesn't install a plain .app; install it by hand")
    if not url or not sha or sha == "no_check":
        raise AppError(f"{meta.get('token')}: no checksum to verify the download against; pin url and sha256 under [apps.{meta.get('token')}]")
    if not url.split("?")[0].lower().endswith(".dmg"):
        raise AppError(f"{meta.get('token')}: download isn't a .dmg ({url}); pin a .dmg under [apps.{meta.get('token')}]")
    return {"cask": meta.get("token"), "url": url, "sha256": sha, "app": app, "version": meta.get("version")}


def resolve(cask: str, arch: str, macos: str, override: dict | None = None, timeout: float = 20) -> dict:
    if override and override.get("url") and override.get("sha256"):
        app = override.get("app") or APP_NAMES.get(cask)
        if not app:
            raise AppError(f"{cask}: set app = \"Name.app\" under [apps.{cask}]")
        return {"cask": cask, "url": override["url"], "sha256": override["sha256"], "app": app, "version": "pinned"}
    try:
        with urllib.request.urlopen(CASK_API.format(name=cask), timeout=timeout) as r:
            meta = json.load(r)
    except (OSError, ValueError) as e:
        raise AppError(f"{cask}: couldn't read the cask metadata ({e}); pin url and sha256 under [apps.{cask}]") from e
    return pick(meta, arch, macos)


def install_script(spec: dict) -> str:
    """Shell for the worker: download, verify SHA-256, copy the .app into /Applications. No sudo."""
    url, sha, app = (shlex.quote(spec[k]) for k in ("url", "sha256", "app"))
    return f"""set -e
t=$(mktemp -d /tmp/fleet-app.XXXXXX); trap 'hdiutil detach -quiet "$t/mnt" 2>/dev/null; rm -rf "$t"' EXIT
curl -fsSL --retry 2 -o "$t/app.dmg" {url}
echo {sha}"  $t/app.dmg" | shasum -a 256 -c - >/dev/null || {{ echo "checksum mismatch for {spec['app']}" >&2; exit 1; }}
hdiutil attach -quiet -nobrowse -readonly -mountpoint "$t/mnt" "$t/app.dmg"
[ -d "$t/mnt/"{app} ] || {{ echo "{spec['app']} not found in the disk image" >&2; exit 1; }}
A="${{FLEET_APPS_DIR:-/Applications}}"
ditto "$t/mnt/"{app} "$A/"{app}
echo "installed $A/{spec['app']} {spec.get('version') or ''}"
"""
