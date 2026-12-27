"""Where the college's recent graduates work (U Career Success's first-destination survey) and which employers
came to the U's STEM career fairs: data the college has but doesn't publish. The chat-summary PDF shows a few
employers from it on page 1; the chat doesn't use it. See docs/ARCHITECTURE.md,
"Career data".

    python -m app.sync careers    # data/internal/ -> data/careers.json
"""

import json
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

from . import config
from .store import write_atomic

# The survey's groups, as its dashboard names the departments.
DEPARTMENTS = ("biomedical", "chemical", "civil", "computer engineering", "computing", "electrical and computer",
               "materials", "mechanical")
# Which survey groups each department site's line draws on, merged in this order.
SURVEY_GROUPS = {"mech": ("mechanical",), "bme": ("biomedical",), "che": ("chemical",), "civil": ("civil",),
                 "ece": ("electrical and computer", "computer engineering"), "mse": ("materials",),
                 "cs": ("computing",)}
# Career fair employers related to each department, by the fair lists' own industry labels.
INDUSTRIES = {
    "mech": {"Aerospace", "Defense", "Manufacturing", "Automotive", "Energy"},
    "bme": {"Medical Devices", "Biotech & Life Sciences", "Healthcare", "Pharmaceuticals"},
    "che": {"Oil & Gas", "Manufacturing", "Food & Beverage", "CPG - Consumer Packaged Goods", "Pharmaceuticals",
            "Natural Resources", "Energy"},
    "civil": {"Civil Engineering", "Construction", "Engineering & Construction", "Environmental Services",
              "Architecture and Planning"},
    "ece": {"Electronic & Computer Hardware", "Utilities and Renewable Energy", "Defense", "Aerospace", "Energy"},
    "mse": {"Manufacturing", "Natural Resources", "Electronic & Computer Hardware", "Aerospace"},
    "cs": {"Internet & Software", "Information Technology", "Electronic & Computer Hardware", "Financial Services",
           "Investment Banking"},
}
MAX_EMPLOYERS = 16
MAX_NAME = 40  # longer names wrap over several lines of the narrow columns, so they're left out
TERM_RE = re.compile(r"^(Spring|Summer|Fall) (\d{4})$")
SEASONS = {"Spring": 0, "Summer": 1, "Fall": 2}
SUFFIX_RE = re.compile(r"(?:,\s*|\s+)(?:inc\.?|incorporated|llc\.?|llp\.?|lp\.?|corp\.?|corporation|co\.|company|"
                       r"ltd\.?)$", re.I)


# ---- names -------------------------------------------------------------------------------------------------

def display(name: str) -> str:
    """The name without legal suffixes ("Example Aerospace Co., Inc." -> "Example Aerospace"). "Smith & Company"
    stays whole, and "The Example Company" becomes "Example"."""
    out = name.strip()
    while m := SUFFIX_RE.search(out):
        rest = out[:m.start()].strip()
        if not rest or re.search(r"(?:&|\band)$", rest, re.I):
            break
        out = rest
    if out != name.strip() and out.lower().startswith("the ") and len(out) > 4:
        out = out[4:]
    return out


def _key(name: str) -> str:
    """For matching one employer across lists: "Example Aerospace, Inc." and "Example Aerospace" are the same."""
    return re.sub(r"[^a-z0-9]", "", display(name).lower().removeprefix("the "))


