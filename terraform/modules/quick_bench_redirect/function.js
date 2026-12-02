// CloudFront Function (cloudfront-js-2.0, viewer request) that answers every request itself, so the
// distribution's origin is never contacted. The Host header is ignored: qb.compiler-explorer.com, quick-bench.com
// and www.quick-bench.com all go to SITE. A leading /<environment> (ENVIRONMENTS) goes to that CE environment, so
// staging can be tested.
// Terraform renders this file with templatefile(), so it must not contain any other dollar-brace or percent-brace
// sequence. function.test.mjs checks that.
var REDIRECT_ENABLED = ${redirect_enabled};
var SITE = ${site};
var ENVIRONMENTS = ${environments};

var ENVIRONMENT_PREFIX = /^\/([a-z0-9-]+)(\/.*)?$/;
var HOME = /^\/(?:index\.html)?$/;
// A Quick Bench id is base64url(sha1(code + options)) without padding: always 27 characters.
var LINK = /^\/(?:q\/)?([A-Za-z0-9_-]{27})\/?$/;
var API = /^\/quick(?:-env)?(?:\/|$)/;
// CE's own favicon. Too big to inline: function code is limited to 10KB.
var FAVICON = 'https://static.ce-cdn.net/favicon.ico';

var PAGE_START = '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">';

// Old "open in Quick Bench" links (from C++ Insights, Build Bench and CE's former button) carry their code in the
// #fragment, which never reaches us. Once CE serves /qb/, the home page POSTs the fragment there, so the code stays
// out of every URL and so out of the logs. The page is hidden meanwhile, so the notice doesn't flash up, but shown
// again if it comes back from the back/forward cache or the POST hasn't got anywhere after 10 seconds. Browsers
// treat a submit during load as replacing this history entry; dropping the hash as well means that if Back does
// return here, it shows the notice rather than posting again.
function forwardFragment(action) {
    return (
        '<script>function quickBenchPost() {' +
        'if (location.hash.length <= 1) return;' +
        'var state = location.hash.slice(1);' +
        'history.replaceState(null, "", location.pathname);' +
        'var root = document.documentElement;' +
        'root.style.display = "none";' +
        'function show() { root.style.display = ""; }' +
        'addEventListener("pageshow", function (e) { if (e.persisted) show(); });' +
        'setTimeout(show, 10000);' +
        'var form = document.createElement("form");' +
        'form.method = "post";' +
        'form.action = ' +
        JSON.stringify(action) +
        ';' +
        'var input = document.createElement("input");' +
        'input.type = "hidden";' +
        'input.name = "state";' +
        'input.value = state;' +
        'form.appendChild(input);' +
        'root.appendChild(form);' +
        'form.submit();' +
        '}' +
        'quickBenchPost();' +
        // Editing just the hash of an open page doesn't reload it.
        'addEventListener("hashchange", quickBenchPost);' +
        '</script>'
    );
}

var PAGE_HEAD =
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<link rel="icon" href="' +
    FAVICON +
    '">' +
    '<style>body{font-family:system-ui,sans-serif;max-width:40em;margin:3em auto;padding:0 1em;line-height:1.5}' +
    'hr{margin:2em 0}</style>';

// CE's Google Benchmark site template (its etc/config/site-templates.yaml), which its Templates menu opens as
// <site>/#<this>. The state stays in the fragment, so out of logs, like CE's own links.
var GOOGLE_BENCHMARK_TEMPLATE =
    "g:!((g:!((g:!((h:codeEditor,i:(filename:'1',fontScale:14,fontUsePx:'0',j:1,lang:c%2B%2B,source:'//+std::vector+vs+std::list:+summing+N+ints.%0A//+Edit+the+code+and+the+chart+re-runs.%0A%23include+%3Cbenchmark/benchmark.h%3E%0A%0A%23include+%3Clist%3E%0A%23include+%3Cvector%3E%0A%0Atemplate+%3Ctypename+Container%3E%0Astatic+void+Sum(benchmark::State%26+state)+%7B%0A++Container+c(state.range(0),+1)%3B%0A++for+(auto+_+:+state)+%7B%0A++++int+sum+%3D+0%3B%0A++++for+(int+x+:+c)+sum+%2B%3D+x%3B%0A++++benchmark::DoNotOptimize(sum)%3B%0A++%7D%0A%7D%0ABENCHMARK(Sum%3Cstd::vector%3Cint%3E%3E)%0A++++-%3ERange(64,+4096)%3B%0ABENCHMARK(Sum%3Cstd::list%3Cint%3E%3E)%0A++++-%3ERange(64,+4096)%3B%0A%0ABENCHMARK_MAIN()%3B%0A'),l:'5',n:'0',t:'0')),k:45,l:'4'),(g:!((h:benchmark,i:(compilationPanelShown:'0',compiler:g162,compilerOutShown:'0',fontScale:14,fontUsePx:'0',lang:c%2B%2B,libs:!((name:benchmark,ver:'162')),options:'-O2',source:1),l:'5',n:'0',t:'0')),k:55,l:'4')),l:'2')),version:4";

// Only true once links go to CE, so only shown then.
var NEW_HOME =
    '<h1>Quick Bench now lives on Compiler Explorer</h1>' +
    '<p>Saved Quick Bench links, and "open in Quick Bench" links from other sites, now open the benchmark on ' +
    '<a href="' +
    SITE +
    '/">Compiler Explorer</a>, where you can edit and run it.</p>' +
    '<p><strong>Start a new benchmark:</strong> in Compiler Explorer, choose <strong>Templates \u2192 Google ' +
    'Benchmark</strong>. <a href="' +
    SITE +
    '/#' +
    GOOGLE_BENCHMARK_TEMPLATE +
    '">Try it now \u2192</a></p>' +
    '<hr>';

// Fred's own "Quick Bench is down" notice, which he served here once he'd shut it down.
var FRED_NOTICE =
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
    '</blockquote>';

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

// postTo, if given, is where the page POSTs a #fragment link.
function page(statusCode, statusDescription, cacheControl, postTo) {
    var data =
        PAGE_START +
        (postTo && REDIRECT_ENABLED ? forwardFragment(postTo) : '') +
        PAGE_HEAD +
        '<title>' +
        (REDIRECT_ENABLED ? 'Quick Bench has moved to Compiler Explorer' : 'Quick Bench is down') +
        '</title>' +
        '</head><body>' +
        (REDIRECT_ENABLED ? NEW_HOME : '') +
        FRED_NOTICE +
        '</body></html>\n';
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
    var base = SITE;
    var prefixed = ENVIRONMENT_PREFIX.exec(uri);
    if (prefixed && ENVIRONMENTS.indexOf(prefixed[1]) >= 0) {
        base += '/' + prefixed[1];
        uri = prefixed[2] || '/';
    }
    var target = base + '/qb/';
    if (API.test(uri)) return gone();
    // Browsers and crawlers ask for it whatever the page says.
    if (uri === '/favicon.ico') return redirect(FAVICON);
    // Short-lived, so a change to the page shows up soon.
    if (HOME.test(uri)) return page(200, 'OK', 'public, max-age=300', target);
    var link = LINK.exec(uri);
    if (!link) return page(404, 'Not Found', 'public, max-age=300');
    if (REDIRECT_ENABLED) return redirect(target + link[1]);
    // Until then a saved link is temporarily unavailable, not replaced by this page. Never cached: it will become a
    // redirect.
    var response = page(503, 'Service Unavailable', 'no-store');
    response.headers['retry-after'] = {value: '86400'};
    return response;
}
