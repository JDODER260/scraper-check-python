# scraper-check

An **"Are you human?" page for the visitors who look like scrapers and AI crawlers**, and only for them. For any Python site.

Most people never see it. A visitor who does ticks a box once and isn't asked again for 12 hours. **No address is ever blocked**:
everybody gets the check instead, so a real person behind a VPN can go on.

**Pick the one for your framework:**

| | |
| --- | --- |
| Flask | [flask-scraper-check](https://github.com/JDODER260/flask-scraper-check) |
| FastAPI, Starlette | [fastapi-scraper-check](https://github.com/JDODER260/fastapi-scraper-check) |
| Django | [django-scraper-check](https://github.com/JDODER260/django-scraper-check), which also learns from your own visits |
| Anything else that speaks WSGI or ASGI | this one, as below |

## Set it up

```
pip install scraper-check
```

1. Make two free keys for your site at [Cloudflare Turnstile](https://www.cloudflare.com/products/turnstile/) (or hCaptcha, or reCAPTCHA v2).
   Your site doesn't have to be behind Cloudflare.
2. Put the check around your site:

```python
from scraper_check_core import ScraperCheck
from scraper_check_core.wsgi import ScraperCheckWSGI      # or: from scraper_check_core.asgi import ScraperCheckASGI

check = ScraperCheck(
    site_key="...",
    secret_key="...",                          # better: SCRAPER_CHECK_SITE_KEY and SCRAPER_CHECK_SECRET_KEY in the environment
    lists_file="/var/lib/mysite/addresses.bin",
    address_header="X-Real-IP",                # what your own proxy writes the visitor's address in. "" without a proxy
    exempt_paths=["/api/", "/webhooks/"],      # what programs are meant to use
    static_paths=["/static/"],                 # your pictures, scripts and styles
)
application = ScraperCheckWSGI(application, check)
```

3. Download the address lists, now and every week (cron), or set `auto_update=True` and the site does it by itself:

```
scraper-check --lists-file /var/lib/mysite/addresses.bin update-lists
```

Until there are keys and lists, nobody is asked anything.

**An API isn't a page.** Programs are supposed to use it, so put it in `exempt_paths`, or they get the check.

## Who is asked

Programs that say they are scrapers, addresses of known scrapers, rented servers, VPNs and Tor, browsers that don't send what a real one always
sends, whoever asks for hidden files like `/.env`, and anybody who opens more than 60 different pages in a minute.

**Never asked:** people who are signed in (tell it how, with `signed_in`), whoever passed, the real crawlers of Google, Bing, Apple and DuckDuckGo,
uptime monitors, your own server, and anything but opening a page. When something breaks (the store, the lists, the provider), the visitor gets through.

## Settings

| Setting | Left out | |
| --- | --- | --- |
| `enabled` | `True` | |
| `provider` | `"turnstile"` | or `"hcaptcha"`, `"recaptcha"` |
| `site_key`, `secret_key` | | from the provider |
| `lists_file` | | where the address lists are kept |
| `auto_update`, `update_days` | `False`, `7` | the running site downloads new lists by itself |
| `update_names` | `False` | also download the newest names of scrapers |
| `lists_on`, `lists_off`, `extra_lists` | | [which lists](https://jdoder260.github.io/django-scraper-check/lists/), by name |
| `address_header` | `""` | `"X-Real-IP"` or `"X-Forwarded-For"`, if your own proxy sets it |
| `trusted_proxies` | `[]` | proxies of yours with public addresses |
| `behind_cloudflare` | `True` | `False` if Cloudflare isn't in front of your site |
| `only_watch` | `False` | count who would be asked, ask nobody. A good way to start |
| `ask_abroad`, `home_countries` | `False`, `["US"]` | also ask everybody from elsewhere |
| `allow_ips`, `ask_ips` | `[]` | never asked, always asked |
| `allow_names`, `ask_names` | `[]` | the same by a piece of the browser's name |
| `exempt_paths`, `static_paths` | `[]` | beginnings of addresses that are never asked: an API, files |
| `not_hidden` | `[]` | beginnings of addresses not to take for hidden files, like `/wp-login.php` |
| `visitor_cookie` | `""` | a cookie every visitor of yours gets: who never keeps it is a program |
| `ask_straight_to` | `[]` | pages where a visitor from nowhere, with no cookie, is asked at once |
| `pages_a_minute`, `pages_an_hour` | `60`, `600` | different pages before being asked |
| `pass_hours`, `keep_days` | `12`, `30` | how long a pass lasts, and how long an address stays watched |
| `contact` | `""` | an email address, phone number or page, for who can't do the check. **Set it** |
| `human_path` | `"/are-you-human/"` | the check's own address |
| `store` | memory | `"redis://..."` or `RedisStore(client)` |
| `signed_in` | | a function: the request in, `True` for people who are never asked |
| `on_asked`, `on_passed` | | functions called with the request and the reason |
| `template` | | a function that draws your own page from a `Page` (escape what you put in it) |

A mistake in the settings is an error when the site starts, with words that say what is wrong.

**More than one worker process?** Each counts for itself, so with three the page limits are about three times as high. To share:
`pip install "scraper-check[redis]"` and `store="redis://localhost/0"`.

**Behind nginx**, set the header yourself, so a visitor can't: `proxy_set_header X-Real-IP $remote_addr;`

**A Content-Security-Policy** must let the check's box in, on the check page only: `check.csp(policy)` gives you the changed header.

## Is it working?

```
scraper-check --config scraper-check.json explain 203.0.113.9     would this address be asked, and why?
scraper-check --config scraper-check.json report                  who was asked, day by day (needs Redis)
scraper-check --config scraper-check.json kept-about 203.0.113.9  what is kept about somebody, --delete takes it away
```

## Good to know

* Your server sends nothing about your visitors to anybody. Only who is asked meets the provider, who then sees their address and browser.
* It keeps no log of visits. It counts pages for an hour, and keeps the addresses it caught for `keep_days`. Say so in your
  [privacy policy](https://jdoder260.github.io/django-scraper-check/legal/).
* The package contains no address lists. Your server downloads them from the people who make them, [on their terms](https://jdoder260.github.io/django-scraper-check/lists/).
* It has no other packages in it. Python 3.9 or newer.
* **Not in this version**, but in the one for Django: learning from your own visits, and admin pages.
* A scraper that runs a real browser on a home connection and reads slowly gets in. This makes copying a whole site slow and dear, not impossible.

## For a framework of your own

`ScraperCheck.check(Request(...))` gives an `Answer` to send, or `None` for "go on". `acheck` is the same for async. `wsgi.py` and `asgi.py`
are thirty lines each and show how.

It gives the same answers as django-scraper-check: `tests/conformance.json` holds that library's own, and every test run compares with them.

## Use at your own risk

This comes as it is, with no warranty. You are responsible for your own site and for keeping to the laws that apply to it. As far as the law allows, the
authors aren't liable for anything that comes from using it. [The whole notice](https://github.com/JDODER260/scraper-check-python/blob/main/DISCLAIMER.md).

[MIT](https://github.com/JDODER260/scraper-check-python/blob/main/LICENSE). This project has nothing to do with Cloudflare, hCaptcha, Google or any other company named here.
