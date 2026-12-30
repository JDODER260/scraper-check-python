"""Passing the check, the page itself, forged things, and everything that breaks."""
import asyncio
import http.client
import io
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server
from wsgiref.validate import validator

from scraper_check_core import MemoryStore, RedisStore, SettingsError, asgi, cli, listsfile, passes, provider, updating
from scraper_check_core.networks import spans
from scraper_check_core.wsgi import ScraperCheckWSGI

from .helpers import BROWSER, CLOUD, GOOGLE, HOME, LISTS, Case, Clock, header, make, mock, visit

logging.getLogger("scraper_check_core").setLevel(logging.CRITICAL + 1)
HUMAN = "/are-you-human/"


def passing(check, address=CLOUD, **form):
    return check.check(visit(address, HUMAN, form={"cf-turnstile-response": "good", **form}))


class PassingTests(Case):
    def test_asked_passed_and_not_asked_again(self):
        told = []
        check = make(on_asked=lambda r, why: told.append(("asked", why)), on_passed=lambda r, why: told.append(("passed", why)))
        asked = check.check(visit(CLOUD, "/shop/?a=1&b=2"))
        self.assertEqual((asked.status, asked.asking), (403, True))
        self.assertIn(b'name="next" value="/shop/?a=1&amp;b=2"', asked.body)
        self.assertIn("no-store", header(asked, "Cache-Control"))
        self.assertEqual(header(asked, "X-Robots-Tag"), "noindex, nofollow")
        passed = passing(check, next="/shop/?a=1&b=2", why="cloud")
        self.assertEqual((passed.status, header(passed, "Location")), (303, "/shop/?a=1&b=2"))
        cookie = header(passed, "Set-Cookie")
        for part in ("Path=/", "Max-Age=43200", "HttpOnly", "SameSite=Lax", "Secure"):
            self.assertIn(part, cookie)
        self.assertIsNone(check.check(visit(CLOUD, cookie=cookie.split(";")[0])))
        self.assertIsNotNone(check.check(visit(CLOUD)))
        self.assertEqual(told, [("asked", "cloud"), ("passed", "cloud"), ("asked", "cloud")])
        self.assertEqual(next(iter(check.watcher.totals(1).values())), {"cloud": 2, "passed": 1, "ok-cloud": 1})

    def test_a_pass_runs_out_and_belongs_to_its_key(self):
        clock = Clock()
        check = make(clock=clock)
        cookie = header(passing(check), "Set-Cookie").split(";")[0]
        clock.now += 12 * 3600 - 1
        self.assertIsNone(check.check(visit(CLOUD, cookie=cookie)))
        clock.now += 1
        self.assertIsNotNone(check.check(visit(CLOUD, cookie=cookie)))
        self.assertIsNotNone(make(secret_key="another").check(visit(CLOUD, cookie=header(passing(check), "Set-Cookie").split(";")[0])))
        self.assertIsNotNone(check.check(visit(CLOUD, cookie=f"{passes.COOKIE}=v1.0123456789abcdef.99999999999.{'0' * 64}")))

    def test_not_passed(self):
        check = make()
        for token in ("bad", "", "x" * 8193):
            answer = check.check(visit(CLOUD, HUMAN, form={"cf-turnstile-response": token, "next": "/a", "why": "cloud"}))
            self.assertEqual((answer.status, header(answer, "Set-Cookie")), (403, None))
            self.assertIn(b"finish", answer.body)
            self.assertIn(b'value="/a"', answer.body)

    def test_the_form_can_be_junk(self):
        check = make()
        for body, kind in ((b"\xff\xfe=%zz&&&", "application/x-www-form-urlencoded"), (b"a=1&" * 30_000, "application/x-www-form-urlencoded"),
                           (b'{"cf-turnstile-response":"good"}', "application/json"), (b"a=1&" * 60, "application/x-www-form-urlencoded")):
            request = visit(CLOUD, HUMAN, form={})
            request.headers["content-type"], request.body = kind, lambda most, b=body: b[:most]
            self.assertEqual(check.check(request).status, 403)

    def test_only_ever_on_to_this_site(self):
        for there in ("https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)", "/a\r\nSet-Cookie: x=1"):
            self.assertEqual(header(passing(make(), next=there), "Location"), "/")
        self.assertEqual(header(passing(make(), next="/caf\u00e9?q=%26 x"), "Location"), "/caf%C3%A9?q=%26%20x")

    def test_everything_is_escaped(self):
        nasty = "\"><script>alert(1)</script>'"
        check = make(site_key=nasty, contact="/contact/" + nasty.replace(" ", ""))
        answer = check.check(visit(CLOUD, HUMAN + "?next=/x" + nasty))
        self.assertEqual(answer.status, 200)
        self.assertNotIn(b"<script>alert", answer.body)
        self.assertNotIn(b"style=", answer.body)
        self.assertNotIn(b"nonsense", passing(make(), why="nonsense", **{"cf-turnstile-response": "bad"}).body)

    def test_the_page_on_its_own(self):
        check = make(contact="help@shop.example")
        german = check.check(visit(HOME, HUMAN, Accept_Language="de-AT"))
        self.assertIn(b'<html lang="de">', german.body)
        self.assertIn(b"mailto:help@shop.example", german.body)
        head = check.check(visit(HOME, HUMAN, method="HEAD"))
        self.assertEqual((head.body, header(head, "Content-Length") > "0"), (b"", True))
        self.assertEqual(check.check(visit(HOME, HUMAN, method="PUT")).status, 405)
        css = check.check(visit(CLOUD, HUMAN + "style.css"))
        self.assertEqual((css.status, header(css, "Content-Type")), (200, "text/css; charset=utf-8"))
        off = make(enabled=False).check(visit(HOME, HUMAN + "?next=/a"))
        self.assertEqual((off.status, header(off, "Location")), (303, "/a"))

    def test_a_page_of_your_own_and_another_provider(self):
        check = make(provider="hcaptcha", template=lambda page: f"<b>{page.provider['css_class']} {page.why}</b>")
        self.assertEqual(check.check(visit(CLOUD)).body, b"<b>h-captcha cloud</b>")

    def test_the_site_under_a_prefix(self):
        request = visit(CLOUD, "/shop/item")
        request.prefix = "/shop"
        self.assertIn(b'action="/shop/are-you-human/"', make().check(request).body)
        own = visit(CLOUD, "/shop/are-you-human/")
        own.prefix = "/shop"
        self.assertEqual(make().check(own).status, 200)


