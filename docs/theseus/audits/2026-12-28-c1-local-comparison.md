# C1 follow-up: local synthetic comparison

Status: exploratory evidence for #291 C10, not acceptance of the campaign.

`python scripts/evaluate_c1_followup.py` reads the sanitized provider payload at
`90ef6816906f4e6e13e83d424c9139071fa2ed65` and the candidate C1 fixture, adds the
same genuine two-message synthetic history to each, and sends both to the local
OpenAI-compatible Gemma endpoint. The history says the amber classifier broke;
the final authored question asks which classifier broke. Temperature 0, seed 42
and a 512-token limit were requested. The script prints a simple stopped-response
keyword observation, never the model's potentially private reasoning.

For a new comparison, run `python scripts/evaluate_c1_followup.py --strict-answer`
with an isolated model endpoint supplied through `--url` and the served model
through `--model`. This mode adds the same one-word instruction immediately
after each fixture's authored question. It reports `correct_choice` only when a
stopped reply selects amber with no other answer text. An answer that says
blue broke and mentions amber fails this check. The original mode is retained
to reproduce the historical measurements below. The strict format is a separate
closed-answer case and still does not measure tool use or general answer quality.

On 2026-12-28, KoboldCpp `koboldcpp/gemma-4-26B-A4B-APEX-I-Compact` produced:

| Case | Roles (including inserted synthetic test history) | U+2063 | Finish | Input / output tokens | Time |
| --- | --- | --- | --- | --- | --- |
| Baseline | 12 messages, including synthetic turns | yes | stop | 957 / 148 | 4.17 s |
| Candidate | system, user, assistant, user | no | stop | 1120 / 225 | 6.11 s |

Both stopped responses contained the expected keyword; this heuristic alone does
not prove a correct answer. A separate run using the same request parameters
reached the output limit in the baseline case, while the candidate returned the
correct short answer (957 / 512 tokens, 13.13 s versus 1120 / 225 tokens,
6.19 s). Despite the requested seed and temperature,
the endpoint produced different baseline results, so timing and success are not
stable estimates. The fixtures contain sanitized placeholders, not a captured
complete production conversation. Context lengths differ and this is not an
isolated benchmark of a single change. No conclusions about actual tool execution,
configuration fidelity, provider-wide compatibility, cache behavior, security, or
other models follow from this probe. The candidate fixture still retains the
historical policy text for C1 characterization; this is not an evaluation of
the later preset-policy change or a Gen 4 experiment.

## Additional runs at `caa7b1609da874750cd03fa9ca23d9e2c6c526e0`

The same command ran three times on 2026-12-28 (each invocation exited 0).
The baseline stopped and mentioned the expected keyword twice and reached the
output limit once; the candidate stopped and mentioned it in all three runs.
Baseline elapsed seconds were 12.92, 4.07 and 4.08 (median 4.08, range
4.07–12.92); candidate seconds were 6.15, 6.18 and 6.14 (median 6.15, range
6.14–6.18). Input counts were 957 and 1120 tokens respectively. These are three
observations of the same synthetic fixture, not a reliable latency benchmark.

An isolated running app was also exercised with two synthetic chat requests
against this local model. Both returned HTTP 200, and the second response
stream contained `amber`. This keyword check does not establish answer quality,
tool execution, or all provider paths. Reproduce with
`PYTHONPATH=/tmp/pydeps:$PWD /tmp/theseus-slice2-venv/bin/python scripts/evaluate_c1_chat_app.py`
or use the project's configured Python environment; no production user data was
used. The script prints the checked-out revision and whether the tree is dirty.

## C8 native schema surface probe

On 2026-12-28, with source at `65f6c40d271386e2f68ecbe1472a940adfa8b21b`
and an untracked copy of `scripts/evaluate_c8_tool_schema.py`, a local
KoboldCpp `koboldcpp/gemma-4-26B-A4B-APEX-I-Compact` endpoint was sent
synthetic document creation, skill viewing, and web search requests. The probe
compared the existing full and compact schema projections with temperature 0,
seed 42, and a 512-token output limit. It checks native tool-call selection,
selected argument values, and JSON Schema validity against the full schema;
it does not execute the tools. Each command exited 0 (successful HTTP and
parsing; exit status does not assert behavioral success).

