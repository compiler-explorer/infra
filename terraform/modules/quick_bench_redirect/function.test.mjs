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

describe('redirect mode', () => {
    const handle = load(true);
    for (const uri of [`/q/${ID}`, `/q/${ID}/`, `/${ID}`, `/${ID}/`]) {
        it(`sends ${uri} to /qb/<id>`, () => {
            const response = handle(uri);
            assert.equal(response.statusCode, 301);
            assert.equal(response.headers.location.value, `https://godbolt.org/qb/${ID}`);
        });
    }
    for (const uri of ['/', '/index.html', '/q/tooshort', `/q/${ID}x`, `/q/${ID.slice(1)}+`, '/robots.txt']) {
        it(`sends ${uri} to /qb/`, () => {
            const response = handle(uri);
            assert.equal(response.statusCode, 301);
            assert.equal(response.headers.location.value, 'https://godbolt.org/qb/');
        });
    }
    for (const uri of ['/quick', `/quick/${ID}`, '/quick-env', '/quick-env/']) {
        it(`answers the old API path ${uri} with 410`, () => {
            assert.equal(handle(uri).statusCode, 410);
        });
    }
    it('does not treat /quickly as the API', () => {
        assert.equal(handle('/quickly').statusCode, 301);
    });
    it('bounds how long browsers cache the redirect', () => {
        assert.equal(handle(`/q/${ID}`).headers['cache-control'].value, 'public, max-age=86400');
    });
});

describe('interstitial mode', () => {
    const handle = load(false);
    it('serves the page at the root, uncached', () => {
        const response = handle('/');
        assert.equal(response.statusCode, 200);
        assert.equal(response.headers['cache-control'].value, 'no-store');
        assert.equal(response.headers['content-type'].value, 'text/html; charset=utf-8');
        assert.match(response.body.data, /Thank you, Fred/);
    });
    for (const uri of [`/q/${ID}`, `/${ID}`]) {
        it(`answers the saved link ${uri} with an uncached 503 and the page`, () => {
            const response = handle(uri);
            assert.equal(response.statusCode, 503);
            assert.equal(response.headers['cache-control'].value, 'no-store');
            assert.equal(response.headers['retry-after'].value, '86400');
            assert.match(response.body.data, /Quick Bench is moving/);
        });
    }
    it('still answers the old API with 410', () => {
        assert.equal(handle(`/quick/${ID}`).statusCode, 410);
    });
});