class WatcherTests(Case):
    def test_hidden_files_are_remembered_until_somebody_passes(self):
        check = make()
        self.assertIsNotNone(check.check(visit(HOME, "/.env")))
        self.assertIsNotNone(check.check(visit(HOME, "/")))
        kept = check.watcher.kept_about(check.visitor(visit(HOME)))
        self.assertIn(f"scraper_check:watched:{HOME}", kept)
        self.assertNotIn(".env", str(kept))
        passing(check, HOME)
        self.assertIsNone(check.check(visit(HOME, "/other")))
        check.check(visit(HOME, "/.env"))
        self.assertIsNone(check.check(visit(HOME, "/third")))
        check.watcher.forget_about(check.visitor(visit(HOME)))
        self.assertFalse(list(check.watcher.kept_about(check.visitor(visit(HOME)))))

    def test_not_hidden_on_a_site_that_has_them(self):
        self.assertIsNone(make(not_hidden=["/wp-login.php"]).check(visit(HOME, "/WP-login.php")))

    def test_who_never_keeps_the_cookie(self):
        clock = Clock()
        check = make(visitor_cookie="visitor", clock=clock)
        for _ in range(6):
            self.assertIsNone(check.check(visit(HOME, "/a")))
        clock.now += 600
        self.assertIsNotNone(check.check(visit(HOME, "/a")))
        clock.now += 86400 * 31
        self.assertIsNone(check.check(visit(HOME, "/b", cookie="visitor=1")))

    def test_files_are_not_pages(self):
        check = make(static_paths=["/static/"])
        self.assertTrue(all(check.check(visit(HOME, f"/static/{i}.js")) is None for i in range(100)))
        self.assertIsNone(check.check(visit(HOME, "/")))

    def test_only_watch(self):
        told = []
        self.assertIsNone(make(only_watch=True, on_asked=lambda r, why: told.append(why)).check(visit(CLOUD)))
        self.assertEqual(told, ["cloud"])


