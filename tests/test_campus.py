"""The campus-site crawler against fake sites (no network): WordPress, sitemap and link-following sites,
robots.txt, scope, change-only re-reads, and how the pages rank against the college's own.

Run:  .venv/bin/python -m tests.test_campus
"""

import asyncio
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from app import campus, config
from app.chat import office_for
from app.index import SearchIndex
from app.store import Store
from app.sync import Syncer
from app.wp import PoliteClient

BODY = "<p>" + "Registration opens in November for spring classes, and the add/drop deadline follows. " * 5 + "</p>"


def html(title, body, links=()):
    nav = "".join(f'<a href="{u}">{u}</a>' for u in links)
    return f"<html><head><title>{title} - The University of Utah</title></head><body><nav>{nav}</nav><main>{body}</main></body></html>"


class FakeCampus:
    def __init__(self):
        self.log = []
        self.sitemap_pages = {"/calendar/": ("2026-11-01", "Academic Calendar"), "/graduation/": ("2026-10-01", "Graduation"),
                              "/staff/grades/": ("2026-10-01", "Grade Entry for Faculty")}
        self.etag = {"/": "v1", "/apply/": "v1", "/apply/index.php": "v1", "/apply/deadlines/": "v1"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        u = urlparse(str(request.url))
        self.log.append(f"{u.hostname}{u.path}")
        host, path = u.hostname, u.path
        if path == "/robots.txt":
            rules = {"links.utah.edu": "User-agent: *\nDisallow: /private/\n",
                     "noai.utah.edu": "User-agent: ClaudeBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"}
            return httpx.Response(200, text=rules.get(host, "User-agent: *\nAllow: /\n"))
        if host == "wpsub.utah.edu" and path == "/wp-json/wp/v2/pages":  # WordPress, but its pages list misses the path
            return httpx.Response(200, json=[], headers={"X-WP-TotalPages": "1"})
        if host == "wpsub.utah.edu" and path == "/orientation/":
            return httpx.Response(200, html=html("Transfer Course Evaluations", BODY.replace("Registration", "Transfer credit")))
        if host == "wp.utah.edu" and path == "/wp-json/wp/v2/pages":
            q = parse_qs(u.query)
            items = [{"id": 1, "link": "https://wp.utah.edu/housing/", "title": {"rendered": "Housing &amp; Residential Education"},
                      "content": {"rendered": BODY.replace("Registration", "Housing applications")}, "modified": "2026-09-01T00:00:00"},
                     {"id": 2, "link": "https://wp.utah.edu/halls/", "title": {"rendered": "Residence Halls"},
                      "content": {"rendered": "[vc_row][/vc_row]"}, "modified": "2026-09-02T00:00:00"},
                     {"id": 3, "link": "https://wp.utah.edu/staff-only/", "title": {"rendered": "Staff Only"},
                      "content": {"rendered": BODY}, "modified": "2026-09-03T00:00:00"},
                     {"id": 4, "link": "https://wp.utah.edu/guide/", "title": {"rendered": "Guide"},
                      "content": {"rendered": ""}, "modified": "2026-09-04T00:00:00"}]
            return httpx.Response(200, json=items[:1] if q.get("per_page") == ["1"] else items, headers={"X-WP-TotalPages": "1"})
        if host == "wp.utah.edu" and path == "/halls/":  # a page-builder page: the API text is empty
            return httpx.Response(200, html=html("Residence Halls", BODY.replace("Registration", "Kahlert Village")))
        if host == "wp.utah.edu" and path == "/guide/":  # a page that redirects to a PDF
            return httpx.Response(200, content=b"%PDF-1.7\n" + b"\x00binary " * 100, headers={"content-type": "application/pdf"})
        if host == "sm.utah.edu" and path == "/sitemap.xml":
            urls = "".join(f"<url><loc>https://sm.utah.edu{p}</loc><lastmod>{m}</lastmod></url>"
                           for p, (m, _) in self.sitemap_pages.items())
            return httpx.Response(200, text=f"<urlset>{urls}</urlset>", headers={"content-type": "application/xml"})
        if host == "sm.utah.edu" and path in self.sitemap_pages:
            title = self.sitemap_pages[path][1]  # the calendar matches the ranking check's query better than the college page
            body = BODY + "<p>Registration deadline: add and drop in spring.</p>" if path == "/calendar/" else BODY.replace("Registration", title)
            return httpx.Response(200, html=html(title, body))
        if host == "links.utah.edu" and path in self.etag:
            if request.headers.get("if-none-match") == self.etag[path]:
                return httpx.Response(304)
            body = {"/": "<p>Welcome.</p>", "/apply/": BODY, "/apply/index.php": BODY,  # one page, two addresses
                    "/apply/deadlines/": BODY.replace("Registration", "Deadlines")}[path]
            links = {"/": ["/apply/", "/private/x/", "https://other.utah.edu/", "/apply/form.pdf", "/apply/?tags=fall",
                     "/apply/index.php"],
                     "/apply/": ["/apply/deadlines/", "/apply/#top"], "/apply/index.php": [], "/apply/deadlines/": ["/"]}[path]
            return httpx.Response(200, html=html(path, body, links), headers={"etag": self.etag[path]})
        if host == "noai.utah.edu":
            return httpx.Response(200, html=html("No AI", BODY))
        if host == "old.utah.edu":  # moved: every page redirects to the new address
            return httpx.Response(301, headers={"location": f"https://new.utah.edu{path}"})
        if host == "new.utah.edu" and path == "/":
            return httpx.Response(200, html=html("Moved Office", BODY.replace("Registration", "Moved office hours")))
        if host == "my.mech.utah.edu":  # its root redirects into a college site the site sync covers
            return httpx.Response(301, headers={"location": "https://www.price.utah.edu/"})
        if host == "www.price.utah.edu" and path == "/":
            return httpx.Response(200, html=html("Price College", BODY))
        return httpx.Response(404)


async def main():
    tmp = Path(tempfile.mkdtemp())
    config.RAW_DIR = tmp / "raw"
    fake = FakeCampus()
    campus.SITES.clear()
    campus.SITES.update({
        "wp.utah.edu": {"name": "Housing & Residential Education", "paths": ["/housing/", "/halls/", "/guide/"]},
        "sm.utah.edu": {"name": "Office of the Registrar", "paths": None},
        "links.utah.edu": {"name": "Admissions", "paths": None},
        "noai.utah.edu": {"name": "No AI", "paths": None},
        "old.utah.edu": {"name": "Moved Office", "paths": None},
        "my.mech.utah.edu": {"name": "Mech pages", "paths": None},
        "wpsub.utah.edu": {"name": "College of Science", "paths": ["/orientation/"]},
    })
    store = Store(tmp / "docs.json", tmp / "state.json")
    store.upsert({"key": "price:page:1", "site": "price", "id": 1, "type": "page", "url": "https://www.price.utah.edu/semester-guidelines/",
                  "title": "Semester Guidelines", "date": "", "modified": "2026-10-01", "text": BODY})
    lines = []
    syncer = Syncer(store, log=lines.append)
    syncer._client = PoliteClient(0, transport=httpx.MockTransport(fake.handler))

    assert campus.backend("newell.mech.utah.edu") == campus.backend("composites.mech.utah.edu") == "mech.utah.edu"
    assert campus.backend("registrar.utah.edu") == "registrar.utah.edu"
    assert not campus.in_scope("https://wp.utah.edu/staff-only/", "wp.utah.edu", ["/housing/"])
    assert not campus.in_scope("https://links.utah.edu/apply/form.pdf", "links.utah.edu", None)
    assert not campus.in_scope("https://links.utah.edu/news/?tags=fall&page=2", "links.utah.edu", None)
    assert campus.in_scope("https://links.utah.edu/?page_id=12", "links.utah.edu", None)
    dec = date(2026, 12, 9)
    assert campus.past_year("/tuition-and-fees/cost-of-attendance-2025-2026/", dec), "an ended academic year is an archive"
    assert campus.past_year("/scholarships/terms_2020_21/", dec) and not campus.past_year("/calendars/law-2026-2027.php", dec)
    assert not campus.past_year("/tuition-and-fees/cost-of-attendance-2025-2026/", date(2026, 6, 1)), "current until July"
    assert not campus.past_year("/news/2026-12-09-post/", dec), "a date is not an academic year"

    await syncer.sync_campus()
    urls = {d["url"] for k, d in store.docs.items() if k.startswith(campus.KEY)}
    assert urls == {"https://wp.utah.edu/housing/", "https://wp.utah.edu/halls/", "https://sm.utah.edu/calendar/",
                    "https://sm.utah.edu/graduation/", "https://sm.utah.edu/staff/grades/",
                    "https://links.utah.edu/apply/", "https://links.utah.edu/apply/deadlines/", "https://new.utah.edu/",
                    "https://wpsub.utah.edu/orientation/"}, sorted(urls)
    moved = next(d for d in store.docs.values() if d["url"] == "https://new.utah.edu/")
    assert moved["site"] == "old.utah.edu" and any("old.utah.edu has moved to new.utah.edu" in l for l in lines)
    assert any("my.mech.utah.edu: skipped" in l and "already indexes" in l for l in lines), lines
    halls = next(d for d in store.docs.values() if d["url"] == "https://wp.utah.edu/halls/")
    assert "Kahlert Village" in halls["text"] and halls["site"] == "wp.utah.edu" and halls["type"] == "page"
    assert halls["title"] == "Residence Halls"
    cal = next(d for d in store.docs.values() if d["url"] == "https://sm.utah.edu/calendar/")
    assert cal["title"] == "Academic Calendar" and cal["modified"] == "2026-11-01", cal
    assert not any("private" in u or "other.utah.edu" in u for u in fake.log), "robots.txt and other hosts are respected"
    assert any("noai.utah.edu: skipped" in l and "AI crawlers" in l for l in lines), lines
    assert not any(u.startswith("noai.utah.edu/") and u != "noai.utah.edu/robots.txt" for u in fake.log)
    print("✓ WordPress, sitemap and link-following sites read; scope, robots.txt and AI opt-outs respected")
    print("  a moved site is read at its new address; one that redirects into a college site is skipped")
    print("  a WordPress site whose pages list misses the paths is read by its links; ?query archive pages are not")
    assert "%PDF" not in campus.CampusSync(syncer.client).load("wp.utah.edu")["pages"]["https://wp.utah.edu/guide/"]["text"]
    print("  the welcome page (too little text), a page that turns out to be a PDF and out-of-scope pages are left out")

    hits = [h["url"] for h in SearchIndex(store.docs).search("registration add drop deadline spring", k=10)]
    assert hits.index("https://www.price.utah.edu/semester-guidelines/") < hits.index("https://sm.utah.edu/calendar/"), hits
    assert office_for("sm.utah.edu") == "the Office of the Registrar (sm.utah.edu)"
    assert office_for("price") == config.SITES["price"]["office"]
    print("✓ the college's page ranks first even when a campus page matches more words; old campus pages name their own office")

    fake.log.clear()
    del fake.sitemap_pages["/graduation/"]
    fake.etag["/apply/deadlines/"] = "v2"
    await syncer.sync_campus(["sm.utah.edu", "links.utah.edu"])
    sm_pages = [u for u in fake.log if u.startswith("sm.utah.edu/") and u not in ("sm.utah.edu/robots.txt", "sm.utah.edu/sitemap.xml")]
    assert sm_pages == ["sm.utah.edu/", "sm.utah.edu/wp-json/wp/v2/pages"], f"unchanged lastmod: no page requests ({sm_pages})"
    assert "https://sm.utah.edu/graduation/" not in {d["url"] for d in store.docs.values()}
    assert "https://wp.utah.edu/housing/" in {d["url"] for d in store.docs.values()}, "sites not re-read keep their pages"
    print("✓ re-read: unchanged sitemap pages cost nothing, removed pages drop out, other sites untouched")

    store.docs.clear()
    fake.log.clear()
    await syncer.sync_campus(offline=True)
    assert not fake.log and len([k for k in store.docs if k.startswith(campus.KEY)]) == 8
    campus.SITES["wp.utah.edu"]["paths"] = ["/housing/"]
    await syncer.sync_campus(offline=True)
    assert not fake.log and "https://wp.utah.edu/halls/" not in {d["url"] for d in store.docs.values()}
    print("✓ --offline rebuilds the documents from data/raw/campus/ with no requests, and applies narrowed paths")
    await syncer._client.aclose()
    print("All campus checks passed.")


if __name__ == "__main__":
    asyncio.run(main())
