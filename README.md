# job-hunter

Finds job postings, works out who to contact about them, and (later) tracks the outreach.

| Phase | What it does | State |
|---|---|---|
| 1 | Collect postings, extract what each role wants, score fit against your resume | Built |
| 2 | Find one or two people tied to each good posting, with verified work addresses | Built |
| 3 | Draft emails and hold them for your approval | Built |
| 3 | Send approved emails, track replies, dashboard | Not started |

## Setup

```powershell
uv sync
uv run job-hunter init
```

Then:

1. Save your resume as `data/master_resume.md`, or several versions under `resumes` in
   `config.yaml` (see "Several resumes" below).
2. Edit `config.yaml`: your searches, title and location filters, companies to watch, and models.
3. Copy `.env.example` to `.env` and add keys for the services you use.

| Key | Used for | Needed when |
|---|---|---|
| `SERPAPI_KEY` | Finding who holds a role, from Google results | `contacts` |
| `HUNTER_API_KEY` | Finding and verifying work addresses | `contacts` |
| `ROCKETREACH_API_KEY` | Optional second source of people and addresses | never required |
| `RAPIDAPI_KEY` | JSearch job search | `sources.jsearch.enabled` |
| `APIFY_TOKEN` | LinkedIn listings via an Apify actor | `sources.apify_linkedin.enabled` |
| `ANTHROPIC_API_KEY` | Claude | only if `llm.provider` is `anthropic` |

The Greenhouse, Lever and Ashby feeds need no key, and local models need no key.

## Models

By default the models run on this machine through [Ollama](https://ollama.com). Each task
names its own model under `llm` in `config.yaml`:

| Setting | Task | What suits it |
|---|---|---|
| `parse_model` | Reading postings | Small and fast; this is the high-volume step |
| `fit_model` | Checking your resume against each requirement | Blank uses `parse_model`; a larger model judges better but is slower |
| `rank_model` | Ranking who to contact | Blank uses `parse_model` |
| `draft_model` | Writing the emails (Phase 3) | The strongest writer you can run |

Install a model with `ollama pull <name>`. `llm.context_tokens` must be large enough for the
instructions, your resume and one posting; the run stops with a clear message rather than
reading a cut-off posting.

To use Claude instead, set `llm.provider: anthropic` and put Claude model ids in the same
settings.

## Several resumes

If you present yourself differently for different kinds of job, list each version under
`resumes` in `config.yaml`:

```yaml
resumes:
  - name: ai_architect
    path: data/resumes/ai_architect.md
    title: AI Architect
    match_titles: [architect, principal, staff, head, director, lead]
  - name: ai_engineer
    path: data/resumes/ai_engineer.md
    title: AI Engineer
    match_titles: []     # the default
```

- A job uses the first resume whose `match_titles` contains a whole word from the job's title;
  a resume with no `match_titles` is the default for everything else.
- That one resume is used throughout: the fit score, the email, and the word-for-word checks.
  The choice is stored with the job and shown by `job-hunter jobs`.
- `title` is how the email describes you for those jobs.
- `job-hunter analyze --rescore` checks your resumes again against every posting read earlier.
  Run it after you edit a resume or change `match_titles`. The postings are not re-read.

## How fit is scored

The model never gives the score. It works in two steps, and the code does the counting:

1. The model reads the posting on its own, without your resume, and lists what is required and
   what is preferred.
2. For each requirement, the model copies the passage of your resume that shows it and says
   whether that is `met`, `partly` or `missing`.
3. The code looks for each passage in your resume word for word, allowing only differences of
   case, punctuation and word endings ("designed" for "designs"). A claim whose passage is not
   there counts as `missing`, and so does a requirement the model skipped. The checklist shows
   the resume's own wording.
4. The score is the share of points earned: a required item is worth 3, a preferred one 1, and
   `partly` earns half.

`job-hunter show <id>` prints the whole checklist with the resume passage behind each line, so a
score can be read rather than trusted. Two limits remain: the code proves a passage is really in
your resume, not that it is relevant to the requirement, and the list of requirements is still
the model's reading of the posting.

## Daily use

```powershell
uv run job-hunter ingest      # fetch postings from every enabled source
uv run job-hunter analyze     # read new postings and check your resume against each
uv run job-hunter jobs        # list jobs, best fit first
uv run job-hunter show 12     # one job: the requirement checklist, fit, contacts
uv run job-hunter contacts    # find people for jobs scoring >= contacts.min_fit_score
uv run job-hunter people      # list the contacts found
uv run job-hunter draft       # write an email per contact; sends nothing
uv run job-hunter drafts      # list drafts and their files
uv run job-hunter approve 3   # approve draft 3 as edited in its file
uv run job-hunter reject 3    # discard draft 3
uv run job-hunter status      # counts and API credits used
```

`job-hunter watch greenhouse stripe` adds a company board by hand. Boards are also added
automatically when an aggregator result's apply link points at one.

## How contacts are found

For each well-matched job, cheapest step first:

1. Anyone the posting itself names.
2. Web search for the likely hiring-manager and recruiter titles, restricted to public
   LinkedIn profile pages in Google's results (up to `contacts.web_searches_per_job`
   searches). People whose current employer is somewhere else are dropped.
   If a RocketReach key is set, its search adds to this list.
