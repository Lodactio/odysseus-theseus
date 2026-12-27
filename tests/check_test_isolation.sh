#!/usr/bin/env bash
# Check what scripts/test-isolated promises, on this machine. Run it as you
# would run the runner: as root, or as a user with sudo without a password.
# pytest cannot do this in CI, because it already runs inside the runner.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

fail() {
    echo "FAILED: $1" >&2
    exit 1
}

if [[ ${1:-} == inside ]]; then
    ((UID != 0)) || fail "the command runs as root"
    grep -q '^CapEff:[[:space:]]*0*$' /proc/self/status || fail "the command has capabilities"
    grep -q '^NoNewPrivs:[[:space:]]*1$' /proc/self/status || fail "the command can gain privileges"
    [[ $(ip -o link show | wc -l) == 1 ]] || fail "there is more than the loopback interface"
    if timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443' 2>/dev/null; then fail "the outside network is reachable"; fi
    [[ ! -v ISOLATION_CHECK_SECRET ]] || fail "the caller's environment is passed on"
    [[ ! -e $2 ]] || fail "the caller's /tmp is visible"
    [[ -O . && -w . ]] || fail "the checkout does not belong to the command's user"
    [[ -O $HOME && -w $HOME ]] || fail "HOME does not belong to the command's user"
    bwrap --die-with-parent --unshare-pid --ro-bind / / --proc /proc --dev /dev /bin/true ||
        fail "bubblewrap does not work"
    exit 0
fi

marker=$(mktemp /tmp/isolation-check.XXXXXX)
trap 'rm -f -- "$marker"' EXIT
ISOLATION_CHECK_SECRET=1 scripts/test-isolated tests/check_test_isolation.sh inside "$marker"
code=0
scripts/test-isolated bash -c 'exit 7' || code=$?
[[ $code == 7 ]] || fail "the exit status is not passed on, but $code"

# Each part of the setup is replaced by a program that only fails. The runner
# must stop. /bin/false goes over the tool in a private mount namespace. The
# first round replaces a tool that the runner does not use, to show that the
# command does run when nothing is wrong.
as_root=()
((UID == 0)) || as_root=(sudo -n --preserve-env=ODYSSEUS_TEST_USER --)
for tool in /usr/bin/tac /usr/bin/unshare /usr/bin/mount /usr/sbin/ip /usr/bin/setpriv; do
    # shellcheck disable=SC2016  # expanded by the inner shell
    output=$("${as_root[@]}" unshare --mount bash -c '
        mount --bind /bin/false "$1" && ! "$1" --version >/dev/null 2>&1 || { echo SETUP; exit; }
        exec runuser -u "$2" -- scripts/test-isolated echo RAN
    ' sh "$tool" "$(id -un)" 2>&1) || true
    [[ $output != *SETUP* ]] || fail "could not replace $tool for the check"
    if [[ $tool == */tac ]]; then
        [[ $output == *RAN* ]] || fail "the runner does not start in this check: $output"
    else
        [[ $output != *RAN* ]] || fail "the runner went on without $tool"
    fi
done
if ((UID == 0)); then
    for account in root 0 no-such-account; do
        if ODYSSEUS_TEST_USER=$account scripts/test-isolated true 2>/dev/null; then
            fail "the runner accepted the account $account"
        fi
    done
fi
echo "scripts/test-isolated keeps its promises for $(id -un)"
