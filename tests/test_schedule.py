"""The class schedule reader against a fake class-schedule site (no network): parsing, what gets re-read,
and the documents it makes.

Run:  .venv/bin/python -m tests.test_schedule
"""

import asyncio
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from app import config
from app.index import SearchIndex, tokenize
from app.schedule import ScheduleSync, listed_subjects, parse_class_list, parse_description
from app.store import Store
from app.sync import Syncer
from app.wp import PoliteClient

ROOT = "https://class-schedule.app.utah.edu"


def card(course, section, title, component, kind, days, time_, room, instructor="Lee, Pat", notes="", syllabus=""):
    title_html = f'<a href="{syllabus}">{title}</a>' if syllabus else f"<span>{title}</span>"
    subj, catno = course.rsplit(" ", 1)
    meeting = (f'<tr><th><span data-day="{days}">{days}</span>/<span data-time="A">{time_}</span></th>'
               f'<th><a href="http://map.utah.edu/">{room}</a></th></tr>') if days else ""
    body = f"""<div class="card-body row d-none d-md-block"><div class="col-12 p-0">
      <div class="buttons"><a href="description.html?subj={subj}&amp;catno={catno}&amp;section={section}">Class Details</a></div>
      <h3><a href="sections.html?subj={subj}&amp;catno={catno}">{course}</a> - <span>{section}</span> {title_html}</h3></div>
      <div class="col-12 p-0"><ul class="row breadcrumb-list list-unstyled">
        <li>Class Number: <a id="9{section}"></a></li><li>Instructor: <span><a href="#">{instructor}</a></span></li>
        <li>Component: <span>{component}</span></li><li>Type: <span data-type="P">{kind}</span></li>
        <li data-units="U4_0"> Units: <span> 4.0</span></li><li>Seats Available: <span>3</span></li></ul>
      <hr/><span>{notes}</span></div></div>"""
    return (f'<div class="class-info card mt-3" id="9{section}">{body}{body.replace("d-none d-md-block", "d-block d-md-none")}'
            f'<div class="card-footer"><table class="table time-table"><thead><tr><th>Days / Times</th><th>Locations</th>'
            f"</tr></thead><tbody>{meeting}</tbody></table></div></div>")


def class_list(subject_name, term, cards):
    return f"<html><body><h1>{subject_name} - Main Campus - {term} Class Schedule</h1>{''.join(cards)}</body></html>"


def description(course, title, requirement, text):
    return f"""<html><body><h1><b><span>{course}</span></b> - <span>{title}</span></h1><main>
      <div class="card"><div class="card-header"> Course Detail </div><div class="card-body">
        <div class="row"><div class="col-md-2 fw-bold"> Units: </div><span class="col"> 4.0</span></div>
        <div class="row"><div class="col-md-2 fw-bold"> Course Components: </div><div class="col">
          <div><span>Laboratory</span><br/></div><div><span>Lecture</span><br/></div></div></div></div></div>
      <div class="card"><div class="card-header"> Enrollment Information </div><div class="card-body">
        <div class="row mt-3"><div class="col-md-2 fw-bold"> Enrollment Requirement: </div>
        <div class="col"><span>{requirement}</span></div></div></div></div>
      <div class="card"><div class="card-header"> Description </div><div class="card-body"><div class="col">{text}</div></div></div>
    </main></body></html>"""


class FakeSchedule:
    def __init__(self):
        self.terms = {"1268": "Fall 2026", "1274": "Spring 2027"}
        self.lists = {
            ("1268", "CS"): class_list("Computer Science", "Fall 2026", [
                card("CS 1400", "001", "Intro Comp Programming", "Lecture", "In Person", "MoWe", "03:00PM-04:20PM",
                     "GC 1900", notes="CS 1400 is the common and recommended first CS course.",
                     syllabus="https://utah.instructure.com/courses/1/assignments/syllabus"),
                card("CS 1400", "002", "Intro Comp Programming", "Laboratory", "In Person", "Tu", "08:35AM-09:25AM",
                     "MEB 3225", notes="CS 1400 is the common and recommended first CS course."),
                card("CS 6968", "090", "Bus Asp of Sec & Privacy", "Special Topics", "Online", "", "", "")]),
            ("1274", "CS"): class_list("Computer Science", "Spring 2027", [
                card("CS 1400", "001", "Intro Comp Programming", "Lecture", "In Person", "TuTh", "10:45AM-12:05PM",
                     "WEB L104", instructor="Kim, Sam")]),
            ("1274", "ME EN"): class_list("Mechanical Engineering", "Spring 2027", [
                card("ME EN 1000", "001", "Intro to Mech Eng", "Lecture", "In Person", "Fr", "09:00AM-09:50AM", "MEK 3550")]),
        }
        self.log = []

    def sitemap(self):
        locs = [f"{ROOT}/main/{t}/class_list.html?subject={s.replace(' ', '%20')}" for t, s in self.lists]
        locs += [f"{ROOT}/main/{t}/index.html" for t in self.terms] + [f"{ROOT}/uac/1274/class_list.html?subject=CS"]
        return "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in locs) + "</urlset>"

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.log.append(str(request.url))
        u = urlparse(str(request.url))
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/sitemap.xml":
            return httpx.Response(200, text=self.sitemap())
        term, page = u.path.split("/")[2], u.path.rsplit("/", 1)[1]
        if page == "class_list.html" and (term, q["subject"]) in self.lists:
            return httpx.Response(200, html=self.lists[(term, q["subject"])])
        if page == "description.html":
            course = f"{q['subj']} {q['catno']}"
            return httpx.Response(200, html=description(
                course, {"CS 1400": "Introduction to Computer Programming"}.get(course, course + " Title"),
                "Prerequisites: 'C' or better in MATH 1050", f"{course} is taught with hands-on projects."))
        return httpx.Response(404)