def _words(name: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", display(name).lower().removeprefix("the ")))


def _shown(name: str, shown: list[tuple[str, ...]]) -> bool:
    """Already in the box: the same name, or one that starts with the other's words ("Example" and "Example
    Health")."""
    w = _words(name)
    return any(w[:min(len(w), len(s))] == s[:min(len(w), len(s))] for s in shown if w and s)


def _unmangle(text: str) -> str:
    """UTF-8 text that was read as Windows-1252 somewhere on the way ("â€“" for an en dash)."""
    if "â€" in text or "Ã" in text:
        try:
            return text.encode("cp1252").decode("utf-8")
        except UnicodeError:
            pass
    return text


# ---- building data/careers.json ----------------------------------------------------------------------------

def _count(raw) -> tuple[int, str]:
    """(lower bound, as shown) from a count as the dashboard prints it. Its lists need two graduates, so "<5" is 2-4."""
    raw = str(raw).strip()
    if raw == "<5":
        return 2, "2-4"
    if raw == "5-9":
        return 5, "5-9"
    if raw.isdigit() and int(raw) >= 10:
        return int(raw), raw
    raise ValueError(f"count {raw!r}: expected '<5', '5-9' or a number of 10 or more")


def read_survey(path: Path) -> dict:
    data = json.loads(path.read_text())
    for field in ("source", "graduates", "refreshed"):
        if not str(data.get(field) or "").strip():
            raise ValueError(f"{path.name}: '{field}' is missing")
    departments = {}
    for key, dept in (data.get("departments") or {}).items():
        if key not in DEPARTMENTS:
            raise ValueError(f"{path.name}: unknown department {key!r}; use one of {list(DEPARTMENTS)}")
        out = {}
        for kind in ("employers", "titles"):
            rows = []
            for row in dept.get(kind) or []:
                if not isinstance(row, list) or len(row) != 3:
                    raise ValueError(f"{path.name}: bad row in {key} {kind}: {row} (expected [name, count, pay])")
                name, count, pay = row
                try:
                    low, shown = _count(count)
                except ValueError as e:
                    raise ValueError(f"{path.name}: {key} {kind}, {name!r}: {e}") from None
                if not str(name).strip() or not isinstance(pay, (int, float)) or pay <= 0:
                    raise ValueError(f"{path.name}: bad row in {key} {kind}: {row}")
                rows.append({"name": str(name).strip(), "low": low, "count": shown})  # pay is left out: it isn't used
            out[kind] = sorted(rows, key=lambda r: (-r["low"], r["name"].lower()))  # never by pay
        departments[key] = out
    return {"source": data["source"], "graduates": data["graduates"], "refreshed": data["refreshed"],
            "departments": departments}


_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _column(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref)[0]:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(path: Path) -> list[tuple[str, list[list[str]]]]:
    """[(sheet name, rows of cell text)] from an .xlsx file, with the standard library only."""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{_NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{_NS}t")))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        out = []
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).iter(f"{_NS}sheet"):
            target = rels[sheet.get(_REL)].lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            rows = []
            for row in ET.fromstring(z.read(target)).iter(f"{_NS}row"):
                cells: dict[int, str] = {}
                for c in row.iter(f"{_NS}c"):
                    v, kind = c.find(f"{_NS}v"), c.get("t")
                    if kind == "s" and v is not None:
                        text = shared[int(v.text)]
                    elif kind == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(f"{_NS}t"))
                    else:
                        text = v.text if v is not None and v.text else ""
                    cells[_column(c.get("r"))] = " ".join(_unmangle(text).split())
                rows.append([cells.get(i, "") for i in range(max(cells, default=-1) + 1)])
            out.append((sheet.get("name").strip(), rows))
    return out


def _term_order(term: str) -> tuple[int, int]:
    season, year = TERM_RE.match(term).groups()
    return int(year), SEASONS[season]


def read_fairs(paths: list[Path], log=print) -> dict:
    """Each workbook has a sheet per fair term ("Fall 2025") with "Employer Name" and "Employer Industry" columns,
    sometimes under a title row."""
    seen: dict[str, dict] = {}
    terms = set()
    for path in paths:
        for sheet, rows in read_xlsx(path):
            if not TERM_RE.match(sheet):
                log(f"[careers] {path.name}: skipped sheet {sheet!r} (its name isn't a term like 'Fall 2025')")
                continue
            lower = [[c.lower() for c in r] for r in rows]
            header = next((i for i, r in enumerate(lower) if "employer name" in r), None)
            if header is None:
                log(f"[careers] {path.name}: skipped sheet {sheet!r} (no 'Employer Name' column)")
                continue
            name_col = lower[header].index("employer name")
            industry_col = lower[header].index("employer industry") if "employer industry" in lower[header] else None
            terms.add(sheet)
            for r in rows[header + 1:]:
                name = r[name_col] if len(r) > name_col else ""
                if not name:
                    continue
                industry = r[industry_col] if industry_col is not None and len(r) > industry_col else ""
                entry = seen.setdefault(_key(name), {"name": name, "industry": industry, "terms": []})
                if sheet not in entry["terms"]:
                    entry["terms"].append(sheet)
                if _term_order(sheet) >= max(map(_term_order, entry["terms"])):  # the newest spelling and industry
                    entry["name"], entry["industry"] = name, industry or entry["industry"]
    for e in seen.values():
        e["terms"].sort(key=_term_order)
    return {"terms": sorted(terms, key=_term_order),
            "employers": sorted(seen.values(), key=lambda e: e["name"].lower())}


def _read_featured(path: Path, data: dict, hidden: set[str]) -> dict[str, list[str]]:
    """featured.txt: the employers to show first, under a [site] line per department.
    Raises on a name that isn't in that department's survey or on a fair list, so the box can't claim an employer the
    data doesn't have."""
    featured, site = {}, None
    fairs = [e["name"] for e in (data["fairs"] or {}).get("employers", [])]
    for line in path.read_text().splitlines() if path.exists() else []:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            site = line.strip("[] ")
            if site not in INDUSTRIES:
                raise ValueError(f"{path.name}: unknown department [{site}]")
            surveyed = [e["name"] for e in (_survey_rows(data["survey"], site) if data["survey"] else [])]
            known = {_key(name): name for name in fairs + surveyed}
            featured[site] = []
        elif site is None:
            raise ValueError(f"{path.name}: {line!r} comes before any [department] line")
        elif _key(line) not in hidden:
            if _key(line) not in known:
                raise ValueError(f"{path.name}: {line!r} isn't in the data for [{site}]")
            featured[site].append(known[_key(line)])
    return featured