class ForgedTests(Case):
    def test_headers(self):
        check = make()
        self.assertIsNotNone(check.check(visit(CLOUD, CF_Connecting_IP=GOOGLE)))
        twice = visit(HOME)
        twice.__init__("GET", "/", True, "127.0.0.1", [("X-Real-IP", GOOGLE), ("X-Real-IP", CLOUD), *BROWSER.items()])
        self.assertEqual(str(check.visitor(twice)), CLOUD)
        self.assertIsNotNone(check.check(visit(HOME, User_Agent="Mozilla/5.0 Chrome/" + "9" * 6000, Sec_Fetch_Mode=None)))

    def test_https_by_a_proxy_of_ours_only(self):
        check = make()
        self.assertTrue(check.is_https(visit(https=False, X_Forwarded_Proto="http, https")))
        far = visit(https=False, X_Forwarded_Proto="https")
        far.remote = CLOUD
        self.assertFalse(check.is_https(far))


class Broken:
    def add(self, *a):
        raise OSError("down")

    incr = get = set = delete = add


class BreakingTests(Case):
    """Whatever breaks, the visitor gets the page they came for."""

    def test_the_store(self):
        check = make(store=Broken())
        self.assertIsNone(check.check(visit(CLOUD)))
        self.assertEqual(passing(check).status, 303)

    def test_your_functions(self):
        def bad(*args):
            raise RuntimeError

        self.assertIsNone(make(signed_in=bad).check(visit(CLOUD)))
        self.assertIsNone(make(template=bad).check(visit(CLOUD)))
        self.assertIsNotNone(make(on_asked=bad).check(visit(CLOUD)))
        self.assertEqual(passing(make(on_passed=bad)).status, 303)
        self.assertEqual(make(template=bad).check(visit(CLOUD, HUMAN)).status, 303)

    def test_the_provider(self):
        def down(url, fields):
            raise OSError

        for ask in (down, lambda *a: {"success": False, "error-codes": ["invalid-input-secret"]}, lambda *a: "what?"):
            check = make()
            check._ask_provider = ask
            self.assertEqual(passing(check).status, 303)
        self.assertNotIn("8.20", str(provider.about(make().settings)))

    def test_the_lists(self):
        folder = self.folder()
        whole = Path(LISTS).read_bytes()
        for junk in (b"", b"ADDRLST1", whole[:-1], b"x" * 500, whole[:12] + b"[" * 200 + whole[212:]):
            (folder / "a.bin").write_bytes(junk)
            self.assertIsNone(make(lists_file=folder / "a.bin").check(visit(CLOUD)))
        (folder / "a.bin").write_bytes(whole)
        check = make(lists_file=folder / "a.bin")
        self.assertIsNotNone(check.check(visit(CLOUD)))
        (folder / "a.bin").write_bytes(whole[:-9])
        check.lists.look_again()
        self.assertIsNotNone(check.check(visit(CLOUD)))
        listsfile.save(folder / "a.bin", {"search": spans([GOOGLE])}, built=5)
        check.lists.look_again()
        self.assertIsNone(check.check(visit(CLOUD)))


class SettingsTests(Case):
    def test_mistakes_are_said_at_the_start(self):
        for wrong in ({"site_keys": "x"}, {"SITE_KEY": "x"}, {"exempt_paths": "/api/"}, {"exempt_paths": ["api"]}, {"allow_ips": ["1.2.3"]}, {"provider": "x"},
                      {"lists_on": ["x"]}, {"lists_off": ["Googlebot"]}, {"pages_a_minute": 0}, {"address_header": "HTTP_X_REAL_IP"}, {"store": object()},
                      {"signed_in": 5}, {"human_path": "/"}, {"extra_lists": {"x": {"group": "home", "url": "https://x.example"}}}):
            with self.assertRaises(SettingsError, msg=wrong):
                make(**wrong)
        self.assertNotIn("secret-key", repr(make().settings))


