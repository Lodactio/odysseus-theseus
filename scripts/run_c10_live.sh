#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: bash scripts/run_c10_live.sh --commit FULL_SHA --port PORT --pid PID
       --server-dir DIR --model ID --timeout SECONDS --output-dir DIR

Run the pinned C10 chat fixture pair from a clean, detached checkout.
Start a dedicated KoboldCpp process first with loopback-only binding and a
fresh working directory that is also its HOME. Pass its listening PID and
private directory. Use the launch command in the audit to tag the process.
The probe writes a private result directory beneath the
existing output directory and prints the completed report path on success.
See docs/theseus/audits/2026-12-28-c1-local-comparison.md for the host setup.
USAGE
}

fail() {
    printf '%s\n' "$1" >&2
    exit 2
}

commit= port= server_pid= server_dir= model= request_timeout= output_dir=
while (($#)); do
    if [[ $1 == --help ]]; then
        usage
        exit 0
    fi
    (($# >= 2)) || fail "Missing value for $1"
    case $1 in
        --commit) commit=$2 ;;
        --port) port=$2 ;;
        --pid) server_pid=$2 ;;
        --server-dir) server_dir=$2 ;;
        --model) model=$2 ;;
        --timeout) request_timeout=$2 ;;
        --output-dir) output_dir=$2 ;;
        *) fail "Unknown option: $1" ;;
    esac
    shift 2
done

[[ $commit =~ ^[0-9a-f]{40}$ ]] || fail 'Pass an exact 40-character commit SHA.'
[[ $port =~ ^[1-9][0-9]{0,4}$ ]] && ((port <= 65535)) || fail 'Pass a valid port.'
[[ $server_pid =~ ^[1-9][0-9]*$ ]] || fail 'Pass the dedicated server PID.'
[[ -n $model && -n $request_timeout ]] || fail 'Pass the served model ID and HTTP timeout.'
[[ -d $server_dir && -d $output_dir ]] || fail 'Pass existing server and output directories.'

server_dir=$(realpath -e -- "$server_dir")
[[ -O $server_dir && $(stat -c '%a' -- "$server_dir") == 700 ]] \
    || fail 'The server directory must be owned by you and have mode 0700.'
output_dir=$(realpath -e -- "$output_dir")
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd -- "$root"
[[ $(git rev-parse --verify HEAD) == "$commit" ]] || fail 'The checkout does not match --commit.'
if git symbolic-ref -q HEAD >/dev/null; then
    fail 'Use a detached checkout.'
fi
status=$(git status --porcelain --untracked-files=all --ignored=matching)
[[ -z $status ]] || fail 'Use a fresh checkout with no modified, untracked or ignored files.'
case "$output_dir/" in
    "$root/"*) fail 'Place the results outside the checkout.' ;;
esac

server_cwd=$(readlink -e -- "/proc/$server_pid/cwd") || fail 'Cannot inspect the dedicated server PID.'
server_env="/proc/$server_pid/environ"
[[ $server_cwd == "$server_dir" ]] && grep -Fzxq -- "HOME=$server_dir" "$server_env" \
    && grep -Fzxq -- "THESEUS_C10_SERVER_DIR=$server_dir" "$server_env" \
    || fail 'Launch the tagged C10 server with the supplied private directory as its cwd and HOME.'
listeners=$(ss -Hltnp "sport = :$port") || fail 'Failed to inspect listening sockets with ss.'
read -r _ _ _ local_address _ owners <<< "$listeners"
[[ $listeners != *$'\n'* && $local_address == "127.0.0.1:$port" && $owners == *"pid=$server_pid,"* ]] \
    || fail 'Expected one listener on the chosen port, bound to 127.0.0.1 and owned by the supplied PID.'

umask 077
result_dir=$(mktemp -d -- "$output_dir/c10-live.XXXXXXXX")
probe_home=$(mktemp -d -- /tmp/theseus-c10.XXXXXXXX)
cleanup() {
    local rc=$?
    rmdir -- "$probe_home" 2>/dev/null || true
    return "$rc"
}
trap cleanup EXIT
if env -i HOME="$probe_home" XDG_CONFIG_HOME="$probe_home" XDG_CACHE_HOME="$probe_home" \
    XDG_DATA_HOME="$probe_home" TMPDIR="$probe_home" PATH=/usr/bin:/bin \
    python3 -IB "$root/scripts/evaluate_c10_suite.py" --local-only \
        --url "http://127.0.0.1:$port/v1/chat/completions" --model "$model" --timeout "$request_timeout" \
        > "$result_dir/report.partial" 2> "$result_dir/probe.stderr"; then
    mv -- "$result_dir/report.partial" "$result_dir/report.json"
    printf '%s\n' "$result_dir/report.json"
else
    rc=$?
    printf 'Probe exited %s. Private diagnostics: %s\n' "$rc" "$result_dir/probe.stderr" >&2
    exit "$rc"
fi
