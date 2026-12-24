from tests.helpers.mail_accounts import account_row, agent_tool, install


def test_search_exception_uses_mcp_error_transport_prefix(monkeypatch, tmp_path):
    install(monkeypatch, tmp_path, account_row(imap_host="127.0.0.1", imap_port=1, imap_password="x"))
    text = agent_tool("search_emails", query="fixture")
    assert text.startswith("Error: Search failed: ") and "\n" not in text