class StoreTests(Case):
    def stores(self):
        yield MemoryStore()
        try:
            import fakeredis
        except ImportError:
            return
        yield RedisStore(fakeredis.FakeRedis())

    def test_they_work_alike(self):
        for store in self.stores():
            self.assertTrue(store.add("a", "1", 60))
            self.assertFalse(store.add("a", "2", 60))
            self.assertEqual((store.get("a"), store.get("none")), ("1", None))
            self.assertEqual([store.incr("n", 60) for _ in range(3)], [1, 2, 3])
            store.set("a", "3", 60)
            store.delete("n")
            self.assertEqual((store.get("a"), store.get("n")), ("3", None))
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda _, s=store: s.incr("many", 60), range(400)))
            self.assertEqual(store.get("many"), "400")

    def test_memory_runs_out_and_stays_small(self):
        clock = Clock()
        store = MemoryStore(most=100, clock=clock)
        store.set("watched", "1", 86400 * 30)
        for i in range(1000):
            store.incr(f"k{i}", 60)
        self.assertEqual((len(store), store.get("watched")), (101, "1"))
        clock.now += 60
        self.assertIsNone(store.get("k999"))

    def test_the_whole_check_on_redis(self):
        try:
            import fakeredis
        except ImportError:
            self.skipTest("fakeredis isn't here")
        server = fakeredis.FakeServer()
        one, two = (make(store=RedisStore(fakeredis.FakeRedis(server=server)), pages_a_minute=3) for _ in range(2))
        self.assertIsNotNone(one.check(visit(HOME, "/.env")))
        self.assertIsNotNone(two.check(visit(HOME, "/")))

        async def both():
            return await two.acheck(visit(CLOUD)), await two.acheck(visit("8.20.99.1"))

        asked, let = asyncio.run(both())
        self.assertEqual((asked.status, let), (403, None))


class UpdatingTests(Case):
    def files(self, **changed):
        """Made-up downloads that are big enough to be believed."""
        def fetch(url):
            for part, text in changed.items():
                if part in url:
                    if isinstance(text, Exception):
                        raise text
                    return text
            if "country-ipv4" in url:
                return "16777216,1300000000,US\n"
            if "country-ipv6" in url:
                return "".join(f"{(0x2600 << 112) + (i << 66)},{(0x2600 << 112) + (i << 66) + 5},US\n" for i in range(10_500))
            if "asn-ipv4" in url:
                return "".join(f"{2_000_000_000 + i * 600},{2_000_000_000 + i * 600 + 255},1,Hetzner Online GmbH\n" for i in range(1100))
            return json.dumps({"prefixes": [{"ipv4Prefix": "66.249.64.0/27"}], "ipv6_prefixes": [], "regions": []}) if "json" in url else ""
        return fetch

    def updated(self, **changed):
        check = make(lists_file=self.folder() / "new" / "a.bin")
        check._fetch = self.files(**changed)
        check.update_lists(warn=lambda text: None)
        return check

    def test_a_good_one_is_used_at_once(self):
        check = self.updated()
        self.assertTrue(check.lists.ready())
        self.assertIsNone(check.check(visit(GOOGLE)))

    def test_refused(self):
        for changed in ({"googlebot": OSError("down")}, {"asn-ipv4": ""}, {"country-ipv4": "16777216,16777300,US\n"},
                        {"gptbot": json.dumps({"prefixes": [{"ipv4Prefix": "0.0.0.0/1"}]})}, {"bingbot": json.dumps({"prefixes": [{"ipv4Prefix": "5.0.0.0/7"}]})}):
            with self.assertRaises(updating.Refused, msg=changed):
                self.updated(**changed)
        self.updated(gptbot=OSError("down"))

    def test_only_https(self):
        for url in ("http://x.example/", "ftp://x.example/", "/etc/passwd"):
            with self.assertRaises(ValueError):
                updating.fetch(url)
        with self.assertRaises(ValueError):
            updating._OnlyHttps().redirect_request(None, None, 302, "", {}, "http://x.example/")

    def test_by_itself_and_one_at_a_time(self):
        path = self.folder() / "a.bin"
        check = make(lists_file=path, auto_update=True)
        slow, times = self.files(), []

        def fetch(url):
            times.append(url)
            return slow(url)

        check._fetch = fetch
        check.check(visit(CLOUD))
        for _ in range(100):
            if path.exists() and not path.with_suffix(".updating").exists():
                break
            time.sleep(0.05)
        self.assertEqual(len(times), len(set(times)))
        self.assertTrue(check.lists.ready())
        self.assertIsNone(updating.in_background(check.settings, lambda: self.fail("not old yet")))


