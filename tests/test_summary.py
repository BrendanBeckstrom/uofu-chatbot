"""The chat-summary PDF without an API key: what the checks keep, which pages become highlights, the PDF itself
with its employer box (made-up career data), and the /api/summary endpoint, with a scripted fake Claude.

Run:  .venv/bin/python -m tests.test_summary
"""

import io
import json
import tempfile
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

from fastapi.testclient import TestClient
from pypdf import PdfReader

from app import config, guard, scope
from app import summary as S
from app.chat import anon_user
from app.index import SearchIndex
from tests.fixtures import page

_tmp = Path(tempfile.mkdtemp())
config.USAGE_PATH = _tmp / "usage.jsonl"
config.CAREERS_PATH = _tmp / "careers.json"  # made-up career data, written below; never the real file
guard.spend = guard.SpendGuard(0, _tmp / "spend.json")

RECENT = (date.today() - timedelta(days=40)).isoformat() + "T10:00:00"
BOX = {"departments": [{"name": "Mechanical Engineering", "employers": ["Example Aerospace", "Big Rail", "Mid Motors"]}],
       "fairs": {"kind": "related", "employers": ["Sample Robotics", "Lone Fair Energy"]},
       "graduates": "bachelor's degree graduates of 2001-2003", "terms": ["Spring 2001", "Fall 2002"]}
MECH = "https://www.mech.utah.edu"
CAPSTONE = MECH + "/capstone/"
TURNS = [
    ("What's mechanical engineering like?",
     f"Seniors spend a year on a design project in teams of 4-6 ([Capstone]({CAPSTONE})). The average starting "
     "salary of $64,488 is from a page last updated in 2023, so it may be out of date; call 801-581-6441."),
    ("What's a good cake recipe?", scope.DECLINE),
]


def docs():
    return {d["key"]: d for d in [
        page(1, "/research/robotics", "Robotics lab", "The robotics lab builds walking robots with 12 students.",
             site="mech", base=MECH, modified=RECENT),
        page(2, "/research/old-lab", "Old lab", "An old robotics lab page from long ago.", site="mech", base=MECH,
             modified="2018-01-01T10:00:00"),
        page(3, "/capstone", "Capstone", "Capstone robotics projects for seniors.", site="mech", base=MECH,
             modified=RECENT),
        page(4, "/bme-lab", "BME robotics", "Biomedical robotics lab.", site="bme", base="https://www.bme.utah.edu",
             modified=RECENT),
        page(5, "/scholarships", "Engineering Scholarships",
             "The college awards up to 290 engineering scholarships each year.", modified=RECENT),
        page(6, "/2026/team-wins", "Student team wins design contest", "Mechanical students won.", kind="post",
             site="mech", base=MECH, date=RECENT),
        page(7, "/2026/seminar", "Seminar: soft robots", "A talk on soft robots.", kind="post", site="mech",
             base=MECH, date=RECENT),
    ]}


class FakeClient:
    def __init__(self, data):
        self.data, self.requests = data, []
        self.messages = self

    async def create(self, **kw):
        self.requests.append(kw)
        return NS(stop_reason="end_turn", content=[NS(type="text", text=json.dumps(self.data))],
                  usage=NS(input_tokens=4000, output_tokens=600, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0))


