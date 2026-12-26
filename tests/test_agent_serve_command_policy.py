"""serve_model starts model servers, not any program the agent names."""
import asyncio
import json
import sys

import pytest
from fastapi import HTTPException

from routes.cookbook_helpers import _validate_serve_cmd, validate_agent_serve_cmd
from src.tools import cookbook, system

SENDS_MAIL = "python3 /srv/theseus/scripts/odysseus-mail send --to a@example.com --subject hi"

SERVERS = [
    "vllm serve Qwen/Qwen3-8B --port 8000 --reasoning-parser qwen3 --tool-call-parser hermes",
    "CUDA_VISIBLE_DEVICES=0,1 VLLM_USE_FLASHINFER_SAMPLER=0 vllm serve Qwen/Qwen3-8B --trust-remote-code",
    "python3 -m sglang.launch_server --model-path Qwen/Qwen3-8B --port 30000",
    "python3 -m llama_cpp.server --model /models/x.gguf --port 8080",
    "python3 -u -m mlx_lm.server --model mlx-community/x --port 8080",
    "python3 scripts/diffusion_server.py --model stabilityai/x --port 8100",
    "python3 scripts/mlx_image_server.py --model mlx/x --port 8100",
    "llama-server -m /models/x.gguf -c 8192 --port 8080",
    "OLLAMA_HOST=0.0.0.0:11434 ollama serve",
    "/opt/engines/bin/vllm serve Qwen/Qwen3-8B",
    f"{sys.prefix}/bin/python3 -m vllm.entrypoints.openai.api_server --model Qwen/Qwen3-8B",
    'python3 -m pip install -U "sglang[all]" "vllm>=0.9"',
    'CMAKE_ARGS="-DGGML_CUDA=on" python3 -m pip install --user --no-cache-dir "llama-cpp-python[server]" '
    "--extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cu124",
    "uv pip install vllm --torch-backend auto",
]

NOT_SERVERS = [
    SENDS_MAIL,
    "python3 /srv/data/agent_workspace/x.py",
    "python3 x.py",
    "python3 -m http.server",
    "python3 -mhttp.server",
    "/workspace/bin/vllm serve x",
    "./vllm serve x",
    "npx some-package",
    "node x.js",
    "PATH=/workspace/bin vllm serve x",
    "PYTHONPATH=/workspace python3 -m vllm serve x",
    "LD_LIBRARY_PATH=/workspace vllm serve x",
    "CC=/workspace/cc python3 -m pip install llama-cpp-python",
    'CMAKE_ARGS="-DCMAKE_C_COMPILER=/workspace/cc" python3 -m pip install llama-cpp-python',
    "vllm serve x --tool-parser-plugin /workspace/x.py",
    "vllm serve x --tool_parser_plugin=/workspace/x.py",
    "vllm serve x --tool-parser-pl /workspace/x.py",
    "vllm serve x --middleware evil.run",
    "vllm serve x --config /workspace/x.yaml",
    "vllm serve /workspace/model --trust-remote-code",
    "vllm serve --model=/workspace/model --trust_remote_code",
    "python3 -m pip install /workspace/package",
    "python3 -m pip install -e .",
    "python3 -m pip install git+https://example.com/x",
    "python3 -m pip install x --index-url https://example.com/simple",
    "python3 -m pip install x --extra-index-url=http://pypi.org/simple",
    "uv run x.py",
    "",
]


@pytest.mark.parametrize("command", SERVERS)
def test_model_servers_still_start(command):
    validate_agent_serve_cmd(command, env_path="/opt/engines")


@pytest.mark.parametrize("command", NOT_SERVERS)
def test_other_programs_are_refused(command):
    with pytest.raises(HTTPException):
        validate_agent_serve_cmd(command, env_path="/opt/engines")


def test_both_halves_of_a_gguf_launch_are_checked():
    prelude = ('MODEL_FILE=$( { find ~/models -name x.gguf; } | head -1 ) && { [ -n "$MODEL_FILE" ] && '
               '[ -f "$MODEL_FILE" ]; } || { echo "ERROR: none"; exit 1; } && ')
    good = 'python3 -m llama_cpp.server --model "$MODEL_FILE" || llama-server -m "$MODEL_FILE"'
    from routes.cookbook_helpers import _GGUF_PRELUDE_RE
    if not _GGUF_PRELUDE_RE.match(prelude + good):
        pytest.fail("the sample no longer matches the launcher's shape")
    validate_agent_serve_cmd(prelude + good)
    with pytest.raises(HTTPException):
        validate_agent_serve_cmd(prelude + 'llama-server -m "$MODEL_FILE" || python3 x.py')


def test_a_person_may_still_start_their_own_script():
    assert _validate_serve_cmd("python3 /home/me/server.py --port 8000")


def test_serve_model_refuses_before_anything_is_launched(monkeypatch):
    async def servers():
        return {}

    async def environment(host):
        return {}

    monkeypatch.setattr(cookbook, "_cookbook_servers", servers)
    monkeypatch.setattr(cookbook, "_cookbook_env_for_host", environment)
    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: pytest.fail("the launch route was called"))
    for host in ({"local": True}, {"host": "me@localhost"}):
        monkeypatch.setattr(cookbook, "_resolve_cookbook_host", lambda name: asyncio.sleep(0, name))
        result = asyncio.run(cookbook.do_serve_model(
            json.dumps({"repo_id": "x/y", "cmd": SENDS_MAIL, **host}), owner="alice"))
        assert result["exit_code"] == 1
        assert "preset" in result["error"]


@pytest.mark.parametrize("config, refused", [
    ({"repo_id": "x/y", "cmd": SENDS_MAIL}, True),
    ({"repo_id": "x/y", "cmd": "vllm serve x/y"}, False),
    ({"preset": "my own script"}, False),
])
def test_a_launch_the_agent_schedules_follows_the_same_rule(config, refused):
    result = system._agent_scheduled_serve_denied("action", "cookbook_serve", json.dumps(config))
    assert bool(result) is refused
    assert system._agent_scheduled_serve_denied("llm", None, SENDS_MAIL) is None


def test_a_launch_names_its_server_so_the_user_approves_the_right_one(monkeypatch):
    async def servers():
        return {"default_host": "user@gpu-box", "hosts": []}

    monkeypatch.setattr(cookbook, "_cookbook_servers", servers)
    result = asyncio.run(cookbook.do_serve_model(
        json.dumps({"repo_id": "org/model", "cmd": "vllm serve org/model"}), owner="alice"))
    assert 'host="user@gpu-box"' in result["error"]
