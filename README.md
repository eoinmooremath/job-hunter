# job-hunter

Finds job postings, works out who to contact about them, and (later) tracks the outreach.

| Phase | What it does | State |
|---|---|---|
| 1 | Collect postings, extract what each role wants, score fit against your resume | Built |
| 2 | Find one or two people tied to each good posting, with verified work addresses | Built |
| 3 | Draft emails and hold them for your approval | Built |
| 3 | Send approved emails, track replies, dashboard | Built; not yet sent through a real mailbox |
| 4 | Prepare application forms for you to check and submit by hand | Built for Ashby, Greenhouse and Lever; never submits |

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
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | Sending approved emails; also reading replies | `send`, `check-replies` |
| `IMAP_HOST`, `IMAP_PORT` | Reading replies, if not Gmail | `check-replies` |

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
uv run job-hunter serve       # the dashboard, at http://127.0.0.1:8765
uv run job-hunter send        # send approved emails that are due (dry unless sending is on)
uv run job-hunter check-replies   # record replies found in the inbox
uv run job-hunter apply 12    # prepare job 12's application form for you to check; submits nothing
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

## The dashboard

```powershell
uv run job-hunter serve              # http://127.0.0.1:8765
uv run job-hunter serve --port 9000
uv run job-hunter serve --demo       # made-up data in a temporary folder; needs no config, never sends
```

It listens on 127.0.0.1 only, so nothing else on the network can reach it, and it has no login:
it is for one person on their own machine. It reads the same database as the commands, which can
keep running alongside it. If the port is taken (another dashboard is already open), it says so
and stops. `--demo` shows invented people at example.com addresses, so you can try every button
without touching your own data; it is built with sending off and no mail server. Pages:

- **Overview**: jobs found and scored, contacts, emails by status, sent, replies, callbacks and
  interviews; the response rate of each email version split by the contact's role, shown as
  "2 of 7" so small numbers look small; and API credits used, in total and this month.
- **Jobs**: every job with its fit score, resume, status and a link to the posting. A job's page
  shows the requirement checklist (requirement, required or preferred, verdict, the resume
  passage or the skill that earned the credit, the note, and any other field a newer scorer
  stores), the contacts and the emails.
- **Review queue**: each draft with its recipient, role, company and job, the warnings and the
  resume evidence. Edit the subject and body in place; saving writes the draft file and the
  database together, and an edit made in the file shows up here. If the file was edited on disk
  after the page was opened, saving from the page leaves the file alone and says so, rather than
  overwriting your editor's changes. Approve, reject, or approve and
  schedule for a local date and time. A draft with warnings cannot be approved until you tick
  "I've checked these warnings" (the same rule as `approve --checked`). Approved emails waiting to
  go are listed below, where you can change their time or put them back to draft.
- **Sent log**: who, where, which job, when, which version and the outcome. An email's page shows
  its timeline (drafted, approved, scheduled, sent, replies, outcomes, notes), lets you set the
  outcome by hand (replied, callback, interview, not interested, bounced) and add notes.
- **Sending**: the sending settings, what is due, and a "Send due now" button.
- **Applications**: application packets (see "Application packets"). Each field with its proposed
  answer, where it came from, notes, warnings and resume evidence; edit and save, approve as ready
  to submit by hand, and a link to the real form. Nothing is submitted from here.

## Application packets

`job-hunter apply` prepares a job's application form for you to check. **It never submits an
application**, and nothing in the program can: it reads the form, proposes an answer for every
field, and you enter them on the real form and press submit yourself.

```powershell
uv run job-hunter apply 12                      # a stored job, by id
uv run job-hunter apply https://jobs.ashbyhq.com/acme/<posting id>   # or a posting link
uv run job-hunter apply 12 --no-model           # leave free-text questions blank
uv run job-hunter apply 12 --rebuild            # replace the job's packet if it still needs review
```

The command only builds packets. Reviewing, editing, approving and marking them submitted happen
on the dashboard's **Applications** page (`job-hunter serve`).

First copy `applicant.example.yaml` to `data/applicant.yaml` (git-ignored) and fill it in: name,
email, phone, location, links, where you may work and whether you need sponsorship, notice period,
start date, salary expectation, how you usually find jobs, the resume file to upload for each
resume profile, and your own answers to other recurring questions (`answers`, matched on words in
the question). Two optional sections cover sensitive questions:

- `demographics`: your own answers to voluntary self-identification questions (gender, race,
  ethnicity, Hispanic or Latino, veteran status, disability, pronouns, sexual orientation, LGBTQ+).
  Only what you write is used, matched to the form option that says the same thing ("Male" picks
  "Male" or "Man"); anything you leave blank is left blank on the form, and nothing is inferred
  from anything else. Demographic keys anywhere else in the file are refused.
