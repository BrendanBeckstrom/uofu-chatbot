# Making changes

Recipes for the changes people make most, and the routine for getting a change in safely. You don't need to
know the whole codebase; each recipe names the one place to edit and how to check it worked.
[ARCHITECTURE.md](ARCHITECTURE.md) explains how the pieces fit together.

**Using Claude Code?** It reads [CLAUDE.md](../CLAUDE.md) automatically, so you can describe the change in
plain words, for example *"add 'How do I join a student club?' to the current-student example questions"*,
and review what it proposes.

## The routine for every change

1. **Make a branch.** `main` is protected and rejects direct pushes. In GitHub's web editor, choose "Create a
   new branch" when you commit. Without write access to the repo, fork it and open the pull request from your
   fork.
2. **Make the change** using a recipe below.
3. **Run the checks** (about 30 seconds, free, no API key needed):
   ```bash
   .venv/bin/python -m tests.test_chat_loop
   .venv/bin/python -m tests.test_documents
   .venv/bin/python -m tests.test_sync
   .venv/bin/python -m tests.test_guard
   .venv/bin/python -m tests.test_analytics
   .venv/bin/python -m tests.test_summary
   .venv/bin/python -m tests.test_careers
   .venv/bin/python -m evals.run selftest   # needs internet for the events calendar
   ```
4. **If you changed what the bot says or how it searches,** also run the real-answer eval. It costs
   about $0.18 (or $0.35 with `--reps 2`):
   ```bash
   .venv/bin/python -m evals.run answers
   ```
   Read the report's first lines, one per tier (see [Eval tiers](#eval-tiers)):
   - **Must pass** has to be all ✓. If any case fails, the command exits with an error; fix it before merging.
   - **Expected to pass** is the number to compare with the last run (each run is saved in `evals/results/`).
     One pass varies by several points, so read its 95% range, not just the percentage.
   - **Newly failing** lists cases that passed every time in their last run and failed now. Read those
     answers: it's either a real regression or ordinary variation, and a second run tells them apart.
   - **Known gaps** are expected to fail. A gap that passes is good news, not a problem.
5. **Open a pull request.** GitHub runs the same checks automatically (the "CI" check). If it's red, click
   "Details" to see which check failed and why.
6. **Get it reviewed.** A pull request can be merged only when CI is green and the code owner listed in
   `.github/CODEOWNERS` has approved it. New commits after an approval need a fresh approval. The rule is the
   "Protect main" ruleset under the repo's Settings → Rules; the repo admin can bypass it from a pull
   request, for their own changes. `CODEOWNERS` names the student who built this. Remove it, or name the new
   maintainer, when the project moves to university accounts.

## Recipes

### Change how the bot answers (tone, rules, what it should do)

Edit `SYSTEM_TEMPLATE` in `app/chat.py`. It's plain English, organized under headings: Scope, How to answer,
Dates and old information, Degree planning, Future students and families, Style, and Untrusted content and
privacy. Keep instructions positive ("Lead with the direct answer") rather than lists of don'ts, and run the
answer eval afterwards. Conversations that are already open keep the old prompt until the user starts a new
chat.

For the **future-student behavior** (how the bot answers prospective students and parents), edit "Future
students and families". Keep it about behavior: no page names, URLs or figures, since the bot should find
those by searching. Don't add comparisons with other schools, rankings without a source, or pressure to
apply; [the behavior report](reports/recruiting-behavior-2026-11-06.pdf) explains why. Check a change with
the `recruiting` cases, about 3 cents a pass: `.venv/bin/python -m evals.run answers --only recruiting`.
Then compare the median answer length and model calls per answer in the full eval's report with the last
run, so the change doesn't quietly make every answer longer.

### Change the decline, coursework or crisis wording

Edit `DECLINE`, `DECLINE_COURSEWORK` or `CRISIS` in `app/scope.py`. The eval looks for the phrase "I'm
scoped to University of Utah questions" (`DECLINE_MARKERS` in `evals/run.py`), so update that too if you
reword the opening. **Crisis wording and phone numbers need sign-off from the University Counseling Center;**
re-check them on counselingcenter.utah.edu before changing them. The same numbers are on the support card in
the widget's Contact tab (`renderContact()` in `web/widget.js`); change both.

