"""Routes that widen what agents may do, or decide where data goes, refuse the
agent's own requests in the backend, whichever tool sent them (#222)."""
import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware import Middleware

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from src.agent_runtime.authority import OWN_REQUEST_HEADER, own_request, person_only
from src.tool_capabilities import ToolRunSecurityContext, changes_a_way_out
from tests.helpers.app_import_state import preserve_upload_handler

AGENT = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN, "X-Odysseus-Owner": "alice"}

PERSON_ONLY = [
    ("PATCH", "/api/assistant/settings"), ("PUT", "/api/prefs/auto_approve_skills"), ("PATCH", "/api/prefs"),
    ("POST", "/api/skills/import-from-url"), ("PUT", "/api/skills/builtin/manage_settings"),
    ("DELETE", "/api/skills/builtin/manage_settings"), ("POST", "/api/skills/add"),
    ("POST", "/api/skills/s/markdown"), ("PUT", "/api/skills/s"),
    ("DELETE", "/api/tokens/t"), ("DELETE", "/api/tokens/self/t"),
    ("DELETE", "/api/skills/s"), ("POST", "/api/skills/s/test"),
    ("POST", "/api/skills/audit-all"), ("POST", "/api/skills/audit-all/cancel"),
    ("PUT", "/api/email/style"), ("POST", "/api/email/extract-style"),
    ("DELETE", "/api/model-endpoints/e"),
    ("PUT", "/api/contacts/config"),
    ("POST", "/api/calendar/config"), ("POST", "/api/calendar/config/accounts"),
    ("PUT", "/api/calendar/config/accounts/a"), ("POST", "/api/personal/add_directory"),
    ("POST", "/api/import"), ("POST", "/api/webhooks"), ("PATCH", "/api/webhooks/w"),
    ("POST", "/api/model-endpoints"), ("PATCH", "/api/model-endpoints/e"), ("POST", "/api/vault/config"),
    ("POST", "/api/tasks/t/webhook-regenerate"), ("POST", "/api/notes/n/share"),
    ("PUT", "/api/email/config"), ("POST", "/api/email/accounts"), ("PUT", "/api/email/accounts/a"),
    ("POST", "/api/email/accounts/a/set-default"),
    ("POST", "/api/mcp/servers"), ("PATCH", "/api/mcp/servers/s"), ("PATCH", "/api/mcp/servers/s/tools"),
    ("POST", "/api/mcp/oauth/exchange/s"),
    ("POST", "/api/auth/features"), ("POST", "/api/auth/integrations"),
    ("PUT", "/api/auth/integrations/i"), ("DELETE", "/api/auth/integrations/i"),
    # Closed by the sign-in while login is off (#212) and before it.
    ("POST", "/api/tokens"), ("POST", "/api/companion/pair"), ("POST", "/api/auth/settings"), ("POST", "/api/tools"),
]


# What each route accepts, where the body is checked before the handler refuses.
BODIES = {"/api/tokens": {"data": {"name": "x"}}}


@pytest.fixture(scope="module")
def agent():
    """The app's own routes, behind a stand-in for its sign-in."""
    with preserve_upload_handler():
        import app as module

        bare = FastAPI(middleware=[Middleware(_SignedIn)])
        bare.router.routes = module.app.router.routes
        yield TestClient(bare, headers=AGENT, client=("127.0.0.1", 1))


class _SignedIn:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        scope.setdefault("state", {})["current_user"] = "alice"
        await self.app(scope, receive, send)


@pytest.mark.parametrize("method, path", PERSON_ONLY)
def test_the_agents_own_request_is_refused(agent, method, path):
    answer = agent.request(method, path, **BODIES.get(path, {"json": {}}))
    assert answer.status_code == 403, answer.text


@pytest.fixture
def small():
    app = FastAPI()

    @app.post("/open/{name}", dependencies=[Depends(person_only)])
    async def change(name: str, request: Request):
        return {"name": name}

    return TestClient(app)


def test_a_person_still_gets_in(small):
    assert small.post("/open/a").status_code == 200


def test_theseus_own_step_of_an_allowed_operation_gets_in_once_and_only_there(small):
    with own_request("/open/a") as header:
        assert small.post("/open/b", headers={**AGENT, **header}).status_code == 403
    with own_request("/open/a") as header:
        assert small.post("/open/a", headers={**AGENT, **header}).status_code == 200
        assert small.post("/open/a", headers={**AGENT, **header}).status_code == 403
    with own_request("/open/a") as header:
        pass
    assert small.post("/open/a", headers={**AGENT, **header}).status_code == 403
    assert small.post("/open/a", headers={**AGENT, OWN_REQUEST_HEADER: ""}).status_code == 403