async def main():
    fake = FakeSchedule()

    assert listed_subjects(fake.sitemap()) == {"1268": {"CS"}, "1274": {"CS", "ME EN"}}, "uac lists are skipped"
    term, name, secs = parse_class_list(fake.lists[("1268", "CS")])
    assert (term, name, len(secs)) == ("Fall 2026", "Computer Science", 3), (term, name, len(secs))
    first = secs[0]
    assert first["meetings"] == [["Mon/Wed 03:00PM-04:20PM", "GC 1900"]], first["meetings"]
    assert (first["instructor"], first["component"], first["type"]) == ("Lee, Pat", "Lecture", "In Person")
    assert first["syllabus"].endswith("/syllabus") and "recommended first CS course" in first["notes"]
    assert secs[2]["meetings"] == [] and secs[2]["type"] == "Online"
    assert "Seats" not in str(secs), "seat counts change daily and stay out of the index"
    info = parse_description(description("CS 1400", "Introduction to Computer Programming", "Prereq: MATH 1050", "Text."))
    assert info == {"title": "Introduction to Computer Programming", "units": "4.0", "components": "Laboratory, Lecture",
                    "requirement": "Prereq: MATH 1050", "description": "Text."}, info
    print("✓ parses the sitemap's terms, the class lists (only the wide layout) and course details")

    tmp = Path(tempfile.mkdtemp())
    config.RAW_DIR = tmp / "raw"
    store = Store(tmp / "docs.json", tmp / "state.json")
    syncer = Syncer(store)
    syncer._client = PoliteClient(0, transport=httpx.MockTransport(fake.handler))

    await syncer.sync_schedule()
    pages = [urlparse(u).path.rsplit("/", 1)[1] for u in fake.log]
    assert pages.count("class_list.html") == 3 and pages.count("description.html") == 3, pages
    cs = store.docs["schedule:course:CS-1400"]
    assert cs["title"] == "CS 1400 Introduction to Computer Programming" and cs["type"] == "course"
    assert "/main/1274/sections.html?subj=CS&catno=1400" in cs["url"], "links the newest term"
    text = cs["text"]
    assert "Offered in: Spring 2027, Fall 2026" in text and "hands-on projects" in text, text
    assert text.index("Spring 2027 sections") < text.index("Fall 2026 sections"), "newest term first"
    assert "Fall 2026 note (all sections): CS 1400 is the common" in text, text
    assert "Spring 2027 section 001: Lecture, In Person, Tue/Thu 10:45AM-12:05PM in WEB L104, instructor Kim, Sam" in text
    me = store.docs["schedule:course:1274-ME EN"]
    assert me["title"] == "ME EN classes offered in Spring 2027", me["title"]
    assert me["text"].startswith("Spring 2027 class schedule for ME EN (Mechanical Engineering)"), me["text"]
    assert "ME EN 1000" in me["text"] and "subject=ME%20EN" in me["url"]
    print(f"✓ first sync: {len(fake.log)} requests; course and subject-term documents, newest term first")

    index = SearchIndex(store.docs)
    assert tokenize("CS1400") == tokenize("CS 1400") == ["cs", "1400"]
    hits = [h["url"] for h in index.search("cs1400 prerequisites")]
    assert cs["url"] in hits[:3] and hits == [h["url"] for h in index.search("CS 1400 prerequisites")], hits
    print("✓ search finds a course by its code, written either way")

    fake.log.clear()
    del fake.lists[("1268", "CS")]  # Fall 2026 leaves the sitemap
    await syncer.sync_schedule()
    pages = [urlparse(u).path.rsplit("/", 1)[1] for u in fake.log]
    assert "description.html" not in pages, "descriptions are re-read only after DESCRIPTION_DAYS"
    assert "schedule:course:CS-6968" not in store.docs and "schedule:course:1268-CS" not in store.docs
    assert "Fall 2026" not in store.docs["schedule:course:CS-1400"]["text"]
    sched = ScheduleSync(syncer.client)
    assert "CS 6968" not in sched.state["courses"] and "1268" not in sched.state["terms"]
    print("✓ next sync: class lists only; a term that leaves the sitemap and its courses drop out")

    store.docs.clear()
    fake.log.clear()
    await syncer.sync_schedule(offline=True)
    assert not fake.log and "schedule:course:CS-1400" in store.docs
    print("✓ --offline rebuilds the documents from data/raw/schedule.json with no requests")
    await syncer._client.aclose()
    print("All schedule checks passed.")


if __name__ == "__main__":
    asyncio.run(main())
