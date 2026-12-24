#!/bin/bash
# Theseus cloud-agent bootstrap. Optional capability failures never block startup.
# Run from the repository or its parent. Works as root or non-root (with sudo).
# Requires Bash and GNU timeout.
export CODEGRAPH_TELEMETRY=0
REPO=${THESEUS_REPO:-odysseus-theseus}
if [ -f requirements-dev.txt ] && [ -f package.json ]; then
  :
elif [ -d "$REPO" ] && cd "$REPO"; then
  :
elif [ -d "Lodactio/$REPO" ] && cd "Lodactio/$REPO"; then
  :
else
  echo "Theseus setup: repository not found: $REPO" >&2; exit 0
fi

LOGS=$(mktemp -d /tmp/theseus-setup.XXXXXX) || exit 0
export LOGS
export CI_PYTHON=${CI_PYTHON:-3.11}
export PRODUCTION_PYTHON=${PRODUCTION_PYTHON:-3.14}

# Use system paths when running as root, user-writable paths otherwise.
if [ "$(id -u)" -eq 0 ]; then
  DEFAULT_STATE_DIR="/usr/local"
  DEFAULT_SERVER_VENV="/opt/theseus-servers"
else
  DEFAULT_STATE_DIR="$HOME/.local"
  DEFAULT_SERVER_VENV="$HOME/.local/theseus-servers"
fi
export PRODUCTION_VENV=${PRODUCTION_VENV:-$DEFAULT_STATE_DIR/theseus-venv-314}
export SERVER_VENV=${SERVER_VENV:-$DEFAULT_SERVER_VENV}
export UV_PYTHON_INSTALL_DIR=${UV_PYTHON_INSTALL_DIR:-$DEFAULT_STATE_DIR/uv-python}
mkdir -p "$(dirname "$PRODUCTION_VENV")" "$(dirname "$SERVER_VENV")" "$UV_PYTHON_INSTALL_DIR" 2>/dev/null || true

# Prefer the environment's PLAYWRIGHT_BROWSERS_PATH, falling back to common locations.
if [ -z "${PLAYWRIGHT_BROWSERS_PATH:-}" ]; then
  if [ -d /opt/ms-playwright ]; then
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
  else
    PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers
  fi
fi
export PLAYWRIGHT_BROWSERS_PATH
export MANIFEST=${THESEUS_MANIFEST:-/tmp/theseus-environment.json}

# Avoid stale readiness reports if setup is interrupted.
rm -f "$MANIFEST"

step() {
  local name=$1 limit=$2 start=$SECONDS rc=0
  shift 2
  timeout -k 10s "$limit" bash -ec "$1" </dev/null >"$LOGS/$name.log" 2>&1 || rc=$?
  printf '%s\t%s\n' "$rc" "$((SECONDS-start))" >"$LOGS/$name.status"
  if [ "$rc" -eq 0 ]; then
    echo "$name: ok ($((SECONDS-start))s)"
  else
    echo "$name: FAILED ($rc), continuing; log: $LOGS/$name.log"
    tail -n 5 "$LOGS/$name.log"
  fi
}

venv_ready() {
  local v=$1 version=$2 actual
  shift 2
  actual=$("$v/bin/python" -c 'import platform; print(platform.python_version())' 2>/dev/null) || actual=
  case "$actual" in "$version"|"$version".*) ;; *)
    # Do not destroy an existing environment of unknown ownership.
    if [ -e "$v" ]; then echo "Invalid or mismatched environment: $v ($actual); repair explicitly" >&2; return 1; fi
    uv venv "$@" --python "$version" "$v" || return 1;;
  esac
}
export -f venv_ready

step python 300 'venv_ready venv "$CI_PYTHON"; uv pip install --python venv/bin/python -r requirements-dev.txt; uv pip check --python venv/bin/python; mkdir -p data' &
step python314 300 'venv_ready "$PRODUCTION_VENV" "$PRODUCTION_PYTHON" --managed-python; uv pip install --python "$PRODUCTION_VENV/bin/python" -r requirements-dev.txt python-magic==0.4.27; uv pip check --python "$PRODUCTION_VENV/bin/python"' &
step node 300 'npm ci --no-audit --no-fund' &
step system 180 'if [ "$(id -u)" -eq 0 ]; then
  apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends bubblewrap iproute2 dovecot-imapd fonts-noto-cjk libmagic1
elif command -v sudo >/dev/null 2>&1; then
  sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends bubblewrap iproute2 dovecot-imapd fonts-noto-cjk libmagic1
else
  echo "Non-root user without sudo; skipping apt-get install" >&2; exit 1
fi' &
step servers 120 'venv_ready "$SERVER_VENV" "$CI_PYTHON"; if [ -f "${THESEUS_SERVER_REQUIREMENTS:-requirements-integration.txt}" ]; then uv pip install --python "$SERVER_VENV/bin/python" -r "${THESEUS_SERVER_REQUIREMENTS:-requirements-integration.txt}"; else echo "WARNING: integration server versions are unpinned"; uv pip install --python "$SERVER_VENV/bin/python" "${RADICALE_SPEC:-radicale}" "${AIOSMTPD_SPEC:-aiosmtpd}"; fi; uv pip check --python "$SERVER_VENV/bin/python"' &
step history 180 '[ "$(git rev-parse --is-shallow-repository)" = false ] || git fetch -q --unshallow origin; [ "$(git rev-parse --is-shallow-repository)" = false ]' &
step codegraph_install 180 'V=$(grep -oE "@colbymchenry/codegraph@[0-9]+\.[0-9]+\.[0-9]+" .mcp.json | head -1); [ -n "$V" ] || { echo "No CodeGraph pin in .mcp.json"; exit 1; }; VER=${V##*@}; if command -v codegraph >/dev/null 2>&1 && [ "$(codegraph --version 2>/dev/null | head -1)" = "$VER" ]; then echo "already installed: $V"; else npm install -g --no-fund --no-audit "$V"; fi' &
wait

