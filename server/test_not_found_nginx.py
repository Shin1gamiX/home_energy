"""Exercise the shipped headers and 404 block with isolated, loopback-only Nginx.

No production configuration, credentials, telemetry or device actions are used.
"""

import http.client
import pathlib
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
EXAMPLE = (ROOT / "deploy/nginx.conf.example").read_text(encoding="utf-8")
NGINX = shutil.which("nginx")
if not NGINX and pathlib.Path("/usr/sbin/nginx").is_file():
    NGINX = "/usr/sbin/nginx"


def not_found_block():
    start = "    # BEGIN Home Energy not found"
    end = "    # END Home Energy not found"
    if EXAMPLE.count(start) != 1 or EXAMPLE.count(end) != 1:
        raise AssertionError("Expected exactly one authoritative 404 block")
    return EXAMPLE[EXAMPLE.index(start):EXAMPLE.index(end) + len(end)]


@unittest.skipUnless(NGINX, "An existing Nginx installation is required")
class NotFoundNginxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="homeenergy-404-test-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.directory = pathlib.Path(cls.temp.name)
        public = cls.directory / "public"
        public.mkdir()
        for name in ("index.html", "history.html", "management.html"):
            (public / name).write_bytes(b"<!doctype html><title>Local test</title>")
        for name in ("404.html", "404.css", "404.js", "styles.css", "history-cache.js", "interface.css"):
            shutil.copyfile(ROOT / name, public / name)
        (public / 'assets').mkdir()
        shutil.copyfile(ROOT / 'assets/solar-home.webp', public / 'assets/solar-home.webp')
        cls.page = (public / "404.html").read_bytes()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            cls.port = probe.getsockname()[1]
        cls.access_log = cls.directory / "access.log"
        configuration = cls.directory / "nginx.conf"
        maps = EXAMPLE[:EXAMPLE.index('\nserver {')]
        headers = '\n'.join(line for line in EXAMPLE.splitlines() if line.startswith('    add_header '))
        configuration.write_text(
            'daemon off;\nmaster_process off;\n'
            f'pid "{cls.directory.as_posix()}/nginx.pid";\n'
            f'error_log "{cls.directory.as_posix()}/error.log" notice;\n'
            'events { worker_connections 32; }\nhttp {\n'
            'types { text/html html; text/css css; application/javascript js; image/webp webp; }\n'
            + maps + '\n'
            f'access_log "{cls.access_log.as_posix()}";\n'
            'server {\n'
            f'listen 127.0.0.1:{cls.port};\nroot "{public.as_posix()}";\n'
            'server_tokens off;\n'
            + headers + '\n'
            + not_found_block() + '\n'
            'location = / { try_files /index.html =404; }\n'
            'location = /index.html { try_files $uri =404; }\n'
            'location = /history.html { try_files $uri =404; }\n'
            'location = /management.html { try_files $uri =404; }\n'
            'location = /api/energy { default_type application/json; return 200 "{}"; }\n'
            'location = /styles.css { try_files $uri =404; }\n'
            'location = /history-cache.js { try_files $uri =404; }\n'
            'location = /interface.css { try_files $uri =404; }\n'
            'location = /assets/solar-home.webp { try_files $uri =404; }\n'
            'location = /api/collector/status { access_log off; return 404; }\n'
            '# A sentinel, never a real proxy or device action.\n'
            'location = /api/collector/restart { return 418 "control sentinel"; }\n'
            'location / { return 404; }\n}\n}\n', encoding="utf-8",
        )
        subprocess.run([NGINX, "-t", "-p", str(cls.directory), "-c", str(configuration)],
                       check=True, capture_output=True)
        cls.process = subprocess.Popen(
            [NGINX, "-p", str(cls.directory), "-c", str(configuration)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        cls.addClassCleanup(cls.stop_nginx)
        for _ in range(100):
            if cls.process.poll() is not None:
                raise RuntimeError(cls.process.stderr.read().decode("utf-8", "replace"))
            try:
                cls.request("/")
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("Isolated Nginx did not start")

    @classmethod
    def stop_nginx(cls):
        if cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)
        cls.process.stderr.close()

    @classmethod
    def request(cls, path, method="GET", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=3)
        try:
            connection.request(method, path, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def test_only_gr_html_receives_a_fresh_server_nonce(self):
        nonces = set()
        forged = 'f' * 32
        for path in ('/', '/index.html', '/history.html?v=1', '/management.html'):
            status, reference, original = self.request(path, headers={'Host': 'home.shin1gamix.com'})
            self.assertEqual(status, 200)
            policy = reference['Content-Security-Policy']
            self.assertIn("script-src 'self';", policy)
            for _ in range(2):
                status, headers, body = self.request(path, headers={
                    'Host': 'home.shin1gamix.gr', 'X-Request-ID': forged,
                })
                self.assertEqual(status, 200)
                self.assertEqual(body, original)
                self.assertIn('no-store', headers['Cache-Control'])
                csp = headers['Content-Security-Policy']
                matches = re.findall(r"'nonce-([a-f0-9]{32})'", csp)
                self.assertEqual(len(matches), 1, path)
                nonce = matches[0]
                self.assertNotEqual(nonce, forged)
                self.assertNotIn(nonce, nonces)
                nonces.add(nonce)
                expected = policy.replace("script-src 'self';", f"script-src 'self' 'nonce-{nonce}';")
                self.assertEqual(csp, expected)

    def test_gr_range_and_conditional_responses_keep_the_original_policy(self):
        gr = {'Host': 'home.shin1gamix.gr'}
        for path in ('/', '/index.html', '/history.html', '/management.html'):
            _, reference, _ = self.request(path, headers={'Host': 'home.shin1gamix.com'})
            _, original, _ = self.request(path, headers=gr)
            for extra, expected in (
                ({'Range': 'bytes=0-6'}, 206),
                ({'Range': 'bytes=99999999-'}, 416),
                ({'Range': 'bytes=0-6', 'If-Range': original['ETag']}, 206),
                ({'Range': 'bytes=0-6', 'If-Range': '"changed"'}, 200),
                ({'If-None-Match': original['ETag']}, 304),
                ({'If-Modified-Since': original['Last-Modified']}, 304),
                ({'If-Match': '"changed"'}, 412),
            ):
                with self.subTest(path=path, extra=extra):
                    status, headers, _ = self.request(path, headers={**gr, **extra})
                    self.assertEqual(status, expected)
                    # Nginx can emit headers twice when a range results in 416.
                    policies = headers.get_all('Content-Security-Policy', [])
                    self.assertEqual(set(policies), {reference['Content-Security-Policy']})
                    if expected != 416:
                        self.assertEqual(len(policies), 1)
                    self.assertIn('no-store', headers['Cache-Control'])

    def test_gr_assets_errors_and_api_never_receive_a_nonce(self):
        for path, expected in (('/styles.css?v=1', 200), ('/api/energy', 200), ('/missing', 404)):
            status, headers, _ = self.request(path, headers={'Host': 'home.shin1gamix.gr'})
            self.assertEqual(status, expected)
            self.assertNotIn('nonce-', headers['Content-Security-Policy'])

    def test_missing_nested_and_private_paths_keep_real_404(self):
        for path in ("/missing-page", "/nested/missing/page?secret-probe=not-reflected",
                     "/server/collector_control.py", "/.git/config", "/404.html",
                     "/assets/solar-home.provenance.json", "/assets/", "/.impeccable/design.json"):
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertEqual(body, self.page)
                self.assertIn("text/html", headers["Content-Type"])
                self.assertNotIn("Location", headers)
                self.assertNotIn(b"secret-probe", body)

    def test_status_remains_blocked_for_all_methods(self):
        for method in ("GET", "HEAD", "POST"):
            with self.subTest(method=method):
                status, _, body = self.request("/api/collector/status?privacy-probe=hidden", method)
                self.assertEqual(status, 404)
                self.assertEqual(body, b"" if method == "HEAD" else self.page)

    def test_head_is_404_without_body(self):
        status, headers, body = self.request("/nested/missing", "HEAD")
        self.assertEqual(status, 404)
        self.assertEqual(int(headers["Content-Length"]), len(self.page))
        self.assertEqual(body, b"")

    def test_assets_are_allowlisted_and_serve_correct_content_types(self):
        for name, content_type in (("404.css", "text/css"), ("404.js", "application/javascript"),
                                   ("styles.css", "text/css"), ("interface.css", "text/css"),
                                   ("assets/solar-home.webp", "image/webp")):
            with self.subTest(name=name):
                status, headers, body = self.request("/" + name)
                self.assertEqual(status, 200)
                self.assertIn(content_type, headers["Content-Type"])
                self.assertEqual(body, (ROOT / name).read_bytes())

    def test_security_headers_survive_error_redirect(self):
        for path in ("/missing", "/api/collector/status"):
            status, headers, _ = self.request(path)
            self.assertEqual(status, 404)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertIn("no-store", headers["Cache-Control"])
            self.assertIn("script-src 'self'", headers["Content-Security-Policy"])

    def test_normal_and_control_routes_are_not_replaced(self):
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/history.html")[0], 200)
        self.assertEqual(self.request("/api/collector/restart", "POST")[0], 418)

    def test_only_versioned_assets_are_cached_with_security_headers(self):
        for path in ('/styles.css?v=release-1', '/404.js?v=release-2', '/history-cache.js?v=release-3',
                     '/interface.css?v=release-4', '/assets/solar-home.webp?v=release-5'):
            status, headers, _ = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn('immutable', headers['Cache-Control'])
            self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
            self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        for path in ('/styles.css', '/interface.css', '/assets/solar-home.webp',
                     '/assets/solar-home.webp?v=invalid.version', '/history.html?v=release-1', '/missing?v=release-1',
                     '/api/collector/status?v=release-1', '/api/collector/restart?v=release-1'):
            _, headers, _ = self.request(path)
            self.assertIn('no-store', headers['Cache-Control'])

    def test_conditional_assets_keep_cache_policy_and_security_headers(self):
        for path in ('/styles.css?v=release-1', '/styles.css'):
            _, original, _ = self.request(path)
            status, headers, body = self.request(path, headers={'If-None-Match': original['ETag']})
            self.assertEqual(status, 304)
            self.assertEqual(body, b'')
            self.assertEqual(headers['Cache-Control'], original['Cache-Control'])
            self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
            self.assertIn("script-src 'self'", headers['Content-Security-Policy'])

    def test_error_redirect_does_not_reintroduce_status_access_logging(self):
        self.request("/api/collector/status?unique-private-status-marker=not-logged")
        self.request("/missing?unique-private-error-marker=not-logged")
        self.request("/history.html?public-log-marker=logged")
        log = self.access_log.read_text(encoding="utf-8")
        self.assertIn("public-log-marker", log)
        self.assertNotIn("unique-private-status-marker", log)
        self.assertNotIn("unique-private-error-marker", log)


if __name__ == "__main__":
    unittest.main()