def build(internal: Path | None = None, out: Path | None = None, log=print) -> dict:
    """Reads data/internal/ and writes data/careers.json. Missing inputs give a valid file without that part."""
    internal, out = internal or config.INTERNAL_DIR, out or config.CAREERS_PATH
    data = {"built": date.today().isoformat(), "survey": None, "fairs": None}
    survey = internal / "first-destination.json"
    if survey.exists():
        data["survey"] = read_survey(survey)
        log(f"[careers] survey: {len(data['survey']['departments'])} departments")
    else:
        log(f"[careers] no {survey}: the PDF will show no survey employers")
    books = sorted((internal / "career-fairs").glob("*.xlsx"))
    if books:
        data["fairs"] = read_fairs(books, log)
        log(f"[careers] career fairs: {len(data['fairs']['employers'])} employers over "
            f"{len(data['fairs']['terms'])} terms")
    else:
        log(f"[careers] no workbooks in {internal / 'career-fairs'}: the PDF will show no career fair employers")
    hide = internal / "hide.txt"
    hidden = {_key(line) for line in hide.read_text().splitlines() if line.strip()} if hide.exists() else set()
    for part in [data["fairs"], *(data["survey"] or {}).get("departments", {}).values()]:
        if part and hidden:
            part["employers"] = [e for e in part["employers"] if _key(e["name"]) not in hidden]
    data["featured"] = _read_featured(internal / "featured.txt", data, hidden)
    write_atomic(out, data)
    log(f"[careers] wrote {out}")
    return data


# ---- the summary PDF's box ---------------------------------------------------------------------------------

def load(path: Path | None = None) -> dict | None:
    path = path or config.CAREERS_PATH
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as e:
        print(f"[careers] can't read {path}: {type(e).__name__}", flush=True)
        return None


def _survey_rows(survey: dict, site: str) -> list[dict]:
    merged: dict[str, dict] = {}
    for group in SURVEY_GROUPS.get(site, ()):
        for r in survey["departments"].get(group, {}).get("employers", []):
            k = _key(r["name"])
            if k in merged:
                merged[k]["low"] += r["low"]
            else:
                merged[k] = dict(r)
    return sorted((r for r in merged.values() if len(display(r["name"])) <= MAX_NAME),
                  key=lambda r: (-r["low"], r["name"].lower()))


def _take_turns(queues: list[list[dict]], limit: int) -> list[dict]:
    """Up to `limit` different employers, one from each department in turn, so one can't fill the list."""
    queues, picked, seen = [list(q) for q in queues], [], set()
    while any(queues) and len(picked) < limit:
        for queue in queues:
            while queue and _key(queue[0]["name"]) in seen:
                queue.pop(0)
            if queue and len(picked) < limit:
                picked.append(queue.pop(0))
                seen.add(_key(picked[-1]["name"]))
    return picked


def box(sites: list[str], data: dict | None = None) -> list[str] | None:
    """The PDF's employers for a chat about these departments (site keys, as summary.departments() gives them): the
    featured ones, then where graduates went, then career fair employers. None without a department or
    career data. data is careers.json; read fresh by default."""
    data = load() if data is None else data
    survey, fairs = (data or {}).get("survey"), (data or {}).get("fairs")
    featured = (data or {}).get("featured") or {}
    picked = _take_turns([[{"name": n} for n in featured.get(s, [])] for s in sites], MAX_EMPLOYERS)
    shown = [_words(e["name"]) for e in picked]
    picked += _take_turns([[e for e in _survey_rows(survey, s) if not _shown(e["name"], shown)] for s in sites]
                          if survey else [], MAX_EMPLOYERS - len(picked))
    room = MAX_EMPLOYERS - len(picked)
    if room and fairs and fairs.get("employers") and fairs.get("terms"):
        shown = [_words(e["name"]) for e in picked]
        pool = sorted((e for e in fairs["employers"]
                       if len(display(e["name"])) <= MAX_NAME and not _shown(e["name"], shown)),
                      key=lambda e: (-len(e["terms"]), e["name"].lower()))
        related = _take_turns([[e for e in pool if e["industry"] in INDUSTRIES.get(s, set())] for s in sites], room)
        picked += related
    return [display(e["name"]) for e in picked] or None
