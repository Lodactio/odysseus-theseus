"""B10: background reply drafts send the same 6000-character body as other reply paths."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _body_limit_args(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_build_email_reply_messages":
            for kw in node.keywords:
                if kw.arg == "body_limit":
                    out.append(ast.unparse(kw.value))
    return out


def test_background_draft_uses_shared_body_limit():
    from routes.email import email_helpers, email_pollers

    assert email_helpers._DEFAULT_BODY_LIMIT == 6000
    assert not hasattr(email_pollers, "_REPLY_BODY_LIMIT")
    assert email_pollers._DEFAULT_BODY_LIMIT is email_helpers._DEFAULT_BODY_LIMIT
    assert _body_limit_args("routes/email/email_pollers.py") == ["_DEFAULT_BODY_LIMIT"]


def test_reply_messages_truncate_body_at_shared_limit():
    from routes.email.email_helpers import _DEFAULT_BODY_LIMIT, _build_email_reply_messages

    body = "x" * (_DEFAULT_BODY_LIMIT * 2)
    messages = _build_email_reply_messages(original_body=body, subject="s", body_limit=_DEFAULT_BODY_LIMIT)
    joined = "".join(str(m.get("content", "")) for m in messages)
    assert "x" * _DEFAULT_BODY_LIMIT in joined
    assert "x" * (_DEFAULT_BODY_LIMIT + 1) not in joined
