// CloudFront Function (cloudfront-js-2.0, viewer request) that answers every request itself, so the
// distribution's origin is never contacted. The Host header is ignored: the same answers serve
// qb.compiler-explorer.com, quick-bench.com and www.quick-bench.com. Terraform renders this file with
// templatefile(), so it must not contain any other dollar-brace or percent-brace sequence.
// function.test.mjs checks that.
var REDIRECT_ENABLED = ${redirect_enabled};
var TARGET = '${target}';

// A Quick Bench id is base64url(sha1(code + options)) without padding: always 27 characters.
var LINK = /^\/(?:q\/)?([A-Za-z0-9_-]{27})\/?$/;
var API = /^\/quick(?:-env)?(?:\/|$)/;

var PAGE =
    '<!DOCTYPE html>\n' +
    '<html lang="en"><head><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<meta name="robots" content="noindex">' +
    '<title>Quick Bench is moving to Compiler Explorer</title>' +
    '<style>body{font-family:system-ui,sans-serif;max-width:40em;margin:3em auto;padding:0 1em;line-height:1.5}' +
    '#fragment{display:none}</style>' +
    '</head><body>' +
    '<h1>Quick Bench is moving to Compiler Explorer</h1>' +
    '<p>For nine years Fred Tingaud built and ran Quick Bench, and C++ programmers everywhere used it to settle ' +
    '"which is faster?" arguments. Thank you, Fred. ' +
    'He explains why he closed it <a href="https://www.patreon.com/FredTingaud/posts/closing-quick-175993917">' +
    'on his Patreon page</a>.</p>' +
    '<p>With his blessing, Quick Bench is becoming part of <a href="https://godbolt.org/">Compiler Explorer</a>. ' +
    'Saved Quick Bench links will work again soon, and will open there.</p>' +
    '<p id="fragment">This link carries its code in the address itself, so keep it: ' +
    'it will open in Compiler Explorer once the move is done.</p>' +
    '<p>To run Quick Bench yourself, see <a href="https://github.com/FredTingaud/bench-runner">bench-runner</a>.</p>' +
    '<script>if(location.hash.length>1)document.getElementById("fragment").style.display="block"</script>' +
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

function interstitial(isLink) {
    var headers = {
        'content-type': {value: 'text/html; charset=utf-8'},
        // Never cached anywhere: these paths will become redirects.
        'cache-control': {value: 'no-store'},
    };
    if (isLink) headers['retry-after'] = {value: '86400'};
    return {
        // A saved link is temporarily unavailable rather than replaced by this page.
        statusCode: isLink ? 503 : 200,
        statusDescription: isLink ? 'Service Unavailable' : 'OK',
        headers: headers,
        body: {encoding: 'text', data: PAGE},
    };
}

// eslint-disable-next-line no-unused-vars
function handler(event) {
    var uri = event.request.uri;
    if (API.test(uri)) return gone();
    var link = LINK.exec(uri);
    if (!REDIRECT_ENABLED) return interstitial(link !== null);
    // Anything else, including the root, goes to /qb/: the browser carries a #fragment across the redirect,
    // and CE decodes Quick Bench's fragment links there.
    return redirect(link ? TARGET + link[1] : TARGET);
}
