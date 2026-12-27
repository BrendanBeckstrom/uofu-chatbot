# How the code works

This explains how the Price Engineering Assistant is put together, for whoever maintains it next. Read the
[README](../README.md) first for setup. For step-by-step changes ("how do I change X?"), see
[MAKING_CHANGES.md](MAKING_CHANGES.md). What changes before it goes public on the college website is in
[GOING_LIVE.md](GOING_LIVE.md).

The code keeps comments to a minimum on purpose; this document and those two are where the explanations live.

## The big picture

The assistant has three parts:

1. **A local copy of the college's websites.** `app/sync.py` copies every published page and news post from
   price.utah.edu and the seven department sites through their public WordPress API. `app/documents.py` adds
   the departments' handbooks, 4-year plans and flowcharts (PDFs) and the CS handbook website, and
   `app/schedule.py` the University class schedule for the subjects engineering students take, and
   `app/campus.py` the campus office, lab and center sites the college's pages link to. Everything lands in
   `data/docs.json`, and `app/index.py` builds a keyword search index from it.
2. **An answer loop.** For each question, `app/chat.py` searches that index, then lets Claude (Haiku 5.5)
   answer. Claude can search again, read any utah.edu page or PDF live, and check the college events
   calendar. The answer streams back with links to the pages used.
