"""Campus sites the college's pages send students to: offices such as the Registrar and Housing, and labs and
centers on engineering addresses. Each is read whole or only under listed paths. See docs/ARCHITECTURE.md,
"Campus sites".

    python -m app.sync campus                              # every site in SITES
    python -m app.sync campus --site registrar.utah.edu    # just these
"""

import asyncio
import hashlib
import json
import re
import time
import urllib.robotparser
from datetime import date
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from . import config
from .documents import CAMPUS_PAGES
from .extract import rendered_page, rest_content_to_text
from .store import doc_key, write_atomic
from .wp import Blocked, PoliteClient, fetch_all, parse_wp_json

KEY = "campus-site"  # document keys start with this; a document's `site` is its host
# host -> {"name": the site's own name, "paths": URL path prefixes to keep, or None for the whole site}
SITES: dict[str, dict] = {  # chosen December 2026 (ARCHITECTURE.md, "Campus sites")
    # Offices students ask about most
    "admissions.utah.edu": {"name": "Utah Admissions", "paths": None},
    "advising.utah.edu": {"name": "Undergraduate Academic Advising", "paths": None},
    "apartments.utah.edu": {"name": "Sunnyside Apartments", "paths": None},
    "bursar.utah.edu": {"name": "Office of the Bursar", "paths": None},
    "cade.utah.edu": {"name": "CADE and the PCE IT Support Group", "paths": None},
    "careers.utah.edu": {"name": "U Career Success", "paths": None},
    "financialaid.utah.edu": {"name": "University Office of Scholarships & Financial Aid", "paths": None},
    "gradschool.utah.edu": {"name": "The Graduate School",
                           "paths": ["/graduate-catalog/", "/thesis/", "/funding/", "/current-students/"]},
    "isss.utah.edu": {"name": "International Student & Scholar Services", "paths": None},
    "learningcenter.utah.edu": {"name": "Learning Center", "paths": None},
    "orientation.utah.edu": {"name": "The Office of Orientation and Transition", "paths": None},
    "our.utah.edu": {"name": "Office of Undergraduate Research", "paths": None},
    "registrar.utah.edu": {"name": "Office of the Registrar", "paths": None},
    "requirements.utah.edu": {"name": "Undergraduate Degree Requirements", "paths": None},
    "robotics.coe.utah.edu": {"name": "University of Utah Robotics Center", "paths": None},
    "us.utah.edu": {"name": "Office of Undergraduate Studies", "paths": None},
    "www.ce.utah.edu": {"name": "B.S. Computer Engineering", "paths": None},
    "www.honors.utah.edu": {"name": "Honors College", "paths": None},
    "www.housing.utah.edu": {"name": "Housing & Dining Programs", "paths": None},
    # Student services, research institutes and centers
    "campusrec.utah.edu": {"name": "Campus Recreation Services", "paths": None},
    "commencement.utah.edu": {"name": "Commencement Ceremonies", "paths": None},
    "commuterservices.utah.edu": {"name": "Commuter Services", "paths": None},
    "composites.mech.utah.edu": {"name": "Utah Composites Laboratory", "paths": None},
    "counselingcenter.utah.edu": {"name": "University Counseling Center", "paths": None},
    "deanofstudents.utah.edu": {"name": "The Office of the Dean of Students", "paths": None},
    "degreeaudit.utah.edu": {"name": "Degree Audit", "paths": None},
    "disability.utah.edu": {"name": "Center for Disability & Access", "paths": None},
    "entrepreneurship.coe.utah.edu": {"name": "Engineering Entrepreneurship Certificate", "paths": None},
    "epic.utah.edu": {"name": "U-EPIC", "paths": None},
    "financialwellness.utah.edu": {"name": "Financial Wellness Center", "paths": None},
    "games.utah.edu": {"name": "Utah Games", "paths": None},
    "housingoptions.utah.edu": {"name": "Housing Options", "paths": None},
    "lassonde.utah.edu": {"name": "Lassonde Entrepreneur Institute", "paths": None},
    "learningabroad.utah.edu": {"name": "Learning Abroad", "paths": None},
    "lib.utah.edu": {"name": "J. Willard Marriott Library", "paths": ["/services/", "/spaces/", "/info/"]},
    "nationallycompetitivescholarships.utah.edu": {"name": "Office of Nationally Competitive Scholarships",
                                                  "paths": None},
    "neurorobotics.ece.utah.edu": {"name": "Utah NeuroRobotics Lab", "paths": None},
    "online.utah.edu": {"name": "UOnline",
                       "paths": ["/graduate-programs/", "/certificates/secure-computing-certificate/", "/current-student-resources/"]},
    "publicsafety.utah.edu": {"name": "University Department of Public Safety", "paths": None},
    "regulations.utah.edu": {"name": "University Regulations Office", "paths": ["/academics/"]},
    "safeu.utah.edu": {"name": "#SAFEU", "paths": None},
    "scholarshipsupporthub.utah.edu": {"name": "Student Affairs Scholarship Support Hub", "paths": None},
    "sci.utah.edu": {"name": "Scientific Computing and Imaging Institute", "paths": None},
    "shop.mech.utah.edu": {"name": "Machine Shop", "paths": None},
    "software.utah.edu": {"name": "Office of Software Licensing", "paths": None},
    "studentaffairs.utah.edu": {"name": "Student Affairs", "paths": None},
    "studenthealth.utah.edu": {"name": "Student Health Center", "paths": None},
    "systems.utah.edu": {"name": "Systems, Industrial, and Management Engineering", "paths": None},
    "treu.cs.utah.edu": {"name": "REU Site: Trust and Reproducibility of Intelligent Computation at Utah",
                        "paths": None},
    "trio.utah.edu": {"name": "TRIO Programs", "paths": None},
    "ucard.utah.edu": {"name": "UCard Services", "paths": None},
    "usr.coe.utah.edu": {"name": "Utah Student Robotics", "paths": None},
    "veterans.utah.edu": {"name": "Veterans Support Center", "paths": None},
    "wellness.utah.edu": {"name": "Center for Campus Wellness", "paths": None},
    "writingcenter.utah.edu": {"name": "University Writing Center", "paths": None},
    "www.energy.utah.edu": {"name": "Utah Center for Renewables, Efficiency, and Workforce (U-CREW)", "paths": None},
    "www.flux.utah.edu": {"name": "Flux Research Group", "paths": None},
    "www.math.utah.edu": {"name": "Department of Mathematics", "paths": ["/undergraduate/", "/tcef/"]},
    "www.nanofab.utah.edu": {"name": "Utah Nanofab", "paths": None},
    "www.physics.utah.edu": {"name": "Department of Physics & Astronomy", "paths": ["/undergraduate-program/"]},
    "www.union.utah.edu": {"name": "A. Ray Olpin Student Union", "paths": None},
    "www.utah.edu": {"name": "The University of Utah", "paths": ["/future-students/", "/students/"]},
    # Labs, research groups and single sections of other colleges' sites
    "advancedenergy.mech.utah.edu": {"name": "Advanced Energy Innovations Lab", "paths": None},
    "aips.mech.utah.edu": {"name": "Utah Lab of Artificial Intelligence Powered Systems", "paths": None},
    "airu.coe.utah.edu": {"name": "AIRU", "paths": None},
    "arch.cs.utah.edu": {"name": "Utah Arch Research Group", "paths": None},
    "asiacampus.utah.edu": {"name": "University of Utah Asia Campus",
                           "paths": ["/undergraduate-degree-programs/", "/apply/"]},
    "bio.mech.utah.edu": {"name": "Computational Biomechanics Group", "paths": None},
    "bioinspired.mech.utah.edu": {"name": "Bioinspired Science and Engineering", "paths": None},
    "biomems.mech.utah.edu": {"name": "Biomedical Micro-Nano Systems Lab", "paths": None},
    "biomintech.mech.utah.edu": {"name": "The BioMINTech Lab", "paths": None},
    "box.utah.edu": {"name": "UBox", "paths": None},
    "chang.mech.utah.edu": {"name": "Wearable NEMS Lab", "paths": None},
    "childcare.utah.edu": {"name": "Student Parent Support Center", "paths": None},
    "cni.bme.utah.edu": {"name": "Center for Neural Interfaces", "paths": None},
    "cte.utah.edu": {"name": "Center for Teaching Excellence", "paths": ["/services/courses/"]},
    "ctop.cs.utah.edu": {"name": "Compiler Technology to Optimize Performance", "paths": None},
    "culture.utah.edu": {"name": "Center for Community & Cultural Engagement", "paths": None},
    "cvrti.utah.edu": {"name": "Nora Eccles Harrison Cardiovascular Research & Training Institute", "paths": None},
    "datascience.utah.edu": {"name": "Utah Center for Data Science", "paths": None},
    "davoodilab.mech.utah.edu": {"name": "Davoodi Lab", "paths": None},
    "eccles.utah.edu": {"name": "David Eccles School of Business",
                       "paths": ["/fintech/", "/lassondex/", "/programs/undergraduate/admissions/declare-minor/", "/programs/mba/full-time-mba/concentrations/"]},
    "eco.ece.utah.edu": {"name": "Energy Control and Optimization Lab", "paths": None},
    "education.research.utah.edu": {"name": "Office of Research Education", "paths": None},
    "egi.utah.edu": {"name": "Energy & Geoscience Institute", "paths": None},
    "emsal.nanofab.utah.edu": {"name": "Electron Microscopy and Surface Analysis Lab", "paths": None},
    "finearts.utah.edu": {"name": "University of Utah College of Fine Arts", "paths": ["/arts-pass"]},
    "fintech.utah.edu": {"name": "FINTECH CENTER", "paths": None},
    "google.utah.edu": {"name": "Google Workspace", "paths": None},
    "graphics.cs.utah.edu": {"name": "Utah Graphics Lab", "paths": None},
    "hcharlab.mech.utah.edu": {"name": "Human-Centered Haptics and Robotics Lab", "paths": None},
    "hfu.mech.utah.edu": {"name": "Fluids & Biomechanics Lab", "paths": None},
    "hgnlab.mech.utah.edu": {"name": "HGN Lab for Bionic Engineering", "paths": None},
    "hr.utah.edu": {"name": "Human Resource Management", "paths": ["/payroll/"]},
    "jobs.utah.edu": {"name": "Student Jobs at the U", "paths": ["/student-jobs/"]},
    "hrelab.mech.utah.edu": {"name": "Human-Robot Empowerment Lab", "paths": None},
    "iss.mech.utah.edu": {"name": "Integrated Self-Powered Sensing Lab", "paths": None},
    "it.utah.edu": {"name": "University Technology Services", "paths": ["/help/"]},
    "itphysics.mech.utah.edu": {"name": "Interfacial & Transport Physics (IT Physics) Lab", "paths": None},
    "kingstedt.mech.utah.edu": {"name": "High Strain-Rate Mechanics of Materials Lab", "paths": None},
    "kpark.mech.utah.edu": {"name": "Utah Nanoscale Thermal Transport (NT2) Lab", "paths": None},
    "kuntz.cs.utah.edu": {"name": "Kuntz Lab", "paths": None},
    "lcas.ece.utah.edu": {"name": "LCAS Laboratory (Integrated Circuits & Systems Lab)", "paths": None},
    "lenzfammlab.mech.utah.edu": {"name": "Foot & Ankle Mechanics and Morphology Laboratory", "paths": None},
    "loam.mech.utah.edu": {"name": "LoAM: Lab of Advanced Manufacturing", "paths": None},
    "mems.utah.edu": {"name": "State of Utah Center of Excellence for Biomedical Microfluidics", "paths": None},
    "mmm.mech.utah.edu": {"name": "Multiscale Mechanics & Materials Laboratory", "paths": None},
    "mmrobotics.mech.utah.edu": {"name": "Magnetic & Medical Robotics Laboratory", "paths": None},
    "mobl.mech.utah.edu": {"name": "Movement Bioengineering Lab", "paths": None},
    "multimateriallab.che.utah.edu": {"name": "Multimaterial Lab", "paths": None},
    "my.ece.utah.edu": {"name": "my.ece.utah.edu", "paths": ["/~blair/", "/~simpson/", "/~rchen/"]},
    "my.eng.utah.edu": {"name": "my.eng.utah.edu",
                       "paths": ["/~sparks/", "/~bedrov/", "/~lzang/", "/~fliu/", "/~u6007330/"]},
    "my.mech.utah.edu": {"name": "my.mech.utah.edu", "paths": ["/~pardyjak/"]},
    "nanoenergy.mse.utah.edu": {"name": "NanoEnergy Lab", "paths": None},
    "newell.mech.utah.edu": {"name": "Integrated Multi-Physics Lab", "paths": None},
    "nmrl.mse.utah.edu": {"name": "NMRL", "paths": None},
    "nobl.mech.utah.edu": {"name": "Neuroergonomics & Occupational Biomechanics Laboratory", "paths": None},
    "nter.mech.utah.edu": {"name": "Numerical Turbulence, Energy, and Reactions group", "paths": None},
    "oeo.utah.edu": {"name": "Office of Equal Opportunity and Title IX", "paths": None},
    "parker.mech.utah.edu": {"name": "Dynamics and Vibrations Lab", "paths": None},
    "pedel.cs.utah.edu": {"name": "PeDEL", "paths": None},
    "pedtrauma.mech.utah.edu": {"name": "Utah Head Trauma Lab", "paths": None},
    "powder.metallurgy.utah.edu": {"name": "Powder Research Lab", "paths": None},
    "prognosis.mech.utah.edu": {"name": "Materials Prognosis from Integrated Modeling & Experiment (M') Lab",
                               "paths": None},
    "rai.utah.edu": {"name": "One-U Responsible AI Initiative", "paths": ["/opportunities/", "/hackathon/"]},
    "resilience.utah.edu": {"name": "U.S.-Canada Center on Climate-Resilient Western Interconnected Grid",
                           "paths": None},
    "robot-learning.cs.utah.edu": {"name": "Utah Learning Lab for Manipulation Autonomy (LL4MA Lab)", "paths": None},
    "scarpulla.ece.utah.edu": {"name": "Scarpulla Research Group", "paths": None},
    "science.utah.edu": {"name": "College of Science", "paths": ["/orientation/transfer-course-evaluations/"]},
    "sexualassault.utah.edu": {"name": "Sexual Assault Awareness & Response Support", "paths": None},
    "srl.ece.utah.edu": {"name": "Sanchez Research Lab", "paths": None},
    "support.cs.utah.edu": {"name": "Kahlert School of Computing IT Support", "paths": None},
    "ta.cs.utah.edu": {"name": "TA Application Portal", "paths": ["/Home/FAQ"]},
    "technologylicensing.utah.edu": {"name": "Technology Licensing Office",
                                    "paths": ["/inventors/", "/programs/", "/energy-accelerator"]},
    "trace.mech.utah.edu": {"name": "TRACE Lab", "paths": None},
    "usmart.ece.utah.edu": {"name": "U-Smart: Utah Smart Energy Lab", "paths": None},
    "uwrl.mech.utah.edu": {"name": "Utah Wearable Robotics (UWR) Laboratory", "paths": None},
    "vesselmechanics.mech.utah.edu": {"name": "Laboratory of Head Injury and Vessel Biomechanics", "paths": None},
    "w.mech.utah.edu": {"name": "Utah Waves & Architected Materials", "paths": None},
    "wilkescenter.utah.edu": {"name": "The Wilkes Center for Climate Science & Policy",
                             "paths": ["/student-innovation-prize/", "/hack/"]},
    "www.asuu.utah.edu": {"name": "ASUU - Associated Students of the University of Utah", "paths": None},
    "www.csme.utah.edu": {"name": "Center for Science and Mathematics Education", "paths": None},
    "scf.utah.edu": {"name": "Student Course Feedback", "paths": None},
    "www.chemistry.utah.edu": {"name": "Department of Chemistry", "paths": ["/undergraduate-program/"]},
    "www.ehs.utah.edu": {"name": "Environmental Health and Safety", "paths": None},
    "www.hinckley.utah.edu": {"name": "The Hinckley Institute", "paths": ["/internships"]},
    "www.msd.utah.edu": {"name": "Master of Software Development", "paths": None},
    "www.roboutes.utah.edu": {"name": "RoboUtes", "paths": None},
    "yoon.ece.utah.edu": {"name": "NanoEngineering for Energy - Yoon Research Group", "paths": None},
}
MAX_PAGES = 600  # per site
MIN_CHARS = 200  # less text than this is a menu, a redirect or an empty shell
SKIP_PATH = re.compile(r"\.(pdf|jpe?g|png|gif|svg|webp|zip|docx?|xlsx?|pptx?|mp[34]|ics|xml|txt|css|js)$"
                       r"|/wp-(admin|login|json)|/feed/?$|/(tag|author|category)/", re.I)
