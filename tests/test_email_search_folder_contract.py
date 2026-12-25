import pytest

from mcp_servers import email_server
from src.mail.contract import MessageList
from tests.helpers.mail_accounts import account_row, use_accounts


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
    use_accounts(monkeypatch, account_row(id='other'), account_row(id='named', is_default=False, name='fixture@example.com'))

    async def search(caller, request, account_id):
        calls.append((request, account_id))
        return MessageList()

    monkeypatch.setattr('src.mail.interface.search_messages', search)
    await email_server.call_tool('search_emails', {
        'query': 'design review', 'account': 'fixture@example.com', email_server._MCP_OWNER_ARG: 'alice', **scope,
    })
    [(request, account_id)] = calls
    assert request.folders == expected and request.query == 'design review'
    assert account_id == 'named'
