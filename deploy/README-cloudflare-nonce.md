# Home Energy CSP and Cloudflare JavaScript Detections

The change in `nginx.conf.example` consists of the `$homeenergy_script_nonce`
map in the HTTP context and one variable in the existing server-level CSP.
Keep the installed routes, TLS settings, hostnames, cache map and other
headers intact. The example is not a replacement for the live configuration.

The map adds a script nonce only for successful HTML responses on
`home.shin1gamix.gr` at `/`, `/index.html`, `/history.html` and
`/management.html`. The app uses external scripts and needs no HTML changes.
[Cloudflare JavaScript Detections](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/javascript-detections/#limitations)
reads the CSP response header and copies its nonce to the injected script.
Keep Bot Fight Mode enabled. Do not add `unsafe-inline` to `script-src`.

Nginx can apply a byte range after calculating response headers. A status
check alone allowed nonces on 206 and 416 responses in the loopback test.
The map requires an empty Range field. Even a failed If-Range match that
returns the whole page retains the original policy.

Use the built-in Nginx [request ID](https://nginx.org/en/docs/http/ngx_http_core_module.html#var_request_id).
It is a 32-character hexadecimal value derived from 16 random bytes.
Verify the target build uses OpenSSL and check its random source before rollout.
[Nginx can fall back to weaker randomness](https://github.com/nginx/nginx/blob/release-1.24.0/src/http/ngx_http_variables.c#L2137-L2149)
if OpenSSL is absent or fails. Treat random generator errors as a reason to
stop the rollout. Never derive the nonce from client headers, log it or copy
it to untrusted markup. Keep these HTML responses uncached at origin and edge.

## Cloudflare rule

In the `shin1gamix.gr` zone, use a [Configuration Rule](https://developers.cloudflare.com/rules/configuration-rules/settings/#rocket-loader)
with the expression `(http.host eq "home.shin1gamix.gr")` and **Rocket Loader off**
as its sole action. Leave zone-wide settings and all other hosts unchanged.
This stops script deferral on this host. The nonce addresses the detection
script warning independently.

## Verification

- Run `node server/test_cloudflare_nonce.cjs` with an existing Playwright
  installation and Chromium. Set `CHROMIUM_EXECUTABLE` if needed. The test
  reads the policy and map from the example, simulates Nginx request IDs
  and Cloudflare nonce propagation, and intercepts all requests locally.
- Run `python -B -m unittest discover -s server -p test_not_found_nginx.py -v`
  with Nginx installed for the native loopback test. It checks the bundled
  map and headers, including ranges, conditional requests, 404s and caching. A skip leaves native
  validation outstanding.
- Before applying a future release, validate the candidate with the target
  Nginx build. Verify that only the map and header changed. Preserve a private
  backup of the current configuration.
- After rollout, compare both origins and public domains. Check repeated fresh
  HTML responses for a unique matching nonce on each injected script, one CSP,
  no shared caching and no browser violations. Check that the signed-out
  Management page, Overview and History still load, the other host retains its
  original policy and the application assets remain unchanged. No login,
  inverter command or Save action is needed.
