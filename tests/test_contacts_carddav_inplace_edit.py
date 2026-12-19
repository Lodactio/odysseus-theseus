"""CardDAV contact edits must not destroy the server card (research K1).

Editing a contact rebuilt the vCard from five fields and PUT it over the
server copy with no ETag check: PHOTO, ORG, BDAY, NOTE and Apple labels were
lost, and a concurrent change on another device was overwritten. Import
could also replace an existing card that shared the UID. A fake CardDAV
server here enforces If-Match / If-None-Match like a real one.
"""

from types import SimpleNamespace

import pytest

import routes.contacts_routes as contacts
import src.url_safety as url_safety

BASE = "https://dav.example.com/book"
CARD_URL = BASE + "/ann.vcf"

CARD = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:ann\r\nFN:Ann Lee\r\nN:Lee;Ann;;;\r\n"
    "ORG:Acme\r\nBDAY:1990-04-01\r\nNOTE:met at the conference\r\n"
    "item1.EMAIL;TYPE=INTERNET:ann@work.example\r\nitem1.X-ABLabel:Work\r\n"
    "item2.EMAIL;TYPE=INTERNET:ann@old.example\r\nitem2.X-ABLabel:Old\r\n"
    "TEL;TYPE=CELL:+1 555 0100\r\n"
    "PHOTO;ENCODING=b;TYPE=JPEG:AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIIIJJJJKKKKLLLLMMMMNNNNOOOOPPPP\r\n"
    " QQQQRRRR\r\n"
    "END:VCARD\r\n"
)


class FakeCardDav:
    def __init__(self):
        self.cards = {}
        self.puts = []
        self._n = 0

    def store(self, url, body):
        self._n += 1
        self.cards[url] = (body, f'"v{self._n}"')
        return self.cards[url][1]

    def __call__(self, method, url, **kw):
        headers = kw.get("headers") or {}
        current = self.cards.get(url)
        if method == "GET":
            if current is None:
                return SimpleNamespace(status_code=404, headers={}, text="")
            return SimpleNamespace(status_code=200, headers={"etag": current[1]}, text=current[0])
        assert method == "PUT"
        self.puts.append((url, dict(headers)))
        if headers.get("If-None-Match") == "*" and current is not None:
            return SimpleNamespace(status_code=412, headers={}, text="exists")
        if "If-Match" in headers and (current is None or current[1] != headers["If-Match"]):
            return SimpleNamespace(status_code=412, headers={}, text="changed")
        self.store(url, kw["content"].decode("utf-8"))
        return SimpleNamespace(status_code=201, headers={}, text="")


@pytest.fixture
def dav(monkeypatch):
    server = FakeCardDav()
    monkeypatch.setattr(contacts, "_get_carddav_config", lambda: {"url": BASE, "username": "", "password": ""})
    monkeypatch.setattr(contacts, "check_outbound_url", lambda url, *, block_private=False: (True, "ok"))
    monkeypatch.setattr(url_safety, "safe_httpx_request", server)
    monkeypatch.setattr(contacts, "_contact_cache", {"contacts": [], "fetched_at": None, "failed_at": None, "by_owner": {}})
    return server


def _seed(dav, card=CARD):
    etag = dav.store(CARD_URL, card)
    parsed = contacts._parse_vcards(card)[0]
    parsed.update(href="/book/ann.vcf", etag=etag)
    contacts._contact_cache["contacts"] = [parsed]
    contacts._contact_cache["fetched_at"] = __import__("datetime").datetime.utcnow()
    return etag


def test_edit_changes_only_edited_fields_and_sends_if_match(dav):
    etag = _seed(dav)

    ok = contacts._update_contact(
        "ann", "Ann Lee-Park", ["ann@work.example", "ann@new.example"], ["+1 555 0100"],
    )

    assert ok
    assert dav.puts[-1][1]["If-Match"] == etag
    body = dav.cards[CARD_URL][0]
    for kept in ("ORG:Acme", "BDAY:1990-04-01", "NOTE:met at the conference",
                 "item1.EMAIL;TYPE=INTERNET:ann@work.example", "item1.X-ABLabel:Work",
                 "TEL;TYPE=CELL:+1 555 0100", "PHOTO;ENCODING=b;TYPE=JPEG:AAAA", " QQQQRRRR"):
        assert kept in body
    assert "FN:Ann Lee-Park" in body and "N:Lee-Park;Ann;;;" in body
    assert "EMAIL:ann@new.example" in body
    # The removed email takes its Apple label along.
    assert "ann@old.example" not in body and "item2." not in body
    assert body.rstrip().endswith("END:VCARD")


def test_concurrent_server_change_is_merged_not_overwritten(dav):
    _seed(dav)
    # Another device adds a phone after Theseus listed the card.
    dav.store(CARD_URL, CARD.replace("TEL;TYPE=CELL:+1 555 0100\r\n", "TEL;TYPE=CELL:+1 555 0100\r\nTEL:+1 555 0199\r\n"))

    ok = contacts._update_contact("ann", "Ann Park", ["ann@work.example", "ann@old.example"], ["+1 555 0100"])

    assert ok
    body = dav.cards[CARD_URL][0]
    assert "FN:Ann Park" in body
    assert "TEL:+1 555 0199" in body  # server's change survives (server wins)


def test_import_never_overwrites_an_existing_card(dav):
    _seed(dav)
    other = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:bob\r\nFN:Bob\r\nEND:VCARD\r\n"
    dav.store(BASE + "/bob.vcf", "BEGIN:VCARD\r\nUID:bob\r\nFN:Bob original\r\nEND:VCARD\r\n")
    clash = CARD.replace("ORG:Acme", "ORG:Imposter")

    result = contacts._import_vcards(clash + other)

    assert result["imported"] == 0 and result["skipped"] == 2
    assert "ORG:Acme" in dav.cards[CARD_URL][0]
    assert "Bob original" in dav.cards[BASE + "/bob.vcf"][0]
    assert all(h.get("If-None-Match") == "*" for _, h in dav.puts)


def test_create_sends_if_none_match(dav):
    assert contacts._create_contact("Cy", "cy@example.com")
    assert dav.puts[-1][1]["If-None-Match"] == "*"
