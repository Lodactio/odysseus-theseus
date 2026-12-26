// Signs a browser test in to an app that runs with login off. The key is fixed,
// so that the cookie is known before the app starts. It must match
// src/local_operator.py; a wrong cookie leads every page to the sign-in page.
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const KEY = 'browser-test-key-that-guards-nothing-at-all';
const COOKIE = 'odysseus_local';
const SESSION = `${Math.floor(Date.now() / 1000) + 24 * 60 * 60}.${'0'.repeat(32)}`;
const VALUE = `${SESSION}.${crypto.createHmac('sha256', KEY).update(`theseus local session v1:${SESSION}`).digest('hex')}`;

/** Put the key in the app's data folder. Call it before the app starts. */
function writeLocalKey(dataDirectory) {
  fs.mkdirSync(dataDirectory, { recursive: true });
  fs.writeFileSync(path.join(dataDirectory, 'local_access_key'), `${KEY}\n`, { mode: 0o600 });
}

/** The cookie of a signed-in browser, for `context.addCookies([...])`. */
const localCookie = origin => ({ name: COOKIE, value: VALUE, url: origin });

/** Headers for a request that a test makes outside the browser. */
const localHeaders = { Cookie: `${COOKIE}=${VALUE}` };

/** A signed-in browser for Playwright's `storageState` option. */
const localStorageState = origin => ({
  cookies: [{ name: COOKIE, value: VALUE, domain: new URL(origin).hostname, path: '/', expires: -1,
    httpOnly: true, secure: false, sameSite: 'Lax' }],
  origins: [],
});

module.exports = { writeLocalKey, localCookie, localHeaders, localStorageState, localCookieHeader: `${COOKIE}=${VALUE}` };
