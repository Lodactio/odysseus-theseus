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
    caller=$2 tmp_marker=$3 checkout_marker=$4
    ((UID != 0)) || fail "the command runs as root"
    [[ $(id -G) == "$(id -g)" && $(id -g) != 0 ]] || fail "the command keeps other groups"
    grep -q '^CapEff:[[:space:]]*0*$' /proc/self/status || fail "the command has capabilities"
    grep -q '^NoNewPrivs:[[:space:]]*1$' /proc/self/status || fail "the command can gain privileges"
    [[ $(ip -o link show | wc -l) == 1 ]] || fail "there is more than the loopback interface"
    if timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443' 2>/dev/null; then fail "the outside network is reachable"; fi
    [[ ! -v ISOLATION_CHECK_SECRET ]] || fail "the caller's environment is passed on"
    [[ ! -e /proc/self/fd/9 ]] || fail "the caller's open files are passed on"
    [[ ! -e $tmp_marker ]] || fail "the caller's /tmp is visible"
    [[ -z $(find /run -mindepth 1 -not -path '/run/mount*') ]] || fail "the caller's /run is visible"
    [[ -O . && -w . && -O scripts/test-isolated ]] || fail "the checkout does not belong to the command's user"
    [[ -O $HOME && -w $HOME ]] || fail "HOME does not belong to the command's user"
    bwrap --die-with-parent --unshare-pid --ro-bind / / --proc /proc --dev /dev /bin/true ||
        fail "bubblewrap does not work"
    if [[ $caller == 0 ]]; then
        if (: </dev/tty) 2>/dev/null; then fail "the command can reach root's terminal"; fi
        touch -- "$checkout_marker"
    fi
    exit 0
fi

# Not under /tmp: the runner hides that, also from the stand-ins below.
work=$(mktemp -d /var/tmp/isolation-check.XXXXXX)
tmp_marker=$(mktemp /tmp/isolation-check.XXXXXX)
checkout_marker=tests/isolation-check-marker
trap 'rm -rf -- "$work" "$tmp_marker" "$checkout_marker"' EXIT

inside=(scripts/test-isolated tests/check_test_isolation.sh inside "$UID" "$tmp_marker" "$checkout_marker")
ISOLATION_CHECK_SECRET=1 "${inside[@]}" 9<"$tmp_marker"
if ((UID == 0)); then
    setpriv --groups 0,4 "${inside[@]}" || fail "the promises do not hold when root is in more groups"
    # Again with a terminal, which `script` provides.
    script -qec "${inside[*]}" /dev/null || fail "the promises do not hold when root has a terminal"
    [[ ! -e $checkout_marker ]] || fail "the command changed root's checkout"
fi
code=0
scripts/test-isolated bash -c 'exit 7' || code=$?
[[ $code == 7 ]] || fail "the exit status is not passed on, but $code"
code=0
timeout 3 scripts/test-isolated bash -c 'exec -a isolation-check-sleep sleep 60' || code=$?
[[ $code == 124 ]] || fail "a time limit ends with $code"
sleep 0.5
if pgrep -f '^isolation-check-sleep' >/dev/null; then fail "the command outlives the runner"; fi

# Run the runner with a file replaced, in a private mount namespace.
as_root=()
((UID == 0)) || as_root=(sudo -n --preserve-env=ODYSSEUS_TEST_USER --)
with_replaced() {
    # shellcheck disable=SC2016  # expanded by the inner shell
    "${as_root[@]}" unshare --mount bash -c '
        mount --bind "$1" "$2" && cmp -s "$1" "$2" || { echo SETUP; exit; }
        exec runuser -u "$3" -- scripts/test-isolated echo RAN
    ' sh "$1" "$2" "$(id -un)" 2>&1 || true
}
expect() {
    [[ $2 != *SETUP* ]] || fail "could not prepare: $3"
    if [[ $1 == runs ]]; then
        [[ $2 == *RAN* ]] || fail "the runner should start with $3: $2"
    else
        [[ $2 != *RAN* ]] || fail "the runner went on with $3"
    fi
}

# A tool that the runner does not use shows that the check itself works.
expect runs "$(with_replaced /bin/false /usr/bin/tac)" "a broken tac"
for tool in /usr/bin/unshare /usr/bin/mount /usr/sbin/ip /usr/bin/setpriv; do
    expect stops "$(with_replaced /bin/false "$tool")" "a broken $tool"
done

# One mount fails at a time, by its number. Root needs three more than others.
cp /usr/bin/mount "$work/real-mount"
mounts=2
((UID != 0)) || mounts=5
for ((number = 1; number <= mounts + 1; number++)); do
    : >"$work/count"
    chmod 666 "$work/count"
    cat >"$work/mount" <<STANDIN
#!/bin/bash
echo >>"$work/count"
[[ \$(/usr/bin/wc -l <"$work/count") != $number ]] || exit 1
exec "$work/real-mount" "\$@"
STANDIN
    chmod 755 "$work" "$work/mount"
    outcome=stops
    ((number <= mounts)) || outcome=runs
    # The mount that puts the stand-in in place is made by the real program.
    expect "$outcome" "$(with_replaced "$work/mount" /usr/bin/mount)" "mount number $number of $mounts failing"
done

if ((UID == 0)); then
    for account in root 0 no-such-account; do
        if ODYSSEUS_TEST_USER=$account scripts/test-isolated true 2>/dev/null; then
            fail "the runner accepted the account $account"
        fi
    done
    # Every account has a home of its own, so that only the named fault remains.
    mkdir "$work/home"
    chown 4321 "$work/home"
    for line in "runs x:4321:4321::$work/home" "stops x:4321:0::$work/home" "stops x:0:4321::/root" \
        "stops x:4321:4321::/nonexistent" "stops x:4321:4321::/root"; do
        { cat /etc/passwd; echo "isolation-check:${line#* }:/bin/sh"; } >"$work/passwd"
        expect "${line%% *}" "$(ODYSSEUS_TEST_USER=isolation-check with_replaced "$work/passwd" /etc/passwd)" "the account $line"
    done
fi
echo "scripts/test-isolated keeps its promises for $(id -un)"
