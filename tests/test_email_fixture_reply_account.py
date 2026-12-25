"""Reading and answering in the test mailbox with a real account selected."""
import json

import pytest


@pytest.mark.asyncio
async def test_the_test_mailbox_is_read_whichever_account_is_selected(tmp_path, monkeypatch):
    import routes.email_routes as module
    monkeypatch.setenv('ODYSSEUS_EMAIL_FIXTURE', '1')
    monkeypatch.setattr('src.constants.DATA_DIR', str(tmp_path))
    (tmp_path / 'fixture_email_messages.json').write_text(json.dumps({'messages': [
        {'owner': 'fixture-owner', 'uid': '10', 'account_id': 'primary-inbox',
         'subject': 'Picnic', 'body': 'Join us Saturday', 'folder': 'INBOX'},
    ]}))
    router = module.setup_email_routes()
    read = next(r.endpoint for r in router.routes if r.path == '/api/email/read/{uid}')
    result = await read(uid='10', folder='INBOX', account_id='validated-account',
                        mark_seen=False, full=False, owner='fixture-owner')
    assert result['body'].strip() == 'Join us Saturday'


@pytest.mark.asyncio
async def test_ai_reply_still_checks_selected_account_before_generation(monkeypatch):
    import routes.email_routes as module
    from fastapi import HTTPException
    checked = []

    def check(account_id, owner):
        checked.append((account_id, owner))
        raise HTTPException(404, 'Account not found')

    monkeypatch.setattr(module, '_assert_owns_account', check)
    router = module.setup_email_routes()
    reply = next(r.endpoint for r in router.routes if r.path == '/api/email/ai-reply')
    result = await reply({'account_id': 'missing-account', 'original_body': 'Hello'}, owner='fixture-owner')
    assert checked == [('missing-account', 'fixture-owner')]
    assert result['success'] is False
    assert 'Account not found' in result['error']