3. The model ranks the candidates against the role.
4. Hunter looks up each chosen person's work address (1 credit when found).
5. If RocketReach is set up and Hunter has nothing, one paid RocketReach lookup
   (capped by `contacts.max_rocketreach_lookups_per_run`).
6. Hunter verifies any address not already confirmed (0.5 credit).

Rules it follows:

- Work addresses only. Personal addresses returned by any service are discarded.
- Only `valid` addresses count as usable, unless `contacts.allow_accept_all` is on.
- Anyone a service reports as having opted out is stored as do-not-contact and skipped.
- LinkedIn is never contacted or logged into; names come from the search engine's results.

## How emails are drafted

Fill in `sender` in `config.yaml` and save your resume first.

- The model writes three things only: the subject, an opening, and a paragraph on fit.
- The program adds the rest from `config.yaml`: the note on how the email was produced, your
  contact line, the opt-out line and your name. The model never sees your contact details.
- Each draft is saved as a file in `data/drafts/`. Edit it there; `approve` takes the text from
  the file. Approval does not send anything.
- One person gets one email, even if they turn up for several postings.

Checks run on every draft, and anything found is written at the top of its file:

- each piece of evidence the model cites must appear word for word in your resume;
- any number in the email must appear in your resume or the posting;
- stock phrases, unfilled placeholders, a resume-style opening, and over-long text are flagged.

A draft with warnings can only be approved with `--checked`. The checks catch invented
experience and invented numbers. They do not catch a true fact attached to the wrong thing,
so read every draft against your resume before approving it.

The experiment: `outreach.variants` lists two versions with the same paragraphs in a different
order (the note on how the email was produced comes late or early). Each new contact gets
whichever version has been used least among contacts in the same role, so hiring managers and
recruiters are each split evenly.

## Privacy

`data/`, `config.yaml` and `.env` are git-ignored. `data/` holds your resume and other
people's names and addresses, so it must stay out of any public repository.

## Tests

```powershell
uv run pytest
```

The tests use canned HTTP responses; they never call a paid service or a model.

## What has and has not run against the real thing

Run live:

- The Greenhouse, Lever and Ashby feeds.
- Posting analysis, checklist fit scoring, contact ranking and email drafting with local models
  through Ollama (drafting with a fictional recipient).
- The Hunter client, with Hunter's dummy test key only.
- The Google queries the web search uses, by hand in a browser.

Not yet run live:

- SerpApi: written from its documentation. Where it puts Google's "location · title ·
  company" line is not documented, so the parser accepts several layouts.
- Hunter lookups of real people.
- JSearch, the Apify LinkedIn actor and RocketReach: written from documentation.
- The Claude backend: request shape checked against the installed SDK only.
