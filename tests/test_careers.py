"""Career data for the summary PDF, with made-up employers only (the real lists are internal and never committed):
reading the survey file and the career fair workbooks, and which employers the PDF's box picks.

Run:  .venv/bin/python -m tests.test_careers
"""

import json
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from app import careers as C

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def xlsx(path: Path, sheets: list[tuple[str, list[list]]]):
    """A minimal workbook. A cell is text (a shared string), ("inline", text), or ("rich", [runs])."""
    shared, sheet_files = [], []

    def cell(ref, value):
        if isinstance(value, tuple) and value[0] == "inline":
            return f'<c r="{ref}" t="inlineStr"><is><t>{escape(value[1])}</t></is></c>'
        if isinstance(value, tuple) and value[0] == "rich":
            shared.append("".join(f"<r><t xml:space=\"preserve\">{escape(run)}</t></r>" for run in value[1]))
        else:
            shared.append(f"<t>{escape(value)}</t>")
        return f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>'

    for rows in (r for _, r in sheets):
        body = "".join(f'<row r="{i}">' + "".join(cell(f"{'AB'[j]}{i}", v) for j, v in enumerate(row) if v)
                       + "</row>" for i, row in enumerate(rows, 1))
        sheet_files.append(f'<worksheet xmlns="{NS}"><sheetData>{body}</sheetData></worksheet>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets>' + "".join(
            f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(sheets, 1))
                   + "</sheets></workbook>")
        # Excel writes relative targets; some tools write absolute ones.
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
                       f'<Relationship Id="rId{i}" Type="{REL}/worksheet" '
                       f'Target="{"/xl/" if i % 2 == 0 else ""}worksheets/sheet{i}.xml"/>'
                       for i in range(1, len(sheets) + 1)) + "</Relationships>")
        z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{NS}">' + "".join(f"<si>{s}</si>" for s in shared) + "</sst>")
        for i, body in enumerate(sheet_files, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", body)


HEADER = ["Employer Name", "Employer Industry"]
FAIRS = [
    ("Fall 2025", [["STEM"], HEADER,
                   ["Example Aerospace Co.", "Aerospace"],
                   [("rich", ["Sample Robotics", ", Inc."]), "Manufacturing"],
                   ["Demo Software LLC", "Internet & Software"],
                   ["Widget Bridges", "Civil Engineering"],
                   ["Smith & Company", "Construction"],
                   ["Mesa Medical Devices", "Medical Devices"],
                   [],
                   [("inline", "Quiet Labs \u00e2\u20ac\u201c West"), "Research"]]),
    ("Spring 2025", [HEADER,
                     ["Example Aerospace Co.", "Aerospace"],
                     ["Sample Robotics", "Manufacturing"],
                     ["Demo Software LLC", "Internet & Software"],
                     ["Widget Bridges", "Civil Engineering"],
                     ["Lone Fair Energy", "Energy"],
                     ["Big Rail Corporation", "Manufacturing"]]),
    ("Notes", [["Made up for the test"]]),
]
SURVEY = {
    "source": "Example First Destination Survey",
    "graduates": "bachelor's degree graduates of 2001-2003",
    "refreshed": "2004-01-01",
    "note": "made up",
    "departments": {
        "mechanical": {"employers": [["Example Aerospace Co.", "<5", 70], ["Big Rail Corp.", "12", 75],
                                     ["Alpha Drones", "<5", 65], ["Mid Motors", "5-9", 60], ["Zed Works", "<5", 250],
                                     ["Beta Labs", "<5", 60], ["Gamma Gears", "<5", 60]],
                       "titles": [["Example Title A", "10", 70]]},
        "electrical and computer": {"employers": [["Volt Power", "5-9", 80], ["Chip Makers, Inc.", "<5", 90],
                                                  ["Alpha Circuits", "<5", 85]], "titles": []},
        "computer engineering": {"employers": [["Chip Makers", "<5", 91], ["Logic Systems", "<5", 92]]},
        "computing": {"employers": [["University of Example", "10", 50]], "titles": []},
        "materials": {"employers": [], "titles": [["Example Title B", "<5", 70]]},
    },
}


def raises(fn, words: str):
    try:
        fn()
    except ValueError as e:
        assert words in str(e), (words, str(e))
        return
    raise AssertionError(f"expected a ValueError about {words!r}")


def main():
    tmp = Path(tempfile.mkdtemp())

    # ---- names ---------------------------------------------------------------------------------------
    for name, shown in [("Example Aerospace Co.", "Example Aerospace"), ("Sample Robotics, Inc.", "Sample Robotics"),
                        ("Demo Software LLC", "Demo Software"), ("Big Rail Corporation", "Big Rail"),
                        ("Coastal Corp", "Coastal"), ("Rail Partners Company LP", "Rail Partners"),
                        ("Example Holdings Co., Inc.", "Example Holdings"), ("The Example Company", "Example"),
                        ("Smith & Company", "Smith & Company"), ("Smith and Co.", "Smith and Co."),
                        ("Inc.", "Inc."), ("Example Bancorporation", "Example Bancorporation"),
                        ("The Example Guild", "The Example Guild")]:
        assert C.display(name) == shown, (name, C.display(name))
    assert C._key("Sample Robotics, Inc.") == C._key("Sample Robotics") == C._key("sample robotics")
    assert C.join([]) == "" and C.join(["A"]) == "A" and C.join(["A", "B"]) == "A and B"
    assert C.join(["A", "B", "C"]) == "A, B and C"
    assert C.join(["Hart, Lane, and Moss", "B", "C"]) == "Hart, Lane, and Moss; B; and C", "names with commas"
    print("✓ legal suffixes are trimmed for reading, names are joined as 'A, B and C'")

    # ---- reading the files ---------------------------------------------------------------------------
    internal = tmp / "internal"
    (internal / "career-fairs").mkdir(parents=True)
    xlsx(internal / "career-fairs" / "fairs.xlsx", FAIRS)
    (internal / "first-destination.json").write_text(json.dumps(SURVEY))
    logged = []
    data = C.build(internal, tmp / "careers.json", log=logged.append)
    assert json.loads((tmp / "careers.json").read_text()) == data
    fairs = data["fairs"]
    assert fairs["terms"] == ["Spring 2025", "Fall 2025"], "sheets named by term, oldest first"
    assert any("'Notes'" in m for m in logged), "other sheets are skipped, with a note"
    by_name = {e["name"]: e for e in fairs["employers"]}
    assert "STEM" not in by_name and "Employer Name" not in by_name, "the title row above the header isn't an employer"
    robotics = by_name["Sample Robotics, Inc."]
    assert robotics["terms"] == ["Spring 2025", "Fall 2025"], "one employer however it's spelled; the newest spelling"
    assert "Quiet Labs \u2013 West" in by_name, "inline text, and UTF-8 that was misread as Windows-1252, repaired"
    assert len(fairs["employers"]) == 9
    mech = data["survey"]["departments"]["mechanical"]["employers"]
    assert [r["name"] for r in mech[:3]] == ["Big Rail Corp.", "Mid Motors", "Alpha Drones"], "most reported first"
    assert mech[2]["count"] == "2-4" and mech[1]["count"] == "5-9" and mech[0]["low"] == 12
    print("✓ the survey file and the fair workbooks are read: title rows, shared and inline text, spellings")

    bad = dict(SURVEY, departments={"mechanical": {"employers": [["Example Aerospace Co.", "3", 70]]}})
    (tmp / "bad.json").write_text(json.dumps(bad))
    raises(lambda: C.read_survey(tmp / "bad.json"), "count '3'")
    (tmp / "bad.json").write_text(json.dumps(dict(SURVEY, departments={"aeronautics": {}})))
    raises(lambda: C.read_survey(tmp / "bad.json"), "unknown department 'aeronautics'")
    (tmp / "bad.json").write_text(json.dumps({k: v for k, v in SURVEY.items() if k != "graduates"}))
    raises(lambda: C.read_survey(tmp / "bad.json"), "'graduates' is missing")
    bad = dict(SURVEY, departments={"civil": {"employers": [["Widget Bridges", "<5", 0]]}})
    (tmp / "bad.json").write_text(json.dumps(bad))
    raises(lambda: C.read_survey(tmp / "bad.json"), "bad row")
    print("✓ a mistyped count, an unknown department or a missing field stops the build with a clear message")

    # ---- what the box shows --------------------------------------------------------------------------
    box = C.box(["mech"], data)
    assert box["departments"] == [{"name": "Mechanical Engineering", "employers": [
        "Big Rail", "Mid Motors", "Alpha Drones", "Beta Labs", "Example Aerospace", "Gamma Gears"]}], \
        "six employers, most reported first, then alphabetical; never by pay (Zed Works pays most)"
    assert box["fairs"] == {"kind": "related", "employers": ["Sample Robotics", "Lone Fair Energy"]}, \
        "related industries, most fairs first, without employers the survey line already names"
    assert box["graduates"] == SURVEY["graduates"] and box["terms"] == ["Spring 2025", "Fall 2025"]

    ece = C.box(["ece"], data)["departments"][0]
    assert ece == {"name": "Electrical & Computer Engineering",
                   "employers": ["Volt Power", "Chip Makers", "Alpha Circuits", "Logic Systems"]}, \
        "the two survey groups merge, one employer counted across both"
    assert C.box(["cs"], data)["departments"][0]["employers"] == ["the University of Example"]

    two = C.box(["cs", "ece"], data)
    assert [d["name"] for d in two["departments"]] == ["Kahlert School of Computing", "Electrical & Computer Engineering"]
    assert two["fairs"]["employers"] == ["Demo Software", "Example Aerospace", "Lone Fair Energy"], \
        "industries of both departments"

    crowded = {"survey": None, "fairs": {"terms": ["Fall 2025"], "employers": [
        {"name": f"Example Defense {c}", "industry": "Defense", "terms": ["Fall 2025"]} for c in "ABCDEFGHI"] + [
        {"name": "Example Software", "industry": "Internet & Software", "terms": ["Fall 2025"]}]}}
    assert "Example Software" in C.box(["ece", "cs"], crowded)["fairs"]["employers"], "one department can't fill the line"

    mse = C.box(["mse"], data)
    assert mse["departments"] == [] and mse["graduates"] == "", "no survey employers: no line, no survey credit"
    assert mse["fairs"]["employers"] == ["Example Aerospace", "Sample Robotics", "Big Rail"]

    alone = C.box([], data)
    assert alone["departments"] == []
    assert alone["fairs"] == {"kind": "every", "employers": [
        "Demo Software", "Example Aerospace", "Sample Robotics", "Widget Bridges"]}, \
        "no department: employers at every fair, alphabetical"
    only_construction = {"survey": None, "fairs": {"terms": fairs["terms"], "employers": [
        e for e in fairs["employers"] if e["industry"] in ("Construction", "Civil Engineering")]}}
    fallback = C.box(["bme"], only_construction)
    assert fallback["fairs"] == {"kind": "often", "employers": ["Smith & Company", "Widget Bridges"]}, \
        "nothing related: the most frequent employers, since fewer than four came to every fair"
    many = {"survey": None, "fairs": {"terms": ["Fall 2025"], "employers": [
        {"name": f"Example {c}", "industry": "Research", "terms": ["Fall 2025"]} for c in "LKJIHGFEDCBA"]}}
    assert C.box([], many)["fairs"]["employers"] == [f"Example {c}" for c in "ABCDEFGHIJ"], "at most ten"
    print("✓ the box: survey employers per department, related fair employers, the fallback without a department")

    empty = C.build(tmp / "nothing-here", tmp / "empty.json", log=lambda m: None)
    assert empty["survey"] is None and empty["fairs"] is None
    assert C.load(tmp / "empty.json") == empty and C.box(["mech"], empty) is None
    assert C.load(tmp / "missing.json") is None
    (tmp / "broken.json").write_text("{")
    assert C.load(tmp / "broken.json") is None
    print("✓ without the internal files the build still writes a valid file, and the box is left out")
    print("All career data checks passed.")


if __name__ == "__main__":
    main()