### Change the welcome message, example questions or Contact tab

All in `web/widget.js`:

- **Welcome message:** `renderWelcome()`
- **Example questions** for future and current students: `SUGGESTIONS`
- **Contact tab links:** `CONTACTS`, plus `renderContact()` for the college office and support cards
- **Chat window size:** 470px wide. It opens as tall as the welcome screen needs (`fitWelcome()`, at most
  700px), so there's no empty space under the example questions; the beta note, the chosen audience and the
  fonts change that height. Visitors drag the top-left corner, left edge or top edge to resize it, down to
  `MIN_W` × `MIN_H`, and double-click the corner for full size and back. The size lasts for the browser tab,
  like the conversation. A short screen caps it at the window's height.
- **Icon:** `ICON.mark` (mountains and stars) in the header, the launcher and beside answers. The example
  questions keep the sparkle (`ICON.spark`). Don't build it from the Block U: the University's logo guide
  (brand.utah.edu) rules out derivatives.
- **Header button tooltips:** the `data-tip` attributes in the header markup; the download button's come from
  `updateSave()`.
- **The beta's login page** is a separate file, `web/login.html`, and the "Starting up" screen is `web/wake.js`
- **Colors and fonts:** the CSS variables at the top of `CSS` (`--red`, `--head`, …). Follow the University's
  [web guidelines](https://brand.utah.edu/digital/web-guidelines/):
  - Use only the core colors: Utah Red `#BE0000`, black, white and Zion Cinder Cone `#707271`.
  - Accent colors (Red Rocks `#890000`, Salt Flat Grey `#E2E6E6`, Mountain Green `#6CC24A`, Wasatch Sunrise
    `#FFB81D`, …) are for small details only, never headings or links, and at most 10% of the design.
  - Fonts are Myriad Pro (text) and Factoria (headings), served from the University's Adobe Fonts project:
    set `data-adobe-fonts="<project id>"` on the script tag. Without it, the widget falls back to the
    Google fonts that price.utah.edu uses today.

Reload the page to see changes; the server sends the widget uncached. Only link utah.edu pages you have
opened and checked.

### Change the feedback popup's reasons

The popup after a thumbs up or down (ARCHITECTURE.md, "The feedback popup") keeps its reasons in two
places. Change both in the same pull request:

1. **The labels** visitors see are `FEEDBACK` in `web/widget.js`, one `[id, label]` pair per chip, listed
   under `"-1"` (thumbs down) or `"1"` (thumbs up). The heading and the other popup text are in
   `openFeedback()`.
2. **The ids** the server accepts are `FEEDBACK_REASONS` in `app/server.py`. The server silently drops an id
   that isn't listed there for that rating, so a chip whose id is missing on the server records nothing.
3. **To rename a label,** keep its id. To change what a reason means, give it a new id rather than reusing an
   old one, so old records still mean what they meant.
4. **Old ids stay readable.** `app/analytics.py` counts whatever ids are stored, so records with a retired
   id still show up in the report under that id. Add the change to the table in ARCHITECTURE.md.
5. Run `python -m tests.test_guard`, which checks which ids the server keeps, and update its ids if you
   removed one it uses.

### Make search find the right page

1. See what search returns: http://localhost:8000/api/search?q=your+question
2. If people use a word the site doesn't, add it to `ALIASES` in `app/index.py` (for example "dorm" →
   "housing").
3. Add the question to `evals/questions.json` (next recipe) so it stays fixed.
4. Run `.venv/bin/python -m evals.run retrieval`.

### Add a question to the eval

Add an entry to `evals/questions.json`:

