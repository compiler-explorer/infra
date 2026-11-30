// CloudFront Function (cloudfront-js-2.0, viewer request) that answers every request itself, so the
// distribution's origin is never contacted. The Host header is ignored: the same answers serve
// qb.compiler-explorer.com, quick-bench.com and www.quick-bench.com. Terraform renders this file with
// templatefile(), so it must not contain any other dollar-brace or percent-brace sequence.
// function.test.mjs checks that.
var REDIRECT_ENABLED = ${redirect_enabled};
var TARGET = '${target}';

// A Quick Bench id is base64url(sha1(code + options)) without padding: always 27 characters.
var HOME = /^\/(?:index\.html)?$/;
var LINK = /^\/(?:q\/)?([A-Za-z0-9_-]{27})\/?$/;
var API = /^\/quick(?:-env)?(?:\/|$)/;

var PAGE_START = '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">';

// Old "open in Quick Bench" links (from C++ Insights, Build Bench and CE's former button) carry their code in the
// #fragment, which never reaches us. Once CE serves /qb/, the home page hands the fragment on before showing
// anything. It runs in the head, so the notice never flashes up first.
var FORWARD_FRAGMENT =
    '<script>if (location.hash.length > 1) location.replace(' + JSON.stringify(TARGET) + ' + location.hash);</script>';

// Fred's own "Quick Bench is down" notice, which he served here once he'd shut it down.
var PAGE_REST =
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<title>Quick Bench is down</title>' +
    '<style>body{font-family:system-ui,sans-serif;max-width:40em;margin:3em auto;padding:0 1em;line-height:1.5}</style>' +
    '</head><body>' +
    '<p>Quick Bench was created and run by Fred Tingaud, who has decommissioned it. His note:</p>' +
    '<blockquote>' +
    '<p>After 9 years, Quick Bench is down.</p>' +
    '<p>In that time, both internet and C++ have changed a lot. Making sure such a website works well requires to ' +
    'never stop updating and upgrading it. In the last few years, I haven\'t been able to find the time to do that ' +
    'correctly, and we\'ve reached a point where it stopped working and I don\'t have the knowledge to repair it, ' +
    'nor the time and energy to learn how to do so. I have posted a longer form explanation ' +
    '<a href="https://www.patreon.com/FredTingaud/posts/closing-quick-175993917">on my Patreon page</a>.</p>' +
    '<p>If you want to use Quick Bench locally, ' +
    '<a href="https://github.com/FredTingaud/bench-runner">you can check it here</a>. ' +
    'It should still work, although containers with the latest compilers are not available.</p>' +
    '</blockquote>' +
    '</body></html>\n';

function redirect(location) {
    return {
        statusCode: 301,
        statusDescription: 'Moved Permanently',
        headers: {
            location: {value: location},
            // Bounded, so a mistake here doesn't live forever in browsers' caches.
            'cache-control': {value: 'public, max-age=86400'},
        },
    };
}

function gone() {
    return {
        statusCode: 410,
        statusDescription: 'Gone',
        headers: {'cache-control': {value: 'public, max-age=86400'}},
    };
}

function page(statusCode, statusDescription, cacheControl, forwardFragment) {
    var data = PAGE_START + (forwardFragment && REDIRECT_ENABLED ? FORWARD_FRAGMENT : '') + PAGE_REST;
    return {
        statusCode: statusCode,
        statusDescription: statusDescription,
        headers: {
            'content-type': {value: 'text/html; charset=utf-8'},
            'cache-control': {value: cacheControl},
        },
        body: {encoding: 'text', data: data},
    };
}

// eslint-disable-next-line no-unused-vars
function handler(event) {
    var uri = event.request.uri;
    if (API.test(uri)) return gone();
    // Short-lived, as the page will change to point at Compiler Explorer.
    if (HOME.test(uri)) return page(200, 'OK', 'public, max-age=300', true);
    var link = LINK.exec(uri);
    if (!link) return page(404, 'Not Found', 'public, max-age=300');
    if (REDIRECT_ENABLED) return redirect(TARGET + link[1]);
    // Until then a saved link is temporarily unavailable, not replaced by this page. Never cached: it will become a
    // redirect.
    var response = page(503, 'Service Unavailable', 'no-store');
    response.headers['retry-after'] = {value: '86400'};
    return response;
}