- `consents.agree_to_all`: when true, agreements, acknowledgements and consents (arbitration,
  "I certify", privacy notices, AI notetakers) get their agreeing option ticked. Each one is still
  flagged, so approving needs the "I've checked these" tick, and you should read them on the form.

Each field is settled by the first of these that applies:

| Step | Fields | Source shown |
|---|---|---|
| Voluntary and demographic questions (gender, race, veteran status, disability, pronouns, any EEO survey) | from your `demographics` section only; otherwise left blank and marked for you, even when the form calls them required | your profile, or blank: needs you |
| Agreements and consents (arbitration, "I certify", privacy, AI notetakers) | ticked only with `consents.agree_to_all`, and flagged; otherwise left for you | your profile, or blank: needs you |
| Cover letters, as an upload or a text box | only from `attachments.cover_letter_for_job`, which has none yet (the documents step on the dashboard branch will provide them); the model never writes one | blank: needs you |
| Your own `answers` in applicant.yaml | matched on the label | your profile |
| Standard fields: name, email, phone, links, location, current company, resume file | from applicant.yaml; the resume file comes from `attachments.resume_file_for_job`: the file listed for the resume profile chosen for this job, else that profile's text file with a warning | your profile |
| Work authorization, sponsorship, notice period, start date, salary, how you heard | rules over applicant.yaml; the country is the one the question names, else the job's location; a country you have not listed is left blank | a rule |
| Free-text questions ("Why do you want to work here?", "Tell us about...") | drafted by `llm.draft_model` from the job's resume and the posting only | drafted by the model |
| Anything else | left blank; marked for you when the form requires it | blank: needs you |

A drafted answer gets the same checks as the emails: every resume passage the model cites must be
in your resume word for word, any number must appear in your resume, the posting or the question,
and stock wording, placeholders and answers over the form's word limit are flagged. When the
question asks for something your resume does not hold (quota figures, a puzzle, preferences), the
model is told to leave it, and it is marked for you instead.

The packet is stored in the database, and a read-only copy goes to `data/applications/` for your
records (rewritten on every change; edits to it are not read back). Review it on the dashboard:

- **Applications** lists packets in three groups: needs review, ready to submit, and submitted by
  hand (rejected ones below), with links to each job and to the real form.
- A packet's page shows every field with its answer, where it came from, notes, warnings and the
  resume passages behind a drafted answer, and the resume file to attach. Edit any of them in
  place and save; a choice must be one of the form's options. Approve marks it ready for you to
  submit by hand; a packet with warnings or fields left for you needs the "I've checked these"
  tick. Reject discards it.
- Once you have submitted the real form yourself, "I submitted it by hand" records the date. The
  overview counts applications submitted by hand, and a job's page links to its packet.

### What each board gives

| Board | Where the form comes from | Notes |
|---|---|---|
| Ashby | The public GraphQL the job page calls, `jobs.ashbyhq.com/api/non-user-graphql`, query `jobPosting` (the board API lists postings but not forms) | Sections of fields, each with path, title, type, required, help text and options. Standard fields have paths starting `_systemfield_` (name, email, resume, location); forms moved over from Greenhouse keep its names (`phone`, `question_123`). The EEO survey comes separately as `surveyForms`. Types seen: String, Email, Phone, LongText, Boolean, ValueSelect, MultiValueSelect, Location (a search box), Date, File. |
| Greenhouse | The board API, `boards-api.greenhouse.io/v1/boards/<slug>/jobs/<id>?questions=true` | `questions` (one question can have two inputs: upload or paste the resume), `location_questions`, `compliance` (US EEO), `demographic_questions` (a newer survey that some boards mark required but that always offers "I don't wish to answer"), `data_compliance` (GDPR consent). Yes/No questions are selects with values 1 and 0. EU boards (`boards.eu.greenhouse.io`) are not handled yet. |
| Lever | The posting's apply page, `jobs.lever.co/<slug>/<id>/apply`, read as HTML with one plain request (the postings API has no questions) | Standard inputs (`name`, `email`, `phone`, `location`, `org`, `urls[...]`, `resume`), custom questions in "cards" whose definition is JSON in a hidden input, and a voluntary EEO block on US postings. The page format is not an API and can change; the packet says so. The page has an hCaptcha on its submit button, which nothing here touches. |

