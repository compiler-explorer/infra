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

`<site>` is the `site` variable, `https://godbolt.org` by default, whichever hostname the request came in on.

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

Fred registered quick-bench.com at IONOS (expires 2027-02-26) and serves it from his own Route 53 zone: apex and
`www` alias his S3 website buckets `quick-bench.com` and `www.quick-bench.com` in us-west-2, which show the
"Quick Bench is down" page (`www` redirects to the apex). There are no other records worth keeping (no MX or TXT).
DNS moves to us first, then the registration, so nothing breaks while the slow transfer runs.

### 1. Our zone, still serving Fred's page

`terraform/quick_bench.tf` sets `adopted_zone = true` and `adopted_legacy_target` to the S3 website endpoint, so
the module makes a `quick-bench.com` zone of ours whose apex and `www` A records alias Fred's buckets, exactly as
his zone does. No certificate or distribution yet. Apply, then read `terraform output quick_bench_name_servers`.

The zone has `prevent_destroy`: the registrar points at its nameservers, and a new zone would get different ones.

### 2. Fred moves the nameservers

Fred sets the domain's nameservers at IONOS to `quick_bench_name_servers`. Nothing visible changes. He must keep
both S3 buckets until step 4 is applied: while our records alias the S3 website endpoint, anyone who created a
bucket with the same name after he deleted his would serve our domain. He should also keep his own hosted zone
for at least 48 hours after the IONOS change: the `.com` delegation has a two-day TTL, and a resolver still holding
the old one asks his nameservers, so deleting the zone sooner makes the domain fail to resolve for some users.

### 3. The registration moves (any time after step 2)

Fred unlocks the domain at IONOS and sends the auth code. In the Route 53 console, Registered domains, Transfer
in: keep the current nameservers, since they're already ours. It costs a year's registration, which is added to
the expiry. It takes up to about 5 days unless Fred approves the transfer at IONOS. Fred shouldn't change the
registrant contact first: that locks transfers for 60 days. Nothing here depends on it, so it can run alongside
step 4.

### 4. Going live

Delete `adopted_legacy_target` and apply. The module requests the certificate, validates it in our zone, creates
the second distribution, then updates the apex and `www` A records to it in place and adds AAAA records. The
records only change after the distribution exists, so the names never go missing. The apply waits for
certificate validation and the CloudFront deployment, typically 5 to 15 minutes. Check `redirect_enabled` first:
see below. Before applying, ask Fred to check that no CloudFront distribution of his (even a disabled one) still
lists quick-bench.com or www as an alternate domain: CloudFront refuses a name already claimed elsewhere, and the
apply would fail (harmlessly; the records stay on S3). Once this is applied and step 2's 48 hours have passed,
Fred can delete his buckets and zone.

### If DNS had stayed with someone else

The module also supports leaving DNS with the current holder (`adopted_zone = false`):

1. With `adopted_domains` set, apply. This only requests the certificate.
2. Send the DNS holder the `quick_bench_certificate_validation` output: CNAMEs to add, and to leave in place,
   since ACM's automatic renewal needs them. ACM gives up after 72 hours; if it does, taint
   `module.quick-bench-redirect.aws_acm_certificate.adopted[0]` and apply again (the CNAMEs are usually the same).
3. Once ACM shows the certificate issued, set `adopted_certificate_issued = true` and apply. That creates the
   second distribution; `quick_bench_distribution_domain_name` is its `dxxxx.cloudfront.net` name.
4. The DNS holder then points `www` at it with a CNAME (one to `qb.compiler-explorer.com` also works, since
   CloudFront picks the distribution by hostname), and the apex with an alias A and AAAA record, which in
   Route 53 works across accounts.

## Going live

`redirect_enabled` is on, so the redirects can be tested from `qb.compiler-explorer.com` before CE serves
`GET /qb/:id` and `POST /qb/` (compiler-explorer#9729). If quick-bench.com's DNS points here before then, turn it
off until CE is ready: browsers cache the 301s for a day. Changing it only updates the function; there's no CloudFront redeploy wait. Until the privacy question in compiler-explorer#9734 is
settled, quick-bench.com shouldn't point here at all.
