"""The University class schedule (class-schedule.app.utah.edu) for the subjects engineering students take:
which courses run in which term, their sections, and each course's units, prerequisites and description.
See docs/ARCHITECTURE.md, "Class schedule".

    python -m app.sync schedule
"""

import json
import re
import time
from datetime import date
from urllib.parse import parse_qs, quote, urlparse

import httpx
from bs4 import BeautifulSoup

from . import config
from .store import doc_key, write_atomic
from .wp import Blocked, PoliteClient

SITE = "schedule"
ROOT = "https://class-schedule.app.utah.edu/"
# Engineering subjects, plus the math, science and writing subjects that appear in the departments' 4-year plans.
SUBJECTS = ["BME", "CH EN", "COMP", "CS", "CVEEN", "DS", "ECE", "ENGIN", "ME EN", "MSE", "NUCL", "ROBOT", "SIME",
            "MATH", "PHYS", "CHEM", "BIOL", "WRTG"]
DESCRIPTION_DAYS = 90  # course descriptions rarely change; sections are re-read on every sync
TERM_RE = re.compile(r"\b(Spring|Summer|Fall) (\d{4})\b")
DAYS = {"Mo": "Mon", "Tu": "Tue", "We": "Wed", "Th": "Thu", "Fr": "Fri", "Sa": "Sat", "Su": "Sun"}


def _text(el) -> str:
    return " ".join(el.get_text(" ", strip=True).split()) if el else ""


def page_url(term: str, page: str, **params) -> str:
    query = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    return f"{ROOT}main/{term}/{page}" + (f"?{query}" if query else "")


def listed_subjects(sitemap_xml: str) -> dict[str, set[str]]:
    """{term code: subjects} from the sitemap's main-campus class lists."""
    out: dict[str, set[str]] = {}
    for loc in re.findall(r"<loc>([^<]+)</loc>", sitemap_xml):
        u = urlparse(loc.strip())
        m = re.fullmatch(r"/main/(\d{4})/class_list\.html", u.path)
        subject = parse_qs(u.query).get("subject", [""])[0]
        if m and subject:
            out.setdefault(m[1], set()).add(subject)
    return out


def parse_class_list(html: str) -> tuple[str, str, list[dict]]:
    """(term name, subject name, sections) from one subject's class list."""
    soup = BeautifulSoup(html, "lxml")
    heading = _text(soup.find("h1"))  # "Computer Science - Main Campus - Fall 2026 Class Schedule"
    m = TERM_RE.search(heading)
    sections = []
    for card in soup.select("div.class-info"):
        body = card.select_one(".card-body")  # the wide layout; a narrow-screen copy follows it
        h3 = body.find("h3") if body else None
        m_head = re.match(r"(.+?) - (\S+)\s*(.*)", _text(h3))
        if not m_head:
            continue
        fields = {}
        for li in body.select("ul li"):
            key, _, value = _text(li).partition(":")
            fields[key.strip()] = value.strip()
        syllabus = next((a["href"] for a in h3.find_all("a", href=True) if "syllabus" in a["href"]), "")
        hr = body.find("hr")
        notes = " ".join(_text(s) for s in hr.find_next_siblings("span")) if hr else ""
        meetings = []
        for row in card.select(".card-footer tbody tr"):
            cells = row.find_all(["th", "td"])
            when = _text(cells[0]).replace(" / ", " ").replace("/", " ") if cells else ""
            for code, day in DAYS.items():
                when = when.replace(code, day + "/")
            when = re.sub(r"/(?=\s|$)", "", when).strip()
            where = _text(cells[1]) if len(cells) > 1 else ""
            if when or where:
                meetings.append([when, where])
        sections.append({
            "course": m_head[1], "section": m_head[2], "title": m_head[3], "class_number": card.get("id", ""),
            "instructor": fields.get("Instructor", ""), "component": fields.get("Component", ""),
            "type": fields.get("Type", ""), "units": fields.get("Units", ""), "meetings": meetings,
            "notes": notes, "syllabus": syllabus,
        })
    subject_name = heading.split(" - ")[0].strip() if " - " in heading else ""
    return (f"{m[1]} {m[2]}" if m else ""), subject_name, sections