class CommandTests(Case):
    def run_it(self, *args):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", out):
            return cli.main(["--lists-file", LISTS, *args]), out.getvalue()

    def test_them(self):
        with mock.patch.dict("os.environ", {"SCRAPER_CHECK_SITE_KEY": "a", "SCRAPER_CHECK_SECRET_KEY": "b"}):
            self.assertIn("yes: Rented server", self.run_it("explain", CLOUD)[1])
            self.assertIn("never: a search", self.run_it("explain", GOOGLE)[1])
            self.assertEqual(self.run_it("explain", "junk")[0], 1)
            self.assertIn("Nothing is kept", self.run_it("kept-about", HOME, "--delete")[1])
            self.assertEqual(self.run_it("report")[0], 0)
            self.assertEqual(self.run_it("--config", "nothing.json", "report")[0], 2)


class ServerTests(Case):
    """Over a real socket."""

    def serve(self, app):
        class Quiet(WSGIRequestHandler):
            def log_message(self, *args):
                pass

        server = make_server("127.0.0.1", 0, validator(app), handler_class=Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_wsgi(self):
        def site(environ, start_response):
            environ["wsgi.input"].read(int(environ.get("CONTENT_LENGTH") or 0))
            start_response("200 OK", [("Content-Type", "text/plain")])
            return iter([b"the ", b"page"])

        port = self.serve(ScraperCheckWSGI(site, make()))

        def ask(method, path, address, body=None, **headers):
            wire = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            wire.request(method, path, body, {**BROWSER, "X-Real-IP": address, **headers})
            answer = wire.getresponse()
            text = answer.read()
            wire.close()
            return answer, text

        self.assertEqual(ask("GET", "/", HOME)[1], b"the page")
        answer, text = ask("GET", "/caf%C3%A9?x=1", CLOUD)
        self.assertEqual(answer.status, 403)
        self.assertIn(b'value="/caf%C3%A9?x=1"', text)
        answer, _ = ask("POST", HUMAN, CLOUD, "cf-turnstile-response=good&next=/caf%25C3%25A9", **{"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((answer.status, answer.headers["Location"]), (303, "/caf%C3%A9"))
        self.assertEqual(ask("GET", "/", CLOUD, Cookie=answer.headers["Set-Cookie"].split(";")[0])[1], b"the page")
        self.assertEqual(ask("POST", "/form", CLOUD, "a=1")[1], b"the page")

    def test_asgi(self):
        async def site(scope, receive, send):
            if scope["type"] == "websocket":
                await send({"type": "websocket.accept"})
                return
            await send({"type": "http.response.start", "status": 200, "headers": []})
            for part in (b"one", b"two"):
                await send({"type": "http.response.body", "body": part, "more_body": part == b"one"})

        async def member(scope):
            return scope["path"] == "/member"

        app = asgi.ScraperCheckASGI(site, make(signed_in=member))

        async def ask(path, address, kind="http", method="GET", parts=(b"",)):
            sent, left = [], list(parts)
            headers = [(k.lower().encode(), v.encode()) for k, v in {**BROWSER, "X-Real-IP": address, "Content-Type": "application/x-www-form-urlencoded"}.items()]

            async def receive():
                return {"type": "http.request", "body": left.pop(0), "more_body": bool(left)}

            async def send(message):
                sent.append(message)

            await app({"type": kind, "method": method, "path": path, "query_string": b"", "headers": headers, "client": ("127.0.0.1", 5),
                       "scheme": "http"}, receive, send)
            return sent

        async def all_of_it():
            self.assertEqual(len(await ask("/", HOME)), 3)
            self.assertEqual((await ask("/", CLOUD))[0]["status"], 403)
            self.assertEqual((await ask("/member", CLOUD))[0]["status"], 200)
            self.assertEqual((await ask("/", CLOUD, "websocket"))[0]["type"], "websocket.accept")
            passed = await ask(HUMAN, CLOUD, method="POST", parts=(b"cf-turnstile-resp", b"onse=good&next=/x"))
            self.assertEqual(passed[0]["status"], 303)

        asyncio.run(all_of_it())
