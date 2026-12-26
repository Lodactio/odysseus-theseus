"""Host-owned Cookbook model launch specification and command builder.

Turns structured launch fields into a validated, shell-quoted command for
vLLM, SGLang, llama.cpp (``llama-server``), and Ollama so clients (web UI,
CLI, companion, or agents) do not have to synthesize shell commands in JS.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any, Iterable, Optional

SUPPORTED_BACKENDS: frozenset[str] = frozenset(("vllm", "sglang", "llama.cpp", "ollama"))
DEFAULT_PORTS: dict[str, int] = {
    "vllm": 8000,
    "sglang": 30000,
    "llama.cpp": 8080,
    "ollama": 11434,
}
_SAFE_EXTRA_ARG_RE = re.compile(r"^[A-Za-z0-9_./:=,@%+-]+$")


def normalize_backend(backend: Optional[str], model_ref: str = "") -> str:
    """Normalize explicit backend name, or infer from the model reference."""
    raw = str(backend or "").strip().lower()
    aliases = {
        "llama-server": "llama.cpp",
        "llama_cpp": "llama.cpp",
        "llamacpp": "llama.cpp",
        "gguf": "llama.cpp",
    }
    raw = aliases.get(raw, raw)
    if raw:
        if raw not in SUPPORTED_BACKENDS:
            raise ValueError(
                f"Unsupported backend '{backend}'. Expected one of: {', '.join(sorted(SUPPORTED_BACKENDS))}"
            )
        return raw
    return detect_backend_for_model(model_ref)


def detect_backend_for_model(model_ref: str) -> str:
    """Infer the default serving backend from a model repo/filename."""
    lower = str(model_ref or "").strip().lower()
    if lower.endswith(".gguf") or "gguf" in lower:
        return "llama.cpp"
    if lower.startswith("ollama:") or (":" in lower and "/" not in lower and not lower.startswith("http")):
        return "ollama"
    return "vllm"


def detect_tool_parser(model_ref: str, backend: str = "vllm") -> Optional[str]:
    """Return the recommended tool-call parser flag value for common model families."""
    lower = str(model_ref or "").strip().lower()
    if backend == "vllm":
        if "qwen" in lower or "hermes" in lower:
            return "hermes"
        if "llama-3" in lower or "llama3" in lower or "llama-4" in lower:
            return "llama3_json"
        if "mistral" in lower:
            return "mistral"
        if "deepseek" in lower:
            return "deepseek_v3"
        if "glm" in lower:
            return "glm45"
    elif backend == "sglang":
        if "qwen" in lower:
            return "qwen25"
        if "llama-3" in lower or "llama3" in lower:
            return "llama3"
        if "mistral" in lower:
            return "mistral"
        if "deepseek" in lower:
            return "deepseekv3"
    return None


@dataclass(frozen=True)
class LaunchSpec:
    backend: str
    model_ref: str
    port: int
    bind_host: str = "0.0.0.0"
    tensor_parallel_size: Optional[int] = None
    max_model_len: Optional[int] = None
    gpu_memory_utilization: Optional[float] = None
    context_size: Optional[int] = None
    gpu_layers: Optional[int] = None
    tool_call_parser: Optional[str] = None
    enable_auto_tool_choice: bool = False
    trust_remote_code: bool = False
    quantization: Optional[str] = None
    dtype: Optional[str] = None
    served_model_name: Optional[str] = None
    extra_args: tuple[str, ...] = ()

    def to_command(self) -> str:
        """Render a safe, single-line, POSIX shell-quoted serve command."""
        q = shlex.quote
        parts: list[str]
        if self.backend == "vllm":
            parts = [
                "vllm", "serve", q(self.model_ref),
                "--host", q(self.bind_host),
                "--port", str(self.port),
            ]
            if self.tensor_parallel_size and self.tensor_parallel_size > 1:
                parts += ["--tensor-parallel-size", str(self.tensor_parallel_size)]
            if self.max_model_len:
                parts += ["--max-model-len", str(self.max_model_len)]
            if self.gpu_memory_utilization is not None:
                parts += ["--gpu-memory-utilization", f"{self.gpu_memory_utilization:.2f}"]
            if self.quantization:
                parts += ["--quantization", q(self.quantization)]
            if self.dtype:
                parts += ["--dtype", q(self.dtype)]
            if self.served_model_name:
                parts += ["--served-model-name", q(self.served_model_name)]
            if self.trust_remote_code:
                parts.append("--trust-remote-code")
            if self.tool_call_parser:
                parts += ["--enable-auto-tool-choice", "--tool-call-parser", q(self.tool_call_parser)]
            elif self.enable_auto_tool_choice:
                parts.append("--enable-auto-tool-choice")
        elif self.backend == "sglang":
            parts = [
                "python3", "-m", "sglang.launch_server",
                "--model-path", q(self.model_ref),
                "--host", q(self.bind_host),
                "--port", str(self.port),
            ]
            if self.tensor_parallel_size and self.tensor_parallel_size > 1:
                parts += ["--tp-size", str(self.tensor_parallel_size)]
            if self.max_model_len:
                parts += ["--context-length", str(self.max_model_len)]
            if self.gpu_memory_utilization is not None:
                parts += ["--mem-fraction-static", f"{self.gpu_memory_utilization:.2f}"]
            if self.quantization:
                parts += ["--quantization", q(self.quantization)]
            if self.dtype:
                parts += ["--dtype", q(self.dtype)]
            if self.served_model_name:
                parts += ["--served-model-name", q(self.served_model_name)]
            if self.trust_remote_code:
                parts.append("--trust-remote-code")
            if self.tool_call_parser:
                parts += ["--tool-call-parser", q(self.tool_call_parser)]
        elif self.backend == "llama.cpp":
            parts = [
                "llama-server",
                "-m", q(self.model_ref),
                "--host", q(self.bind_host),
                "--port", str(self.port),
            ]
            ctx = self.context_size or self.max_model_len
            if ctx:
                parts += ["-c", str(ctx)]
            if self.gpu_layers is not None:
                parts += ["-ngl", str(self.gpu_layers)]
            if self.served_model_name:
                parts += ["--alias", q(self.served_model_name)]
        elif self.backend == "ollama":
            model = self.model_ref.removeprefix("ollama:").strip()
            parts = ["ollama", "run", q(model)]
        else:
            raise ValueError(f"Unsupported backend '{self.backend}'")

        for arg in self.extra_args:
            parts.append(q(arg))
        return " ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "model_ref": self.model_ref,
            "port": self.port,
            "bind_host": self.bind_host,
            "tensor_parallel_size": self.tensor_parallel_size,
            "max_model_len": self.max_model_len,
            "gpu_memory_utilization": self.gpu_memory_utilization,
            "context_size": self.context_size,
            "gpu_layers": self.gpu_layers,
            "tool_call_parser": self.tool_call_parser,
            "enable_auto_tool_choice": self.enable_auto_tool_choice,
            "trust_remote_code": self.trust_remote_code,
            "quantization": self.quantization,
            "dtype": self.dtype,
            "served_model_name": self.served_model_name,
            "extra_args": list(self.extra_args),
            "cmd": self.to_command(),
        }


def _validate_extra_args(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError("extra_args must be a list of argument tokens")
    cleaned: list[str] = []
    for item in raw:
        token = str(item or "").strip()
        if not token:
            continue
        if not _SAFE_EXTRA_ARG_RE.match(token):
            raise ValueError(f"Unsafe character in extra_args token: {token!r}")
        cleaned.append(token)
    return tuple(cleaned)


def _opt_pos_int(value: Any, field_name: str, *, allow_zero: bool = False) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc
    if num < 0 or (num == 0 and not allow_zero):
        raise ValueError(f"{field_name} must be >= {0 if allow_zero else 1}")
    return num


def _opt_util(value: Any, field_name: str) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a number between 0 and 1") from exc
    if not (0.05 <= num <= 1.0):
        raise ValueError(f"{field_name} must be between 0.05 and 1.0")
    return num


def build_launch_spec(raw: dict[str, Any], *, default_repo_id: str = "") -> LaunchSpec:
    """Validate and construct a ``LaunchSpec`` from a structured dict."""
    if not isinstance(raw, dict):
        raise ValueError("launch_spec must be an object")

    model_ref = str(raw.get("model_ref") or default_repo_id or "").strip()
    if not model_ref:
        raise ValueError("model_ref (or repo_id) is required")

    backend = normalize_backend(raw.get("backend"), model_ref)

    port_val = raw.get("port")
    if port_val is None or port_val == "":
        port = DEFAULT_PORTS[backend]
    else:
        port = _opt_pos_int(port_val, "port") or DEFAULT_PORTS[backend]
        if not (1 <= port <= 65535):
            raise ValueError("port must be between 1 and 65535")

    bind_host = str(raw.get("bind_host") or raw.get("host") or "0.0.0.0").strip()
    if not re.match(r"^[A-Za-z0-9._:-]+$", bind_host):
        raise ValueError(f"Invalid bind_host: {bind_host!r}")

    tp = _opt_pos_int(raw.get("tensor_parallel_size"), "tensor_parallel_size")
    max_len = _opt_pos_int(raw.get("max_model_len"), "max_model_len")
    ctx = _opt_pos_int(raw.get("context_size"), "context_size")
    gpu_layers = _opt_pos_int(raw.get("gpu_layers"), "gpu_layers", allow_zero=True)
    mem_util = _opt_util(raw.get("gpu_memory_utilization"), "gpu_memory_utilization")

    raw_parser = raw.get("tool_call_parser")
    if raw_parser == "auto":
        tool_parser = detect_tool_parser(model_ref, backend)
    elif raw_parser:
        tool_parser = str(raw_parser).strip()
    else:
        tool_parser = None

    quant = str(raw.get("quantization") or "").strip() or None
    dtype = str(raw.get("dtype") or "").strip() or None
    served_name = str(raw.get("served_model_name") or "").strip() or None
    extra_args = _validate_extra_args(raw.get("extra_args"))

    return LaunchSpec(
        backend=backend,
        model_ref=model_ref,
        port=port,
        bind_host=bind_host,
        tensor_parallel_size=tp,
        max_model_len=max_len,
        gpu_memory_utilization=mem_util,
        context_size=ctx,
        gpu_layers=gpu_layers,
        tool_call_parser=tool_parser,
        enable_auto_tool_choice=bool(raw.get("enable_auto_tool_choice", False)),
        trust_remote_code=bool(raw.get("trust_remote_code", False)),
        quantization=quant,
        dtype=dtype,
        served_model_name=served_name,
        extra_args=extra_args,
    )


def reconcile_task_status_snapshot(
    stored_tasks: Iterable[dict[str, Any]],
    live_session_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """Recover Cookbook task statuses on the host from live session IDs.

    Tasks previously marked ``running``, ``queued``, or ``ready`` whose backing
    session is no longer alive are marked ``stopped`` with ``recovered=True`` so
    clients opening from another tab or device see truthful state without
    probing tmux/SSH from the browser.
    """
    live = {str(sid).strip() for sid in live_session_ids if str(sid or "").strip()}
    reconciled: list[dict[str, Any]] = []
    for raw in stored_tasks:
        if not isinstance(raw, dict):
            continue
        task = dict(raw)
        sid = str(task.get("sessionId") or task.get("session_id") or "").strip()
        status = str(task.get("status") or "").strip().lower()
        if status in ("running", "queued", "ready") and sid and sid not in live:
            task["status"] = "stopped"
            task["recovered"] = True
        else:
            task.setdefault("recovered", False)
        reconciled.append(task)
    return reconciled