def parse_description(html: str) -> dict:
    """Title, units, components, enrollment requirement and description from a course's detail page."""
    soup = BeautifulSoup(html, "lxml")
    out = {"title": "", "units": "", "components": "", "requirement": "", "description": ""}
    h1 = _text(soup.find("h1"))  # "CS 1400 - Introduction to Computer Programming"
    out["title"] = h1.split(" - ", 1)[1].strip() if " - " in h1 else h1
    for card in soup.select("main .card"):
        header = _text(card.select_one(".card-header"))
        if header == "Description":
            out["description"] = _text(card.select_one(".card-body"))
            continue
        for row in card.select(".card-body .row"):
            label = _text(row.select_one(".fw-bold")).rstrip(":")
            value = " ".join(_text(el) for el in row.find_all(recursive=False)[1:])
            if label == "Units":
                out["units"] = value
            elif label == "Course Components":
                out["components"] = ", ".join(_text(s) for s in row.select("span")) or value
            elif label == "Enrollment Requirement":
                out["requirement"] = value
    return out


class ScheduleSync:
    """Keeps data/raw/schedule.json: {"terms": {code: {name, read, subjects: {subject: {name, sections}}}},
    "courses": {"CS 1400": {title, units, components, requirement, description, url, read}}}."""

    def __init__(self, client: PoliteClient, log=None, subjects: list[str] | None = None):
        self.client, self.log = client, log or (lambda m: None)
        self.subjects = subjects or SUBJECTS
        self.path = config.RAW_DIR / "schedule.json"
        try:
            self.state: dict = json.loads(self.path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            self.state = {}
        self.state.setdefault("terms", {})
        self.state.setdefault("courses", {})

    def save(self):
        write_atomic(self.path, self.state)

    async def sync(self) -> int:
        """Re-reads every listed term's class lists, then any course description that's missing or old.
        Returns how many requests found something new or changed."""
        listed = listed_subjects((await self.client.get(ROOT + "sitemap.xml")).text)
        changed = 0
        for code in [c for c in self.state["terms"] if c not in listed]:
            del self.state["terms"][code]
            changed += 1
        for code in sorted(listed):  # term codes sort in time order: 1268 (Fall 2026) < 1274 (Spring 2027)
            todo = [s for s in self.subjects if s in listed[code]]
            self.log(f"[schedule] {code}: reading {len(todo)} subjects (~{len(todo) * config.CRAWL_DELAY / 60:.0f} min)")
            term = self.state["terms"].setdefault(code, {"name": "", "subjects": {}})
            for subject in todo:
                try:
                    resp = await self.client.get(page_url(code, "class_list.html", subject=subject))
                except (httpx.HTTPError, Blocked) as e:
                    self.log(f"[schedule]   skip {code} {subject}: {type(e).__name__}")
                    continue
                name, subject_name, sections = parse_class_list(resp.text)
                entry = {"name": subject_name, "sections": sections}
                if term["subjects"].get(subject) != entry:
                    term["subjects"][subject] = entry
                    changed += 1
                term["name"] = name or term["name"]
            for subject in [s for s in term["subjects"] if s not in todo]:
                del term["subjects"][subject]
            term["read"] = date.today().isoformat()
            self.save()

        latest = self.latest_sections()
        cutoff = time.time() - DESCRIPTION_DAYS * 86400
        todo = [c for c in latest if self.state["courses"].get(c, {}).get("checked", 0) < cutoff]
        if todo:
            self.log(f"[schedule] reading {len(todo)} course descriptions (~{len(todo) * config.CRAWL_DELAY / 60:.0f} min)")
        for n, course in enumerate(todo, 1):
            code, section = latest[course]
            subject, catno = course.rsplit(" ", 1)
            url = page_url(code, "description.html", subj=subject, catno=catno, section=section["section"])
            try:
                info = parse_description((await self.client.get(url)).text)
            except (httpx.HTTPError, Blocked) as e:
                self.log(f"[schedule]   skip {course}: {type(e).__name__}")
                continue
            old = self.state["courses"].get(course, {})
            info.update(url=url, read=date.today().isoformat(), checked=time.time())
            if {k: v for k, v in old.items() if k not in ("read", "checked")} != \
                    {k: v for k, v in info.items() if k not in ("read", "checked")}:
                changed += 1
            self.state["courses"][course] = info
            if n % 25 == 0:
                self.log(f"[schedule]   {n}/{len(todo)}")
                self.save()
        for course in [c for c in self.state["courses"] if c not in latest]:
            del self.state["courses"][course]
        self.save()
        return changed

    def latest_sections(self) -> dict[str, tuple[str, dict]]:
        """{course: (newest term code, its first section)}, over every saved term."""
        out = {}
        for code in sorted(self.state["terms"]):
            for subject in self.state["terms"][code]["subjects"].values():
                for s in subject["sections"]:
                    if s["course"] not in out or out[s["course"]][0] != code:
                        out[s["course"]] = (code, s)
        return out

    def docs(self) -> list[dict]:
        """One document per course (its description, then its sections, newest term first) and one per subject
        and term listing the courses offered."""
        terms = sorted(self.state["terms"].items(), reverse=True)
        by_course: dict[str, list[tuple[str, dict, list[dict]]]] = {}
        subject_names: dict[str, str] = {}  # course -> its subject's name, which search matches "CS" to
        out = []
        for code, term in terms:
            for subject, entry in term["subjects"].items():
                courses: dict[str, list[dict]] = {}
                for s in entry["sections"]:
                    courses.setdefault(s["course"], []).append(s)
                for course, sections in courses.items():
                    by_course.setdefault(course, []).append((code, term, sections))
                    subject_names.setdefault(course, entry["name"])
                if not courses:
                    continue
                label = f"{subject} ({entry['name']})" if entry["name"] else subject
                lines = [f"{c} {self._title(c, s[0])} ({len(s)} section{'s' * (len(s) > 1)})" for c, s in courses.items()]
                out.append(self._doc(
                    f"{code}-{subject}", page_url(code, "class_list.html", subject=subject),
                    f"{subject} classes offered in {term['name']}",  # no subject name: "CS" expands to it in search
                    f"{term['name']} class schedule for {label}, read {term.get('read', '')}. "
                    f"{len(courses)} courses:\n" + "\n".join(lines)))
        for course, offerings in by_course.items():
            info = self.state["courses"].get(course, {})
            first = offerings[0][2][0]
            kind = f"a {subject_names[course]} course" if subject_names.get(course) else "a course"
            head = [f"{course} {self._title(course, first)}: {kind} in the University class schedule."]
            if info.get("units"):
                head.append(f"Units: {info['units']}.")
            if info.get("components"):
                head.append(f"Components: {info['components']}.")
            if info.get("requirement"):
                head.append(f"Enrollment requirement: {info['requirement']}")
            if info.get("description"):
                head.append(f"Description: {info['description']}")
            names = [t["name"] for _, t, _ in offerings]
            head.append(f"Offered in: {', '.join(names)}. Seats and waitlists change daily: see the live schedule.")
            body = []
            for code, term, sections in offerings:
                body.append(f"\n{term['name']} sections (read {term.get('read', '')}):")
                notes: dict[str, list[str]] = {}
                for s in sections:
                    when = "; ".join(" in ".join(p for p in m if p) for m in s["meetings"]) or "no meeting time listed"
                    who = f", instructor {s['instructor']}" if s["instructor"] else ""
                    # no course code here: repeated on every line, it made the section lists outrank the description
                    body.append(f"- {term['name']} section {s['section']}: {s['component']}, {s['type']}, "
                                f"{when}{who}")
                    if s["notes"]:
                        notes.setdefault(s["notes"], []).append(s["section"])
                for note, secs in notes.items():
                    which = "all sections" if len(secs) == len(sections) else "sections " + ", ".join(secs)
                    body.append(f"- {term['name']} note ({which}): {note}")
            code = offerings[0][0]
            subject, catno = course.rsplit(" ", 1)
            out.append(self._doc(course.replace(" ", "-"), page_url(code, "sections.html", subj=subject, catno=catno),
                                 f"{course} {self._title(course, first)}", "\n".join(head + body)))
        return out

    def _title(self, course: str, section: dict) -> str:
        return self.state["courses"].get(course, {}).get("title") or section["title"]

    @staticmethod
    def _doc(item_id: str, url: str, title: str, text: str) -> dict:
        return {"key": doc_key(SITE, "course", item_id), "site": SITE, "id": item_id, "type": "course",
                "url": url, "title": title, "date": "", "modified": "", "text": text}
