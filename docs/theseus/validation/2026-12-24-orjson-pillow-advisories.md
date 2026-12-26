# orjson and Pillow advisories: exposure check

- **Date:** 2026-12-24
- **Status:** exposure check complete. The maintainer approved the CI handling below on 2026-12-24 for [#70](https://github.com/Lodactio/odysseus-theseus/issues/70). Review it by 2027-01-31.
- **Scope:** whether the five open advisories are reachable from Theseus. No application code or dependency was changed. The only CI change is the five ignored IDs described below.
- **Target revision:** `dev` at `06a0feef135d0145d4af8e08a3b539bf8b6f3f16`, with `orjson` 3.13.0, `chromadb-client` 1.5.9 and `pillow` 13.0.0.
- **Extends:** section 2 of the [2026-12-21 CI failure note](2026-12-21-preexisting-ci-failures.md), which found the `orjson` advisories but did not test whether they are reachable.

## Verdict

PyPI has no fixed release of either package as of this date. No reachable path was found.

| Advisory | Problem | Reachable from Theseus? | Basis |
| --- | --- | --- | --- |
| CVE-2026-111186 (`orjson`) | Overflow in `dumps()` of a list of strings followed by numbers | No path found | Theseus never sends such a list, and the client rejects mixed-type metadata lists |
| CVE-2026-120506 (`orjson`) | Out-of-bounds write in `dumps()` when nested arrays close | No path found | Request nesting is fixed by code; at most three closing or separator bytes follow a string before the next capacity check |
| CVE-2026-111182 (`orjson`) | `loads()` can confuse keys whose hashes collide | No path found | An attacker must choose a JSON key. Theseus writes fixed metadata keys; users control values only |
| CVE-2026-111189 (`orjson`) | `loads()` of a released `memoryview` | No | The client passes `response.text`, a `str` |
| CVE-2026-137940 (`pillow`) | `ImageMath` integer divide or modulo crash | No | See [Pillow](#pillow) |

## What Theseus sends through orjson

`chromadb-client` is the only installed package that requires `orjson`, and Theseus does not import it. The client serializes every request body in `chromadb/api/fastapi.py` (`_make_request`). These are all the callers that send user-influenced content:

| Caller | User-controlled values | Shape |
| --- | --- | --- |
| `src/rag_vector.py`, `src/embedding_lanes.py` | Chunk text, file name and path, owner, search text (as a vector) | Lists of strings, flat metadata objects, vectors |
| `src/memory_vector.py` | Memory text and IDs | Lists of strings, fixed metadata |
| `src/tool_index.py` | MCP tool names and descriptions | Lists of strings, flat metadata objects |
| `scripts/migrate_faiss_to_chroma.py` | A local `docs.json`, run by the operator | Same; metadata keys come from that file |

The client also checks types before sending: IDs and documents must be strings, and metadata values must be scalars or lists of one type. Vectors are sent as base64 strings, or as `float32` arrays to a server without base64 support.

## Why the overflows are not reached

Before writing a string of `n` bytes, `orjson` reserves `8n + 32`, so at least `7n + 30` bytes stay free afterwards. Opening a list or object reserves space for its items. An overflow needs many unchecked writes after the last reservation: a run of numbers, or many closing brackets. Theseus's bodies have neither.

This was measured, not only read:

1. `orjson` 3.13.0 was built from the PyPI source with a counter that records the free space after each write and aborts at zero.
2. Two positive controls, one for each `dumps()` advisory, aborted that build. The counter therefore detects both problems.
3. The real `VectorRAG`, `MemoryVectorStore` and `ToolIndex` classes ran through the real client against a local Chroma 1.5.9 server, about 110 rounds for each vector encoding, with random text including quotes, control characters and emoji. Embeddings were stubbed. The lowest free space was 950 bytes.
4. Each request shape was then rebuilt with string lengths chosen to walk its end across the buffer limit, for eight buffer sizes. The lowest free space was 36 bytes.

Object metadata stayed above 500 bytes in step 4, because opening an object reserves more than its strings can use up.

## Pillow

Theseus has no reference to `ImageMath`. In the installed core and development packages, only Pillow's own module mentions it.

One optional package does use it, which the issue text did not record: `psd-tools` 1.28.0, in `_remove_white_background()`. That expression only adds, subtracts and multiplies, and divides as floating point by a value of at least 1. The advisory concerns integer divide and modulo. Theseus only checks whether `psd-tools` is installed (`routes/shell_routes.py`) and never opens a file with it.

## CI handling

`.github/workflows/dependency-review.yml` ignores these five advisories one by one with `--ignore-vuln`. Each has a written reason.

1. Review the entries by 2027-01-31, and remove each one as soon as a fixed release exists.
2. Never ignore a package or disable the job.
3. Do not downgrade. CVE-2026-120506 affects `orjson` from 3.10.6 and CVE-2026-111182 from 2.0.10.

The job stops at its first failing command, so while these advisories failed it, the audits of `requirements-dev.txt` and `requirements-optional.txt` never ran. Now they do. All four commands were also run without the exceptions for this note, and reported only these five advisories.

`meteorjson`, a temporary Trail of Bits fork that is maintained until 2027-05-31, is the alternative if the vulnerable code must go before a fixed release exists. It replaces a library that Chroma imports with a third-party fork, so it needs its own review.

## Recheck when

- a request to Chroma gains nested lists, numbers mixed into string lists, or metadata keys chosen by a user;
- another package that uses `orjson` is added;
- `ImageMath`, or PSD rendering through `psd-tools`, is used;
- a fixed `orjson`, `chromadb-client` or `pillow` is released.

## Not covered

- The Chroma server process in the Compose sidecar was not assessed. Theseus treats it as a trusted internal service.
- The measurements used Python 3.13 on x86-64 Linux and a local `orjson` build, not the published wheel or the Docker image.
- `kokoro` was checked without its full dependency tree, because it does not install on Python 3.13.

## Recheck, 2026-12-26

- PyPI still lists `orjson` 3.13.0, `pillow` 13.0.0 and `chromadb-client` 1.5.9 as the latest releases.
- Pillow 13.1.0, which is expected to fix CVE-2026-137940, is [planned for 2027-01-02](https://github.com/python-pillow/Pillow/issues/10276). When it is out, require it in `requirements.txt` and remove that ignored ID.

### A NumPy `float64` overflow that the table above does not cover

[CERT/CC VU#691395](https://kb.cert.org/vuls/id/691395) also describes an overflow when `dumps()` writes a NumPy `float64` array with `OPT_SERIALIZE_NUMPY`. It lists that flaw as CVE-2026-120506 and the nested-array flaw as CVE-2026-120505. The published CVE-2026-120506 record describes the nested-array flaw instead, and no record for CVE-2026-120505 was found. `pip-audit` may therefore never report the `float64` flaw on its own, and removing an ignored ID does not show that it is fixed.

**No path found.** The Chroma client does pass `OPT_SERIALIZE_NUMPY`, but Theseus gives it embeddings as Python lists (`EmbeddingLane.encode` and its callers call `tolist()`). The client turns lists into `float32` arrays for writes, and into plain lists for queries. This was checked by reading the code at `dev` `6f91965c`, not measured.

Do not pass a NumPy array to a Chroma call: the client keeps its dtype, and a `float64` array sent to a server without base64 support would reach the flawed code. Before removing the `orjson` entries, check that the fixed release covers this flaw too.

The nested-array result still rests on the measurement above. The request shapes added to `src/memory_vector.py`, `src/index_purge.py` and `src/library_folders.py` since then were read, not measured, and add no deeper list nesting.

