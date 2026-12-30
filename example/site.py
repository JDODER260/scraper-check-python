"""A tiny site with the check around it. python example/site.py, then open http://localhost:8000/

The address lists are downloaded first, which takes about half a minute. The keys are Turnstile's own for
testing: they always pass. There is no proxy here and you are on this computer, so you aren't asked. See the
check itself at http://localhost:8000/are-you-human/
"""
import logging
from wsgiref.simple_server import make_server

from scraper_check_core import ScraperCheck
from scraper_check_core.wsgi import ScraperCheckWSGI

logging.basicConfig(level=logging.INFO)


def site(environ, start_response):
    start_response("200 OK", [("Content-Type", "text/plain; charset=utf-8")])
    return [b"The page you came for."]


check = ScraperCheck(site_key="1x00000000000000000000AA", secret_key="1x0000000000000000000000000000000AA",
                     lists_file="addresses.bin", auto_update=True, contact="help@example.com")

if __name__ == "__main__":
    make_server("127.0.0.1", 8000, ScraperCheckWSGI(site, check)).serve_forever()
