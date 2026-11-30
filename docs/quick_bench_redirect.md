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
| anything else | 404, the home page | same |

The home page is Fred's own "Quick Bench is down" notice, credited to him. It can later point at Compiler
Explorer. Saved links get a 503 rather than a 200 so nothing indexes or caches the page as their content;
redirects carry `max-age=86400` so a mistake doesn't stay in browser caches forever. Query strings are dropped.

Old "open in Quick Bench" links (from C++ Insights, Build Bench and CE's own former button) put their code in
`quick-bench.com/#<base64 JSON>`. The fragment never reaches the server. In redirect mode the home page carries a
`<head>` script that, when `location.hash` is set (on load, or when only the hash of an open page changes), hides
the page and submits a form: `POST <site>/qb/`
with `state=<the fragment>` (`application/x-www-form-urlencoded`). The code goes in the request body, never in a URL,
so it stays out of CloudFront, ALB and CE logs, the same reason CE's own links use `#g:`. CE converts it server-side
(`convertQuickBenchHash`) and renders the result like `/z/`, inline, never redirecting to a URL holding the code.
Without a hash the page just shows the notice. In interstitial mode there's no script, since CE doesn't serve
`POST /qb/` yet, and those links stay on the notice.

godbolt.org's CloudFront default behaviour already allows POST, forwards the body and never caches POSTs, so it
needs no change. The function sets no Content-Security-Policy, so the inline script is fine.

`<site>` follows the Host the request came in on, so each hostname stays within its own CE site: `sites` maps a
domain (and its subdomains) to a site, and anything else goes to `default_site`. By default
`qb.compiler-explorer.com` goes to `https://compiler-explorer.com`, and `quick-bench.com` and `www` go to
`https://godbolt.org`.

A leading `/<environment>` from `environments` (default `staging` and `beta`) is kept, for testing a CE
deployment: `/staging/q/<id>` goes to `<site>/staging/qb/<id>`, and `/staging#<state>` POSTs to
`<site>/staging/qb/`. The rest of the path is handled as above, so `/staging/robots.txt` is a 404.

## Hostnames

There are two distributions sharing the one function.

- `qb.compiler-explorer.com`, using the existing `*.compiler-explorer.com` certificate. This needs nothing from
  anyone else, so it's where to test: `curl -i https://qb.compiler-explorer.com/q/<id>`.
- `quick-bench.com` and `www.quick-bench.com` (`adopted_domains`), with their own certificate. CloudFront only
  serves a hostname listed on a distribution with a certificate covering it, so pointing a quick-bench.com
  CNAME at `qb.compiler-explorer.com` alone isn't enough: without this second distribution CloudFront would
  refuse the request.

## Bringing quick-bench.com over

### If its DNS moves into our Route 53

1. Create an `aws_route53_zone` for `quick-bench.com` and apply it on its own: `adopted_zone_id` must be known
   at plan time, so it can't be set in the same apply that creates the zone. Copy across any records worth
   keeping from the old zone by hand, including the apex and `www` records so the site doesn't vanish between steps.
2. Point the domain's nameservers at the new zone at the registrar, and wait for that to propagate.
3. Set `adopted_domains = ["quick-bench.com", "www.quick-bench.com"]` and `adopted_zone_id` to the new zone, and
   apply. The module validates the certificate and makes the apex and `www` alias records itself, replacing
   the copied ones. Certificate validation waits up to 75 minutes for the nameserver change; if it times out,
   apply again.

### If its DNS stays with someone else for now

1. Set `adopted_domains = ["quick-bench.com", "www.quick-bench.com"]` and apply. This only requests the
   certificate.
2. Send the DNS holder the `quick_bench_certificate_validation` output: CNAMEs to add, and to leave in place,
   since ACM's automatic renewal needs them. ACM gives up after 72 hours; if it does, taint
   `module.quick-bench-redirect.aws_acm_certificate.adopted[0]` and apply again (the CNAMEs are usually the same).
3. Once ACM shows the certificate issued, set `adopted_certificate_issued = true` and apply. That creates the
   second distribution; `quick_bench_distribution_domain_name` is its `dxxxx.cloudfront.net` name.
4. The DNS holder then points:
   - `www.quick-bench.com` at it with a CNAME. A CNAME to `qb.compiler-explorer.com` also works, since
     CloudFront picks the distribution by hostname.
   - the apex `quick-bench.com` at it. An apex can't be a CNAME, so this needs the DNS provider's alias
     record: in Route 53, an alias A (and AAAA) record to the `dxxxx.cloudfront.net` name, which works across
     accounts.

Moving to our own DNS later is the first route with the same certificate: set `adopted_zone_id` and drop
`adopted_certificate_issued`. The plan then replaces the validation resource and shows the second distribution
updating; neither changes anything real, since the certificate is the same.

## Going live

`redirect_enabled` is on, so the redirects can be tested from `qb.compiler-explorer.com` before CE serves
`GET /qb/:id` and `POST /qb/` (compiler-explorer#9729). If quick-bench.com's DNS points here before then, turn it
off until CE is ready: browsers cache the 301s for a day. Changing it only updates the function; there's no CloudFront redeploy wait. Until the privacy question in compiler-explorer#9734 is
settled, quick-bench.com shouldn't point here at all.
