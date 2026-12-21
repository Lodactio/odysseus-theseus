import json
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "static/js/cookbookServe.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary not on PATH")
def test_cached_model_refresh_keeps_same_server_rows_visible():
    """Refreshing the same server keeps existing model rows on screen."""
    script = r"""
      import { chromium } from 'playwright';
      const browser = await chromium.launch({ headless: true });
      const page = await browser.newPage();
      const pageErrors = [];
      page.on('pageerror', error => pageErrors.push(String(error?.message || error)));
      await page.goto(process.env.ODYSSEUS_TEST_STATIC_ORIGIN + '/static/js/cookbook.js');

      let delayMs = 0;
      let failRefresh = false;
      await page.route('**/api/**', async (route) => {
        const url = new URL(route.request().url());
        if (url.pathname === '/api/model/cached') {
          if (delayMs) await new Promise(resolve => setTimeout(resolve, delayMs));
          if (failRefresh) {
            return route.fulfill({ status: 500, contentType: 'text/plain', body: 'boom' });
          }
          return route.fulfill({
            json: { models: [{ repo_id: 'Qwen/Qwen3-8B', name: 'Qwen3-8B', status: 'ready', size: '5 GB', backend: 'vllm' }] },
          });
        }
        return route.fulfill({ json: { models: [], system: { backend: 'cpu' }, profiles: [] } });
      });

      await page.setContent(`
        <div id="toast"></div>
        <div id="hwfit-cached-list"></div>
        <div id="serve-tags"></div>
        <select id="hwfit-cache-server"><option value="local">local</option></select>
      `);

      const first = await page.evaluate(async () => {
        await import('/static/js/cookbook.js');
        const serve = await import('/static/js/cookbookServe.js');
        await serve._fetchCachedModels(true);
        const list = document.getElementById('hwfit-cached-list');
        return {
          rows: [...list.querySelectorAll('.memory-item[data-repo]')].map(el => el.dataset.repo),
          sig: list.dataset.cookbookScanSig || '',
        };
      });

      delayMs = 250;
      const during = await page.evaluate(async () => {
        const serve = await import('/static/js/cookbookServe.js');
        const pending = serve._fetchCachedModels(true);
        await new Promise(resolve => setTimeout(resolve, 60));
        const list = document.getElementById('hwfit-cached-list');
        const snapshot = {
          rows: [...list.querySelectorAll('.memory-item[data-repo]')].map(el => el.dataset.repo),
          loading: !!list.querySelector('.cookbook-cached-scan-loading'),
          loadingText: list.querySelector('.cookbook-cached-scan-loading')?.textContent || '',
        };
        await pending;
        return snapshot;
      });

      delayMs = 0;
      failRefresh = true;
      const failed = await page.evaluate(async () => {
        const serve = await import('/static/js/cookbookServe.js');
        await serve._fetchCachedModels(true);
        const list = document.getElementById('hwfit-cached-list');
        return {
          rows: [...list.querySelectorAll('.memory-item[data-repo]')].map(el => el.dataset.repo),
          error: list.querySelector('.cookbook-cached-scan-error')?.textContent || '',
        };
      });

      console.log(JSON.stringify({ first, during, failed, pageErrors }));
      await browser.close();
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    data = json.loads(result.stdout.strip().splitlines()[-1])
    assert data["pageErrors"] == [], data["pageErrors"]
    assert data["first"]["rows"] == ["Qwen/Qwen3-8B"]
    assert data["first"]["sig"]
    assert data["during"]["rows"] == ["Qwen/Qwen3-8B"]
    assert data["during"]["loading"] is True
    assert "Refreshing cached models" in data["during"]["loadingText"]
    assert data["failed"]["rows"] == ["Qwen/Qwen3-8B"]
    assert "Refresh failed:" in data["failed"]["error"]


def test_cached_model_scan_only_latest_request_can_render():
    source = SOURCE.read_text(encoding="utf-8")

    assert "let _cachedModelsFetchId = 0;" in source
    assert "const fetchId = ++_cachedModelsFetchId;" in source
    assert source.count("fetchId !== _cachedModelsFetchId") >= 2
    assert "fetchId === _cachedModelsFetchId && list.querySelector('.serve-empty-auto-scan')" in source


def test_cached_model_titles_share_a_detected_provider_color():
    source = SOURCE.read_text(encoding="utf-8")

    assert "const _mc = modelColor(m._family || m.repo_id) || '';" in source


def test_cached_model_scan_plays_one_shot_domino_entrance():
    source = SOURCE.read_text(encoding="utf-8")

    assert "function _playCachedModelDomino(list)" in source
    assert "_playCachedModelDomino(list);" in source
    assert "cookbook-serve-models-just-loaded" in source
    assert "clearTimeout(list._serveModelDominoTimer);" in source