def main():
    # ---- which turns and departments -----------------------------------------------------------
    turns = S.chat_turns([r for q, a in TURNS for r in (("user", q), ("assistant", a))])
    assert [q for q, _ in turns] == ["What's mechanical engineering like?"], "declined turns are left out"
    assert S.departments(turns) == ["mech"]
    assert S.departments([("Tell me about chemical engineering", "Chemical engineering students... see ME too.")]) \
        == ["che"], "'tell me' isn't Mechanical Engineering, and a passing mention isn't the chat's topic"
    print("✓ declined and crisis turns stay out; the chat's departments are found")

    index = SearchIndex(docs())
    pages = S.college_pages(index, ["mech"], {CAPSTONE})
    urls = [p["url"] for p in pages]
    assert MECH + "/research/robotics" in urls and config.SITE + "/scholarships" in urls
    assert MECH + "/research/old-lab" not in urls, "pages over 2 years old aren't highlights"
    assert MECH + "/capstone" not in urls, "pages the chat already cited aren't repeated"
    assert all(p["site"] in ("mech", "price") for p in pages), "only the chat's departments and the college"
    assert MECH + "/2026/team-wins" in urls, "the department's newest news posts are candidates"
    assert MECH + "/2026/seminar" not in urls, "routine notices like seminars aren't"
    print("✓ highlights come from recent pages of the chat's departments that it didn't already cite")

    anchors = S.ANCHORS
    S.ANCHORS = {"mech": {MECH + "/about-mech": "department facts"}}
    facts = "Department facts. " + "Filler words. " * 150 + "The department awarded 400 degrees."
    with_anchor = SearchIndex({**docs(), "mech:page:8": page(8, "/about-mech", "About Mechanical", facts, site="mech",
                                                             base=MECH, modified=RECENT)})
    anchored = S.college_pages(with_anchor, ["mech"], {CAPSTONE})
    about = next(p for p in anchored if p["url"] == MECH + "/about-mech")
    assert about["kind"] == "department facts" and "400 degrees" in about["text"], "anchors are offered, in full"
    assert not any(p["url"] == MECH + "/about-mech" for p in S.college_pages(with_anchor, ["mech"], {MECH + "/about-mech"}))
    S.ANCHORS = anchors
    print("✓ anchor pages are always offered, with more of their text, unless the chat already cited them")

    # ---- the checks ------------------------------------------------------------------------------
    robotics = 1 + urls.index(MECH + "/research/robotics")
    scholarships = 1 + urls.index(config.SITE + "/scholarships")
    data = {
        "title": "Mechanical engineering at the U",
        "overview": "You asked what mechanical engineering is like. The average starting salary is $64,488.",
        "key_points": [
            {"text": "Seniors work in teams of 4-6 on a year-long design project.", "url": CAPSTONE},
            {"text": "Seniors spend a year on a design project.", "url": "https://evil.example/x"},
            {"text": "The $64,488 starting salary is from 2023 and may be out of date.", "url": ""},
            {"text": "Graduates earn $120,000.", "url": ""},
        ],
        "next_steps": [{"text": "Call the Mechanical Engineering office at 801-581-6441.", "url": ""}],
        "highlights": [
            {"heading": "Walking robots", "text": "The robotics lab builds walking robots with 12 students.",
             "page": robotics, "stat": "12", "stat_label": "students", "link_text": "See the walking robots"},
            {"heading": "Scholarships", "text": "Up to 290 engineering scholarships a year.", "page": scholarships,
             "stat": "290", "stat_label": "scholarships", "link_text": "See all 300 scholarships"},
            {"heading": "Made up", "text": "A lab with 99 robots.", "page": robotics, "stat": "", "stat_label": ""},
            {"heading": "Robots", "text": "The robotics lab builds walking robots.", "page": robotics,
             "stat": "5", "stat_label": "robots"},
            {"heading": "Dated", "text": f"In {RECENT[:4]}, the robotics lab builds walking robots.", "page": robotics,
             "stat": "", "stat_label": ""},
            {"heading": "Ranked", "text": "The robotics lab is ranked among the best.", "page": robotics,
             "stat": "", "stat_label": ""},
            {"heading": "Compared", "text": "Better than Utah State for robotics.", "page": robotics,
             "stat": "", "stat_label": ""},
            {"heading": "Nowhere", "text": "No such page.", "page": 99, "stat": "", "stat_label": ""},
        ],
    }
    out = S.check(data, turns, pages)
    assert [k["text"][:8] for k in out["key_points"]] == ["Seniors ", "Seniors "], out["key_points"]
    assert out["overview"] == "You asked what mechanical engineering is like.", "pay is cut from the overview too"
    for kept in ("Apply for a paid internship.", "Pay tuition by August.", "Students earn 3 credits.", "UROP pays students."):
        assert not S.PAY_RE.search(kept), kept
    for cut in ("The average salary is $70,000.", "Graduates earn about $70,000.", "Median pay is high."):
        assert S.PAY_RE.search(cut), cut
    assert out["key_points"][0]["url"] == CAPSTONE and out["key_points"][1]["url"] == "", "only links the chat gave"
    assert [h["heading"] for h in out["highlights"]] == ["Walking robots", "Scholarships", "Robots", "Dated"], \
        "the page's own date counts as part of the page"
    assert out["highlights"][2]["stat"] == "", "a figure the page doesn't show is dropped, the highlight kept"
    assert out["highlights"][0]["link_text"] == "See the walking robots"
    assert out["highlights"][1]["link_text"] == "", "link text with a figure the page doesn't show falls back to the title"
    page_text = "a $30 million grant; up to $100 per semester for clubs; 290 scholarships"
    assert S.big_number("30", "million NSF grant", page_text) == ("$30 million", "NSF grant")
    assert S.big_number("100", "dollars per semester", page_text) == ("", ""), "small amounts stay in the text"
    assert S.big_number("290", "scholarships", page_text) == ("290", "scholarships")
    about = "The college had more than $91 million in research funding in 2025. Kahlert School of Computing faculty."
    assert S.named("The college had $91 million in research funding. Kahlert School faculty lead it.", about)
    assert not S.named("Research funding is strong. Two students won Outstanding Researcher Awards.", about), \
        "a name from another page (an award) drops the highlight"
    assert S.dated_ranking(f"Ranked 38th by U.S. News in {date.today().year}")
    assert not S.dated_ranking("No. 82 in the world (2010)")
    print("✓ checks drop made-up figures, outside links, undated rankings, graduates' pay and comparisons with other schools")

    # ---- the PDF ---------------------------------------------------------------------------------
    out["titles"] = {CAPSTONE: "Capstone Senior Design"}
    pdf = S.render(out)
    catalog = PdfReader(io.BytesIO(pdf)).trailer["/Root"]
    assert "/StructTreeRoot" in catalog and catalog["/Lang"] == "en", "a tagged PDF screen readers can follow"
    page_html = S.page_html(out, date.today())
    assert "About the Price College" in page_html and "Capstone Senior Design" in page_html
    assert ">See the walking robots</a>" in page_html and ">Engineering Scholarships</a>" in page_html
    assert date.today().strftime("%B %-d, %Y") in page_html, "the date the PDF was made is in the header"
    cards = page_html[page_html.index('class="cards"'):]
    assert "updated" not in cards and "published" not in cards, "highlight cards don't stamp the page's date"
    wordy = [dict(h, text=h["text"] + " The lab also runs outreach for local schools." * 6) for h in out["highlights"]]
    six = {**out, "highlights": (wordy * 2)[:6]}
    assert len(PdfReader(io.BytesIO(S.render(six))).pages) == 2, "long cards shrink to keep the highlights on one page"
    no_highlights = S.page_html({**out, "highlights": []}, date.today())
    assert "About the Price College" not in no_highlights
    print("✓ the PDF renders, accessible; cards link with their call to action; no highlights means no About section")

    # ---- the employer box ------------------------------------------------------------------------
    assert "Where U engineers work" not in page_html, "no career data, no box"
    boxed = S.page_html({**out, "careers": BOX}, date.today())
    assert boxed.index("Next steps") < boxed.index("Where U engineers work") < boxed.index("About the Price College")
    assert "recent graduates went to work at Example Aerospace, Big Rail and Mid Motors." in boxed
    assert "employers in related fields include Sample Robotics and Lone Fair Energy." in boxed
    assert ("its survey of bachelor's degree graduates of 2001-2003 and its STEM career fair lists, Spring 2001 to "
            "Fall 2002.") in boxed.replace("&#x27;", "'"), "the footnote's years and terms come from the data"
    assert '<a href="https://careers.utah.edu/events/">' in boxed and "in Utah" not in boxed
    fairs_only = S.page_html({**out, "careers": {**BOX, "departments": [], "graduates": "",
                                                 "fairs": {"kind": "every", "employers": ["Widget Bridges"]}}},
                             date.today())
    assert "Where U engineers work" not in fairs_only and "Career fair employers" in fairs_only
    assert "came to every U STEM career fair from Spring 2001 to Fall 2002 include Widget Bridges." in fairs_only
    assert "survey" not in fairs_only[fairs_only.index("Career fair employers"):], "no survey line, no survey credit"

    pdf = S.render({**six, "careers": BOX})
    pages = PdfReader(io.BytesIO(pdf)).pages
    assert len(pages) == 2 and "Where U engineers work" in pages[0].extract_text(), \
        "the box ends page 1; the highlights keep a page of their own"
    long_points = [{"text": "Seniors work in teams of 4-6 on a year-long design project with a company sponsor "
                            "that meets with the team every few weeks. " * 3, "url": ""}] * 6
    long = {**out, "key_points": long_points, "next_steps": out["next_steps"] * 3, "careers": BOX}
    pages = PdfReader(io.BytesIO(S.render({**long, "highlights": []}))).pages
    assert len(pages) == 2 and "Where U engineers work" in pages[1].extract_text(), "the box moves whole to page 2"
    pages = PdfReader(io.BytesIO(S.render(long))).pages
    assert len(pages) == 2 and "More worth knowing" in pages[1].extract_text(), \
        "when the summary spills onto page 2, the highlights fit under it there rather than start page 3"
    print("✓ the employer box sits between the next steps and the highlights, worded from the data")

    # ---- the endpoint ----------------------------------------------------------------------------
    from app import server
    server.syncer.maybe_sync = lambda: False
    server.engine.index = index
    client = TestClient(server.app)
    token = client.post("/api/token").json()["token"]
    headers = {"X-Chat-Token": token}
    assert client.post("/api/summary", json={"session_id": "nosuchsession"}).status_code == 401
    assert client.post("/api/summary", json={"session_id": "nosuchsession"}, headers=headers).status_code == 404

    sess = server.engine.sessions.get("summary-test-1")
    sess.user = anon_user(guard.verify_token(token))
    sess.transcript = [r for q, a in TURNS for r in (("user", q), ("assistant", a))]
    fake = FakeClient(data)
    server.engine.client = fake
    guard.summary_limiter.hits.clear()
    config.CAREERS_PATH.write_text(json.dumps({"built": "2004-01-01", "fairs": None, "survey": {
        "source": "Example Survey", "graduates": "graduates of 2001-2003", "refreshed": "2004-01-01",
        "departments": {"mechanical": {"titles": [], "employers": [
            {"name": "Example Aerospace Co.", "low": 12, "count": "12"}]}}}}))
    r = client.post("/api/summary", json={"session_id": sess.id}, headers=headers)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf", (r.status_code, r.text[:200])
    assert r.content.startswith(b"%PDF") and "attachment" in r.headers["content-disposition"]
    first = PdfReader(io.BytesIO(r.content)).pages[0].extract_text()
    assert "went to work at Example Aerospace." in " ".join(first.split()), "career data is read when the PDF is made"
    sent = fake.requests[0]["messages"][0]["content"]
    assert "cake" not in sent and "<college_pages>" in sent, "declined turns never reach the model"
    assert guard.spend.spent > 0, "the call counts toward the daily budget"

    r2 = client.post("/api/summary", json={"session_id": sess.id}, headers=headers)
    assert r2.status_code == 200 and len(fake.requests) == 1, "a second download of the same chat is free"

    other = client.post("/api/token").json()["token"]
    r3 = client.post("/api/summary", json={"session_id": sess.id}, headers={"X-Chat-Token": other})
    assert r3.status_code == 404, "another browser can't download this chat"

    empty = server.engine.sessions.get("summary-test-2")
    empty.user = anon_user(guard.verify_token(token))
    assert client.post("/api/summary", json={"session_id": empty.id}, headers=headers).status_code == 422
    print("✓ endpoint: token and the chat's own browser required, PDF returned, repeat download cached")
    server.engine.client = None
    print("All summary checks passed.")


if __name__ == "__main__":
    main()
