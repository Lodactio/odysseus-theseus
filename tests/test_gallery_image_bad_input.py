import asyncio
import base64
import io
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Request
from PIL import Image, ImageFilter

import routes.gallery_routes as gallery
from src import worker_supervisor

ROUTES = ['sharpen', 'remove-bg', 'denoise', 'upscale-local', 'enhance-face']


def route(name):
    return next(r for r in gallery.setup_gallery_routes().routes if r.path == f'/api/image/{name}')


def call(name, monkeypatch, body):
    monkeypatch.setattr(gallery, 'require_privilege', lambda *args: 'alice')
    monkeypatch.setattr(gallery, '_local_image_models_enabled', lambda: True)
    monkeypatch.setattr(gallery, '_remote_image_ops_base', lambda: '')

    worker_supervisor.compute.open()  # another test may have shut the app down
    messages = [{'type': 'http.request', 'body': json.dumps(body).encode(), 'more_body': False}]

    async def receive():
        if messages:
            return messages.pop()
        await asyncio.Event().wait()  # the browser stays connected

    async def answer():
        result = await route(name).endpoint(Request({'type': 'http', 'headers': []}, receive))
        if name != 'sharpen':
            return result
        sent = []

        async def send(message):
            sent.append(message.get('body', b''))

        await result({'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send)
        return json.loads(b''.join(sent))

    return asyncio.run(answer())


@pytest.mark.parametrize('name', ROUTES)
@pytest.mark.parametrize('body', [
    {},
    {'image': '!!notb64'},
    {'image': base64.b64encode(b'hello').decode()},
])
def test_bad_image_is_a_client_error(name, body, monkeypatch):
    with pytest.raises(HTTPException) as exc:
        call(name, monkeypatch, body)
    assert exc.value.status_code == 400


def test_sharpen_still_accepts_a_valid_image(monkeypatch):
    output = io.BytesIO()
    Image.new('RGB', (4, 4), 'red').save(output, format='PNG')
    result = call('sharpen', monkeypatch, {'image': base64.b64encode(output.getvalue()).decode()})
    assert Image.open(io.BytesIO(base64.b64decode(result['image']))).size == (4, 4)


def test_a_sharpened_picture_is_unchanged_by_the_move_to_a_worker(monkeypatch):
    source = Image.effect_noise((200, 150), 60).convert('RGB')
    output = io.BytesIO()
    source.save(output, format='PNG')
    result = call('sharpen', monkeypatch, {
        'image': 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode(), 'amount': 80})
    sharpened = Image.open(io.BytesIO(base64.b64decode(result['image'])))
    # What the route did itself before.
    before = source.filter(ImageFilter.UnsharpMask(radius=2, percent=160, threshold=3))
    assert (sharpened.mode, sharpened.tobytes()) == (before.mode, before.tobytes())


@pytest.mark.parametrize('user, privileges, status', [
    (None, {}, 401),
    ('alice', {'can_generate_images': False}, 403),
])
def test_sharpen_checks_the_account_before_it_takes_a_place(monkeypatch, user, privileges, status):
    monkeypatch.setenv('AUTH_ENABLED', 'true')
    monkeypatch.setattr(worker_supervisor.compute, 'reserve', lambda *a, **k: pytest.fail('a place was reserved'))
    accounts = SimpleNamespace(is_configured=True, get_privileges=lambda name: privileges)

    async def receive():
        pytest.fail('the body was read')

    request = Request({'type': 'http', 'headers': [], 'client': ('10.0.0.1', 1),
                       'app': SimpleNamespace(state=SimpleNamespace(auth_manager=accounts))}, receive)
    request.state.current_user = user
    with pytest.raises(HTTPException) as refused:
        asyncio.run(route('sharpen').endpoint(request))
    assert refused.value.status_code == status
