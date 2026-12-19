"""Characterization tests for the outbound compose HTML sanitizer.

``_sanitize_email_html`` cleans the WYSIWYG composer's HTML before /send puts
it in the text/html part. The expected outputs below were recorded from the
hand-rolled ``html.parser`` implementation that preceded the nh3 one, so the
swap keeps the same observable output for normal compose HTML.

Outputs are compared after normalization (tag/attribute tokens with sorted
attributes, entity-decoded text), because the two serializers escape text and
attribute values differently (``&quot;`` vs ``"``, ``&nbsp;`` vs U+00A0) in
ways a mail client cannot tell apart.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

import pytest

from routes.email.email_routes import _sanitize_email_html


class _Tokens(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens: list[tuple] = []

    def handle_starttag(self, tag, attrs):
        self.tokens.append(("start", tag, tuple(sorted(attrs))))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        self.tokens.append(("end", tag))

    def handle_data(self, data):
        if self.tokens and self.tokens[-1][0] == "data":
            self.tokens[-1] = ("data", self.tokens[-1][1] + data)
        else:
            self.tokens.append(("data", data))


def _normalize(markup):
    if markup is None:
        return None
    parser = _Tokens()
    parser.feed(markup)
    parser.close()
    return parser.tokens


LINK = 'target="_blank" rel="noopener noreferrer"'


def _wrap(inner: str) -> str:
    return f"<html><body>{inner}</body></html>"


# (input, output recorded from the pre-nh3 implementation)
NORMAL_COMPOSE = [
    (
        "<p>Hello <b>Bob</b>,</p><p>Thanks for the <i>update</i>.</p>",
        _wrap("<p>Hello <b>Bob</b>,</p><p>Thanks for the <i>update</i>.</p>"),
    ),
    (
        "<div>Line one<br>Line two<br/>Line three</div>",
        _wrap("<div>Line one<br>Line two<br>Line three</div>"),
    ),
    (
        "<ul><li>one</li><li><strong>two</strong></li></ul><ol><li>a</li></ol>",
        _wrap("<ul><li>one</li><li><strong>two</strong></li></ul><ol><li>a</li></ol>"),
    ),
    ("<h1>T</h1><h2>S</h2><h3>s</h3><h4>four</h4>", _wrap("<h1>T</h1><h2>S</h2><h3>s</h3>four")),
    (
        '<p>See <a href="https://example.com/a?x=1&amp;y=2">link</a> or '
        '<a href="mailto:bob@example.com">mail</a></p>',
        _wrap(
            f'<p>See <a href="https://example.com/a?x=1&amp;y=2" {LINK}>link</a> or '
            f'<a href="mailto:bob@example.com" {LINK}>mail</a></p>'
        ),
    ),
    (
        "<blockquote><p>On Mon, Alice wrote:</p><blockquote><p>nested &quot;quote&quot; "
        "it's</p></blockquote></blockquote>",
        _wrap(
            "<blockquote><p>On Mon, Alice wrote:</p><blockquote><p>nested &quot;quote&quot; "
            "it&#x27;s</p></blockquote></blockquote>"
        ),
    ),
    (  # signature block
        '<div>-- <br><span>Bob Smith</span><br><span style="color:#888">CEO, '
        '<a href="https://acme.test">Acme</a></span></div>',
        _wrap(
            f'<div>-- <br><span>Bob Smith</span><br><span>CEO, '
            f'<a href="https://acme.test" {LINK}>Acme</a></span></div>'
        ),
    ),
    (
        '<pre><code>if (a &lt; b) { x = "y"; }</code></pre>',
        _wrap("<pre><code>if (a &lt; b) { x = &quot;y&quot;; }</code></pre>"),
    ),
    (
        "<p><u>u</u> <s>s</s> <strike>st</strike> <del>d</del> <em>e</em></p>",
        _wrap("<p><u>u</u> <s>s</s> <strike>st</strike> <del>d</del> <em>e</em></p>"),
    ),
    (
        "<p>a &amp; b &lt;tag&gt; &nbsp; caf\u00e9 \U0001F600</p>",
        _wrap("<p>a &amp; b &lt;tag&gt; \xa0 caf\u00e9 \U0001F600</p>"),
    ),
    # Images, tables and inline styles are not allowed today: tags and
    # attributes are dropped, text is kept.
    ('<img src="https://t.test/p.png" alt="pixel">after image', _wrap("after image")),
    ("<table><tr><td>c1</td><td>c2</td></tr></table>", _wrap("c1c2")),
    (
        '<p style="font-size:20px;color:red" class="x" id="y" onclick="alert(1)">styled</p>',
        _wrap("<p>styled</p>"),
    ),
    ("<p>Hi</p>\n<p>Second paragraph</p>", _wrap("<p>Hi</p>\n<p>Second paragraph</p>")),
    (
        '<a href="https://ok.test/?q=&quot;x&quot;">quoted</a>',
        _wrap(f'<a href="https://ok.test/?q=&quot;x&quot;" {LINK}>quoted</a>'),
    ),
    ('<a href="HTTPS://OK.TEST/">caps</a>', _wrap(f'<a href="HTTPS://OK.TEST/" {LINK}>caps</a>')),
    ('<a href="  https://ok.test/  ">padded</a>', _wrap(f'<a href="https://ok.test/" {LINK}>padded</a>')),
]

ATTACKS = [
    ("<script>alert(1)</script>safe", _wrap("safe")),
    ("<style>p{color:red}</style>after style", _wrap("after style")),
    ('<p onmouseover="alert(1)">hover</p>', _wrap("<p>hover</p>")),
    ('<a href="javascript:alert(1)">js</a>', _wrap("<a>js</a>")),
    ('<a href=" JaVaScRiPt:alert(1)">js2</a>', _wrap("<a>js2</a>")),
    ('<a href="java&#x09;script:alert(1)">js3</a>', _wrap("<a>js3</a>")),
    ('<a href="data:text/html;base64,PHNjcmlwdD4=">data</a>', _wrap("<a>data</a>")),
    ('<a href="vbscript:msgbox(1)">vb</a>', _wrap("<a>vb</a>")),
    ('<a href="/relative/path">rel</a>', _wrap("<a>rel</a>")),
    ('<a href="//evil.test/x">proto-rel</a>', _wrap("<a>proto-rel</a>")),
    (
        '<a href="https://ok.test" onclick="steal()" target="_self" rel="opener">ok</a>',
        _wrap(f'<a href="https://ok.test" {LINK}>ok</a>'),
    ),
    ('<img src="cid:logo" onerror="alert(1)">', None),
    ('<iframe src="https://evil.test"></iframe>framed', _wrap("framed")),
    ('<svg onload="alert(1)"><circle/></svg>svg', _wrap("svg")),
    ('<form action="https://evil.test"><input name="p"><button>Go</button></form>', _wrap("Go")),
    ("<!-- secret comment -->visible", _wrap("visible")),
    ('"><script>alert(1)</script>', _wrap("&quot;&gt;")),
    ('<object data="x"></object><embed src="y">z', _wrap("z")),
    ('<meta http-equiv="refresh" content="0;url=https://evil.test">m', _wrap("m")),
    ('<base href="https://evil.test/">b', _wrap("b")),
    ("", None),
    ("   ", None),
    ("<script>only script</script>", None),
]


@pytest.mark.parametrize("raw,expected", NORMAL_COMPOSE + ATTACKS)
def test_matches_previous_output_after_normalization(raw, expected):
    assert _normalize(_sanitize_email_html(raw)) == _normalize(expected)


ODD_INPUTS = [
    "<scr<script>ipt>alert(1)</script>",
    "<p>unclosed <b>bold",
    "</b>stray close",
    "<textarea><b>t</b></textarea>",
    "<noscript><img src=x onerror=alert(1)></noscript>",
    "<svg><script>alert(1)</script></svg>",
    "<math><mtext><table><mglyph><style><img src=x onerror=alert(1)>",
    '<a href="https://ok.test"><img src=x onerror=alert(1)></a>',
    "<p title='x' onclick=\"a('\\\"')\">q</p>",
]


@pytest.mark.parametrize("raw", [r for r, _ in NORMAL_COMPOSE + ATTACKS] + ODD_INPUTS)
def test_output_never_carries_active_content(raw):
    out = _sanitize_email_html(raw)
    if out is None:
        return
    # Checked on parsed tokens: escaped text such as "&lt;img onerror=...&gt;"
    # is inert and allowed.
    tags = {t[1] for t in _normalize(out) if t[0] in ("start", "end")}
    assert tags <= {
        "html", "body", "b", "strong", "i", "em", "u", "s", "strike", "del", "a", "br",
        "p", "div", "ul", "ol", "li", "blockquote", "span", "h1", "h2", "h3", "code", "pre",
    }
    for tok in _normalize(out):
        if tok[0] == "start":
            names = {k for k, _ in tok[2]}
            if tok[1] == "a":
                assert names <= {"href", "target", "rel"}
                href = dict(tok[2]).get("href")
                if href is not None:
                    assert re.match(r"^(https?:|mailto:)", href, re.I), tok
            else:
                assert not names, tok


def test_bare_anchor_gets_no_target_or_rel():
    assert _sanitize_email_html("<a>x</a>") == _wrap("<a>x</a>")


def test_text_is_escaped():
    out = _sanitize_email_html("&lt;script&gt;alert(1)&lt;/script&gt;")
    assert "<script" not in out
    assert html.unescape(out) == "<html><body><script>alert(1)</script></body></html>"


# Where the nh3 output differs from the pre-nh3 html.parser output. Each case
# is harmless: nh3 parses like a browser, so the old output was rendered the
# same way by the recipient's client, or the new text is escaped and inert.
DOCUMENTED_DIFFERENCES = [
    # old: "<p>unclosed <b>bold" (left unclosed)
    ("<p>unclosed <b>bold", _wrap("<p>unclosed <b>bold</b></p>")),
    # old: "</b>stray close" (stray end tag passed through)
    ("</b>stray close", _wrap("stray close")),
    # old: "<p><div>block in p</div></p>"; browsers build this same tree
    ("<p><div>block in p</div></p>", _wrap("<p></p><div>block in p</div><p></p>")),
    # old: None (the img tag was dropped); <noscript> content is raw text to
    # html5ever, so it survives as escaped text
    (
        "<noscript><img src=x onerror=alert(1)></noscript>",
        _wrap("&lt;img src=x onerror=alert(1)&gt;"),
    ),
]


@pytest.mark.parametrize("raw,expected", DOCUMENTED_DIFFERENCES)
def test_documented_differences_from_previous_sanitizer(raw, expected):
    assert _normalize(_sanitize_email_html(raw)) == _normalize(expected)
