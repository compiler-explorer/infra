// Runs function.js as Terraform would render it, in a bare context like CloudFront's.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {describe, it} from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('function.js', import.meta.url), 'utf8');
const ID = 'Yw05jL2OjJ12vT_xft47d6vkMC4';

function load(redirectEnabled) {
    const code = source
        .replace('$' + '{redirect_enabled}', String(redirectEnabled))
        .replace('$' + '{target}', 'https://godbolt.org/qb/');
    const context = vm.createContext({});
    vm.runInContext(code, context);
    return uri => context.handler({request: {uri, method: 'GET', headers: {host: {value: 'quick-bench.com'}}}});
}

describe('template', () => {
    it('has only the two placeholders Terraform fills', () => {
        const directives = source.match(/[$%]\{[^}]*\}/g);
        assert.deepEqual(directives, ['$' + '{redirect_enabled}', '$' + '{target}']);
    });
    it('fits within the CloudFront Functions code limit', () => {
        assert.ok(Buffer.byteLength(source) < 10 * 1024);
    });
});

function assertPage(response, statusCode, cacheControl) {
    assert.equal(response.statusCode, statusCode);
    assert.equal(response.headers['cache-control'].value, cacheControl);
    assert.equal(response.headers['content-type'].value, 'text/html; charset=utf-8');
    assert.match(response.body.data, /Quick Bench is down/);
}

for (const redirectEnabled of [false, true]) {
    describe(`either mode (redirect_enabled = ${redirectEnabled})`, () => {
        const handle = load(redirectEnabled);
        for (const uri of ['/', '/index.html']) {
            it(`serves the home page at ${uri}`, () => assertPage(handle(uri), 200, 'public, max-age=300'));
        }
        for (const uri of ['/q/tooshort', `/q/${ID}x`, `/q/${ID.slice(1)}+`, '/robots.txt', '/qb/', '/quickly']) {
            it(`serves the page as a 404 at ${uri}`, () => assertPage(handle(uri), 404, 'public, max-age=300'));
        }
        for (const uri of ['/quick', `/quick/${ID}`, '/quick-env', '/quick-env/']) {
            it(`answers the old API path ${uri} with 410`, () => assert.equal(handle(uri).statusCode, 410));
        }
    });
}

describe('redirect mode', () => {
    const handle = load(true);
    const FORWARD = '<script>if (location.hash.length > 1) location.replace("https://godbolt.org/qb/" + location.hash);';
    for (const uri of ['/', '/index.html']) {
        it(`forwards #fragment links from ${uri}, in the head`, () => {
            const html = handle(uri).body.data;
            assert.ok(html.indexOf(FORWARD) > 0 && html.indexOf(FORWARD) < html.indexOf('</head>'));
        });
    }
    it('only forwards from the home page', () => {
        assert.doesNotMatch(handle('/robots.txt').body.data, /<script/);
    });
    for (const uri of [`/q/${ID}`, `/q/${ID}/`, `/${ID}`, `/${ID}/`]) {
        it(`sends ${uri} to /qb/<id>`, () => {
            const response = handle(uri);
            assert.equal(response.statusCode, 301);
            assert.equal(response.headers.location.value, `https://godbolt.org/qb/${ID}`);
            assert.equal(response.headers['cache-control'].value, 'public, max-age=86400');
        });
    }
});

describe('interstitial mode', () => {
    const handle = load(false);
    it('does not forward #fragment links from the home page yet', () => {
        assert.doesNotMatch(handle('/').body.data, /<script/);
    });
    for (const uri of [`/q/${ID}`, `/${ID}`]) {
        it(`answers the saved link ${uri} with an uncached 503 and the page`, () => {
            const response = handle(uri);
            assertPage(response, 503, 'no-store');
            assert.equal(response.headers['retry-after'].value, '86400');
        });
    }
});