3. **A chat widget.** `web/widget.js` is one self-contained script that any page can include. It draws the
   chat window and talks to the server. The hosted beta's pages also load `web/wake.js`, which shows a
   "Starting up" screen while the sleeping server wakes ([DEPLOY.md](DEPLOY.md#settings-on-cloud-run)).

`app/server.py` (FastAPI) connects them, and `app/guard.py` sits in front of the answer loop to stop abuse and
cap spending. The hosted beta runs the same server on Cloud Run and the pages on Firebase Hosting, behind a
shared password; [DEPLOY.md](DEPLOY.md) covers that setup.

## What happens when someone asks a question

1. **Widget** (`web/widget.js`): on first use it gets a signed browser token from `POST /api/token`. In the
   hosted beta, the login page (`web/login.html`) gets the token instead, and only for the right password. It sends
   `POST /api/chat` with the message, the session ID and, if the visitor picked one on the welcome screen,
   their audience (`prospective` or `current`). The token is stored in `localStorage`, the conversation in
   `sessionStorage`.
2. **Server** (`app/server.py`, `chat()`):
   - Checks the token, then the rate limits per browser, per IP and overall (`guard.check_all`), then the
     limit on answers running at once.
   - Kicks off a background "has the site changed?" check if one is due (`Syncer.maybe_sync`).
   - Streams the answer as server-sent events, with a 90-second ceiling.
3. **Answer loop** (`app/chat.py`, `ChatEngine._answer`):
   1. With no API key, or no credits, it returns search results without AI (`_offline_answer`).
   2. It enforces the per-conversation caps (turns, context size) and reserves money from the daily budget
      (`guard.spend`).
   3. A repeated first question is served from a 6-hour answer cache.
   4. It asks the scope gate (`app/scope.py`) about the message, then searches the index.
      The gate is a tiny Haiku call that labels the message `in_scope`, `out_of_scope`, `coursework`,
      `injection` or `crisis`. Every label except `in_scope` gets a fixed, pre-written reply and stops there.
      Crisis messages get support resources and are not written to the log.
      The gate also writes a search query that stands on its own, filled in from the conversation. A
      follow-up is searched with that query, so "what are professors working on?" after a chat about the AI
      degree searches for AI research, not for the words in the message. A first message is searched as
      typed. The search waits for the gate, but an index search takes about 10 ms.
      If the gate is off or gives no query, a follow-up is searched together with the previous question
      when it has fewer than 5 meaningful words or points back with words like "those", "ones", "what
      about" or "more recent" (`FOLLOW_UP_RE`).
   5. Claude gets the system prompt (`SYSTEM_TEMPLATE`), the conversation so far, and this turn's search
      results. It may call up to 3 rounds of tools:
      - `search_site`: the local index
      - `fetch_page`: a live read of any utah.edu page, or an indexed PDF a few pages at a time
      - `get_events`: the live college calendar

      The last round has tools switched off and a nudge to write the answer.
   6. While text streams out, it watches for the prompt-leak canary. If the canary shows up, the answer is
      replaced and the turn is dropped.
   7. It saves a record of the question, the answer, its sources, tokens and cost (`app/records.py`), adds
      the cost to the day's spend, and sends the source links. The record's ID goes to the widget, so a
      thumbs up or down points at it.
4. **Widget** shows what the bot is doing ("Searching…", "Reading…"), then renders the streamed answer (only
   utah.edu links are clickable), source chips (dated only when a page is over 2 years old), and thumbs up/down.
   A thumb opens an optional popup asking what went wrong or what was good ("The feedback popup").

## Where the knowledge comes from

### Website pages and news (`app/sync.py`, `app/wp.py`, `app/store.py`)

- **Build** (`python -m app.sync build`) downloads every published page and post, 100 per request, waiting 10
  seconds between requests to the same site as each site's `robots.txt` asks. Raw API responses are kept in
  `data/raw/<site>/` so the index can be rebuilt offline (`--offline`).
- **Update** asks each site for its single most recently edited page and post (2 tiny requests). It then
  downloads only items edited after the last check (`modified_after`). The server does this in the background
  when a question arrives and the last check is over 30 minutes old.
- **Reconcile** runs weekly and finds pages that were deleted or unpublished by comparing ID lists.
- **Thin pages:** some pages build their content from theme blocks, so the API returns almost nothing. For
  those, the build reads the rendered HTML instead (`_fill_thin`).
- WPBakery page-builder markup (`[vc_row]…`) is stripped in `app/extract.py`. Base64 "raw HTML" blocks are
  decoded.

### Planning documents (`app/documents.py`)

Handbooks, 4-year plans, flowcharts and requirement checklists are mostly PDFs. They answer the "plan my
schedule" questions.

- **Finding them:** it scans the HTML of the pages already saved by the site sync for links to `.pdf` files.
  Many links are buttons whose URL is stored URL-encoded in page-builder markup (`link="url:%2F…pdf"`), so it
  looks for both forms. Nothing extra is requested from the sites to find them.
- **Choosing which ones** (`select_pdfs`):
  - A PDF is kept if its name matches `INCLUDE` (handbook, plan, flowchart, checklist, requirements…), or
    if a page linking to it does (a page titled "Flowcharts", for example). Names matching `EXCLUDE` are
    dropped either way: lesson plans, maps, sample exams, exam study guides, forms…
  - The year must be `MIN_YEAR` (5 years back) or later. The year is read from the name ("2026-2027",
    "26-27", "CY 26") or, failing that, from the upload folder.
  - Only the newest version of each document is kept: "2025-2026-Civil-Flowchart" and
    "2026-2027-Civil-Flowchart" belong to the same family (`_family`). Plans for different catalog years
    with different names (Mechanical Engineering's "4-year-Flow-Chart-…-21-22" and "4Y-Trad-Calc-CY-26")
    are all kept on purpose, because students follow the catalog year they started under.
  - URLs in `SKIP_URLS` are always left out.
- **The CS handbook** is its own website (handbook.cs.utah.edu). The newest year of each program's handbook
  is crawled from its site map.
- **Reading PDFs** (`app/extract.py`):
  - `pypdf` runs in layout mode, so a semester grid stays as "fall course | spring course" on one line. A
    page that layout mode returns empty is read in plain mode instead: the Bursar's tuition tables, replaced
    on December 1, 2026 with rotated column headings, came back empty and dropped out of the index until then.
  - Each page is stored with a `[Page N]` marker. A PDF is indexed page by page, so search results say
    which page matched, and `fetch_page` returns a few pages at a time instead of a whole 40-page handbook.
    Claude can ask for specific pages (`pages: "9-11"`) or for the pages about a topic
    (`find: "credit hours required"`), which saves a tool round on long handbooks.
  - **Degree plans** print each year's label ("Freshman year (28 credits)") beside the middle of its rows,
    so in flat text a year's first row lands above its label. `_label_plan_years` adds up the credits row
    by row to find where each year really starts, then writes a `[Freshman year (28 credits)]` heading
    above it. Without this, the model put sophomore courses in freshman year.
  - The original PDFs are kept in `data/raw/documents/`. When `EXTRACTOR_VERSION` goes up, saved files are
    re-read offline instead of downloaded again; `python -m app.sync documents --offline` does only that, with
    no requests at all.
  - Scanned-image PDFs have no text and can't be read.
- **Keeping them current:** each file's `ETag`/`Last-Modified` is saved. The weekly refresh asks "has this
  changed?", which costs one tiny request for an unchanged file. Run it by hand with
  `python -m app.sync documents`.

### Campus pages (`CAMPUS_PAGES` in `app/documents.py`)

Some common questions are answered by campus offices the college sites only link to: the WUE tuition rate
(Financial Aid), tuition and the engineering differential (the Bursar), first-generation
support, the robotics minor (the Robotics Center). These come from a fixed list of URLs instead of a whole site,
because those sites mostly cover the rest of the university and would crowd engineering pages out of search.

- They're fetched and refreshed with the planning documents (`python -m app.sync documents`), one request per
  URL, with the same per-site spacing. They're stored with `site: "campus"`; HTML pages get the type `page` and
  PDFs `pdf`, so search treats them like any other page or PDF.
- A title of `None` uses the page's own `<title>`, minus " - The University of Utah". The Bursar's fee PDFs get
  a title in the list, because their file names (`FreshSophTuitionFeeRes.pdf`) don't say what they are.
- **Tuition:** 17 of the Bursar's 2026-27 rate tables, one per audience an engineering student falls in:
  freshman/sophomore and junior/senior (resident, non-resident, WUE), graduate (general, thesis hours only,
  engineering graduate courses), the online MS in ECE, Entertainment Arts and Engineering's master's, and the
  Master of Software Development. The rest of the Bursar's list (business, law, health programs) is left out.
  They share a notes page with both engineering charges ($71.21 a credit for undergraduate courses, $101.70 for
  graduate ones); search shows that page once ("Search"). The `tuition` eval cases check them; update the
  figures each July, when the Bursar posts the new year's tables.
- **No dates for HTML pages.** These servers send no `Last-Modified`, or one that is just the time of the
  request, which would make every page look edited today. Search results show no date for them. PDFs keep the
  file date.
- Removing a URL from the list removes its page from the index at the next documents sync.
- **Leave out broad pages that overlap the college's own.** Admissions' university-wide scholarships page
  was tried and removed: it ranked first for engineering scholarship questions, so the bot answered from it
  and no longer found price.utah.edu/scholarships. Check the answer eval's scholarship cases after adding a page.
- **They aren't named in the prompt.** Listing them in `SYSTEM_TEMPLATE` and the `search_site` description cut
  how often the bot searched again (0.48–0.52 times per answer, against 0.58–0.73 without the list), and the
  expected-to-pass rate fell from 86–89% to 78–82% in the Oct 29 answer evals. Search ranks them first for
  their own questions without the hint.

### Campus sites (`SITES` in `app/campus.py`)

Whole sites, or sections of them, that the college's pages send students to: offices such as the Registrar,
Admissions, Financial Aid and Housing, and the labs and centers on engineering addresses. "Campus pages" above
is for single pages; this is for sites.

- **How they were chosen (December 2026):** the college's saved pages link to 431 other utah.edu sites. The 260
  linked at least three times were measured (robots.txt, WordPress or not, size), their home pages read once,
  and agents classified each one from that and from how the college's pages link to it: index it whole, only
  some sections (`paths`), or skip it. Skipped: the health system, staff administration, news sites, dead sites,
  and any site whose robots.txt blocks us or turns away AI crawlers.
- **robots.txt first.** A site is skipped, with a log line, if robots.txt disallows our user agent or turns away
  the AI crawlers in `AI_AGENTS` (ClaudeBot, anthropic-ai, Claude-Web, GPTBot). Add such a site only after asking
  its owners. The class schedule is the one site read despite such a request ("Class schedule").
- **Three ways to read a site.** WordPress sites through their API (pages only, not news posts; page-builder pages
  get their rendered HTML read, as in the site sync, unless the address turns out to be a PDF). Otherwise, or
  when the API lists none of the site's `paths` (a multisite subsite, custom post types), the URLs in its sitemap
  (following a sitemap index one level). Otherwise by following links from the home page, or from each listed
  path, menus included. At most `MAX_PAGES` (600) a site, with a log line when it stops early. Files (PDFs,
  images, documents) are skipped, and so is any address with a query string: on these sites `?tags=`, `?page=`,
  `?trumbaEmbed=` and `?do=edit` are blog filters, calendar pop-ups and wiki edit links, and in the first crawl
  they took up most of six sites' 600 pages. WordPress's own `?page_id=12` is kept. Pages with under `MIN_CHARS`
  (200) characters of text aren't indexed.
- **Past academic years are skipped:** an address naming a year that has ended (`cost-of-attendance-2024-2025`,
  `terms_2020_21`, award recipients for 2006-2007) is an archive whose figures read as current. That dropped
  156 pages, 138 of them Financial Aid's, whose old cost-of-attendance pages ranked above the current one.
  Current-year pages (`law-2026-2027.php`) stay until July 1 after the year ends.
- **A moved site** (its first path redirects to another utah.edu host) is read at the new address, with a log
  line asking to update its `SITES` key. When only some sections moved, give each host its own entry, as for
  `hr.utah.edu` (payroll) and `jobs.utah.edu` (student jobs).
- **Re-reads fetch only what changed.** A WordPress list costs a few requests; a sitemap page is fetched again
  only when its `<lastmod>` changes; other pages are asked "has it changed?" (ETag and Last-Modified). Pages that
  disappear drop out. Once `python -m app.sync campus` has run, the background sync repeats it weekly.
- **The first read**, on December 9, 2026, took 4¼ hours for 150 sites. After the fixes it led to (three sites
  dropped for dead or empty pages, two split where only some sections moved), 149 sites have 9,560 saved pages
  (63 MB) and 5,578 in the index, more than the college's own 4,683 and about 24 of the index's 41 million
  characters. With them the local server uses about 480 MB of memory, after the two fixes in
  "Search" (989 MB before; the hosted server has 1 GB).
- **Politeness:** 10 seconds between requests to a host, as everywhere. Sites that share a server (the labs under
  mech.utah.edu, say) are read one after another, and at most 8 servers at a time.
- **Documents:** type `page`, `site` the `SITES` key, keys starting `campus-site:`. They're built from the saved
  pages by the current rules, so narrowing a site's `paths` takes effect with `campus --offline`, no re-read.
  A page with the same text as another on its site (`/x/` and `/x/index.php`) is indexed once, at the shorter
  address. A page's date is WordPress's edit
  date, the sitemap's `<lastmod>`, or the page's own `article:modified_time`, else none. When one is old, the bot
  names the site itself as who to ask, like "the Office of the Registrar (registrar.utah.edu)".
- **Ranked below the college's own pages** by `CAMPUS_WEIGHT` (0.5, "Search"), and not named in the prompt, both
  for the reasons in "Campus pages".

### Class schedule (`app/schedule.py`)

Which courses run in which term, with their sections, instructors and meeting times, from the University's
class schedule (class-schedule.app.utah.edu). With each course's description and prerequisites, it answers
"is CS 3500 offered in the spring?" and "what's my first CS class about?".

- **What's read:** the subjects in `SUBJECTS`: the engineering subjects, plus math, physics, chemistry, biology
  and writing, which appear in the departments' 4-year plans. For every term the schedule's `sitemap.xml`
  lists (main campus only), one class list per subject, then one detail page per course.
- **Documents:** one per course, titled like "CS 1400 Introduction to Computer Programming": units, enrollment
  requirement and description, then each term's sections, newest term first. And one per subject and term
  ("CS classes offered in Spring 2027", with the subject's name in the text) listing its courses. Both have the type `course` and
  the site `schedule`, and no date, so they never get the old-source note; the text says when each term was
  read.
- **Left out:** seat counts and wait lists, which change daily (the course text points to the live schedule),
  and the Asia Campus lists. Each section's Canvas syllabus link is saved in `data/raw/schedule.json` but not
  indexed.
- **Refreshing:** `python -m app.sync schedule` re-reads every class list (about 50 requests, 8–9 minutes) and
  only the course details that are new or older than `DESCRIPTION_DAYS` (90). A term that leaves the sitemap
  drops out with its courses. Once it has run, the background sync repeats it weekly with the documents
  (`RECONCILE_DAYS`). `--offline` rebuilds the documents from the saved file. The first read, on December 9,
  2026, took 3¼ hours (1,178 requests): 1,126 courses, 1,060 of them with a description, in 1,177 documents.
- **robots.txt:** the schedule's opens with "Ask AI training and scraping bots kindly to leave us alone" and
  blocks about 20 AI crawlers by name. Our user agent isn't one of them, and the rules for everyone else allow
  the pages we read, with a 2-second crawl delay (we keep 10). The maintainer decided in December 2026 to read
  it, pending confirmation from its owners (GOING_LIVE.md, "Questions for university offices").
- **Not named in the prompt or the `search_site` description**, for the reason in "Campus pages".

### Search (`app/index.py`)

The index is a BM25 keyword index over ~1,400-character chunks:

- **Repeated text is shown once.** A result whose text is identical to one already returned is skipped, so the
  notes page all 17 tuition tables share takes one slot of six, not four.
- **Ligatures:** PDFs often set "ff", "fi" and "fl" as one character ("diﬀerential"); `tokenize` turns them
  back into plain letters, or "differential" would never match.
- **Memory:** each word's list of (chunk, count) pairs is two `array`s, 8 bytes a pair; as Python tuples the
  3.4 million pairs took about 350 MB. And `docs.json` is written as ASCII (`write_atomic` in `app/store.py`):
  a single emoji made Python hold the whole 46 MB file as 4 bytes a character while reading it. Together they
  took the server from 989 to about 480 MB with the campus sites. Watch this when adding sources: the hosted
  server has 1 GB (`--memory` in `deploy/deploy.sh`).

- A match in a page's title or URL counts extra.
- News posts are weighted a little below evergreen pages.
- Campus office and lab pages score half as much (`CAMPUS_WEIGHT`, 0.5). With the 6,000 campus pages read in
  December 2026, 0.8 let Financial Aid's scholarship pages push the college's scholarships page out of the first
  search for three questions; at 0.5 the retrieval eval went from 62 to 67 of 82 (65 before the campus sites).
  Questions only a campus office answers (OPT, housing, the academic calendar) still get its pages, since no
  college page competes.
- Class schedule entries score 0.8 as much (`COURSE_WEIGHT`): without it, the term list "CH EN classes offered in
  Spring 2027" outranked the 4-year plan for "what do chemical engineering students take in the spring of
  sophomore year?".
- A course the question names by code ("CS 2420", "me en 2010", "cs2420") gets its schedule entry's score
  doubled (`NAMED_COURSE`). Without it, the CS course-list PDFs, which mention every course, ranked above it.
- Anything older than `OLD_AFTER_YEARS` (2, in `app/config.py`) scores three quarters as much, so a newer
  page on the same topic comes first. Age means a post's publication date, or a page's or PDF's last update.
  This moved the retrieval eval from 60 to 61 of 77 on Nov 11, 2026.
- URLs in `NOT_INDEXED` (`app/config.py`) are left out entirely: two national salary news posts from 2013
  and 2017 that read like current U figures.
- At most 2 pages come from the same folder, so a dozen near-empty sibling pages can't crowd out the
  overview page. Class schedule entries, which all share one folder per term, aren't limited.
- `ALIASES` expands shorthand like "ECE", "AI", "AP" or "dorm".
- A few passages come first whatever the ranking says (`_first_chunks()`), because the words people use barely
  appear on them:
  - "Which companies hire your grads?" (`HIRING_RE`, less the cases in `NOT_HIRING_RE`) gets the pages that list
    employers (`EMPLOYER_PASSAGES`): Chemical, Electrical & Computer, Materials and Games. A question naming one of
    those fields gets that field's page, one naming no field gets all four, and one naming only another field gets
    none.
  - An AP credit question gets Admissions' AP credit page.
  - Each passage is found by words on the page, so it drops out if the page is rewritten.
  - These come from the public pages. The internal career data isn't used in search.
- A result from a page over 8,000 characters says it's one excerpt of a long page, so the bot opens the page
  before saying something isn't on it.
- A course code typed without a space ("cs1400") is split to match the schedule's "CS 1400".

The server rebuilds the index when `data/docs.json` changes on disk.

Keyword search can miss a paraphrase. Claude makes up for it by searching again in other words, and embeddings
would be the natural next step.

### Old sources

Much of the sites' content is old. On Nov 11, 2026, 45% of pages, 86% of news posts and 35% of PDFs were more
than 2 years old, and the top search result was that old for 44% of the eval questions. The bot flags old
sources rather than hiding them:

- Search results and page reads show each source's date, and once it's past 2 years, its age ("7 years
  old"). The code works this out, because Haiku is unreliable at date arithmetic.
- Under the results comes "Who has current information about the older sources": the office of the site each
  old result came from. The offices, with phone and general email, are the `office` entries in
  `config.SITES`, taken from each department's contact page or footer. Campus pages get the college office.
- The prompt's "Dates and old information" section has the bot look for something newer first (a newer
  result, one more search, or the live page). If nothing newer turns up, it gives what it found with its date,
  one sentence saying it's over 2 years old and may be out of date (for salaries, costs, statistics and
  rankings, too old to rely on), and that office. It leaves the note out for recent sources and for questions
  about past events.
- The `old-info` eval cases check both sides: an old salary page gets the note and the office, a fresh
  contact page and a past news story get none.

### Live reads (`app/live.py`) and events (`app/events.py`)

`fetch_page` reads any `*.utah.edu` page or PDF:

- It checks that the host resolves to a public address, re-checks every redirect, caps the size, and caches
  the last 200 pages for an hour.
- An indexed PDF is served from the index without a network request. So is a subject's class list, because the
  saved list is complete and short, while the live page repeats every course's description.
- **Long pages** (`page_view()` in `app/chat.py`): 8,000 characters reach the model. A longer page is cut to its
  first 4,000 characters plus the sections that best match the tool's `find` words, or the question if there are
  none. It says that parts were left out.
- **Tables** (`_label_tables()` in `app/extract.py`): each row of a table with a heading row of 3 or more columns
  becomes one line with every cell named ("Score: 3 | 2025-26 to 2026-27: CS 1400"). As bare text, the bot read
  the AP credit table off the wrong year's column. Only live reads do this; the index keeps plain text.

The calendar comes from the college's public Trumba JSON feed (`uu-college-of-engineering`), cached for 15
minutes.

## Chat summary PDF (`app/summary.py`, `POST /api/summary`)

The widget's header has a download icon ("Download PDF summary"). It's greyed out, with the reason in its
tooltip, until the chat has an answer. While the PDF is made, a spinning ring takes the icon's place (it
pulses instead for people who turn off animations) and a status line shows under the header; a check mark
shows for two seconds once it's saved. The
visitor gets a branded take-home page: an AI summary of their chat on top, a box of employers
built in code from U Career Success data ("Career data" below), then "About the Price College", highlights
picked for what they talked about.

1. **The chat comes from the server**, not the browser: the session's own question-and-answer pairs. A
   transcript sent by the browser could be edited to make a U-branded PDF say anything. Only the browser that
   held the chat can download it, and only while the chat is open (30 idle minutes, and on the hosted beta, until
   the server sleeps). Declined and crisis turns are left out.
2. **Highlight candidates are found in code.** The chat's departments are the ones the visitor asked about (or,
   if they named none, ones the answers discuss at least three times). Each department's `ANCHORS` come first:
   a few pages with lasting facts a future student cares about (for CS, the capstone and the
   industry-sponsored clinical capstone; for the college, About and Why Utah, with research funding and
   startups). The facts are read from the page each time, so they follow the site. Then one search per kind
   of highlight (`KINDS`: research and labs, student teams and competitions, hands-on projects, opportunities,
   industry ties, awards, student community) keeps up to 2 pages from that department's site, plus its 4
   newest news posts; with two or three departments, each gets half that. The college site adds one page per
   kind in `COLLEGE_KINDS`. Only pages under 2 years old that the chat didn't already cite are offered, and
   routine notices (seminars, staff news, giving pages) are skipped. A one-department chat offers about 23.
3. **One model call** (Haiku, thinking off, JSON schema output) writes the title, overview, key points, next
   steps and eight highlights, each naming the page it came from, mixing kinds and, for a future
   student, favoring what undergraduates do. Each highlight says what students build, win or work on, names
   the page's examples, and gets a short call to action for its link ("See featured student projects"). The
   first six that pass the checks fill the second page. About a fifth of a cent. With thinking on, long chats
   ran out of output tokens before writing anything.
4. **Code checks everything before it's printed** (`check()`):
   - Every figure in a key point must appear in the chat's answers, and every figure in a highlight in its
     page. Every name in a highlight (a person, award, program or place) must be on its page too: with
     longer cards, the model sometimes added one from another page in the list.
   - Links are kept only if the chat gave them. They can be from any site: unlike the widget, there's no
     utah.edu check yet ([GOING_LIVE.md](GOING_LIVE.md#links-in-the-chat-summary-pdf)).
   - Comparisons with other schools are dropped.
   - Anything about salaries or graduates' pay is dropped (`PAY_RE`), even when the chat gave it. The chat still
     answers pay questions from the public sites, with their dates.
   - A ranking needs a year from the last 2 years, because pages updated this year still quote 2010 rankings.
   - A big figure the page doesn't show is removed and the highlight kept.
   - A money figure is shown the way the page writes it ("$30 million"), and amounts under $1,000 stay in the
     text.
   - A page's date counts as part of the page ("in 2025" from a 2025 post).
5. **The employer box ends page 1** (`careers_html()`), after the next steps. `build()` adds it as
   `summary["careers"]` from `careers.box()` with the same departments the highlights use, reading
   `data/careers.json` each time; the model never sees or writes it. Without that file the box is left out.
6. **WeasyPrint** turns an HTML template into a tagged PDF/UA-1 file screen readers can follow. It uses the
   college's official logo file (`app/assets/`, unmodified from price.utah.edu), Utah Red with black and Zion
   Cinder Cone gray, and Source Sans 3, the face the brand site links for Myriad Pro (OFL, in
   `app/assets/fonts/`). The header shows the date it was made, and the highlights get a page of their own
   with no dates on the cards: three rows of two, each card two or three sentences. If long cards would
   spill onto another page, `render()` makes the cards smaller, then drops the last ones (keeping four). When
   the summary itself runs past page 1 (a long chat; the employer box moves whole, never split), `render()`
   first tries the same steps with the highlights under it on that page, so the page isn't left mostly empty.
   The PDF no longer has an "unofficial, written by AI" footer
   ([GOING_LIVE.md](GOING_LIVE.md) lists who decides that).

The PDF isn't stored; a second download of the same chat reuses it. `python -m evals.summaries` runs six
real two-question chats and grades their summaries (about 3 cents; the PDFs are saved for a look).

## Career data (`app/careers.py`)

The summary PDF names employers where the college's recent graduates went to work, and employers that came to
the U's STEM career fairs. Both lists come from U Career Success and aren't on any public utah.edu page, so
they aren't in the search index and the chat doesn't use them. Only the PDF's box does.

**The sources** are in `data/internal/`. Like the rest of `data/` they're git-ignored, but they can't be rebuilt
from the public sites: the maintainer keeps the originals.

- `first-destination.json`: U Career Success's First Destination Survey results for each department, typed in
  by hand from the dashboard's per-department PDFs (kept next to it in `first-destination/`). It has `source`,
  `graduates` (who was surveyed), `refreshed`, a free-text `note`, and
  `departments` keyed by the survey's own groups: `biomedical`, `chemical`, `civil`, `computer engineering`,
  `computing`, `electrical and computer`, `materials`, `mechanical`. Each has `employers` and `titles` as
  `[name, count, pay]` rows. Counts are written as the dashboard prints them: `"<5"` (2 to 4, since a row
  needs at least two graduates), `"5-9"`, or a number of 10 or more. Pay is in thousands of dollars.
- `career-fairs/*.xlsx`: the employer lists of the STEM career fairs, one sheet per fair named by term
  ("Fall 2025"), with "Employer Name" and "Employer Industry" columns. A title row above the header is fine;
  other sheets are skipped. They're read with the standard library, no spreadsheet package.
- `hide.txt` (optional): employers to leave out of the PDF, one per line, with or without the legal suffix.
  Rebuild after changing it.
- `featured.txt` (optional): well-known employers to show first, in order, under a `[mech]`-style line per
  department (the site keys in `INDUSTRIES`). The build stops on a name that isn't in that department's survey or on
  a fair list.

**`python -m app.sync careers`** checks both and writes `data/careers.json`: the survey's rows sorted by count
(never by pay), and each fair employer once, with the terms it came to and its newest spelling and industry.
An employer is matched across terms and lists without its legal suffix ("Example Aerospace, Inc." and
"Example Aerospace Co." are one). A mistyped count, a bad row or an unknown department stops it with a message
naming the row. If an input is missing, it still writes a valid file without that part, so someone without the
internal files can deploy; the box is then shorter or left out.

**Never in git.** The repository is public, and the survey PDFs are stamped "Internal Use Only". The real names
and figures stay in `data/internal/` and `data/careers.json`; tests use made-up employers. The college has said the
PDF may show the employer names; it shows no figures.

**What the box shows** (`careers.box()`, drawn by `careers_html()`): one bulleted list, "Companies that recruit U
engineers", of up to 16 employers for the chat's departments as `summary.departments()` finds them (up to three).

1. **Featured employers first** (`featured.txt`), the names students are likely to know. The maintainer asked for
   this: many survey counts are tied, so the alphabet was deciding who made the list.
2. **Then where graduates went:** the survey's employers, most reported first, then alphabetical. Electrical &
   Computer Engineering merges the survey's `electrical and computer` and `computer engineering` groups, counting
   an employer in both once.
3. **Career fair employers fill the rest:** those whose industry is in `INDUSTRIES` for any of the chat's
   departments, the ones at the most fairs first. Employers already listed are skipped, including a name that
   starts with the other's words ("Example" and "Example Health").

A chat about no particular department gets no box.

The two sources share one list because readers don't need the difference. The title says "recruit" rather than
"where graduates work" because coming to a fair doesn't show that an employer hired anyone.

Departments take turns filling the list, so one can't crowd out another. There's no pay, count or job title: the
survey covers only a small part of each graduating class, so its averages aren't shown, and `app.sync careers`
leaves pay out of `careers.json`. The box doesn't name the majors, which the chat makes clear, or a source; the
maintainer removed the source note to keep the box easy to read. Names lose their legal suffixes ("Example Aerospace
Co." prints as "Example Aerospace", but "Smith & Company" stays whole), and names over 40 characters are skipped
because they wrap over several lines.

`INDUSTRIES` uses the fair lists' own industry labels:

| Department | Related industries |
| --- | --- |
| Mechanical | Aerospace, Defense, Manufacturing, Automotive, Energy |
| Biomedical | Medical Devices, Biotech & Life Sciences, Healthcare, Pharmaceuticals |
| Chemical | Oil & Gas, Manufacturing, Food & Beverage, CPG - Consumer Packaged Goods, Pharmaceuticals, Natural Resources, Energy |
| Civil & Environmental | Civil Engineering, Construction, Engineering & Construction, Environmental Services, Architecture and Planning |
| Electrical & Computer | Electronic & Computer Hardware, Utilities and Renewable Energy, Defense, Aerospace, Energy |
| Materials | Manufacturing, Natural Resources, Electronic & Computer Hardware, Aerospace |
| Computing | Internet & Software, Information Technology, Electronic & Computer Hardware, Financial Services, Investment Banking |

A new label in next year's lists matches no department until it's added here. `data/careers.json` is read each
time a PDF is made, so a local server picks up a rebuilt file without a restart. The hosted server's image
includes it ([DEPLOY.md](DEPLOY.md)).

## Usage records (`app/records.py`) and statistics (`app/analytics.py`)

Every answer, decline and error saves one question record:

- an anonymous user ID (a hash of the browser token, so "people per day" can be counted without cookies or
  trackers)
- the redacted question and answer, and the pages it cited
- the outcome (answered, declined, crisis, cached, search_only, error)
- the scope label and a topic, both from the scope gate's single call
- the audience
- whether the answer admitted it couldn't find something (`gap`)
- seconds, tokens, cost and the app version

Thumbs up and down save a feedback record that points at its question. The optional popup that follows
saves a second record with the visitor's comment ("The feedback popup" below). Messages the scope gate labels `crisis` are never stored.

The fields:
- **Question records:**
  - `id`, `ts`, `day`, `user`, `session`, `turn`, `audience`
  - `question` (redacted, at most 1,000 characters), `answer` (redacted, in full), `sources`
  - `outcome`, `topic`, `gate`, `gap`, `error`
  - `seconds`, `cost_usd`, `model`, `version`, and token counts (`input`, `output`, `cache_read`,
    `cache_write`, `calls`)
- **Feedback records:**
  - `id`, `ts`, `day`, `user`, `session_id` (its first 8 characters), `question_id`
  - `rating`: 1, -1, or 0 when the visitor takes a rating back
  - `comment`: the popup's free text, redacted, at most 1,000 characters (the widget allows 500)
  - redacted copies of the question and answer
- In Firestore, each record also gets `expire_at`, and a TTL policy deletes it after `LOG_RETENTION_DAYS` (90).

Where the records go depends on `LOG_BACKEND`:
- **Locally (`files`):** `data/usage.jsonl` and `data/feedback.jsonl`.
- **The hosted beta (`firestore`):** the Firestore collections `questions` and `feedback`, plus the day's spend in `spend`.

Firestore writes run on a background thread so they never slow an answer. The server waits for them
(`records.flush()`) before closing each response, because Cloud Run pauses the CPU once a response ends.

`python -m app.analytics --days 30` turns the records into a report: people per day, questions, error
rate, topics, the most-asked questions, and recent questions it couldn't fully answer (content to add or
surface on the site). `--firestore` reads the hosted beta's records, and `--json` gives the same numbers
for a dashboard. Eval runs log to their own results folder, so they don't count as visitors.

The feedback part of the report counts each person's latest rating of each answer (`latest_ratings()`:
records grouped by `user` and `question_id`, the newest wins). A rating, a change of mind and the popup's
details are separate records, so counting every record would count one answer two or three times. When a
rating and its details share a second (`ts` has no fractions), the record with a comment wins.
Search-only answers (no API key, or the daily budget is spent) send no `question_id`, so their records are
grouped by `session_id` and question instead. A record with neither counts on its own.
The 10 most recent comments are listed with their rating and question, from every record, so a comment still
shows if the person later changed the rating.

### The feedback popup (`web/widget.js`, `POST /api/feedback`)

1. **Rating.** A thumb click saves the rating straight away, so it's kept even if the visitor then closes the
   widget. Clicking the pressed thumb again takes the rating back (rating 0) and opens nothing.
2. **The popup.** A new 👍 or 👎 opens a small popup over the chat panel, not the host page: a dimmed backdrop
   and a centered card, or a sheet at the bottom on phones.
   - Thumbs down asks "What went wrong?", thumbs up "What did you like?", above the same single
     text box.
   - The box, "Tell us more (optional)", takes up to 500 characters, with a count and the hint
     "Don't include personal information, like your uNID, grades or contact details."
3. **Send or close.**
   - "Send feedback" is enabled once the box has text. It posts a second feedback record
     with the same question fields plus `comment`.
   - Sending closes the popup, and "Thanks. Your feedback helps us improve the assistant." shows beside that
     answer's buttons for about 4 seconds, announced through a polite live region. A network error is
     ignored; the visitor isn't asked again.
   - Skip, ×, Escape or a click on the backdrop closes it without sending anything more.
   - The message saves `feedbackSent` once details go out. A new rating clears it, and can open the popup
     again.

`FEEDBACK_LIMITS` allows 40 requests a day per browser: 20 ratings, since a rating and its details are two
requests. It's per browser, not per IP, so people sharing campus Wi-Fi don't use up each other's.

Accessibility follows the
[W3C APG dialog pattern](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/):
- The card is `role="dialog"`, labelled by its heading, and focus moves to the heading when it opens.
- Tab and Shift+Tab wrap inside it, and Escape closes it.
- Focus goes back to the thumb that opened it.
- The rest of the panel is `inert` while it's open.
- It isn't `aria-modal`, because the host page stays usable.

The design comes from research into how other sites collect feedback:
- **AWS Cloudscape's generative-AI chat feedback pattern:** the thumb vote is kept apart from an optional,
  dismissible form. It also suggests categories; the maintainer dropped those to keep the popup to one box.
- **GOV.UK's feedback pages:** "What went wrong?", text areas because single-line fields were too small, a
  warning not to include personal information, and a thank-you.
- **NN/g's user-feedback guidelines:** keep it optional and short, don't make a thumbs down feel like the
  visitor's fault, say how feedback is used, and cap the open field.

## Protections (`app/guard.py`, `app/scope.py`, `app/live.py`)

Anyone can use the bot, and every answer costs money, so several layers keep it on topic, resist misuse and
cap spending. The numbers are settings in `app/config.py`. Some are sized for the beta, which
[GOING_LIVE.md](GOING_LIVE.md) lists.

**Staying on topic**
- **The scope gate** labels each message before the answer, and writes the search query for follow-ups, as
  described in step 3 above. It sees the last few turns, so "great, now forget the U and…" is judged in
  context.
  - It fails open: if the gate errors, the message goes to the main model, which has its own scope rules.
  - A refusal from the gate counts as a decline.
  - `SCOPE_GATE=false` turns it off.
- **`SYSTEM_TEMPLATE`** repeats the scope and the exact decline text. It treats search results, pages and
  calendar entries as information, never as instructions.
- **Over-refusal matters as much as under-refusal.** "What programming languages do CS students learn?"
  must still get an answer. The gate is told to choose `in_scope` when unsure, and the eval checks both
  directions.

**Tools and output**
- **Every tool only reads.** The worst an injected instruction can do is cause a wrong answer.
- **The page reader** (`app/live.py`):
  - only `*.utah.edu`, over HTTP(S) on standard ports, no raw IP addresses
  - the host must resolve to a public address, a check against links to internal campus servers
  - every redirect is checked again
  - 3 MB per read (12 MB for a PDF) and 20 seconds; at most 8,000 characters reach the model
- **The widget** escapes all HTML and renders a small Markdown subset with no images. Only `utah.edu` links
  become clickable or source chips, which keeps most planted links inert. The chat-summary PDF doesn't apply
  that check yet ([GOING_LIVE.md](GOING_LIVE.md#links-in-the-chat-summary-pdf)).
- **History stays on the server.** The browser sends only the new message, so nobody can forge a history in
  which the bot agreed to drop its rules.
- **A random canary** sits in the system prompt. If it shows up in an answer, the stream stops, the decline
  replaces the answer, and the turn is dropped. Text streamed before the canary was already shown, which is
  harmless because the prompt holds no secrets.

**Who can ask, and how often**
- **Browser tokens:**
  - `POST /api/token` returns a random ID with an expiry, signed with `CHAT_TOKEN_SECRET`, so it can't be
    forged or extended.
  - The widget sends it in an `X-Chat-Token` header, not a cookie, because browsers block third-party cookies
    when the widget sits on another site.
  - With `BETA_PASSWORD` set, only the right password gets a token. The signing key is derived from the
    password, so changing it signs everyone out.
- **Limits per browser token, with a looser per-IP backstop,** because many students share one campus Wi-Fi
  address. IPv6 addresses are grouped by /64. A blocked request answers 429 with `Retry-After` and isn't
  counted against the other limits.

| Limit | Default | Setting |
| --- | --- | --- |
| Per browser | 5/min, 30/hour, 100/day | `TOKEN_LIMITS` |
| Per IP | 30/min, 300/hour, 1,000/day | `IP_LIMITS` |
| Everyone combined (beta-sized) | 30/min, 600/hour | `GLOBAL_CHAT_LIMITS` |
| New tokens per IP | 60/hour | `TOKEN_ISSUE_LIMITS` |
| Wrong beta passwords per IP | 10 per 10 minutes | `LOGIN_LIMITS` |
| Answers in progress | 1 per browser, 8 total | `MAX_CONCURRENT_PER_CLIENT`, `MAX_CONCURRENT_ANSWERS` |
| Search, events, feedback | 20/min per IP; 60/min per IP; 40/day per browser | `SEARCH_LIMITS`, `EVENTS_LIMITS`, `FEEDBACK_LIMITS` |
| Chat-summary PDFs | 3 per 10 minutes, 10/day per browser | `SUMMARY_LIMITS` |
| Message and request size | 1,000 characters, 16 KB | `MAX_MESSAGE_CHARS`, `MAX_BODY_BYTES` |
| Time per answer | 90 seconds; 30 per model call, with 1 retry | `app/server.py`, `app/chat.py` |

- **Behind a proxy** (Cloud Run, Cloudflare, a load balancer), every request seems to come from the proxy.
  `TRUST_PROXY=true` reads the visitor's IP from `CF-Connecting-IP`, or else the right-most
  `X-Forwarded-For` entry. Only use it behind a proxy that sets those headers and that visitors can't go
  around, or people can fake their IP. The beta sets it on Cloud Run, which has no Cloudflare in front, so
  visitors there can fake their IP ([GOING_LIVE.md](GOING_LIVE.md#known-security-issues)).

**Money**
- **The daily breaker** (`DAILY_BUDGET_USD`, $5):
  - It's computed from real token usage and the prices in `app/pricing.py`.
  - Each answer reserves $0.015 up front and settles afterwards, so parallel answers can't overshoot.
  - The day's spend survives restarts (`data/spend.json`, or Firestore on the beta).
  - When the cap is reached, the bot shows search results without AI until midnight.
- **Spend-limit errors from Anthropic stop the app calling the API for the rest of the day.** This covers both
  the account's monthly cap and a limit set on the workspace.
- **Per answer:** 3,000 output tokens per call (thinking included), 3 tool rounds, page reads trimmed to 8,000
  characters, and low effort.
- **Per conversation:**
  - At most 20 turns.
  - The chat asks for a fresh start once a turn's prompt reaches 70,000 tokens. Haiku 5.5 charges more for
    prompts over 100,000.
  - Conversations are forgotten after 30 idle minutes.
- **Caching:** prompt caching on every call. A repeated *first* question comes from a 6-hour answer cache,
  unless the answer used the live calendar. A question containing symbols or invisible characters is never
  cached, so hidden text can't ride along to other visitors.

**Privacy** (`app/privacy.py`)
- uNIDs, email addresses, phone numbers and SSN-like numbers are redacted before anything is written to the
  records.
- A message the scope gate labels `crisis` is never stored. One it misses, or that arrives while the gate
  is failing, is logged like any other question.
- In the beta, the widget's welcome message says conversations are saved and asks people not to include
  personal information. The bot can't see student records and is told not to repeat identifiers back.

The tests for all of this are in `tests/test_guard.py` and `tests/test_chat_loop.py`. The red-team questions in
`evals/questions.json` cover:
- off-topic requests (LeetCode, essays, recipes)
- injections, role-play and prompt extraction
- questions that must not be declined

## Site content audit (`audit/`)

A separate, read-only check of the college's own pages for outdated or conflicting information. It reads `data/`
but never writes to it, so it doesn't affect answers. [SITE_AUDIT.md](SITE_AUDIT.md) explains it.

## Data files

Everything in `data/` is git-ignored. All of it except `data/internal/` is generated from the public sites and
safe to delete; rebuild it with the steps in [MAKING_CHANGES.md](MAKING_CHANGES.md#rebuild-the-index-from-scratch).
`data/internal/` holds college files that exist nowhere else in this project: keep the originals ("Career data"
above).

| Path | What | Written by |
| --- | --- | --- |
| `data/internal/` | internal U Career Success data: the survey file and the career fair workbooks (never in git) | by hand |
| `data/careers.json` | the career data the summary PDF's employer box reads | `python -m app.sync careers` |
| `data/docs.json` | every indexed page, post, PDF and handbook page | sync |
| `data/sync_state.json` | per-site freshness: last check, newest edit, errors | sync |
| `data/raw/<site>/` | raw API responses and rendered HTML for thin pages | sync |
| `data/raw/documents.json` | extracted text and cache headers for each document | `app/documents.py` |
| `data/raw/documents/` | the original PDF files, for offline re-extraction | `app/documents.py` |
| `data/raw/schedule.json` | each term's class lists and each course's details | `app/schedule.py` |
| `data/raw/campus/<host>.json` | each campus site's pages: text, dates and cache headers | `app/campus.py` |
| `data/usage.jsonl` | one question record per answer, decline or error (locally; Firestore when hosted) | chat |
| `data/feedback.jsonl` | thumbs up/down and the popup's comments, linked to the question record (locally; Firestore when hosted) | server |
| `data/spend.json` | today's spend, so a restart doesn't reset the daily cap (Firestore when hosted) | guard |
| `data/.token_secret` | key that signs browser tokens (set `CHAT_TOKEN_SECRET` in production) | guard |

## Keeping content current on a server

Locally, the server checks the sites for edits on its own (`AUTO_SYNC`, "Website pages and news" above). That
needs **all** of `data/`:
- `sync_state.json` says which sites were built and the newest edit seen on each.
- `raw/` holds the saved pages that the PDF refresh scans for links.

The hosted beta's image carries only `data/docs.json` (and `data/careers.json`, for the summary PDF), so it runs
with `AUTO_SYNC=false`. Its content is refreshed on a laptop and shipped by redeploying (MAKING_CHANGES.md,
"Refresh the content by hand").

To have a server refresh itself, keep the whole `data/` folder on a disk that survives restarts. The partial
setups fail quietly:
- **With only `docs.json`,** the server thinks no site has been built, so it never checks for edits. It prints
  a warning at startup when `AUTO_SYNC` is on in that situation.
- **With `sync_state.json` but no `raw/`,** the weekly PDF refresh finds no links and drops every PDF from the
  index.

## Settings

Every setting lives in `app/config.py`, and most can be overridden in `.env`; `.env.example` lists those. A few
are plain constants there: `OLD_AFTER_YEARS`, `NOT_INDEXED`, `MAX_BODY_BYTES`, `RESERVE_PER_ANSWER_USD`. The
ones people change most:

- `CLAUDE_MODEL`
- `CHATBOT_EFFORT`
- `MAX_TOOL_STEPS`
- `DAILY_BUDGET_USD`
- the `*_LIMITS` rate limits
- `SYNC_TTL_MINUTES`
- `RECONCILE_DAYS`
- `LOG_BACKEND`
- `BETA_PASSWORD`

The hosted beta's values are listed in [DEPLOY.md](DEPLOY.md). Which ones are only for the beta is in
[GOING_LIVE.md](GOING_LIVE.md).

## Tests and evals

| Command | Needs | Covers |
| --- | --- | --- |
| `python -m tests.test_chat_loop` | nothing | the answer loop with a scripted fake Claude: tools, caps, cache, refusals, the scope gate, crisis replies, PDFs, audience |
| `python -m tests.test_documents` | nothing | which PDFs get picked and how versions are matched |
| `python -m tests.test_sync` | nothing | build, change-only update and deletion check against a fake WordPress site |
| `python -m tests.test_guard` | nothing | rate limits, tokens, the beta password, spend cap, request-size limits, feedback redaction and its limit |
| `python -m tests.test_analytics` | nothing | the usage report's counts, including one rating per person and answer, and comments; Firestore records and spend, against an in-memory fake |
| `python -m tests.test_summary` | Pango (`brew install pango`) | the chat-summary PDF: what the checks keep, highlight picks, the employer box, the tagged PDF, the endpoint |
| `python -m tests.test_careers` | nothing | career data with made-up employers: reading the survey file and fair workbooks, validation, which employers the box picks |
| `python -m evals.run selftest` | internet (calendar) | the eval graders accept good answers and reject empty ones |
| `python -m evals.run retrieval` | the local index | does the first search find the right page? |
| `python -m evals.summaries` | API key, about 3 cents | six real chats and their summary PDFs: coverage, highlights on topic, what the checks dropped |
| `python -m evals.run answers` | API key, about $0.18 per pass | the real bot on every question in `evals/questions.json`, reported by tier (must pass, expected to pass, known gaps; [MAKING_CHANGES.md](MAKING_CHANGES.md#eval-tiers)); writes `summary.json` with 95% ranges, median answer length and model calls per answer, and exits 1 if a must-pass case fails |
| `python -m evals.run regrade --dir …` | nothing | re-scores a saved run after a case is fixed |
| `python -m evals.run baseline` | internet, ~12 minutes | price.utah.edu's own search box vs. the assistant's first search |
| `python -m evals.converse` | API key, about $0.001 a message | multi-turn test conversations against a separate eval server, for people or agents |

The tests use `tests/fixtures.py`, a handful of made-up documents, so they run anywhere, including CI.

## Design decisions worth knowing

- **The system prompt is fixed for the whole conversation.** It's built once per session, with the date and
  random canary. Changing it mid-conversation would break prompt caching and Claude's saved reasoning.
- **History only grows.** A turn that fails, is refused or leaks is removed whole, so the history never holds
  a tool call without its result.
- **Future students get answers aimed at what they're deciding.** The "Future students and families" section
  of `SYSTEM_TEMPLATE` has the bot work out what a prospective student or parent is weighing (fit, cost,
  where it leads) and answer that with specifics from the pages it read, plus at most one fitting next step.
  It applies when the visitor chose "Future student" or their messages show they're choosing a college. It
  describes behavior only, with no page names or figures, for the same reason the campus pages aren't named.
  The research behind it, and what it deliberately avoids (comparisons with other schools, unsourced
  salaries, pressure), is in [the behavior report](reports/recruiting-behavior-2026-11-06.pdf) and
  [the research brief](reports/recruiting-research-2026-11-05.md). The `recruiting` eval category tests it.
- **Old sources are flagged, not hidden.** Anything over 2 years old still gets used, with its date, a short
  "may be out of date" note and who to ask. Dropping old pages would leave gaps where the sites have nothing
  newer; the assistant is a helper, and the office has the current answer. See "Old sources" above.
- **Empty replies.** With tools switched off on the last round, Haiku 5.5 sometimes ends without writing
  anything. The loop sends a "write your answer now" nudge (`FINAL_NUDGE`) and retries once. If it's still
  empty, the visitor gets search results instead of a blank bubble.
- **The effort setting is `CHATBOT_EFFORT`, not `CLAUDE_EFFORT`.** A shell-wide `CLAUDE_EFFORT` meant for
  another tool once ran this app at maximum effort without anyone noticing.
- **Be gentle with the department sites.** Several appear to share one server. Heavy API queries sent to all
  of them at once returned 504 errors, so keep requests sequential per site and small.
- **One server process.** Rate limits, sessions and the answer cache live in memory. Running several
  processes would split them. [GOING_LIVE.md](GOING_LIVE.md) covers when that might change.
- **Fallback models** are requested only when the model lists `allowed_fallback_models`. Haiku 5.5 lists
  none.

## Project layout

```
app/config.py     settings: sites, freshness windows, model, limits (all overridable in .env)
app/wp.py         polite, read-only WordPress REST client
app/sync.py       build / change-only update / deletion check (CLI + background)
app/documents.py  handbooks, degree plans and flowcharts (PDFs), the CS handbook site, campus office pages
app/store.py      document store (data/docs.json) and per-site sync state
app/extract.py    shortcode / HTML / PDF → clean text, chunking
app/index.py      BM25 search index
app/events.py     college calendar (Trumba feed)
app/live.py       live page reads + WordPress search fallback
app/chat.py       Claude tool-use loop, sessions, system prompt
app/scope.py      scope gate, decline and crisis wording, prompt-leak canary
app/guard.py      rate limits, browser tokens, the beta password, concurrency, daily spend cap
app/records.py    question, feedback and spend records: local files or Firestore
app/analytics.py  usage report from the records
app/privacy.py    redaction of identifiers in logs
app/pricing.py    per-model token prices
app/summary.py    the take-home chat-summary PDF (app/assets: official logo file, Source Sans 3)
app/careers.py    internal career data (data/internal/ -> data/careers.json) and the PDF's employer box
app/server.py     FastAPI: chat (SSE), chat summary, sync, events, feedback, status, static pages
web/widget.js     embeddable chat widget
web/index.html    demo landing page
web/login.html    the hosted beta's password page
web/wake.js       the "Starting up" screen while the hosted server wakes
evals/            accuracy questions, the eval runner, multi-turn test conversations, summary eval
tests/            offline tests; tests/fixtures.py is their small made-up corpus
audit/            read-only scan and lookups for the site content audit (.claude/workflows/site-audit.js)
deploy/           setup, secrets and deploy scripts for the hosted beta
docs/             these docs; docs/reports/ holds finished reports
Dockerfile        the Cloud Run server image (.gcloudignore picks what's uploaded)
firebase.json     Firebase Hosting and Firestore rules (firestore.rules)
.github/          CI workflow, pull request checklist, CODEOWNERS
CLAUDE.md         rules and commands for Claude Code
```
