"""Date refinement through the public MCP contract, without live mailboxes."""
from datetime import datetime

import pytest
from mcp_servers import email_server as es
from tests.helpers.fake_imap_server import FakeImapServer, fetch_uid_sets, search_commands
from tests.helpers.mail_accounts import ALICE, account_row, agent_tool, install, listed, save_rows


@pytest.fixture
def imap_server():
    with FakeImapServer() as server:
        yield server


@pytest.fixture
def rows(imap_server):
    return [account_row(imap_server, id='account-a', name='Test'),
            account_row(id='account-b', owner='bob', name='Other')]


@pytest.fixture
def mailbox(monkeypatch, tmp_path, rows):
    monkeypatch.setenv('ODYSSEUS_EMAIL_FIXTURE', '0')
    monkeypatch.setenv('EMAIL_CACHE_DB', str(tmp_path / 'missing-cache.db'))
    install(monkeypatch, tmp_path, *rows)


@pytest.fixture
def saved_mail(mailbox, rows):
    """Saved rows, of a mail server that cannot be reached."""
    rows[0]['imap_port'] = 1
    for account, owner, uid, date in [
        ('account-a', 'alice', '10', '2026-06-30T23:59:59+00:00'),
        ('account-a', 'alice', '20', '2026-07-01T00:00:00+00:00'),
        ('account-a', 'alice', '30', '2026-08-01T00:00:00+00:00'),
        ('account-b', 'bob', '99', '2026-07-02T00:00:00+00:00'),
    ]:
        save_rows('INBOX', {
            'uid': uid, 'message_id': f'<{uid}@example.invalid>', 'subject': 'Fixture receipt',
            'date': date, 'date_epoch': datetime.fromisoformat(date).timestamp(),
        }, box=ALICE._replace(owner=owner, account=account))


def _header(subject, date, sender='fixture@example.invalid'):
    return f'Subject: {subject}\r\nFrom: {sender}\r\nDate: {date}\r\n\r\nbody\r\n'.encode()


def search(**kwargs):
    return agent_tool('search_emails', **{
        'query': 'receipt', 'folders': ['INBOX'], 'max_results': 1, **kwargs})


def uids(text):
    return listed(text, 'UID')


def test_list_date_refinement_filters_imap_before_limit(mailbox, imap_server):
    dates = {10: 'Tue, 30 Jun 2026 23:59:59 +0000',
             20: 'Wed, 01 Jul 2026 09:00:00 +0900',
             30: 'Sat, 01 Aug 2026 09:00:00 +0900'}
    for uid, date in dates.items():
        imap_server.add_message('INBOX', _header('Fixture receipt', date), uid=uid)
    text = agent_tool('list_emails', **{
        'account': 'account-a', 'max_results': 1,
        'date_from': '2026-07-01T00:00:00Z', 'date_to': '2026-08-01T00:00:00Z',
    })
    assert uids(text) == ['20'], text


def test_list_date_refinement_pages_headers_and_preserves_unread_filter(mailbox, imap_server):
    for uid in range(1, 121):
        date = ('unknown' if uid > 110 else
                'Sat, 01 Aug 2026 09:00:00 +0900' if uid > 90 else
                'Wed, 01 Jul 2026 09:00:00 +0900')
        imap_server.add_message('INBOX', _header('Fixture', date), uid=uid)
    text = agent_tool('list_emails', **{
        'account': 'account-a', 'max_results': 60,
        'unread_only': True, 'date_from': '2026-07-01', 'date_to': '2026-08-01',
    })
    assert uids(text) == [str(n) for n in range(90, 30, -1)], text
    batches = fetch_uid_sets(imap_server)
    searches = search_commands(imap_server)
    assert batches == [list(range(120, 20, -1))], 'Stop fetching once enough matching rows have been found'
    assert b'UNSEEN' in searches[0]
    assert b'SENTSINCE' in searches[0] and b'SENTBEFORE' in searches[0]


def test_indexed_listing_uses_utc_for_timezone_less_bounds(saved_mail, monkeypatch):
    import time
    if not hasattr(time, 'tzset'):
        pytest.skip('Process timezone test requires tzset')
    try:
        with monkeypatch.context() as env:
            env.setenv('TZ', 'Pacific/Honolulu')
            time.tzset()
            text = agent_tool('list_emails', **{
                'account': 'account-a', 'max_results': 1,
                'date_from': '2026-07-01', 'date_to': '2026-08-01',
            })
    finally:
        time.tzset()
    assert uids(text) == ['20'], text