# A query string is nearly always a filter, archive page, calendar pop-up or edit link: hundreds of near-copies.
# WordPress sites without pretty addresses are the exception (?page_id=12).
KEEP_QUERY = re.compile(r"^(page_id|p)=\d+$")
YEARS_RE = re.compile(r"(?<!\d)(20\d\d)[-_](?:20)?(\d\d)(?!\d)")  # an academic year: 2024-2025, 2024-25, 2020_21
AI_AGENTS = ("ClaudeBot", "anthropic-ai", "Claude-Web", "GPTBot")
WP_FIELDS = "id,link,title,content,modified,type"


def backend(host: str) -> str:
    """Labs like newell.mech.utah.edu usually share their department's server: one crawl at a time per server."""
    parts = host.split(".")
    return ".".join(parts[-3:]) if len(parts) > 3 else host


def in_scope(url: str, host: str, paths: list[str] | None) -> bool:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or (u.hostname or "").lower() != host:
        return False
    if SKIP_PATH.search(u.path) or (u.query and not KEEP_QUERY.match(u.query)) or past_year(u.path):
        return False
    return not paths or any(u.path.startswith(p) for p in paths)


def past_year(path: str, today: date | None = None) -> bool:
    """An address for an academic year that has ended, like Financial Aid's cost-of-attendance-2024-2025 or
    scholarship terms_2020_21: archives whose figures read as current."""
    today = today or date.today()
    current_end = today.year + (today.month >= 7)  # the academic year ends in spring
    for start, end in YEARS_RE.findall(path):
        if int(end) == (int(start) + 1) % 100 and int(start) + 1 < current_end:
            return True
    return False


