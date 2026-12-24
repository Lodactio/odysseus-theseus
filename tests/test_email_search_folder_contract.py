import pytest

from mcp_servers import email_server
from src.mail.contract import MessageList


@pytest.mark.asyncio
@pytest.mark.parametrize('scope,expected', [
    ({'folder': 'Archive'}, ('Archive',)),
    ({'folder': 'Finance/2026'}, ('Finance/2026',)),
    ({'folders': ['INBOX', 'Sent']}, ('INBOX', 'Sent')),
    ({'folders': ['Sent'], 'folder': 'Archive'}, ('Sent',)),
    ({}, ()),
])
async def test_search_honors_advertised_folder(monkeypatch, scope, expected):
    calls = []
    monkeypatch.setattr(email_server, '_list_accounts_raw', lambda: [])
    monkeypatch.setattr(email_server, '_mcp_owner_required', lambda: False)
    monkeypatch.setattr(email_server, '_account_id', lambda account: f'id of {account}')

    async def search(caller, request, account_id):
        calls.append((request, account_id))
        return MessageList()

    monkeypatch.setattr('src.mail.interface.search_messages', search)
    await email_server.call_tool('search_emails', {
        'query': 'design review', 'account': 'fixture@example.com', **scope,
    })
    [(request, account_id)] = calls
    assert request.folders == expected and request.query == 'design review'
    assert account_id == 'id of fixture@example.com'