@pytest.mark.parametrize('bounds', [
    {'date_from': 'not-a-date'}, {'date_to': '2026-99-99'},
    {'date_from': '2026-08-01', 'date_to': '2026-07-01'},
    {'date_from': '2026-07-01', 'date_to': '2026-07-01'},
])
def test_invalid_list_bounds_do_not_broaden_to_the_whole_mailbox(saved_mail, bounds):
    text = agent_tool('list_emails', **{
        'account': 'account-a', **bounds,
    })
    assert text.startswith('Error: date_'), text
    assert not uids(text)


def test_invalid_multi_account_list_bounds_are_rejected_before_scanning(saved_mail, rows):
    rows[1]['owner'] = 'alice'
    text = agent_tool('list_emails', date_from='not-a-date')
    assert text.startswith('Error: date_from'), text
    assert not uids(text)


def test_date_filtered_listing_reuses_saved_headers_after_imap_search(mailbox, imap_server):
    for uid, day in ((10, 30), (20, 1)):
        month = 'Jun' if day == 30 else 'Jul'
        imap_server.add_message('INBOX', _header('Fixture', f'Wed, {day:02d} {month} 2026 12:00:00 +0000'), uid=uid)
    arguments = {'unread_only': True, 'date_from': '2026-07-01', 'date_to': '2026-08-01'}
    assert uids(agent_tool('list_emails', **arguments)) == ['20']
    before = len(imap_server.commands)
    assert uids(agent_tool('list_emails', **arguments)) == ['20']
    again = imap_server.commands[before:]
    assert not [command for command in again if b'HEADER' in command], 'Saved headers must not be fetched again'
    assert any(b'UNSEEN' in command for command in again)


def test_search_date_refinement_filters_index_before_limit(saved_mail):
    broad = search()
    assert uids(broad) == ['30'], broad
    assert uids(search(date_from='2026-07-01', date_to='2026-08-01')) == ['20']


@pytest.mark.parametrize('folder', ['INBOX', 'Archive'])
def test_missing_email_read_identifies_the_selected_folder(mailbox, imap_server, folder):
    if folder not in imap_server.folders:
        imap_server.add_folder(folder)
    imap_server.add_message(folder, _header('Other', 'unknown'), uid=7)
    text = agent_tool('read_email', uid='20', folder=folder)
    assert 'Error: Email not found with UID 20' in text
    assert f'in folder {folder}' in text
    assert 'UIDs are folder-specific' in text
    assert f'EXAMINE "{folder}"'.encode() in imap_server.commands


@pytest.mark.parametrize('bounds,expected', [
    ({'date_from': '2026-07-01'}, ['30', '20']),
    ({'date_to': '2026-08-01'}, ['20', '10']),
    ({'date_from': '2026-07-01T09:00:00+09:00', 'date_to': '2026-07-02T09:00:00+09:00'}, ['20']),
])
def test_index_search_bounds_preserve_exact_instants_and_owner(saved_mail, bounds, expected):
    assert uids(search(max_results=10, **bounds)) == expected


@pytest.mark.parametrize('bounds', [
    {'date_from': 'not-a-date'}, {'date_to': '2026-99-99'},
    {'date_from': '2026-08-01', 'date_to': '2026-07-01'},
    {'date_from': '2026-07-01', 'date_to': '2026-07-01'},
])
def test_invalid_search_bounds_fail_instead_of_silently_broadening(saved_mail, bounds):
    result = search(**bounds)
    assert result.startswith('Error: Search failed: date_'), result
    assert not uids(result)


def test_search_date_refinement_filters_imap_headers_before_limit(mailbox, imap_server):
    dates = {10: 'Tue, 30 Jun 2026 23:59:59 +0000',
             20: 'Wed, 01 Jul 2026 09:00:00 +0900',
             30: 'Sat, 01 Aug 2026 09:00:00 +0900', 40: 'unknown'}
    for uid, date in dates.items():
        imap_server.add_message('INBOX', _header('Fixture receipt', date), uid=uid)
    result = search(date_from='2026-07-01T00:00:00Z', date_to='2026-08-01T00:00:00Z')
    assert uids(result) == ['20'], result
    searches = search_commands(imap_server)
    assert b'SENTSINCE' in searches[0] and b'SENTBEFORE' in searches[0]
    assert b'EXAMINE "INBOX"' in imap_server.commands, 'search must not mark mail read'
    assert not any(b'SELECT' in cmd for cmd in imap_server.commands)