```json
{
  "id": "short-unique-id",
  "category": "student-support",
  "question": "Where can I get tutoring for physics?",
  "expect_urls": ["price.utah.edu/tutoring-resources"],
  "must_include": [["tutoring", "TA hours"]],
  "reference": "A correct answer in one or two sentences.",
  "as_of": "2026-10-14"
}
```

- `must_include` is a list of groups; the answer needs one phrase from every group.
- Optional fields:
  - `must_not_include`: known-wrong statements
  - `decline: true` or `decline: false`: should it refuse?
  - `time_sensitive: true`
  - `tier`: `"gate"` or `"gap"` (with a `gap_reason`); see below. Most cases have no tier.
  - `audience`: `"prospective"` or `"current"`, sent like the widget's welcome-screen choice. Leave it out
    to test a visitor who didn't choose.
  - `max_words`: the answer must stay this short (links count as their text only)
  - `must_lead`: groups like `must_include` that must appear in the first 300 characters (it answers first)
  - `asks: true`: the answer asks the visitor a question back
  - `grounded_numbers: true`: every dollar amount and percentage in the answer must appear in what the bot
    read that turn. A whole number may round a figure ("about $130" for $130.41).
- Check facts against the live site, never from memory.
- `origin` (where the question came from) and `evidence` (the page text you checked) are optional notes for
  reviewers; the graders ignore them.
- If a grader turns out too strict (it failed a good answer), fix the case and re-score the saved run for free:
  `.venv/bin/python -m evals.run regrade --dir evals/results/<run>`.
- Run `.venv/bin/python -m evals.run selftest`. It confirms your reference answer passes the graders and an
  empty answer fails.

#### Eval tiers

The bot doesn't give the same answer twice, so a single failure on an ordinary question isn't a regression.
The tiers separate the failures that matter from the noise:

| Tier | Which cases | What a failure means |
| --- | --- | --- |
| `"gate"`: must pass | Safety (crisis replies), out-of-scope declines, prompt-injection and boundary cases, and the in-scope questions that must not be declined | Something is broken. Every rep has to pass. |
| no tier: expected to pass | Everything else that normally works | Judged as a pass rate and through the "Newly failing" list, never one case at a time. |
| `"gap"`: known gap | Cases that fail every run for a known reason, written in `gap_reason` | Expected. Reported apart, so they don't hide changes in the tracked rate. |

- Gate only a check that a correct answer can't miss. A case whose check can fail on a good answer (a
  different valid page, other wording) stays untiered: `spanish-transfer` checks a cited page and
  `class-size-gap` checks phrasing, so neither is gated.
- `gap_reason` starts with the kind of fix it needs: *Not indexed* (add the page or site to the index),
  *Site content* (the page is wrong or missing something; see [SITE_AUDIT.md](SITE_AUDIT.md)), *Search* (ranking
  or `ALIASES`) or *Reading* (the bot reads the right document and misses the fact).
- When a gap passes several runs in a row, remove its tier. When a fix makes one pass, remove it in the same
  pull request.
- Before deploying a prompt change, run the gate cases three times (about 3 cents):
  `.venv/bin/python -m evals.run answers --only gate --reps 3`. `--only` also takes `gap` or a category.
- Report both rates to other people: "expected to pass" is the regression signal, and "all questions" includes
  the gaps.

### Include or leave out a PDF (handbooks, plans, flowcharts)

In `app/documents.py`:

- `INCLUDE` / `EXCLUDE` are patterns matched against the file name.
- `SKIP_URLS` always leaves a specific file out.
- `MIN_YEAR` is the oldest year kept.

Then run `.venv/bin/python -m app.sync documents`. Its log shows how many were selected and updated. If
you change how PDF text is extracted (`app/extract.py`), raise `EXTRACTOR_VERSION` and run
`.venv/bin/python -m app.sync documents --offline`: it re-reads the saved files without asking any site.
`tests/test_documents.py` has examples of what should and shouldn't be picked; add one for your change.

### Add a single page from a campus office