With only the three relevant tools offered, all six calls selected the expected
tool and supplied matching, schema-valid arguments. Prompt token counts for
full were 1185, 1180 and 1182; compact counts were 556, 551 and 553. Elapsed
seconds were 1.73, 0.86 and 1.33 for full, versus 2.99, 1.89 and 1.82 for
compact. Command:

```sh
set -o pipefail; PYTHONPATH=/tmp/pydeps:$PWD /tmp/theseus-slice2-venv/bin/python scripts/evaluate_c8_tool_schema.py
```

With all 93 built-in tools offered, each of six requests selected the expected
tool. Full produced matching, schema-valid arguments in all three cases;
compact did so for skill and search, but document creation produced arguments
that both failed schema validation and did not match the expected fields.
Prompt token counts for full were 23746, 23741 and 23743; compact counts were
8481, 8476 and 8478. Elapsed seconds were 58.98, 1.95 and 1.59 for full,
versus 10.81, 2.42 and 1.43 for compact. Command:

```sh
set -o pipefail; PYTHONPATH=/tmp/pydeps:$PWD /tmp/theseus-slice2-venv/bin/python scripts/evaluate_c8_tool_schema.py --all-tools
```

The full and compact 93-tool schemas occupied 99017 and 32534 JSON bytes;
the repository estimator reported 29226 and 9611 schema tokens, respectively.
Removing descriptions and titles recursively from the full structures yielded
the compact structures in a separate structural comparison; this does not
establish model-facing semantic equivalence. The full inventory is not a
policy-filtered production toolbox. This is one run of each synthetic case,
not a controlled latency benchmark, execution-success test, answer-quality
evaluation, permission test, or evidence of general capability. In particular,
the compact document-creation result is a concrete negative observation and
precludes treating these surfaces as equivalent on this evidence.

## Isolated CachyOS host run for #291 C10

Use a fresh checkout of the full commit you were asked to evaluate. The checkout
must contain `scripts/run_c10_live.sh` and the committed C10 fixtures. This probe
uses Bash, Git, Python 3.10 or newer, and the Linux `ss` command from iproute2.
It sends two synthetic requests directly to a separately launched KoboldCpp and
does not start the Theseus app or use its database, configuration, or volumes.

