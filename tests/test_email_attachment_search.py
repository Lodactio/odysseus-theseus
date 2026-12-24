import sqlite3
from email.message import EmailMessage
from src.mail.server import index
from tests.helpers.document_source import document_source, function_body
from tests.helpers.js_modules import email_library_source
from tests.helpers.mail_accounts import ALICE, account_row, install, mail_routes, save_rows, saved_rows


def test_attachment_filename_is_part_of_ui_index_search(tmp_path, monkeypatch):
    install(monkeypatch, tmp_path, account_row())
    save_rows("INBOX", {"uid": "7", "message_id": "<7@example>", "subject": "Quarterly files"},
              {"uid": "8", "message_id": "<8@example>", "subject": "Other files"})
    index.save_attachment_names(ALICE, "INBOX", "7", ["PDPUK-tax-return.pdf"])

    result = mail_routes()["search_emails"](
        q="PDPUK-tax", folder="INBOX", limit=20, account_id="acct", local_only=True, scope="folder", owner="alice")

    assert result["total"] == 1
    assert [e["uid"] for e in result["emails"]] == ["7"]


def test_signature_only_message_has_no_visible_attachments():
    from routes.email_helpers import _has_visible_attachments

    msg = EmailMessage()
    msg.set_content("Regards")
    msg.add_related(
        b"tiny-logo",
        maintype="image",
        subtype="png",
        cid="logo",
        filename="signature.png",
        disposition="inline",
    )

    assert _has_visible_attachments(msg) is False


def test_header_only_related_message_is_not_marked_as_attached():
    from src.mail.server.lists import from_fetch

    raw = (
        b"Content-Type: multipart/related; boundary=abc\r\n"
        b"Subject: Signature only\r\nFrom: a@example.com\r\n\r\n"
    )
    parsed = from_fetch(ALICE, "INBOX", 9, {b"FLAGS": (), b"RFC822.SIZE": 123, b"RFC822.HEADER": raw})
    assert parsed.has_attachments is False


def test_real_attachment_remains_visible_alongside_signature():
    from routes.email_helpers import _has_visible_attachments

    msg = EmailMessage()
    msg.set_content("See attached")
    msg.add_attachment(b"report", maintype="application", subtype="pdf", filename="report.pdf")
    msg.add_attachment(b"tiny-logo", maintype="image", subtype="png", filename="logo.png")

    assert _has_visible_attachments(msg) is True


def test_remote_search_explicitly_checks_mime_filename_headers():
    from src.mail.server.lists import _any_key

    criteria = _any_key("report.pdf")
    assert "HEADER Content-Disposition" in criteria
    assert "HEADER Content-Type" in criteria


def test_forwarding_filters_signature_assets_and_mobile_export_stops_bubbling():
    inbox = open("static/js/emailInbox.js", encoding="utf-8").read()
    document = document_source()

    assert "const forwardedAttachments = mode === 'forward'" in inbox
    assert "forwardedAttachments.map" in inbox
    assert ": [];" in inbox[inbox.index("const forwardedAttachments"):inbox.index("content += '\\n---\\n'", inbox.index("const forwardedAttachments"))]
    assert "showExportMenu(e, e.currentTarget.getBoundingClientRect())" in document


def test_attachment_open_spins_icon_only():
    library = email_library_source()
    start = library.index("reader.querySelectorAll('.email-attachment-open')")
    end = library.index("reader.querySelectorAll('.email-attachment-download')", start)
    handler = library[start:end]

    assert "openBtn.appendChild(wp.element)" in handler
    assert "email-attachment-open-label" not in handler


def test_move_document_creates_destination_before_adopting_it():
    handler = function_body("moveActiveDocumentToNewChat")

    assert "_autoCreateSession({ adopt: false, forceNew: true })" in handler
    assert "await _moveDocToSession(activeDocId, sessionId, { switchChat: true })" in handler


def test_deferred_attachment_check_shows_feedback_and_repairs_stale_card_icon():
    library = email_library_source()
    start = library.index("function _loadDeferredAttachmentsIntoReader")
    end = library.index('\n// "Open in new tab"', start)
    loader = library[start:end]

    assert "Loading attachments…" in loader
    assert "matchingEmail.has_attachments = visibleCurrent.length > 0" in loader
    assert "querySelector('.email-card-attachment')?.remove()" in loader


def test_attachment_cache_backfill_preserves_message_id(tmp_path, monkeypatch):
    from routes.email import email_routes

    db_path = install(monkeypatch, tmp_path, account_row())
    save_rows("INBOX", {"uid": "7", "has_attachments": True})
    signature = [{"filename": "signature.png", "size": 1000}]
    email_routes._email_attachment_meta_cache_put("alice", "acct", "INBOX", "7", "<message@example>", signature)
    email_routes._email_attachment_meta_cache_put("alice", "acct", "INBOX", "7", "", signature)

    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT message_id FROM email_attachment_metadata_cache").fetchone()[0] == "<message@example>"
    conn.close()
    assert [row.has_attachments for row in saved_rows()] == [False]


def test_single_email_tag_has_no_more_control():
    library = email_library_source()
    group = library[library.index("function _emailTagGroupHtml("):library.index("function _fitEmailCardTags(")]
    assert "if (visible.length === 1) return visible[0];" in group
    assert "if (visible.length === 2) return visible.join('');" in group
    assert group.index("if (visible.length === 2)") < group.index("email-tags-more-single")


def test_email_folder_and_filter_pickers_treat_their_buttons_as_inside_clicks():
    library = email_library_source()

    assert library.count(
        "bindMenuDismiss(menu, finishClose, e => !picker.contains(e.target))"
    ) == 2
    assert "bindMenuDismiss(menu, finishClose, e => picker.contains(e.target))" not in library


def test_empty_reply_has_two_editable_rows_and_reply_survives_compact_toolbar():
    inbox = open("static/js/emailInbox.js", encoding="utf-8").read()
    library = email_library_source()

    assert "<p><br></p><p><br></p>\\n" in inbox
    fit_start = library.index("function _fitReaderActions")
    fit_end = library.index("const _readerActionFitObserver", fit_start)
    fit = library[fit_start:fit_end]
    assert '[data-act="reply-all"], [data-act="forward"]' in fit
    assert '[data-act="reply"]' not in fit


def test_email_toolbar_places_attachment_before_link():
    document = document_source()
    toolbar_start = document.index('<div class="md-toolbar-items"')
    toolbar_end = document.index('</div>', toolbar_start)
    toolbar = document[toolbar_start:toolbar_end]

    assert toolbar.index('id="md-toolbar-attach-btn"') < toolbar.index('data-md="link"')