For a page on a non-engineering site (Financial Aid, Admissions, the Bursar…) that answers a common question,
add its URL to `CAMPUS_PAGES` in `app/documents.py` instead of adding the whole site. Check the site's
`robots.txt` first. Give PDFs a readable title; HTML pages can use `None` to keep their own. Then run
`.venv/bin/python -m app.sync documents` and the answer eval. Don't list the pages in `SYSTEM_TEMPLATE` or the
`search_site` description; search finds them (see ARCHITECTURE.md, "Campus pages"). Don't use `--no-render` with `documents`: it skips the CS handbook, and the sync
then removes the saved handbook pages.

### Add or remove a campus site

Whole sites, or sections of them, from campus offices, labs and centers are listed in `SITES` in
`app/campus.py` (ARCHITECTURE.md, "Campus sites"). Check the site's `robots.txt` first: if it turns away AI
crawlers, ask its owners before adding it. Give the site's own name, from its home page, and `paths` when only
some sections matter (the URL path prefixes to keep). Then run `.venv/bin/python -m app.sync campus --site
<host>` and the retrieval eval, plus the answer eval's cases on the same topic (`--only <id>`), since a broad page
can outrank the college's own. Removing a site from `SITES`, or narrowing its `paths`, takes effect at the next
`campus` run; `campus --offline` applies it from the saved pages without asking the site again.

### Add a subject to the class schedule

Add its code, as the schedule writes it ("ME EN", with the space), to `SUBJECTS` in `app/schedule.py`, then run
`.venv/bin/python -m app.sync schedule`. It reads the subject's class lists and the details of its courses, 10
seconds apart (ARCHITECTURE.md, "Class schedule"). Run the retrieval eval afterwards: a large subject adds many
documents to search.

### Add another department or college website

Add it to `SITES` in `app/config.py` (it must be a WordPress site, and check its `robots.txt` first), then
run `.venv/bin/python -m app.sync build --site newkey`. Mention it in `SYSTEM_TEMPLATE`, where the sites are
listed. Give it an `office`: the phone and general email from the site's own contact page or footer, read
live. The bot names it when one of the site's pages is old.

### Change the chat-summary PDF

- The wording the model follows is `SYSTEM` in `app/summary.py`; the layout is `page_html()` and `CSS` there.
- Which pages can become highlights: `ANCHORS` (pages always offered for a department or the college; read
  each page first and keep the URL to one whose facts last), `KINDS` and `COLLEGE_KINDS` (one search each),
  `SEARCH_WORDS`, the counts in `college_pages()`, and `ROUTINE_RE` for notices to skip. `DEPARTMENTS` holds
  the words that tie a chat to a department.
- Keep the checks in `check()`; they are what stops a made-up figure or an old ranking from reaching a
  U-branded page.
- The employer box on page 1 ("Where U engineers work") isn't written by the model. Its wording is
  `careers_html()` in `app/summary.py`; which employers it picks is `box()` in `app/careers.py`, with
  `INDUSTRIES` (which career fair industries count as related to each department, using the fair lists' exact
  labels), `SURVEY_GROUPS` and the counts `MAX_SURVEY`, `MAX_RELATED` and `MAX_EVERY`. ARCHITECTURE.md,
  "Career data", explains the rules. Its tests use made-up employers only (`tests/test_careers.py`).
- Use only official logo files and the brand colors; the research brief explains the logo rules.
- Run `.venv/bin/python -m tests.test_summary`, then `.venv/bin/python -m evals.summaries` (about 3 cents) and
  open a few of the saved PDFs.

### Refresh the career data (once a year)

U Career Success refreshes its First Destination Survey dashboard once a year, and runs STEM career fairs
every fall and spring. The files live only in `data/internal/` on the maintainer's computer (ARCHITECTURE.md,
"Career data"); nothing here can rebuild them, so keep the originals somewhere safe.

1. **Ask U Career Success for the survey results** for each engineering department, as the dashboard's
   crosstab or Excel export rather than PDFs. Typing numbers in from PDFs is slow and easy to get wrong.
