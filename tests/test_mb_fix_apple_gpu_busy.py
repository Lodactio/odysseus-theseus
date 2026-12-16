"""B9: the Apple Silicon fallback GPU probe uses the same 20% busy threshold."""
import asyncio
import sys
from types import SimpleNamespace

import services.hwfit.hardware as hardware
from routes import cookbook_routes


def _list_gpus_endpoint():
    return next(
        route.endpoint for route in cookbook_routes.setup_cookbook_routes().routes
        if route.path == "/api/cookbook/gpus" and "GET" in route.methods
    )


def test_apple_fallback_threshold_matches_primary():
    assert not hasattr(cookbook_routes, "_APPLE_FALLBACK_BUSY_FREE_FRACTION")
    assert cookbook_routes._APPLE_BUSY_FREE_FRACTION == 0.2


def test_idle_mac_with_40_percent_free_is_not_busy(monkeypatch):
    monkeypatch.setattr(cookbook_routes, "require_admin", lambda request: None)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(hardware, "detect_system", lambda fresh=True: {
        "backend": "metal", "gpu_count": 1, "gpu_vram_gb": 10, "available_ram_gb": 4,
    })

    endpoint = _list_gpus_endpoint()
    # No nvidia-smi on a Mac: the local probe cannot start the binary.
    monkeypatch.setattr(cookbook_routes.asyncio, "create_subprocess_exec",
                        _raise_file_not_found, raising=True)
    result = asyncio.run(endpoint(SimpleNamespace(), host=None, ssh_port=None))

    gpu = result["gpus"][0]
    assert gpu["source"] == "apple-metal"
    assert gpu["busy"] is False  # 40% free: idle under the shared 20% threshold

    monkeypatch.setattr(hardware, "detect_system", lambda fresh=True: {
        "backend": "metal", "gpu_count": 1, "gpu_vram_gb": 10, "available_ram_gb": 1,
    })
    result = asyncio.run(endpoint(SimpleNamespace(), host=None, ssh_port=None))
    assert result["gpus"][0]["busy"] is True  # 10% free


async def _raise_file_not_found(*args, **kwargs):
    raise FileNotFoundError("nvidia-smi")
