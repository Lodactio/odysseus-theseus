"""Outbound mail carries the sender's own domain in its Message-ID: some
providers silently drop ``odysseus.local``. That every sender uses it is
covered in tests/test_mail_senders.py."""

from __future__ import annotations

from src.email_mime import message_id_for


def test_message_id_for_uses_sender_domain():
    assert message_id_for("alice@mail.example.org").endswith("@mail.example.org>")
    assert message_id_for("Alice <alice@example.com>").endswith("@example.com>")
    assert message_id_for("x@b\u00fccher.de").endswith("@xn--bcher-kva.de>")
    # No usable domain: the standard library default, never odysseus.local.
    assert "odysseus.local" not in message_id_for("")
