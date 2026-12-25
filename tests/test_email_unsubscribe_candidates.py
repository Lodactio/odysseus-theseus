"""How a List-Unsubscribe header is read, and what looks like a newsletter."""
import pytest

from src.mail.contract import app_caller
from src.mail import interface as mail
from src.mail.server import unsubscribe
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import account_row, install


def test_a_header_with_an_address_and_a_web_page():
    ways = unsubscribe.methods("<mailto:list@example.com?subject=unsubscribe&body=remove%20me>, "
                               "<https://example.com/unsubscribe/token>")
    assert [way.to_dict() for way in ways] == [
        {"kind": "mailto", "target": "list@example.com", "subject": "unsubscribe", "body": "remove me",
         "executable": True},
        {"kind": "url", "target": "https://example.com/unsubscribe/token", "executable": False},
    ]


def test_a_header_cannot_add_lines_to_the_message_that_is_sent():
    (way,) = unsubscribe.methods("<mailto:list@example.com?subject=a%0D%0ABcc:%20evil@example.com>")
    assert way.subject == "a Bcc: evil@example.com"
    assert unsubscribe.methods("<mailto:a@example.com%0D%0ABcc:evil@example.com>, <javascript:alert(1)>") == ()


@pytest.fixture
def scan(monkeypatch, tmp_path):
    """Scan an inbox with one message for each set of headers."""
    server = FakeImapServer()
    install(monkeypatch, tmp_path, account_row(server))

    async def run(*messages, **options):
        for number, headers in enumerate(messages, start=1):
            headers = {"Subject": f"Sale {number}", "From": "Shop <deals@example.com>", **headers}
            server.add_message("INBOX", simple_message(
                headers.pop("Subject"), sender=headers.pop("From"),
                extra_headers="".join(f"{name}: {value}\r\n" for name, value in headers.items())))
        return await mail.scan_unsubscribe(app_caller("alice"), **options)

    yield run
    server.close()


async def test_only_messages_with_the_header_are_offered(scan):
    found = await scan({"Subject": "Limited time discount", "Precedence": "bulk"})
    assert (found.offers, found.scanned) == ((), 1)


async def test_a_newsletter_is_scored_by_its_headers_and_the_ais_verdict(scan):
    found = await scan({
        "Subject": "Limited time discount", "Precedence": "bulk", "List-Id": "Shop Deals <deals.example.com>",
        "List-Unsubscribe": "<mailto:unsubscribe@example.com?subject=unsubscribe>"}, spam={"1": "marketing blast"})
    (offer,) = found.offers
    assert offer.message.uid == "1" and offer.recommended.kind == "mailto"
    assert "marketing blast" in offer.reasons and offer.score == 100


@pytest.mark.parametrize("first,second", [
    ({"List-Id": "Shop <deals.example.com>", "List-Unsubscribe": "<mailto:out@example.com>"},) * 2,
    # A link with a token of its own in every message, and another list name.
    ({"List-Id": "one.example.com", "List-Unsubscribe": "<https://example.com/u/a>"},
     {"List-Id": "two.example.com", "List-Unsubscribe": "<https://example.com/u/b>", "From": "DEALS@example.com"}),
])
async def test_messages_of_one_sender_are_one_offer(scan, first, second):
    found = await scan(first, second)
    assert [sorted(offer.uids) for offer in found.offers] == [["1", "2"]]
    assert (found.senders, found.messages) == (1, 2)


async def test_a_scan_is_limited_and_says_that_there_is_more(scan):
    shops = [{"From": f"s{n}@example.com", "List-Unsubscribe": f"<mailto:out{n}@example.com>"} for n in range(4)]
    found = await scan(*shops, limit=1, max_scan=3)
    assert (len(found.offers), found.senders, found.scanned, found.has_more) == (1, 3, 3, True)
