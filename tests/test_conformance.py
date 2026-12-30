"""The cases every language's version answers alike. django-scraper-check gave the answers."""
import hashlib
import json

from scraper_check_core import Request, csp, names, networks, page, passes, sources, watch

from .helpers import CASES, LISTS, Case, make

DONE = set()


def settings_of(case):
    given = {**CASES["base_settings"], **case["settings"]}
    if given["lists_file"]:
        given["lists_file"] = LISTS
    return given


class ConformanceTests(Case):
    def cases(self, part):
        DONE.add(part)
        self.assertTrue(CASES[part])
        return CASES[part] if isinstance(CASES[part], list) else CASES[part].items()

    def test_who_is_asked(self):
        for case in self.cases("why"):
            asked = []
            check = make(**settings_of(case), signed_in=lambda native: native["signed_in"],
                         on_asked=lambda native, why, asked=asked: asked.append(why))
            for i, step in enumerate(case["steps"]):
                cookies = dict(step["cookies"])
                if step["pass"]:
                    text = f"v1.{hashlib.sha256(step['pass'].encode()).hexdigest()[:16]}.99999999999"
                    cookies[passes.COOKIE] = f"{text}.{passes._signature('secret-key', text)}"
                headers = {**step["headers"], "cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
                request = Request(step["method"], step["path"], step["https"], step["remote"], headers, native=step)
                with self.subTest(case["name"], step=i):
                    asked.clear()
                    answer = check.check(request)
                    self.assertEqual(asked[0] if asked else None, step["why"])
                    self.assertEqual(answer is not None, step["why"] is not None)

    def test_whose_address(self):
        for case in self.cases("visitor"):
            check = make(**{**settings_of(case), "address_header": case["address_header"]})
            found = check.visitor(Request("GET", "/", remote=case["remote"], headers=case["headers"]))
            self.assertEqual(found and str(found), case["visitor"], case)

    def test_reading_the_lists(self):
        for case in self.cases("reading"):
            found = sources.read(case["format"], case["text"], ["US"], names.Names())
            self.assertEqual({str(v): [[str(a), str(b)] for a, b in rows] for v, rows in found.items()}, case["spans"], case["format"])

    def test_the_small_ones(self):
        for path, hidden in self.cases("hidden"):
            self.assertEqual(watch.is_hidden(path), hidden, path)
        for text, local in self.cases("local"):
            self.assertEqual(networks.is_local(networks.parse(text)), local, text)
        for text, parsed in self.cases("parse"):
            found = networks.parse(text)
            self.assertEqual(found and str(found), parsed, text)
        for text, link in self.cases("contact"):
            self.assertEqual(page.contact_link(text), link, text)
        for case in self.cases("mostly_without"):
            self.assertEqual(watch.mostly_without(case["without"], case["kept"], case["seconds"]), case["program"], case)
        for case in self.cases("csp"):
            self.assertEqual(csp.with_check(csp.read(case["before"])), case["after"], case)
        for case in self.cases("pass"):
            self.assertEqual(passes.read(case["secret"], case["cookie"], case["now"]), case["id"], case)
        for text, path in self.cases("next"):
            self.assertEqual(page.next_path(text), path, text)
        for text, tag in self.cases("language"):
            self.assertEqual(page.language(text), tag, text)

    def test_names(self):
        for case in self.cases("names"):
            found = names.data.load("names") if case["names"] is None else json.loads(json.dumps(case["names"]))
            try:
                names.checked(found)
                ok = True
            except ValueError:
                ok = False
            self.assertEqual(ok, case["ok"], case["what"])

    @classmethod
    def tearDownClass(cls):
        left = set(CASES) - DONE - {"about", "base_settings"}
        if len(DONE) > 3 and left:
            raise AssertionError(f"cases nobody ran: {left}")