In a fish terminal, choose the installed KoboldCpp executable, existing local
Gemma GGUF, unused port, context size, and optional GPU arguments for this host.
The two cases use the same endpoint, model, sampling settings, and token limit.
Record the KoboldCpp release/build, GGUF variant/quantization, context size and
GPU settings alongside any published metrics. Use public identifiers in place
of local file paths. Consult the [KoboldCpp documentation](https://github.com/LostRuins/koboldcpp/wiki)
for backend options supported by your build.

```fish
set koboldcpp /absolute/path/to/koboldcpp
set gguf /absolute/path/to/the-test-gemma.gguf
set port CHOOSE_AN_UNUSED_PORT
set context_size CHOOSE_THE_TEST_CONTEXT_SIZE
set gpu_args # Add the required backend and device/layer arguments as separate list items.
set server_dir (mktemp -d /tmp/theseus-c10-server.XXXXXXXX)
printf 'Server directory: %s\n' "$server_dir"
ss -Hltnp "sport = :$port" # This must be empty before starting the test process.
env -i PATH=/usr/bin:/bin HOME="$server_dir" XDG_CONFIG_HOME="$server_dir/config" \
    XDG_CACHE_HOME="$server_dir/cache" XDG_DATA_HOME="$server_dir/data" \
    TMPDIR="$server_dir" THESEUS_C10_SERVER_DIR="$server_dir" \
    bash -c 'cd -- "$1" && test -x "$2" && test -f "$3" || exit; \
        exec "$2" --model "$3" "${@:4}"' bash \
    "$server_dir" "$koboldcpp" "$gguf" --skiplauncher --host 127.0.0.1 --port "$port" \
    --contextsize "$context_size" $gpu_args
```

Run that command in the foreground with a local GGUF and without a shared
configuration, admin mode, routing, `--singleinstance`, or a tunnel. Wait for
KoboldCpp to finish loading. In another fish terminal, use `ss` to find its
listening PID. Choose the commit, the served model ID, and the HTTP timeout for
each request. Copy `server_dir` and `port` from the first terminal.

```fish
set repo /absolute/path/to/odysseus-theseus
set candidate FULL_SHA_CONTAINING_THE_C10_HOST_SCRIPT
set port SAME_TEST_PORT_AS_ABOVE
set server_dir /tmp/theseus-c10-server.COPY_ACTUAL_SUFFIX
ss -Hltnp "sport = :$port"
set server_pid COPY_LISTENING_PID_FROM_SS
set model COPY_THE_SERVED_MODEL_ID
set request_timeout CHOOSE_SECONDS_PER_REQUEST
set run_dir (mktemp -d /tmp/theseus-c10-checkout.XXXXXXXX)
set results /absolute/path/to/existing/private-results-directory
git -C "$repo" worktree add --detach "$run_dir/checkout" "$candidate"
bash "$run_dir/checkout/scripts/run_c10_live.sh" --commit "$candidate" --port "$port" \
    --pid "$server_pid" --server-dir "$server_dir" --model "$model" \
    --timeout "$request_timeout" --output-dir "$results"
```

The script checks the exact detached checkout, the listening PID, loopback
binding, and the server's tagged private working directory and home. It runs the probe
without inherited proxy settings and rejects redirects. On success its stdout
is the path of `report.json`, in a new private directory under `results`.
Exit 0 means both responses were parsed. Check `strict_probe[].correct_choice`
for the actual outcome. On failure the script returns the evaluator's nonzero
status after launch and leaves its private `probe.stderr` for diagnosis. Keep
server logs and failure diagnostics private. Review `report.json` before
sharing it, including its operator-supplied model identifier. Stop the dedicated
server with Ctrl+C when finished and remove the detached checkout with
`git -C "$repo" worktree remove "$run_dir/checkout"`.

| C10 dimension | Evidence from this run |
| --- | --- |
| Role integrity | Role order and U+2063 presence in the two strict request payloads. Offline summaries also report fixture structure. |
| Objective adherence | Whether each response stopped and returned the expected one-word answer. |
| Tokens and latency | Provider-reported input/output/total counts when available, plus per-request elapsed seconds. A missing count is unmeasured. The pair is always baseline first, and one pair is not a stable benchmark. |
| Deep Research | Offline fixture comparison from #290 only. |
| Preset and skill fidelity, tool execution, cache behavior, broader quality and provider coverage | Unmeasured. No Gen 4 experiment is run. |

The baseline is the fixture pinned to `90ef6816`. The candidate fixture is
pinned in the evaluator independently of the checkout SHA. `revision` records
the checkout used to run the probe, while the offline summary identifies the
fixture revisions and the live rows identify the exact strict message payloads
by SHA-256. These are fixture replays rather than captures of the checked-out
application assembling new requests.

### Optional C8 schema re-probe

While the same dedicated listener is running, run the existing C8 evaluator
from the same detached checkout. Use a disposable Python environment with the
project dependencies installed. Choose a context size that can fit the full
schema; the historical `--all-tools` probe reported about 24,000 prompt tokens
for the full schema. The evaluator currently uses a 120-second timeout per
request. Increase the context only if the local build and hardware can support
it. If the endpoint rejects a case, record it and the exit status.

```fish
set c8_python /absolute/path/to/disposable-dependency-environment/bin/python
set c8_dir (mktemp -d /tmp/theseus-c8.XXXXXXXX)
mkdir -m 700 "$c8_dir/data"
bash -c '
    set -euo pipefail
    cd -- "$1"
    shift
    umask 077
    env -i PATH=/usr/bin:/bin HOME="$1" TMPDIR="$1" XDG_CONFIG_HOME="$1/config" \
        XDG_CACHE_HOME="$1/cache" XDG_DATA_HOME="$1/data" ODYSSEUS_DATA_DIR="$1/data" \
        DATABASE_URL="sqlite:///$1/data/c8.db" PYTHONPATH="$PWD" \
        "$2" -B scripts/evaluate_c8_tool_schema.py --all-tools \
        --url "http://127.0.0.1:$3/v1/chat/completions" --model "$4" \
        > "$1/c8.jsonl" 2> "$1/c8.stderr"
' bash "$run_dir/checkout" "$c8_dir" "$c8_python" "$port" "$model"
set c8_status $status
printf 'C8 exit %s, result %s\n' "$c8_status" "$c8_dir/c8.jsonl"
```

The C8 rows compare tool selection, expected arguments, and full-schema
validation. No tools are executed. Inspect the rows even if the evaluator exits
0, and review its provider-supplied fields before sharing the JSON Lines file.