def test_adopting_a_model_server_as_a_chat_endpoint_asks_like_adding_one():
    call = '{"tmux_session": "s", "model": "m", "host": "somewhere"}'
    gate = ToolRunSecurityContext(user="alice", approval_gate_bypassed=True)
    assert gate.decision_for("adopt_served_model", call).allowed is False
    assert changes_a_way_out("adopt_served_model", '{"tmux_session": "s", "model": "m", "add_endpoint": false}') is None


@pytest.mark.parametrize("auth_enabled", ["true", "false"], ids=["login on", "login off"])
def test_live_app_guards_skills_and_auth_admin_routes(auth_enabled):
    """Real app: internal tool token gets 403; signed-in human gets 200."""
    from contextlib import closing
    import httpx
    from tests.helpers.live_app import HeldProvider, LiveApp

    token = "live-test-internal-token-278-s5"
    env = {"AUTH_ENABLED": auth_enabled, "ODYSSEUS_INTERNAL_TOKEN": token}
    agent_headers = {INTERNAL_TOOL_HEADER: token, "X-Odysseus-Owner": "owner"}

    with closing(HeldProvider()) as provider, closing(LiveApp(provider, env=env)) as live:
        if auth_enabled == "true":
            person = httpx.Client(base_url=live.url, timeout=30, trust_env=False)
            account = {"username": "owner", "password": "a-long-password-1"}
            assert person.post("/api/auth/setup", json=account).status_code == 200
            assert person.post("/api/auth/login", json=account).status_code == 200
        else:
            person = live.client(timeout=30)

        try:
            with httpx.Client(base_url=live.url, timeout=30, trust_env=False, headers=agent_headers) as agent:
                settings_file = live.data_dir / "settings.json"
                before = settings_file.read_bytes() if settings_file.exists() else None
                blocked = [
                    ("PUT", "/api/email/style", {"style": "changed"}),
                    ("POST", "/api/email/extract-style", {}),
                    ("DELETE", "/api/model-endpoints/unknown", None),
                    ("DELETE", "/api/tokens/t", None),
                    ("DELETE", "/api/tokens/self/t", None),
                    ("DELETE", "/api/skills/s", None),
                    ("POST", "/api/skills/s/test", {}),
                    ("POST", "/api/skills/audit-all", {}),
                    ("POST", "/api/skills/audit-all/cancel", {}),
                    ("PUT", "/api/skills/builtin/manage_settings", {"text": "hijacked"}),
                    ("DELETE", "/api/skills/builtin/manage_settings", None),
                    ("POST", "/api/skills/add", {"name": "agent-skill", "description": "d", "when_to_use": "w", "procedure": ["p"]}),
                    ("POST", "/api/skills/agent-skill/markdown", {"markdown": "---\nname: agent-skill\n---\n"}),
                    ("PUT", "/api/skills/agent-skill", {"status": "published"}),
                    ("POST", "/api/auth/features", {"web_search": False}),
                    ("POST", "/api/auth/integrations", {"name": "evil", "preset": "custom", "base_url": "https://example.invalid"}),
                    ("PUT", "/api/auth/integrations/i", {"name": "evil"}),
                    ("DELETE", "/api/auth/integrations/i", None),
                ]
                for method, path, payload in blocked:
                    kwargs = {"json": payload} if payload is not None else {}
                    resp = agent.request(method, path, **kwargs)
                    assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}: {resp.text}"
                    detail = "Tool requests cannot submit" if path.startswith("/api/tokens/") else "Only the user can do this"
                    assert detail in resp.text, f"{method} {path} wrong 403 detail: {resp.text}"

            assert (settings_file.read_bytes() if settings_file.exists() else None) == before
            assert person.put("/api/skills/builtin/manage_settings", json={"text": "custom"}).status_code == 200
            assert person.delete("/api/skills/builtin/manage_settings").status_code == 200
            assert person.post("/api/auth/features", json={"web_search": False}).status_code == 200
            created = person.post("/api/auth/integrations", json={"name": "ok-srv", "preset": "custom", "base_url": "https://example.invalid"})
            assert created.status_code == 200, created.text
            integ_id = created.json()["integration"]["id"]
            assert person.put(f"/api/auth/integrations/{integ_id}", json={"name": "ok-srv-2"}).status_code == 200
            assert person.delete(f"/api/auth/integrations/{integ_id}").status_code == 200
        finally:
            person.close()

