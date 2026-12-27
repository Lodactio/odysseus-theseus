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

# Try to type into the terminal behind each open file, as a hostile test would:
# directly, and after taking the terminal over.
if [[ ${1:-} == attack ]]; then
    exec python3 -c '
import fcntl, os, termios
for attempt in range(2):
    for descriptor in (0, 1, 2):
        try:
            fcntl.ioctl(descriptor, termios.TIOCSTI, b"X")
        except OSError:
            pass
    if attempt == 0 and os.fork() == 0:
        os.setsid()
        try:
            fcntl.ioctl(0, termios.TIOCSCTTY, 1)
        except OSError:
            os._exit(0)
    elif attempt == 0:
        os.wait()
        break
'
fi

# Run the command that follows, then report whether something was typed.
if [[ ${1:-} == victim ]]; then
    "${@:2}" || true
    typed=""
    read -r -s -t 1 -n 1 typed || true
    if [[ $typed == X ]]; then echo TYPED; else echo CLEAN; fi
    exit 0
fi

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
        [[ $(ps -e -o pid= | wc -l) -lt 20 && ! -e /proc/$5/environ ]] || fail "processes outside are visible"
        touch -- "$checkout_marker"
    fi
    exit 0
fi

# Not under /tmp: the runner hides that, also from the stand-ins below.
work=$(mktemp -d /var/tmp/isolation-check.XXXXXX)
tmp_marker=$(mktemp /tmp/isolation-check.XXXXXX)
checkout_marker=tests/isolation-check-marker
trap 'rm -rf -- "$work" "$tmp_marker" "$checkout_marker"' EXIT

inside=(scripts/test-isolated tests/check_test_isolation.sh inside "$UID" "$tmp_marker" "$checkout_marker" $$)
ISOLATION_CHECK_SECRET=1 "${inside[@]}" 9<"$tmp_marker"
if ((UID == 0)); then
    setpriv --groups 0,4 "${inside[@]}" || fail "the promises do not hold when root is in more groups"
    # Again with a terminal, which `script` provides.
    script -qec "${inside[*]}" /dev/null || fail "the promises do not hold when root has a terminal"
    [[ ! -e $checkout_marker ]] || fail "the command changed root's checkout"
    # The same attack without the runner shows that it works on this machine.
    self=tests/check_test_isolation.sh
    account=$(id -nu -- "$(getent passwd "${ODYSSEUS_TEST_USER:-1000}" | cut -d: -f3)")
    direct=$(script -qec "$self victim runuser -u $account -- $self attack" /dev/null < <(sleep 3))
    isolated=$(script -qec "$self victim scripts/test-isolated $self attack" /dev/null < <(sleep 3))
    [[ $isolated == *CLEAN* ]] || fail "the command typed into root's terminal: $isolated"
    if [[ $direct == *TYPED* ]]; then
        echo "Typing into root's terminal works without the runner, and not with it."
    else
        echo "This kernel refuses typing into a terminal, so that attack proves nothing here."
    fi
fi
code=0
scripts/test-isolated bash -c 'exit 7' || code=$?
[[ $code == 7 ]] || fail "the exit status is not passed on, but $code"
# Start a command in the background and wait until it says that it runs. A sleeper
# says so by its name, which is only this check's. A shell ignores an interrupt for what it starts this way.
sleeper=isolation-check-sleep-$$
start() {
    : >"$work/output"
    env --default-signal=INT scripts/test-isolated "$@" </dev/null >"$work/output" &
    runner=$!
    for _ in {1..150}; do
        if [[ -s $work/output ]] || pgrep -f "^$sleeper" >/dev/null; then return; fi
        sleep 0.1
    done
    fail "the command does not start: $*"
}
gone() {
    for _ in {1..50}; do
        if ! pgrep -f "^$sleeper" >/dev/null; then return; fi
        sleep 0.1
    done
    fail "the command outlives $1"
}
code=0
timeout 5 scripts/test-isolated bash -c "echo started; exec -a $sleeper sleep 60" >"$work/output" || code=$?
[[ $code == 124 ]] || fail "a time limit ends with $code"
[[ -s $work/output ]] || fail "the command did not start within the time limit"
gone "a time limit"
if ((UID == 0)); then
    start bash -c "exec -a $sleeper sleep 60"
    kill -KILL "$runner"
    gone "a runner that was killed"
    # A command that ends slowly: the runner waits for it, however often it is told to stop.
    for signal in TERM INT HUP; do
        start bash -c 'trap "sleep 1; exit 5" TERM; echo started; for _ in {1..100}; do sleep 0.1; done'
        for _ in 1 2 3; do kill "-$signal" "$runner" || true; sleep 0.2; done
        code=0
        wait "$runner" || code=$?
        [[ $code == 5 ]] || fail "a command that ends slowly after $signal gives $code"
    done
    # Some commands leave the process group, or the session, that they start in.
    for leave in "" "timeout 60" "setsid -w"; do
        for signal in TERM INT HUP; do
            # shellcheck disable=SC2086  # two words, or none
            start $leave bash -c "exec -a $sleeper sleep 60"
            kill "-$signal" "$runner"
            gone "$signal, with '$leave'"
            if wait "$runner"; then fail "a command stopped by $signal succeeds, with '$leave'"; fi
        done
    done
    # The end of the first process also ends such a command. This one shows that
    # the signal itself gets there: it reports how a child in another session ended.
    start python3 -c '
import signal, subprocess, sys
signal.signal(signal.SIGTERM, lambda *_: None)
child = """trap "exit 5" TERM; echo started; for _ in {1..100}; do sleep 0.1; done"""
sys.exit(subprocess.Popen(["bash", "-c", child], start_new_session=True).wait())
'
    kill -TERM "$runner"
    code=0
    wait "$runner" || code=$?
    [[ $code == 5 ]] || fail "a stop signal does not reach another session, which gives $code"
    # The signal arrives once, or a command could take it for a second request.
    start python3 -c '
import signal, sys, time
count = 0
def stop(*_):
    global count
    count += 1
signal.signal(signal.SIGTERM, stop)
print("started", flush=True)
deadline = time.monotonic() + 20
while not count and time.monotonic() < deadline:
    time.sleep(0.05)
time.sleep(1)
sys.exit(count != 1)
'
    kill -TERM "$runner"
    wait "$runner" || fail "a stop signal does not arrive exactly once"
fi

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
    { cat /etc/passwd; printf '%s\n' "isolation-check:x:4321:4321::$work/home:/bin/sh" "4321:x:0:0::/root:/bin/sh"; } >"$work/passwd"
    expect stops "$(ODYSSEUS_TEST_USER=isolation-check with_replaced "$work/passwd" /etc/passwd)" "an account of root named 4321"
    { cat /etc/group; echo "$(getent passwd "${ODYSSEUS_TEST_USER:-1000}" | cut -d: -f4):x:0:"; } >"$work/group"
    expect stops "$(with_replaced "$work/group" /etc/group)" "a group of root named like the test user's"
    ln -s "$PWD/scripts/test-isolated" "$work/link"
    [[ $("$work/link" stat -c %U scripts/test-isolated) != root ]] || fail "a link to the runner misses the checkout"
fi
echo "scripts/test-isolated keeps its promises for $(id -un)"
