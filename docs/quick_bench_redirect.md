# quick-bench.com redirector

Old Quick Bench links (`quick-bench.com/q/<id>` and friends) are answered by a CloudFront Function. The plan of
record is compiler-explorer's `docs/QuickBenchAdoption.md` (section 5) and compiler-explorer#9730.

Terraform: `terraform/quick_bench.tf`, using `terraform/modules/quick_bench_redirect`. The function is
`function.js` in that module, with tests alongside (`node --test` from the module directory; CI runs them).

## What it answers

| Path | Interstitial mode (`redirect_enabled = false`) | Redirect mode |
|------|------|------|
| `/`, `/index.html` | 200, the home page | 200, the home page, which POSTs a `#fragment` to `<site>/qb/` |
| `/q/<id>`, `/<id>` (27-character base64url) | 503, `Retry-After`, the home page, `no-store` | 301 to `<site>/qb/<id>` |
| `/quick...`, `/quick-env...` (QB's JSON API), any method | 410 | same |
| `/favicon.ico` | 301 to CE's favicon on `static.ce-cdn.net` | same |
| anything else | 404, the home page | same |

The home page is Fred's own "Quick Bench is down" notice, credited to him. In redirect mode a separate section above it
says Quick Bench now lives on Compiler Explorer, linking to `<site>`, and links to CE's Google Benchmark site template
(`<site>/template/Google-Benchmark`, the id from CE's `etc/config/site-templates.yaml`). The page's `<head>` names CE's favicon too.
Saved links get a 503 rather than a 200 so nothing indexes or caches the page as their content; redirects carry
`max-age=86400` so a mistake doesn't stay in browser caches forever. Query strings are dropped.

Old "open in Quick Bench" links (from C++ Insights, Build Bench and CE's own former button) put their code in
`quick-bench.com/#<base64 JSON>`. The fragment never reaches the server. In redirect mode the home page carries a
`<head>` script that, when `location.hash` is set (on load, or when only the hash of an open page changes), hides
the page and submits a form: `POST <site>/qb/`
with `state=<the fragment>` (`application/x-www-form-urlencoded`). The code goes in the request body, never in a URL,
so it stays out of CloudFront, ALB and CE logs, the same reason CE's own links use `#g:`. CE converts it server-side
(`convertQuickBenchHash`) and renders the result like `/z/`, inline, never redirecting to a URL holding the code.
Without a hash the page just shows the notice. In interstitial mode (the fallback, see "Going live") there's no
script, and those links stay on the notice.

godbolt.org's CloudFront default behaviour already allows POST, forwards the body and never caches POSTs, so it
needs no change. The function sets no Content-Security-Policy, so the inline script is fine.

`<site>` is the `site` variable, `https://godbolt.org` by default, whichever hostname the request came in on.

A leading `/<environment>` from `environments` (default `staging` and `beta`) is kept, for testing a CE
deployment: `/staging/q/<id>` goes to `<site>/staging/qb/<id>`, and `/staging#<state>` POSTs to
`<site>/staging/qb/`. The rest of the path is handled as above, so `/staging/robots.txt` is a 404.

Access logs go to `s3://compiler-explorer-logs/cloudfront-quick-bench/` (`log_bucket`, `log_prefix`), kept for a
month like the other logs there. Like godbolt.org's, they record the path and query string; no Quick Bench link puts
anything in the query, and an old link's code is in the fragment, which never reaches the server. They're kept out
of `cloudfront/`, so the Athena `cloudfront_logs` table and its saved queries don't count quick-bench.com traffic.

## Hostnames

One distribution serves `qb.compiler-explorer.com`, `quick-bench.com` and `www.quick-bench.com`
(`adopted_domains`), with a certificate of its own covering all three names. Before the go-live it used the shared
`*.compiler-explorer.com` certificate. Test on `curl -i https://qb.compiler-explorer.com/q/<id>`.

## Bringing quick-bench.com over

The domain is registered with our Route 53 Domains (transferred from Fred), on our own zone's nameservers. Until the
go-live, our zone's apex and `www` aliased Fred's S3 website buckets (`adopted_legacy_target`), as his zone did, so
moving the nameservers changed nothing. It's live now (December 2026, with Fred's agreement); these were the steps.

1. Apply. This creates the zone and the two records, then points the registration's nameservers at the zone
   (`aws_route53domains_registered_domain`).
2. Go live (see below): delete `adopted_legacy_target` and apply. The new certificate is validated, the
   distribution takes it and the new names, and only then do the records switch to it.

Fred agreed to keep his zone and both S3 buckets until at least 8 December 2026, since resolvers can hold the
old `.com` delegation for two days (some longer) and send traffic through his zone to his buckets. After that
nothing of ours depends on them.

## Going live

Done in December 2026, once CE served `GET /qb/:id` and `POST /qb/` (compiler-explorer#9729) and Fred agreed:
`adopted_legacy_target` was deleted, with `redirect_enabled` on. To take quick-bench.com back off the redirector,
set `redirect_enabled = false` (saved links then get the 503 notice; it only updates the function, with no
CloudFront redeploy wait). Browsers keep 301s already served for a day.