# The pinned Playwright expects its own Chromium revision; link it to a preinstalled build.
# Supports both bare symlink layouts (/opt/pw-browsers/chromium) and versioned dirs
# (/opt/ms-playwright/chromium-1255).
step browser_link 15 'R=$(node -p "require(\"./node_modules/playwright-core/browsers.json\").browsers.find(b => b.name === \"chromium\").revision")
  [ -d "$PLAYWRIGHT_BROWSERS_PATH" ] || { echo "Browser path not found: $PLAYWRIGHT_BROWSERS_PATH"; exit 1; }
  for n in chromium chromium_headless_shell; do
    L=$PLAYWRIGHT_BROWSERS_PATH/$n-$R
    if [ -e "$L" ]; then
      continue
    fi
    SRC=""
    if [ -L "$PLAYWRIGHT_BROWSERS_PATH/$n" ]; then
      SRC=$(dirname "$(dirname "$(readlink "$PLAYWRIGHT_BROWSERS_PATH/$n")")")
    else
      SRC=$(find "$PLAYWRIGHT_BROWSERS_PATH" -maxdepth 1 -mindepth 1 -type d -name "${n}-*" | sort -V | tail -n 1)
    fi
    if [ -z "$SRC" ] || [ ! -e "$SRC" ]; then
      echo "No preinstalled browser found for $n in $PLAYWRIGHT_BROWSERS_PATH" >&2; exit 1
    fi
    if [ ! -w "$PLAYWRIGHT_BROWSERS_PATH" ]; then
      echo "Browser path not writable: $PLAYWRIGHT_BROWSERS_PATH" >&2; exit 1
    fi
    ln -sfn "$SRC" "$L"
  done'

# Verify actual capabilities, after dependencies are stable.
step browser 120 'node -e '\''const {chromium}=require("playwright"); (async()=>{const b=await chromium.launch(); try {const p=await b.newPage(); await p.setContent("<title>ready</title>"); if(await p.title()!=="ready") throw Error("browser smoke test"); console.log(b.version());} finally {await b.close();}})().catch(e=>{console.error(e);process.exit(1)});'\'' ' &
step containment 20 'bwrap --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 --proc /proc --dev /dev --unshare-pid --die-with-parent /bin/true' &
step imap_binary 15 'dovecot --version' &
step caldav_import 15 '"$SERVER_VENV/bin/python" -c "import radicale; from importlib.metadata import version; print(version(\"radicale\"))"' &
step smtp_import 15 '"$SERVER_VENV/bin/python" -c "import aiosmtpd; from importlib.metadata import version; print(version(\"aiosmtpd\"))"' &
step libmagic 15 '"$PRODUCTION_VENV/bin/python" -c "import magic; print(magic.from_buffer(b\"hello world\"))"' &
step fonts 15 'fc-list :lang=ja | grep -i "Noto"' &
if [ "$(cut -f1 "$LOGS/codegraph_install.status" 2>/dev/null)" = 0 ]; then
  step codegraph_index 180 'if [ -d .codegraph ]; then codegraph sync; else codegraph init --yes; fi' &
fi
wait

# No fabricated readiness: installation/import checks are not protocol tests.
# Use a system interpreter so a failed app venv does not prevent reporting.
if command -v python3 >/dev/null; then
python3 - <<'PY'
import json, os, pathlib, subprocess, tempfile
from datetime import datetime, timezone
logs = pathlib.Path(os.environ['LOGS'])
names = 'python python314 node browser_link system servers history codegraph_install browser containment imap_binary caldav_import smtp_import libmagic fonts codegraph_index'.split()
steps = {}
for name in names:
    p = logs / (name + '.status')
    if p.exists():
        rc, seconds = map(int, p.read_text().split())
        steps[name] = dict(status='passed' if rc == 0 else 'failed', exit_code=rc, seconds=seconds, log=str(logs / (name+'.log')))
    else:
        steps[name] = dict(status='not_attempted')
def passed(name): return steps[name]['status'] == 'passed'
def version(exe):
    try: return subprocess.check_output([exe, '--version'], stderr=subprocess.STDOUT, text=True, timeout=5).strip()
    except (OSError, subprocess.SubprocessError): return None
root = pathlib.Path.cwd()
manifest = dict(schema_version=1, generated_at=datetime.now(timezone.utc).isoformat(), repository=str(root), logs=str(logs), steps=steps,
    runtimes={k:dict(executable=v, version=version(v), dependencies_verified=passed(s)) for k,v,s in [('ci',str(root/'venv/bin/python'),'python'),('production',os.environ['PRODUCTION_VENV']+'/bin/python','python314')]},
    capabilities={k:('smoke_test_passed' if passed(s) else 'unverified') for k,s in [('browser','browser'),('containment','containment'),('libmagic','libmagic'),('fonts','fonts'),('full_git_history','history'),('codegraph','codegraph_index')]},
    integration_servers={k:dict(installation_check='passed' if passed(s) else 'unverified', protocol_check='not_attempted') for k,s in [('imap','imap_binary'),('caldav_carddav','caldav_import'),('smtp','smtp_import')]})
path = pathlib.Path(os.environ['MANIFEST'])
with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
    json.dump(manifest,f,indent=2); f.write('\n'); tmp=f.name
os.replace(tmp,path)
print('Agent capability manifest:',path)
PY
else
  echo "System python3 unavailable; inspect setup logs directly: $LOGS" >&2
fi
echo "Theseus setup complete (optional failures allowed). Logs: $LOGS"
exit 0