Run live (2026-12-14), with made-up applicant data and the fictional resume in tests/fixtures:
packets for Ashby postings at Linear, OpenAI and Ramp and a Greenhouse posting at Discord, and the
form reads above for all three boards. The dashboard pages were checked in a browser against that
data. With `muse-glimmer:30b` the model declined every free-text question on the engineering and
research forms (the resume is a data scientist's) and said what was missing; on Ramp's Data
Scientist form it drafted one answer from the resume, which the checks flagged because it gave no
evidence passages. Expect several minutes per answer when the model does not fit in GPU memory.
Not run live: a packet built from your own profile.

Where the document store plugs in: `src/job_hunter/applying/attachments.py` holds
`resume_file_for_job` and `cover_letter_for_job`, the only two places a packet asks for
documents. When the `documents` module (resume PDFs, approved cover letters) is merged, they can
call it.

### Later: filling the real form in a browser (not built)

A later step could save the typing while still leaving the decision and the submit button to you:

1. From an approved packet only, open its `apply_url` in a visible browser window that you
   control (for example Playwright with a headed Chromium, or a browser extension), never headless.
2. For each answer with a value, find the input by the board's key. Greenhouse and Lever inputs
   carry the names stored as `key` (and `alt_keys`); Ashby's page is built by script, so its inputs
   would have to be matched by label or by the field path, which has not been checked against the
   rendered page yet. Type text, pick options by label, tick checkboxes, attach `resume_to_attach` through
   the file input, and for Ashby's Location box type the place and wait for you to pick the match.
3. Skip every field marked `left_for_you_on_the_form` and every blank one. Highlight them on the
   page so you can see what remains.
4. Stop there. The code would hold no reference to the submit button and send no request of its
   own; a check in tests would fail the build if any code path clicks or posts to a submit
   endpoint. If a CAPTCHA or bot check appears, it is yours to deal with; the tool does nothing
   about it.
5. You read the filled form, change anything, answer the remaining questions and press submit
   yourself, then run `job-hunter mark-submitted <id>`.

## Sending

Approving an email never sends it. Emails go out only when a send run happens, either
`job-hunter send` or "Send due now" on the dashboard, and only under these rules, which the code
enforces whichever way the run is started:

- Nothing is sent unless `outreach.sending_enabled: true` is in `config.yaml`. Otherwise a run is
  dry: it lists what it would send and changes nothing. `send --dry-run` does the same with
  sending on.
- At most `outreach.daily_send_limit` emails a day (default 5), and only inside
  `outreach.send_hours` (default weekdays, 9:00 to 17:00 local time). Anything due outside the
  window waits for the next run inside it.
- Only approved emails whose scheduled time has passed are sent; an approved email with no time
  goes at the next run. A draft, a rejected email or one already sent is never sent, nor is
  anything to an address marked do-not-contact, to an address an earlier email bounced from or
  was declined by ("not interested"), or to an address that has already had an email.
- Each email is tried once. Just before it is handed to the mail server it is marked `sending`,
  so two runs cannot both send it. If the program stops at that moment, the email stays `sending`
  and is never sent again by itself: its page asks you to look in your Sent folder and mark it
  sent or failed. The Message-ID and the time sent are stored. A failure marks the email
  `failed` with the error, shown in the sent log; it is not tried again until you press "Retry".
  A refused recipient does not stop the run; a server error does.

Nothing runs on a timer. To send scheduled emails without opening the dashboard, run
`job-hunter send` from Windows Task Scheduler (for example hourly on weekdays).

### Gmail with an app password

1. Turn on 2-Step Verification for the Google account you send from (Google Account, Security).
2. Create an app password: Google Account, Security, "App passwords" (or go to
   myaccount.google.com/apppasswords). Name it "job-hunter". Google shows a 16-character password
   once. You create it yourself; never give it to anyone, including an assistant.
3. Put it in `.env`, which is git-ignored:

   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=you@gmail.com
   SMTP_PASSWORD=the app password, spaces removed
   ```

4. Set `sender.email` in `config.yaml` to the same address: it is the From address.
5. Check with a dry run first: `uv run job-hunter send` should list what it would send.
6. Turn sending on in `config.yaml`:

   ```yaml
   outreach:
     sending_enabled: true
     daily_send_limit: 5
     send_hours: {days: weekdays, start: 9, end: 17}
   ```

To stop sending, set `sending_enabled: false`; the change takes effect at the next run, and the
dashboard reads it on every page without a restart. Revoke the app password in your Google
account to cut access completely. Port 465 (implicit TLS) also works; other ports use STARTTLS.

### Replies

`job-hunter check-replies` logs in to the inbox over IMAP with the same app password (Gmail's
IMAP server is used automatically; set `IMAP_HOST` for another provider), reads the headers of
the last 30 days' messages without marking anything read, and matches each to a sent email by
its `In-Reply-To` or `References` header, or failing that by the sender's address. A match is
recorded on the email's timeline once, and its outcome becomes "replied" if none was set. A
delivery failure notice that quotes the email marks it "bounced". Set callbacks and interviews by
hand on the email's page.

There is no open tracking. A tracking pixel makes a one-to-one email look like bulk mail and hurts
delivery, and many mail clients block it anyway, so the only signal used is an actual reply.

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
- Sending and reading replies: tested with a stand-in for the mail server and a made-up
  database only. No email has been sent through Gmail yet, so start with a dry run, then turn
  sending on with `daily_send_limit: 1` and check the first email in your Sent folder.
