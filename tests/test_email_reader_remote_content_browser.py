"""The HTML mail reader must not fetch remote content until the user asks.

Renders hostile message bodies through the real reader pipeline
(`_safeRenderEmailBody`) in Chromium, mounts the result in the page, and
checks that no request leaves the app origin. Image-bearing markup other than
<img> must either become a click-to-load placeholder or be stripped.
"""
import os
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://mail.test"


@pytest.fixture
def page():
    if sync_playwright is None:
        pytest.fail("playwright is required for email reader browser tests. Install requirements-dev.txt")
    with sync_playwright() as playwright:
        launch_kwargs = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
            launch_kwargs["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"]
        browser = playwright.chromium.launch(**launch_kwargs)
        page = browser.new_page()
        foreign = []

        def serve(route):
            url = route.request.url
            if not url.startswith(ORIGIN + "/"):
                foreign.append(url)
                route.abort()
                return
            relative = url[len(ORIGIN) + 1:].split("?", 1)[0]
            if not relative:
                route.fulfill(body="<html><body></body></html>", content_type="text/html")
            elif relative.startswith("api/"):
                route.fulfill(status=404, body="{}", content_type="application/json")
            elif (ROOT / relative).is_file():
                route.fulfill(path=str(ROOT / relative))
            else:
                route.fulfill(status=404, body="Not found")

        page.route("**/*", serve)
        page.goto(ORIGIN + "/")
        page.foreign_requests = foreign
        yield page
        browser.close()


RENDER_AND_MOUNT = """async (bodyHtml) => {
  const { _safeRenderEmailBody } = await import('/static/js/emailLibrary/bodyRender.js');
  const html = _safeRenderEmailBody({ body_html: bodyHtml });
  const host = document.createElement('div');
  host.className = 'email-reader-body html-body';
  host.innerHTML = html;
  document.body.appendChild(host);
  return {
    html,
    placeholders: [...host.querySelectorAll('.email-inline-image-placeholder')]
      .map(ph => ph.dataset.emailImgSrc || ''),
  };
}"""


HOSTILE_BODY = "\n".join([
    "<p>Hello</p>",
    '<div style="background-image: url(https://evil.example/css-bg.png); font-weight: bold">bg</div>',
    '<div style="background: url(\'//evil.example/css-shorthand.png\') no-repeat">short</div>',
    '<div style="background-image: image-set(\'https://evil.example/imgset.png\' 1x)">set</div>',
    '<div style="list-style-image: u\\72l(https://evil.example/escaped.png)">esc</div>',
    '<div style="cursor: ur/**/l(https://evil.example/comment.png), auto">cmt</div>',
    '<table background="https://evil.example/table-bg.png"><tr>'
    '<td background="https://evil.example/td-bg.png">cell</td></tr></table>',
    '<video poster="https://evil.example/poster.png" src="https://evil.example/v.mp4">'
    '<source src="https://evil.example/v2.mp4"></video>',
    '<audio src="https://evil.example/a.mp3" autoplay></audio>',
    '<input type="image" src="https://evil.example/input.png" alt="Go">',
    '<picture><source srcset="https://evil.example/pic.webp">'
    '<img src="https://evil.example/pic.png" alt="Pic"></picture>',
    '<img srcset="https://evil.example/only-srcset.png 1x">',
    '<a href="https://example.test/" ping="https://evil.example/ping">link</a>',
    '<svg><image href="https://evil.example/svg.png"></image></svg>',
])


def test_reader_loads_no_remote_content_on_open(page):
    result = page.evaluate(RENDER_AND_MOUNT, HOSTILE_BODY)
    page.wait_for_timeout(300)

    assert page.foreign_requests == [], page.foreign_requests
    html = result["html"]
    for leak in ("css-bg", "css-shorthand", "imgset.png", "escaped.png", "comment.png",
                 "table-bg", "td-bg", "v.mp4", "v2.mp4", "a.mp3", "pic.webp", "evil.example/ping",
                 "svg.png"):
        assert leak not in html, (leak, html)
    for attr in ("background=", "poster=", "srcset=", "ping=", "<video", "<audio", "<source"):
        assert attr not in html, (attr, html)
    # Harmless styling survives.
    assert "font-weight: bold" in html, html


def test_image_bearing_media_is_routed_through_click_to_load_placeholders(page):
    result = page.evaluate(RENDER_AND_MOUNT, HOSTILE_BODY)

    assert sorted(result["placeholders"]) == sorted([
        "https://evil.example/poster.png",
        "https://evil.example/input.png",
        "https://evil.example/pic.png",
        "https://evil.example/only-srcset.png",
    ]), result["placeholders"]
    assert page.foreign_requests == [], page.foreign_requests