def clean_url(url: str) -> str:
    url = urldefrag(url)[0]
    return url.replace("http://", "https://", 1)


def page_title(title: str, host: str) -> str:
    title = re.sub(r"\s*[|–-]\s*(The )?University of Utah\s*$", "", " ".join(title.replace("\xad", "").split()))
    return title or host


class CampusSync:
    """data/raw/campus/<host>.json: {"how": wordpress | sitemap | links, "checked": time,
    "pages": {url: {title, text, modified, etag, last_modified, links}}}."""

    def __init__(self, client: PoliteClient, log=None, sites: dict | None = None):
        self.client, self.log = client, log or (lambda m: None)
        self.sites = SITES if sites is None else sites
        self.dir = config.RAW_DIR / "campus"

    def load(self, host: str) -> dict:
        try:
            return json.loads((self.dir / f"{host}.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    # ---- one site -------------------------------------------------------------------------------

    async def sync_site(self, key: str) -> int:
        """Re-reads a site, fetching only pages that are new or changed. Returns how many changed or left."""
        paths = self.sites[key].get("paths")
        rp = await self._robots(f"https://{key}")
        host = await self._moved_to(key, paths)
        base = f"https://{host}"
        if host != key:
            rp = await self._robots(base)
        keep = lambda url: in_scope(url, host, paths) and rp.can_fetch(config.USER_AGENT, url)  # noqa: E731
        state = self.load(key)
        old = state.get("pages", {})
        pages = {}
        if await self._is_wordpress(base):
            how, pages = "wordpress", await self._wordpress(base, keep, old)
        if not pages:  # not WordPress, or its pages list misses the paths (a multisite subsite, custom post types)
            listed = await self._sitemap(base, rp, keep)
            if listed:
                how, pages = "sitemap", await self._fetch_listed(host, listed, old)
            else:
                how, pages = "links", await self._follow_links(host, base, paths, keep, old)
        changed = sum(1 for u, p in pages.items() if old.get(u, {}).get("text") != p["text"])
        changed += sum(1 for u in old if u not in pages)
        write_atomic(self.dir / f"{key}.json", {"how": how, "host": host, "checked": time.time(), "pages": pages})
        kept = sum(1 for p in pages.values() if len(p["text"]) >= MIN_CHARS)
        self.log(f"[campus] {key}: {kept} pages indexed ({how}), {changed} new, changed or gone")
        return changed

    async def _moved_to(self, key: str, paths) -> str:
        """The host a site's pages are really on, when its address redirects (housing.utah.edu ->
        www.housing.utah.edu). Checked on the first listed path, since some sites redirect only their root."""
        try:
            resp = await self.client.get(f"https://{key}{(paths or ['/'])[0]}", retries=1)
        except (httpx.HTTPError, Blocked):
            return key
        host = (urlparse(str(resp.url)).hostname or key).lower()
        if host == key or not host.endswith(".utah.edu"):
            return key
        college = {(urlparse(s["base"]).hostname or "").lower() for s in config.SITES.values()}
        if host in college:
            raise Blocked(f"{key} redirects to {host}, which the site sync already indexes")
        self.log(f"[campus] {key} has moved to {host}; reading it there (update its SITES key)")
        return host

    async def _robots(self, base: str) -> urllib.robotparser.RobotFileParser:
        rp = urllib.robotparser.RobotFileParser()
        try:
            resp = await self.client.get(f"{base}/robots.txt", retries=1)
            lines = resp.text.splitlines() if "text/plain" in resp.headers.get("content-type", "") else []
        except httpx.HTTPStatusError:  # no robots.txt: everything is allowed
            lines = []
        rp.parse(lines)
        if not rp.can_fetch(config.USER_AGENT, f"{base}/"):
            raise Blocked(f"robots.txt on {base} disallows this crawler")
        blocked = [a for a in AI_AGENTS if lines and not rp.can_fetch(a, f"{base}/")]
        if blocked:  # the site's owners asked AI crawlers to stay away (see "Campus sites" in ARCHITECTURE.md)
            raise Blocked(f"robots.txt on {base} turns away AI crawlers ({', '.join(blocked)}); ask its owners first")
        return rp

    async def _is_wordpress(self, base: str) -> bool:
        try:
            resp = await self.client.get(f"{base}/wp-json/wp/v2/pages", retries=0, per_page=1, _fields="id")
            return "json" in resp.headers.get("content-type", "") and isinstance(parse_wp_json(resp.text), list)
        except (httpx.HTTPError, ValueError):
            return False

    async def _wordpress(self, base: str, keep, old: dict) -> dict:
        pages = {}
        items = [i for i in await fetch_all(self.client, base, "pages", fields=WP_FIELDS) if keep(clean_url(i["link"]))]
        for item in items[:MAX_PAGES]:
            url, modified = clean_url(item["link"]), item.get("modified") or ""
            text = rest_content_to_text((item.get("content") or {}).get("rendered", ""))
            title = page_title(BeautifulSoup(item["title"]["rendered"], "lxml").get_text(), urlparse(base).hostname)
            if len(text) < config.THIN_PAGE_CHARS:  # page-builder content: read the rendered page instead
                prev = old.get(url, {})
                if prev.get("modified") == modified and prev.get("text"):
                    text = prev["text"]
                else:
                    try:
                        resp = await self.client.get(url)
                        if "html" in resp.headers.get("content-type", ""):  # some pages redirect to a PDF
                            text = rendered_page(resp.text, url)["text"]
                    except (httpx.HTTPError, Blocked):
                        pass
            pages[url] = {"title": title, "text": text, "modified": modified}
        self._capped(base, len(items))
        return pages

    async def _sitemap(self, base: str, rp, keep) -> dict[str, str]:
        """{url: lastmod} from the site's sitemap (following a sitemap index one level)."""
        todo, seen, out = list(rp.site_maps() or []) or [f"{base}/sitemap.xml"], set(), {}
        while todo and len(seen) < 30:
            sm = todo.pop(0)
            if sm in seen:
                continue
            seen.add(sm)
            try:
                resp = await self.client.get(sm, retries=1)
            except (httpx.HTTPError, Blocked):
                continue
            if "<sitemapindex" in resp.text:
                todo += [u.strip() for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", resp.text)]
                continue
            for block in re.findall(r"<url>(.*?)</url>", resp.text, re.S):
                loc = re.search(r"<loc>\s*([^<]+?)\s*</loc>", block)
                mod = re.search(r"<lastmod>\s*([^<]+?)\s*</lastmod>", block)
                url = clean_url(loc[1]) if loc else ""
                if url and keep(url):
                    out[url] = mod[1] if mod else ""
        return out

    async def _get_page(self, url: str, prev: dict) -> tuple[dict | None, list[str]]:
        """Fetch one HTML page (conditionally, when we have its cache headers). Returns (page, links), or
        (None, []) when it's gone, not HTML, or redirected off the site."""
        headers = {k: v for k, v in (("If-None-Match", prev.get("etag")),
                                     ("If-Modified-Since", prev.get("last_modified"))) if v}
        try:
            resp = await self.client.get(url, headers=headers or None)
        except (httpx.HTTPError, Blocked):
            return None, []
        if resp.status_code == 304 and prev.get("text") is not None:
            return prev, prev.get("links", [])
        if "html" not in resp.headers.get("content-type", "") or urlparse(str(resp.url)).hostname != urlparse(url).hostname:
            return None, []
        page = rendered_page(resp.text, url)
        soup = BeautifulSoup(resp.text, "lxml")  # every link, menus included, for link-following
        links = sorted({clean_url(urljoin(str(resp.url), a["href"])) for a in soup.find_all("a", href=True)})
        return {"title": page_title(page["title"], urlparse(url).hostname), "text": page["text"],
                "modified": page.get("updated") or "", "etag": resp.headers.get("etag"),
                "last_modified": resp.headers.get("last-modified"), "links": links}, links

    async def _fetch_listed(self, host: str, listed: dict[str, str], old: dict) -> dict:
        pages = {}
        for n, (url, lastmod) in enumerate(list(listed.items())[:MAX_PAGES], 1):
            prev = old.get(url, {})
            if lastmod and prev.get("lastmod") == lastmod and prev.get("text") is not None:
                pages[url] = prev
                continue
            page, _ = await self._get_page(url, prev)
            if page:
                pages[url] = {**page, "modified": page["modified"] or lastmod[:10], "lastmod": lastmod}
            if n % 50 == 0:
                self.log(f"[campus] {host}: {n}/{min(len(listed), MAX_PAGES)}")
        self._capped(host, len(listed))
        return pages

    async def _follow_links(self, host: str, base: str, paths, keep, old: dict) -> dict:
        starts = [f"{base}{p}" for p in paths] if paths else [f"{base}/"]
        queue, seen, pages = [clean_url(u) for u in starts], set(), {}
        while queue and len(pages) < MAX_PAGES:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            page, links = await self._get_page(url, old.get(url, {}))
            if page:
                pages[url] = page
                queue += [u for u in links if u not in seen and keep(u)]
                if len(pages) % 50 == 0:
                    self.log(f"[campus] {host}: {len(pages)} pages read, {len(queue)} links waiting")
        if queue:
            self.log(f"[campus] {host}: stopped at MAX_PAGES ({MAX_PAGES}); {len(set(queue) - seen)} links not read")
        return pages

    def _capped(self, where: str, found: int):
        if found > MAX_PAGES:
            self.log(f"[campus] {where}: {found} pages in scope, kept the first {MAX_PAGES} (MAX_PAGES)")

    # ---- documents ------------------------------------------------------------------------------

    def docs(self) -> list[dict]:
        out, listed = [], {u.rstrip("/") for u in CAMPUS_PAGES}  # single pages app/documents.py already indexes
        for key, meta in self.sites.items():
            state, seen = self.load(key), set()
            for url, p in sorted(state.get("pages", {}).items(), key=lambda kv: len(kv[0])):  # "/x/" before "/x/index.php"
                if len(p.get("text", "")) < MIN_CHARS or url.rstrip("/") in listed:
                    continue
                if not in_scope(url, state.get("host", key), meta.get("paths")):  # rules or paths changed since the read
                    continue
                digest = hashlib.sha1(p["text"].encode()).digest()
                if digest in seen:  # the same page at a second address
                    continue
                seen.add(digest)
                item_id = hashlib.sha1(url.encode()).hexdigest()[:12]
                out.append({"key": doc_key(KEY, "page", item_id), "site": key, "id": item_id, "type": "page",
                            "url": url, "title": p["title"], "date": "", "modified": p.get("modified") or "",
                            "text": p["text"]})
        return out


def office(host: str) -> str | None:
    """Who has current information about a campus site's page: the site itself, by its own name."""
    meta = SITES.get(host)
    return f"the {meta['name']} ({host})" if meta else None


async def sync_sites(client: PoliteClient, hosts: list[str], log=None, sites: dict | None = None) -> int:
    """Sites on different servers in parallel (at most 8 servers at once); one at a time per server."""
    camp, groups, gate = CampusSync(client, log, sites), {}, asyncio.Semaphore(8)
    for host in hosts:
        groups.setdefault(backend(host), []).append(host)

    async def run(group):
        total = 0
        async with gate:
            for host in group:
                try:
                    total += await camp.sync_site(host)
                except (httpx.HTTPError, Blocked, ValueError) as e:
                    camp.log(f"[campus] {host}: skipped ({type(e).__name__}: {e})"[:300])
        return total

    return sum(await asyncio.gather(*(run(g) for g in groups.values())))
