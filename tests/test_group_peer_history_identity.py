"""Peer injections retain their context role but hydrate as the named agent."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.helpers.js_modules import js_function_source

ROOT = Path(__file__).resolve().parents[1]


def _node(script, *args):
    result = subprocess.run(['node', '--input-type=module', '-e', script, *map(json.dumps, args)],
                            cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize('mode', ['parallel', 'round_robin'])
def test_peer_sync_persists_explicit_identity(mode):
    import asyncio
    from services.group.orchestrator import GroupParticipant, run_group_round

    async def _run():
        members = [
            GroupParticipant(participant_id='a', session_id='a', display_name='Persona A', model='model-a'),
            GroupParticipant(participant_id='b', session_id='b', display_name='Model B', model='model-b'),
        ]
        sent = []

        async def generate_reply(p, _msg):
            return f'Reply from {p.model}'

        async def inject_peer(target_sid, payload):
            sent.append((target_sid, payload))

        async for _ in run_group_round(
            participants=members,
            message='Hi',
            generate_reply=generate_reply,
            inject_peer_message=inject_peer,
            mode=mode,
            shuffle=False,
        ):
            pass
        return sent

    data = asyncio.run(_run())
    assert len(data) == 2
    for target_sid, message in data:
        assert message['role'] == 'user'  # Model context must retain peer attribution.
        peer = 'model-b' if target_sid == 'a' else 'model-a'
        name = 'Model B' if peer == 'model-b' else 'Persona A'
        assert message['content'] == f'[{name}]: Reply from {peer}'
        assert message['metadata'] == {'group_peer': True, 'group_model': name, 'model': peer}


@pytest.mark.skipif(not shutil.which('node'), reason='node not installed')
@pytest.mark.parametrize('role,content,meta,expected_role,expected_content', [
    ('user', '[Persona A]: Reply', {'group_peer': True, 'group_model': 'Persona A'}, 'assistant', 'Reply'),
    ('user', '[Persona A]: Human text', {}, 'user', '[Persona A]: Human text'),
    ('user', 'Human text', {}, 'user', 'Human text'),
    ('assistant', 'Parent reply', {'group_model': 'Persona A'}, 'assistant', 'Parent reply'),
    ('user', 'No matching prefix', {'group_peer': True, 'group_model': 'Persona A'}, 'user', 'No matching prefix'),
    ('user', '[3]: Human text', {'group_peer': True, 'group_model': 3}, 'user', '[3]: Human text'),
    ('user', '[Persona A]: Human text', {'group_peer': False, 'group_model': 'Persona A'}, 'user', '[Persona A]: Human text'),
])
def test_history_uses_explicit_peer_identity_only(role, content, meta, expected_role, expected_content):
    source = js_function_source('_renderHistoryMessage', (ROOT / 'static/js/sessions.js').read_text())
    result = _node(r'''
const source=JSON.parse(process.argv[1]),message=JSON.parse(process.argv[2]);
function _displayHistoryContent(text){return text;}function _stripUserVisionBlocks(text){return text;}
function _addHistoryMessageWithFullRenderer(role,content,model,metadata){return {role,content,metadata};}
const run=eval('('+source+')');console.log(JSON.stringify(run(message,'session-model')));
''', source, {'role': role, 'content': content, 'metadata': meta})
    assert result['role'] == expected_role
    assert result['content'] == expected_content
    assert result['metadata'] == {**meta, '_fromHistory': True}
