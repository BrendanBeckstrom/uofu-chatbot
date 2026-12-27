"""A small BM25 keyword index over document chunks. No embeddings API needed."""

import math
import re
from array import array
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from . import config
from .campus import KEY as CAMPUS_KEY
from .extract import chunk_text, split_pages

STOPWORDS = set("""
a an and are as at be been but by can could do does for from had has have how i if in into is it its
me my of on or our so than that the their them then there these they this to us was we were what when
where which who why will with would you your about any all also am get just more most not only other
some such tell want know please help need find
""".split())

# Common shorthand people type -> words that actually appear on the sites.
ALIASES = {
    "ai": "artificial intelligence", "ap": "advanced placement", "ece": "electrical computer", "bme": "biomedical", "chpe": "chemical", "che": "chemical",
    "cvee": "civil environmental", "mse": "materials", "mech": "mechanical", "cs": "computing computer science",
    "soc": "computing", "kahlert": "computing", "grad": "graduate", "undergrad": "undergraduate",
    "phd": "doctoral graduate", "ms": "master graduate", "master": "graduate", "masters": "graduate", "ta": "teaching assistant",
    "advisor": "advising", "advisors": "advising", "advising": "advisor", "majors": "degree program",
    "major": "degree program", "apply": "admission", "applying": "admission",
    "scholarship": "scholarships financial", "tuition": "cost financial", "cost": "tuition", "costs": "tuition", "ambassador": "ambassadors",
    "extra": "additional", "class": "course", "classes": "courses",
    "housing": "living learning floor", "dorm": "housing living learning floor", "dorms": "housing living learning floor",
}

# "Which companies hire your grads?" shares almost no words with the few pages that list employers, so when a query
# asks that, search puts these passages first: (words naming the field, page, words in the passage).
HIRING_RE = re.compile(
    r"\b(?:who|compan(?:y|ies)|employers?|firms?)\b.*\b(?:hir(?:e|es|ed|ing)|recruit\w*|employ\w*|grads|graduates|alumni)\b|"
    r"\b(?:hir(?:e|es|ed|ing)|recruit\w*)\b.*\b(?:grads|graduates|engineers?|alumni|from the (?:u|university))\b|"
    r"\b(?:grads|graduates|alumni)\b.*\b(?:work|working|jobs|employ\w*|hired|end up|compan(?:y|ies))\b|"
    r"\bengineers?\b.*\b(?:employers|employed|hired|get jobs)\b", re.I)
NOT_HIRING_RE = re.compile(r"\b(?:tas?|teaching assistants?|on[- ]campus|work[- ]study|student (?:jobs?|workers?|employees?)|"
                           r"faculty|professors?|our (?:company|firm|team)|my (?:company|firm|team)|salar\w+)\b", re.I)
EMPLOYER_PASSAGES = [
    (re.compile(r"\bchem\w*|\bche\b|\bchpe\b", re.I), "https://www.che.utah.edu/prospective",
     "list of companies that have hired"),
    (re.compile(r"\belectric\w*|\bcomputer eng\w*|\bece\b", re.I), "https://www.ece.utah.edu/future-students",
     "Who Hires Our Graduates"),
    (re.compile(r"\bmaterials?\b|\bmetallurg\w*|\bmse\b", re.I), "https://mse.utah.edu/prospective-students-page",
     "where our graduating students have gone"),
    (re.compile(r"\bgam(?:es?|ing)\b", re.I), "https://games.utah.edu/about-utah-games/alumni",
     "where our students are working"),
]
OTHER_FIELD_RE = re.compile(r"\bmech\w*|\bcivil\b|\benvironmental\b|\bbiomed\w*|\bbme\b|\bcomput\w*|\bcs\b|\bsoftware\b|"
                            r"\bnuclear\b|\brobot\w*", re.I)

# AP credit questions name a course ("CS 1400"), so that course's own pages used to push the credit table out.
AP_RE = re.compile(r"\b(?:ap|advanced placement)\b.*\b(?:credits?|scores?|exams?|tests?|count)\b|"
                   r"\b(?:credits?|scores?|got an? [345]|exams?)\b.*\b(?:ap|advanced placement)\b", re.I)
AP_PASSAGE = ("https://admissions.utah.edu/information-resources/prior-learning-credit/advanced-placement-credit",
              "advanced placement (ap) exam can earn")

TOKEN_RE = re.compile(r"[a-z0-9]+")
# PDFs often set "ff", "fi" and "fl" as one character, so "diﬀerential" never matched "differential"
LIGATURES = str.maketrans({"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
                           "\ufb05": "st", "\ufb06": "st"})
