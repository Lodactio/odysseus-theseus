"""Browser-free tests for host-owned Cookbook launch specs and status recovery."""
from __future__ import annotations

import pytest

from services.cookbook.launch_spec import (
    build_launch_spec,
    detect_backend_for_model,
    detect_tool_parser,
    reconcile_task_status_snapshot,
)


def test_vllm_launch_spec_builds_safe_quoted_command():
    spec = build_launch_spec({
        "backend": "vllm",
        "model_ref": "Qwen/Qwen3-32B",
        "port": 8001,
        "tensor_parallel_size": 2,
        "max_model_len": 32768,
        "gpu_memory_utilization": 0.9,
        "tool_call_parser": "auto",
        "trust_remote_code": True,
        "served_model_name": "qwen3-32b",
    })
    cmd = spec.to_command()
    assert cmd.startswith("vllm serve Qwen/Qwen3-32B ")
    assert "--port 8001" in cmd
    assert "--tensor-parallel-size 2" in cmd
    assert "--max-model-len 32768" in cmd
    assert "--gpu-memory-utilization 0.90" in cmd
    assert "--enable-auto-tool-choice --tool-call-parser hermes" in cmd
    assert "--trust-remote-code" in cmd
    assert "--served-model-name qwen3-32b" in cmd


def test_sglang_llamacpp_and_ollama_commands():
    sglang = build_launch_spec({
        "backend": "sglang",
        "model_ref": "deepseek-ai/DeepSeek-V3",
        "tensor_parallel_size": 4,
        "tool_call_parser": "auto",
    })
    s_cmd = sglang.to_command()
    assert "python3 -m sglang.launch_server" in s_cmd
    assert "--port 30000" in s_cmd
    assert "--tp-size 4" in s_cmd
    assert "--tool-call-parser deepseekv3" in s_cmd

    llama = build_launch_spec({
        "model_ref": "/models/model.gguf",
        "context_size": 16384,
        "gpu_layers": 99,
    })
    assert llama.backend == "llama.cpp"
    l_cmd = llama.to_command()
    assert l_cmd.startswith("llama-server -m /models/model.gguf ")
    assert "-c 16384" in l_cmd
    assert "-ngl 99" in l_cmd

    ollama = build_launch_spec({"model_ref": "qwen3:8b"})
    assert ollama.backend == "ollama"
    assert ollama.to_command() == "ollama run qwen3:8b"


def test_backend_and_tool_parser_detection():
    assert detect_backend_for_model("foo/bar.GGUF") == "llama.cpp"
    assert detect_backend_for_model("ollama:llama3.2") == "ollama"
    assert detect_backend_for_model("meta-llama/Llama-3.3-70B-Instruct") == "vllm"
    assert detect_tool_parser("meta-llama/Llama-3.3-70B-Instruct", "vllm") == "llama3_json"
    assert detect_tool_parser("mistralai/Mistral-Small", "sglang") == "mistral"


def test_launch_spec_rejects_unsafe_inputs():
    with pytest.raises(ValueError, match="Unsupported backend"):
        build_launch_spec({"backend": "bash", "model_ref": "foo/bar"})
    with pytest.raises(ValueError, match="Unsafe character"):
        build_launch_spec({"backend": "vllm", "model_ref": "foo/bar", "extra_args": [";rm -rf /"]})
    with pytest.raises(ValueError, match="port"):
        build_launch_spec({"backend": "vllm", "model_ref": "foo/bar", "port": 99999})
    with pytest.raises(ValueError, match="gpu_memory_utilization"):
        build_launch_spec({"backend": "vllm", "model_ref": "foo/bar", "gpu_memory_utilization": 2.0})
    with pytest.raises(ValueError, match="bind_host"):
        build_launch_spec({"backend": "vllm", "model_ref": "foo/bar", "bind_host": "0.0.0.0;id"})


def test_reconcile_task_status_snapshot_recovers_stale_tasks():
    stored = [
        {"id": "1", "sessionId": "cb-live", "status": "running"},
        {"id": "2", "sessionId": "cb-gone", "status": "ready"},
        {"id": "3", "sessionId": "cb-done", "status": "stopped"},
    ]
    out = reconcile_task_status_snapshot(stored, live_session_ids=["cb-live"])
    by_id = {item["id"]: item for item in out}
    assert by_id["1"]["status"] == "running"
    assert by_id["1"]["recovered"] is False
    assert by_id["2"]["status"] == "stopped"
    assert by_id["2"]["recovered"] is True
    assert by_id["3"]["status"] == "stopped"
    assert by_id["3"]["recovered"] is False
