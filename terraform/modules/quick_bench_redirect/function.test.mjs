// Runs function.js as Terraform would render it, in a bare context like CloudFront's.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {describe, it} from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('function.js', import.meta.url), 'utf8');
const ID = 'Yw05jL2OjJ12vT_xft47d6vkMC4';

// The module's defaults, rendered as jsonencode() would.
const PLACEHOLDERS = {
    redirect_enabled: null,
    default_site: JSON.stringify('https://godbolt.org'),
    sites: JSON.stringify({'compiler-explorer.com': 'https://compiler-explorer.com'}),
    environments: JSON.stringify(['staging', 'beta']),
};

function load(redirectEnabled) {
    let code = source;
    for (const [name, value] of Object.entries({...PLACEHOLDERS, redirect_enabled: String(redirectEnabled)})) {
        code = code.replace('$' + '{' + name + '}', value);
    }
    const context = vm.createContext({});
    vm.runInContext(code, context);
    return (uri, host = 'quick-bench.com') =>
        context.handler({request: {uri, method: 'GET', headers: host ? {host: {value: host}} : {}}});
}

describe('template', () => {
    it('has only the placeholders Terraform fills, once each', () => {
        const directives = source.match(/[$%]\{[^}]*\}/g);
        assert.deepEqual(directives, Object.keys(PLACEHOLDERS).map(name => '$' + '{' + name + '}'));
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
    const FORWARD = 'form.action = "https://godbolt.org/qb/";';
    for (const uri of ['/', '/index.html']) {
        it(`posts #fragment links on from ${uri}, from the head, and on a later hash change`, () => {
            const html = handle(uri).body.data;
            assert.match(html, /addEventListener\("hashchange", quickBenchPost\)/);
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

describe('where links go', () => {
    const handle = load(true);
    const cases = [
        ['quick-bench.com', `/q/${ID}`, `https://godbolt.org/qb/${ID}`],
        ['www.quick-bench.com', `/${ID}`, `https://godbolt.org/qb/${ID}`],
        ['qb.compiler-explorer.com', `/q/${ID}`, `https://compiler-explorer.com/qb/${ID}`],
        ['QB.Compiler-Explorer.com', `/q/${ID}`, `https://compiler-explorer.com/qb/${ID}`],
        ['evilcompiler-explorer.com', `/q/${ID}`, `https://godbolt.org/qb/${ID}`],
        ['qb.compiler-explorer.com:443', `/q/${ID}`, `https://compiler-explorer.com/qb/${ID}`],
        ['qb.compiler-explorer.com.', `/q/${ID}`, `https://compiler-explorer.com/qb/${ID}`],
        [null, `/q/${ID}`, `https://godbolt.org/qb/${ID}`],
        ['qb.compiler-explorer.com', `/staging/q/${ID}`, `https://compiler-explorer.com/staging/qb/${ID}`],
        ['quick-bench.com', `/staging/${ID}/`, `https://godbolt.org/staging/qb/${ID}`],
        ['quick-bench.com', `/beta/q/${ID}`, `https://godbolt.org/beta/qb/${ID}`],
    ];
    for (const [host, uri, location] of cases) {
        it(`sends ${host}${uri} to ${location}`, () => {
            const response = handle(uri, host);
            assert.equal(response.statusCode, 301);
            assert.equal(response.headers.location.value, location);
        });
    }
    for (const [host, uri, action] of [
        ['quick-bench.com', '/', 'https://godbolt.org/qb/'],
        ['qb.compiler-explorer.com', '/', 'https://compiler-explorer.com/qb/'],
        ['qb.compiler-explorer.com', '/staging', 'https://compiler-explorer.com/staging/qb/'],
        ['quick-bench.com', '/staging/', 'https://godbolt.org/staging/qb/'],
        ['quick-bench.com', '/beta/index.html', 'https://godbolt.org/beta/qb/'],
    ]) {
        it(`posts #fragment links from ${host}${uri} to ${action}`, () => {
            const response = handle(uri, host);
            assert.equal(response.statusCode, 200);
            assert.ok(response.body.data.includes(`form.action = ${JSON.stringify(action)};`));
        });
    }
    for (const uri of [`/prod/q/${ID}`, '/staging/robots.txt', '/staging/qb/', `/Staging/q/${ID}`]) {
        it(`serves ${uri} as a 404`, () => assert.equal(handle(uri).statusCode, 404));
    }
    it('answers the old API under an environment with 410', () => {
        assert.equal(handle(`/staging/quick/${ID}`).statusCode, 410);
    });
});

describe('overlapping sites', () => {
    it('picks the most specific domain, whatever the order', () => {
        for (const sites of [
            {'compiler-explorer.com': 'https://compiler-explorer.com', 'qb.compiler-explorer.com': 'https://godbo.lt'},
            {'qb.compiler-explorer.com': 'https://godbo.lt', 'compiler-explorer.com': 'https://compiler-explorer.com'},
        ]) {
            let code = source;
            for (const [name, value] of Object.entries({...PLACEHOLDERS, redirect_enabled: 'true', sites: JSON.stringify(sites)})) {
                code = code.replace('$' + '{' + name + '}', value);
            }
            const context = vm.createContext({});
            vm.runInContext(code, context);
            const go = host => context.handler({request: {uri: `/q/${ID}`, headers: {host: {value: host}}}}).headers.location.value;
            assert.equal(go('qb.compiler-explorer.com'), `https://godbo.lt/qb/${ID}`);
            assert.equal(go('www.compiler-explorer.com'), `https://compiler-explorer.com/qb/${ID}`);
        }
    });
});