COURSE_RE = re.compile(r"\b([a-z]{2,5})(\d{4})\b")  # "cs1400" -> "cs 1400", the way the schedule writes it
CODE_RE = re.compile(r"(?=\b([a-z]{2,5}(?: [a-z]{2})? \d{4})\b)")  # "cs 2420", "me en 2010" (overlapping)


def _stem(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def as_of(doc: dict) -> str:
    """A post's publication date, or when a page or file was last updated (YYYY-MM-DD, or "")."""
    return ((doc.get("date") if doc.get("type") == "post" else doc.get("modified")) or "")[:10]


def years_old(day: str, today: date | None = None) -> int | None:
    """Whole years since an ISO date, or None when there's no usable date."""
    try:
        then = date.fromisoformat(day[:10])
    except (TypeError, ValueError):
        return None
    today = today or date.today()
    return today.year - then.year - ((today.month, today.day) < (then.month, then.day))


def is_old(day: str, today: date | None = None) -> bool:
    n = years_old(day, today)
    return n is not None and n >= config.OLD_AFTER_YEARS


def tokenize(text: str, expand: bool = False) -> list[str]:
    toks = TOKEN_RE.findall(COURSE_RE.sub(r"\1 \2", text.translate(LIGATURES).lower()))
    if expand:
        toks = toks + [w for t in toks if t in ALIASES for w in ALIASES[t].split()]
    return [_stem(t) for t in toks if t not in STOPWORDS and len(t) > 1]


class SearchIndex:
    K1, B = 1.4, 0.75
    TITLE_BONUS = 1.5       # extra idf-weighted credit when a query term is in the title or URL
    NEWS_WEIGHT = 0.8       # prefer evergreen pages over news posts
    DOC_WEIGHT = 0.8        # PDFs and handbook pages: strong for planning questions, below pages for general ones
    OLD_WEIGHT = 0.75       # anything past config.OLD_AFTER_YEARS, so a newer page on the same topic comes first
    CAMPUS_WEIGHT = 0.5     # campus office and lab sites (app/campus.py), so the college's own page comes first;
                            # at 0.8, financialaid.utah.edu's scholarship pages outranked price.utah.edu/scholarships
    COURSE_WEIGHT = 0.8     # class schedule entries (app/schedule.py): a subject's term list matched "what classes
                            # do sophomores take in spring" better than the 4-year plan did
    NAMED_COURSE = 2.0      # the schedule entry of a course the question names by code, like "CS 2420"
    PER_FOLDER = 2          # max pages from one parent folder, so a set of sibling stubs (".../aerospace",
                            # ".../energy-systems", each just "Affiliated Faculty: TBA") can't crowd out the overview

    def __init__(self, docs: dict[str, dict]):
        # A background sync edits the store's dict while this index is still in use, so keep a copy.
        self.docs = {k: d for k, d in docs.items() if d["url"].rstrip("/") not in config.NOT_INDEXED}
        today = date.today()
        self.old = {k for k, d in self.docs.items() if is_old(as_of(d), today)}
        self.built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.excluded: set[str] = set()  # URLs found to be gone since the last rebuild
        self.chunks: list[tuple[str, str]] = []  # (doc key, text)
        # term -> (chunk numbers, counts). Arrays take 8 bytes a pair where tuples took ~100: with the campus sites
        # the tuples alone needed about 350 MB of the hosted server's 1 GB.
        self.postings: dict[str, tuple[array, array]] = {}
        self.lengths = array("I")
        self.doc_terms: dict[str, set[str]] = {}
        for key, d in self.docs.items():
            self.doc_terms[key] = set(tokenize(" ".join([
                d["title"], urlparse(d["url"]).path.replace("-", " "), d.get("context", "")])))
            title_toks = tokenize(d["title"])
            for piece in self._pieces(d):
                idx = len(self.chunks)
                self.chunks.append((key, piece))
                toks = tokenize(piece) + title_toks
                self.lengths.append(len(toks))
                for term, tf in Counter(toks).items():
                    ids, tfs = self.postings.get(term) or self.postings.setdefault(term, (array("I"), array("I")))
                    ids.append(idx)
                    tfs.append(tf)
        self.avg_len = sum(self.lengths) / max(len(self.lengths), 1)
        listed = {url: words.lower() for _, url, words in EMPLOYER_PASSAGES} | dict([AP_PASSAGE])
        self.passages = {}  # page -> the number of its passage that _first_chunks() shows
        for idx, (key, text) in enumerate(self.chunks):
            url = self.docs[key]["url"].rstrip("/")
            if url in listed and listed[url] in text.lower():
                self.passages.setdefault(url, idx)
        self.course_codes = {}  # "cs 2420" -> the key of its class schedule entry
        for key, d in self.docs.items():
            m = re.match(r"([A-Z]{2,5}(?: [A-Z]{2})? \d{4})\b", d["title"]) if d["type"] == "course" else None
            if m:
                self.course_codes[m[1].lower()] = key

    @staticmethod
    def _pieces(d: dict) -> list[str]:
        if d["type"] != "pdf":
            return chunk_text(d["text"])
        return [f"[Page {n}] {piece}" for n, text in split_pages(d["text"]).items() for piece in chunk_text(text)]

    def _first_chunks(self, query: str) -> list[int]:
        """Passages to show ahead of the ranking: the AP credit table's page, or the lists of who hires graduates of the
        fields a query names (of any field if it names none)."""
        if AP_RE.search(query):
            return [self.passages[AP_PASSAGE[0]]] if AP_PASSAGE[0] in self.passages else []
        if not HIRING_RE.search(query) or NOT_HIRING_RE.search(query):
            return []
        named = [p for p in EMPLOYER_PASSAGES if p[0].search(query)]
        if not named and OTHER_FIELD_RE.search(query):
            return []
        return [self.passages[url] for _, url, _ in named or EMPLOYER_PASSAGES if url in self.passages]

    def stats(self) -> dict:
        types = Counter(d["type"] for d in self.docs.values())
        return {"built_at": self.built_at, "docs": len(self.docs), "chunks": len(self.chunks), "old": len(self.old), **types}

    def exclude(self, url: str):
        self.excluded.add(url.rstrip("/"))

    def search(self, query: str, k: int = 6, per_doc: int = 2) -> list[dict]:
        terms = set(tokenize(query, expand=True))
        if not terms:
            return []
        named = {self.course_codes.get(c) for c in CODE_RE.findall(COURSE_RE.sub(r"\1 \2", query.lower()))}
        n = len(self.chunks)
        scores: dict[int, float] = defaultdict(float)
        idfs = {}
        for term in terms:
            posting = self.postings.get(term)
            if not posting:
                continue
            df = len(posting[0])
            idf = idfs[term] = math.log(1 + (n - df + 0.5) / (df + 0.5))
            for idx, tf in zip(*posting):
                norm = tf + self.K1 * (1 - self.B + self.B * self.lengths[idx] / self.avg_len)
                scores[idx] += idf * tf * (self.K1 + 1) / norm

        ranked = []
        for idx, score in scores.items():
            key = self.chunks[idx][0]
            kind = self.docs[key]["type"]
            if kind == "post":
                score *= self.NEWS_WEIGHT
            elif kind in ("pdf", "handbook"):
                score *= self.DOC_WEIGHT
            elif kind == "course":
                score *= self.COURSE_WEIGHT
            if key in self.old:
                score *= self.OLD_WEIGHT
            if key.startswith(CAMPUS_KEY):
                score *= self.CAMPUS_WEIGHT
            if key in named:
                score *= self.NAMED_COURSE
            score += self.TITLE_BONUS * sum(idf for t, idf in idfs.items() if t in self.doc_terms[key])
            ranked.append((score, idx))
        first = self._first_chunks(query)
        if first:
            top = max((score for score, _ in ranked), default=0)
            ranked = [(top + len(first) - i, idx) for i, idx in enumerate(first)] + \
                     [r for r in ranked if r[1] not in first]
        ranked.sort(reverse=True)

        results, per, folders, seen = [], Counter(), Counter(), set()
        for score, idx in ranked:
            key, text = self.chunks[idx]
            doc = self.docs[key]
            if per[key] >= per_doc or doc["url"].rstrip("/") in self.excluded:
                continue
            if text in seen:  # the same text in another file, like the notes page all four tuition PDFs share
                continue
            if not per[key] and doc["type"] == "page":
                u = urlparse(doc["url"].rstrip("/"))
                folder = u.netloc + u.path.rsplit("/", 1)[0]
                if folders[folder] >= self.PER_FOLDER:
                    continue
                folders[folder] += 1
            per[key] += 1
            seen.add(text)
            results.append({
                "title": doc["title"], "url": doc["url"], "type": doc["type"], "site": doc["site"],
                "date": (doc.get("date") or "")[:10], "updated": (doc.get("modified") or "")[:10],
                "score": round(score, 2), "text": text, "length": len(doc["text"]),
            })
            if len(results) >= k:
                break
        return results

    def lookup(self, url: str) -> dict | None:
        url = url.rstrip("/")
        return next((d for d in self.docs.values() if d["url"].rstrip("/") == url), None)

    def latest_posts(self, n: int = 4, site: str = "price") -> list[dict]:
        posts = [d for d in self.docs.values() if d["type"] == "post" and d["site"] == site]
        posts.sort(key=lambda d: d.get("date") or "", reverse=True)
        return [{"title": p["title"], "url": p["url"], "date": (p.get("date") or "")[:10]} for p in posts[:n]]