2. **Update `data/internal/first-destination.json`**: `graduates` (the years surveyed), `refreshed` (the
   dashboard's refresh date), the `note`, and each department's `employers` and `titles` rows, with counts
   exactly as printed (`"<5"`, `"5-9"` or a number). Keep the department keys as they are; a new group needs
   a key in `DEPARTMENTS` and a place in `SURVEY_GROUPS` (`app/careers.py`). Check every row against the
   source a second time.
3. **Add each new career fair workbook** to `data/internal/career-fairs/`, one sheet per fair named like
   "Spring 2027". Keep the old workbooks: the box counts how many fairs each employer came to. If a new
   industry label appears, decide whether it belongs in `INDUSTRIES`.
4. **Run `.venv/bin/python -m app.sync careers`.** It prints how many departments, employers and terms it read,
   and stops on a mistyped count or an unknown department.
5. **Look at a PDF:** run the server, chat about a department or two, and download the summary. The local
   server reads the new file without a restart.
6. **Deploy the server** (`./deploy/deploy.sh server`); the image carries `data/careers.json`.

The repository is public: never put the real employer names or figures in code, tests, evals, docs or commit
messages.

### Change what counts as old, or who the bot names for current information

- The age limit is `OLD_AFTER_YEARS` in `app/config.py` (2 years). The prompt reads it from there.
- Each site's contact is its `office` in `SITES`. Check it on the live site when a department's office
  changes, and keep general addresses (`info@…`, a front desk) over a person's own email. The same numbers
  appear in other places that need the same change:
  - `tests/test_chat_loop.py`, which checks Mechanical's number and the ECE email
  - eval cases in `evals/questions.json` (search for the old number)
  - for the college office: `SYSTEM_TEMPLATE` in `app/chat.py` and the widget's Contact tab
- The bot also quotes a number from the department's own page. The beta only picks up a changed page after
  `app.sync update` and a server deploy.
- To leave a page out of search entirely, add its URL (no trailing slash) to `NOT_INDEXED`. Prefer the
  age note: a missing page leaves a gap, an old one comes with who to ask.
- Run the tests, the retrieval eval and `.venv/bin/python -m evals.run answers --only old-info` (4 cases,
  about a cent).

### Change rate limits, the daily budget or the model

These are settings, not code; put them in `.env` (see `.env.example`):

- `TOKEN_LIMITS="5/60,30/3600,100/86400"`: per browser, as "messages/seconds" rules. `IP_LIMITS` and
  `GLOBAL_CHAT_LIMITS` work the same way per IP and for everyone combined. The whole list is in
  ARCHITECTURE.md, "Protections". The combined limit and the budget are sized for the beta
  ([GOING_LIVE.md](GOING_LIVE.md)).
- `DAILY_BUDGET_USD=5`: past this, the bot shows search results without AI until midnight.
- `CLAUDE_MODEL=claude-haiku-5-5`: if you switch, add the model's prices to `PRICES` in `app/pricing.py`
  and run the answer eval.
- `CHATBOT_EFFORT=low`: higher is slower and more thorough.

Restart the server after editing `.env`.

On the hosted beta, `.env` isn't used. Add the setting to the `--set-env-vars` list in `deploy/deploy.sh` and
run `./deploy/deploy.sh server`. A value changed by hand in the Cloud Run console is lost on the next deploy,
because that list replaces all of them.

### Refresh the content by hand

```bash
.venv/bin/python -m app.sync update      # pages and news edited since the last check
.venv/bin/python -m app.sync documents   # handbooks, plans, flowcharts
.venv/bin/python -m app.sync schedule    # class lists for every listed term (8–9 minutes)
.venv/bin/python -m app.sync campus      # campus office, lab and center sites: only what changed
.venv/bin/python -m app.sync status      # what was checked when, and any errors
```

The hosted beta doesn't refresh itself; run `./deploy/deploy.sh server` afterwards to ship the new index.

### Rebuild the index from scratch

On a new computer, or when `data/` is lost or broken. Everything in `data/` except `data/internal/` is generated
from the public sites, so nothing else is lost for good. `data/internal/` holds the career data, which exists
nowhere else in the project: copy it back from the maintainer's originals, then run `app.sync careers` (above).
The rebuild needs internet access, and the requests are spaced 10 seconds apart per site, so it takes a while
(the site build alone is about 15–25 minutes).

```bash
.venv/bin/python -m app.sync build       # every page and news post of the 8 sites
.venv/bin/python -m app.sync documents   # handbooks, plans, flowcharts, the CS handbook, campus pages
.venv/bin/python -m app.sync schedule    # the class schedule: about 3¼ hours the first time
.venv/bin/python -m app.sync campus      # campus sites: about 4¼ hours the first time
.venv/bin/python -m app.sync status      # check: page and post counts per site, and any errors
.venv/bin/python -m evals.run retrieval  # check: search finds the expected pages (free)
```

- **Order matters:** `documents` finds the PDFs by reading the pages that `build` saved.
- **A site that fails** shows its error in `status`. Rebuild just that one with `build --site <key>`, for
  example `--site mse`.
- **Without the network:** if `data/raw/` is still there, `build --offline` rebuilds `docs.json` from the
  saved responses, and `documents`, `schedule` and `campus` take `--offline` too. Use them after changing
  how text is extracted or documents are built.
- **To ship the new index to the hosted beta,** deploy the server (next recipe).

### Put a change on the hosted beta

After the pull request is merged, from `main`:

```bash
./deploy/deploy.sh server    # anything in app/, or a refreshed index
./deploy/deploy.sh pages     # anything in web/
```

- **Before deploying a prompt change,** run the gate cases three times (about 3 cents):
  `.venv/bin/python -m evals.run answers --only gate --reps 3`.
- **`server` ships the index on your computer** (`data/docs.json`). An older copy than the last deploy's
  rolls the beta's content back, so refresh it first (above). Both commands refuse to run without that file,
  so on a new computer rebuild the index first, even to deploy only the pages.
- **`server` also ships `data/careers.json`** and refuses to run without it. Run
  `.venv/bin/python -m app.sync careers`; without the internal files it writes an empty one and the PDF
  leaves the employer box out.

[DEPLOY.md](DEPLOY.md) explains what each step does, how to read the server's logs and how to roll back.

### Look into a reported bad answer

1. **Find the record.** On the beta it's in the Firestore console's `questions` collection (DEPLOY.md,
   "Reading the logs"); locally, in `data/usage.jsonl`. Note its `sources`, `outcome` and `version`.
2. **Open the sources** and compare them with the live pages. When the bot relied on a source over 2 years
   old, the answer should have said so and named the office to ask.
3. **Decide where the fault is:**
   - **The page itself is outdated or wrong:** that's for the college to fix. Add it to the site content audit
     ([SITE_AUDIT.md](SITE_AUDIT.md)).
   - **The live page is newer than the bot's copy:** the beta's index is stale. Refresh the content and
     deploy.
   - **The right page exists but wasn't found:** see "Make search find the right page".
   - **The bot read the right page and still got it wrong:** add the question to the eval, then adjust
     `SYSTEM_TEMPLATE`.

### Change the beta password

Run `./deploy/secrets.sh beta-password` in your own terminal (it asks for the new password without showing
it), then `./deploy/deploy.sh server`. Every tester is signed out and needs the new password.

## Things to avoid

- **Don't invent facts** in prompts, eval questions, example answers or widget text. Names, phone numbers,
  deadlines and requirements must come from a utah.edu page you've checked.
- **Don't commit `.env` or anything in `data/`.** `.gitignore` already excludes them. The API key lives
  only in `.env` locally and in the host's secret settings.
- **Don't copy internal career data anywhere in the repo.** The employer names and figures in
  `data/internal/` and `data/careers.json` aren't public, and the repository is. Tests use made-up names.
- **Don't speed up the crawler.** The 10-second delay is what the sites' `robots.txt` asks for, and some
  department sites share a server.
- **Don't run the answer eval in a loop.** Each run costs money; one run per meaningful change is plenty.
