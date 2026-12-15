# job-hunter

Finds job postings, works out who to contact about them, and tracks the outreach.

**[See it in action: the demo page with screenshots](https://eoinmooremath.github.io/job-hunter/)** (made-up demo
data only). The page's source is in [`docs/`](docs/index.html). Its screenshots come from `job-hunter serve --demo`.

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
  Run it after you edit a resume, your skills list or `match_titles`. The postings are not re-read.

## How fit is scored

The model never gives the score, and it never judges how strong you are. Both come from your
skills list, `data/skills.yaml` (`skills_path` in config.yaml), which you check by hand.

1. The model reads the posting on its own, without your resume, and lists what is required and
   what is preferred.
2. For each requirement, the model names the skills from your list that it is about (by id) and
   the area it belongs to (software, communication, sales and so on). It sees only skill names
   and areas, never your levels or years.
3. The code gives the credit from your list:
   - level: `expert` or `core` is met, `working` is partly, `exposure` earns nothing;
   - area: a skill counts only toward the areas listed for it, so fifteen years of teaching never
     count toward "10+ years of software engineering";
   - years: the code reads "N+ years" from the requirement itself and compares it with the
     skill's years. Under half of N is missing, and a required item asking for twice your years
     caps the whole score at 40;
   - closeness: a skill the model calls related rather than the same earns partly at most.
4. The score is the share of points earned: a required item is worth 3, a preferred one 1, and
   `partly` earns 0.4.

### The skills list

Each skill has a level, professional years, the areas it counts toward, and `links`: lines copied
from your resumes that show it, each with the role it comes from and that role's share of the
years. `part_of` records overlap. `corporate_training` (1.8 years) is part of
`teaching_presenting` (15), so its years are inside the 15, never on top of them. The scorer
never adds skills together either: it uses the single best one.

`job-hunter skills` prints the list as a tree (a skill sits under the one it is part of), shows
which resumes each line appears in, and lists problems: a quote found in no resume, or a part
worth more years than its whole. It exits with an error when there are any, and `analyze` warns
about them too. The resumes it checks are listed under `sources:` at the top of the file.

`job-hunter show <id>` prints the checklist: for each requirement, the skill that earned the
credit and its line from the resume used for that job. When that resume shows none of the
skill's lines, the credit stands (the list is about you), but the checklist says so: add it to
that resume or mention it in the letter. Letters can draw on the same links.

Two limits remain: which skill a requirement is about is still the model's call (a near miss is
only partly caught by the closeness rule), and the list of requirements is its reading of the
posting.

Without a skills list, fit falls back to resume quotes: the model copies the passage of your
resume that shows each requirement, and the code confirms it word for word, allowing only
differences of case, punctuation and word endings.

## Daily use

```powershell
uv run job-hunter ingest      # fetch postings from every enabled source
uv run job-hunter add <link>  # add one Ashby, Greenhouse or Lever posting by its link
uv run job-hunter analyze     # read new postings and check your resume against each
uv run job-hunter skills      # your skills list as a tree, every link checked against your resumes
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
   One more search (`contacts.hiring_post_search`) looks for LinkedIn posts announcing the
   opening: their authors are often the person hiring, and are marked "says they are hiring".
   If a RocketReach key is set, its search adds to this list.
3. Real titles: search results often give a city or a fragment ("New York, New York, United
   States", "Codex") as the title. With `APIFY_TOKEN` set, each person's LinkedIn profile is read
   (`contacts.profile_lookup`, up to `contacts.max_profiles_per_job`, about $0.004 each, two per
   Apify run because the free plan stops larger runs) and their current title at the company
   replaces it. Anyone whose profile shows the company only as a past employer is dropped.
4. The model ranks the candidates by how close their area is to the role.
5. Fixed rules on the title then decide what each person is to the opening and overrule the
   model's label (`people.py`):

   | Title | Shown as | Contacted? |
   |---|---|---|
   | Recruiter, talent acquisition, sourcer | Recruiter | yes |
   | Manager, team lead, tech lead | Team manager | yes, ranked a little higher |
   | Director, head of | Director / head | yes |
   | VP, C-level, founder, managing director, partner | Executive | yes, ranked lower |
   | A leader in an unrelated area (as the model judges it) | Other team | no |
   | Anything else (engineer, scientist, member of staff), or the job's own title | Peer (not hiring) | no, unless the posting names them or they say they are hiring |
   | No usable title | Title unknown | yes, at a capped score |

6. Hunter looks up each chosen person's work address (1 credit when found).
7. If RocketReach is set up and Hunter has nothing, one paid RocketReach lookup
   (capped by `contacts.max_rocketreach_lookups_per_run`).
8. Hunter verifies any address not already confirmed (0.5 credit).

`job-hunter contacts --recheck` applies steps 3 and 5 to contacts already found, without new
searches or address lookups. It adds a warning to any draft still waiting for review when the
person turns out to be a peer, in another area, an executive, unconfirmed, or gone.

Rules it follows:

- Work addresses only. Personal addresses returned by any service are discarded.
- Only `valid` addresses count as usable, unless `contacts.allow_accept_all` is on.
- Anyone a service reports as having opted out is stored as do-not-contact and skipped.
- LinkedIn is never logged into. Names come from the search engine's results, and profiles from
  an Apify actor that reads what LinkedIn shows signed-out visitors.

## How emails are drafted

Fill in `sender` in `config.yaml` and save your resume first.

- The model writes three things only: the subject, an opening, and a paragraph on fit. It also
  picks two or three pairs: the posting's own words for a need, and your words that meet it.
- The program shows those pairs to the reader in place of the fit paragraph, under "Your
  posting, next to my work:". Each pair is the posting's line in quotes, then your line with
  where you did it, for example:

  ```
  - "Own the agent work; support the whole product."
    Worked directly with the client from idea to delivery. (AI Engineer, Bravent)
  ```

  A pair is shown only if both sides are found word for word: the posting line in the posting,
  yours in your resume or in a project write-up (`project_files`). Pairs that fail are listed as
  warnings. With fewer than two good pairs, the model's fit paragraph is used instead.
- `project_files` lists Markdown write-ups of your own work, such as this pipeline. They're
  quotable like your resume, and checked just as strictly.
- The program adds the rest from `config.yaml`: the note on how the email was produced, your
  contact line, the opt-out line and your name. The model never sees your contact details.
- `job-hunter redraft <id> ...` (or `--job <id>`) writes drafts again in the current form: same
  person, same A/B version. The previous text is kept as notes in the draft file. Only drafts
  still waiting for review can be rewritten.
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

### Several jobs at one company

Each person gets one cold email, however many postings at a company they were found for. The
people found only for one role (each role's own hiring manager, say) get an email about that role
alone. Someone found for two (often the recruiter) keeps the email they already have:

- If it is still a draft, it gains one line before the closing, "I have also applied for your
  <role> (<link>) opening." Your edits to the draft are kept. It is marked to check, and the
  review card shows "one email, 2 roles". A redraft keeps the line.
- If it is approved, it is left alone, and the draft run says it does not name the new role. To
  have both in one email, move it back to review and draft it again.
- If it was sent, no second cold email is written. The run says to mention the new role if they
  reply, or in a follow-up.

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
without touching your own data; it is built with sending off and no mail server. It has a light
and a dark theme (Auto follows the system; the switch is at the bottom of the side bar). Pages:

- **Overview**: jobs found and scored, contacts, emails by status, sent, replies, callbacks and
  interviews; a pipeline chart from jobs to interviews; emails sent and answered per week; the
  experiment, as each version's reply rate with its 95% interval per contact role, the counts
  ("2 of 7", so small numbers look small) and a one-line verdict from Fisher's exact test that says
  "too early to tell" until there is enough data; and API credits used, in total and this month.
  Every chart has a table view.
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
  go are listed below, where you can change their time or put them back to draft. Each card also
  chooses the attachments (see "Resumes and cover letters"). Keys: `j`/`k` next and previous
  draft, `e` edit the body, `s` save, `a` approve.
- **Sent log**: who, where, which job, when, which version and the outcome. An email's page shows
  its timeline (drafted, approved, scheduled, sent, replies, outcomes, notes), lets you set the
  outcome by hand (replied, callback, interview, not interested, bounced) and add notes.
- **Sending**: the sending settings, what is due, and a "Send due now" button.
- **Applications**: application packets (see "Application packets"). Each field with its proposed
  answer, where it came from, notes, warnings and resume evidence; edit and save, approve as ready
  to submit by hand, and a link to the real form. Nothing is submitted from here.
- **Resumes & letters**: your resumes, the versions made in the dashboard, and cover letters, each
  with a PDF and the changes from what it was made from.
- **Follow-ups**: sent emails with no answer after `outreach.follow_up_days` (default 7), with a
  link to the thread in Gmail and a "Mark followed up" button. Nothing is sent from it.
- The sent log can be downloaded as CSV.

## Resumes and cover letters

Each email can carry one resume and one cover letter as PDFs.

- **Suggested resume.** A draft's card preselects the resume the email was written from (the
  one the job was scored against). Pick another from the list, or "No resume".
- **Your own PDF.** If a PDF sits next to a resume's Markdown file (`data/resumes/ai_engineer.md`
  and `data/resumes/ai_engineer.pdf`), that PDF is attached as it is. Otherwise the Markdown is
  turned into a clean one-page-style PDF.
- **New versions.** "Edit as a new version" opens a Markdown editor with a live preview. Saving
  stores a new version in the database and leaves your resume files alone; it can be kept for
  that company only. Versions are never edited in place, so an approved email keeps the version
  it was approved with.
- **Cover letters.** See below. Only an approved cover letter can be attached.
- **Changes.** Every version can be compared with the one it was made from (or any other):
  added and removed lines, and the changed words inside a line.
- **What goes out.** The PDFs are made when you approve, so what you approved is what is
  attached. A send run refuses an email whose approved attachment file has gone missing.

An attachment on a first email to a stranger can make it more likely to be filtered as spam,
and some people do not open attachments from unknown senders. If replies are poor, try sending
without one and offering the resume in the email instead; the dashboard records which emails
carried what.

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
| Cover letters, as an upload or a text box | the job's newest approved cover letter from Resumes & letters: a PDF for an upload, the letter from "Dear" on for a text box. A letter not yet approved is not used, and the field says so; the packet's model never writes one | your profile, or blank: needs you |
| Your own `answers` in applicant.yaml | matched on the label | your profile |
| Standard fields: name, email, phone, links, location, current company, resume file | from applicant.yaml; the resume file is, in order: the file listed in applicant.yaml for the resume chosen for this job, your own PDF next to that resume's Markdown, or the Markdown made into a PDF (flagged so you open it first) | your profile |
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

Documents come from the same store as email attachments: `src/job_hunter/applying/attachments.py`
(`resume_file_for_job`, `cover_letter_for_job`) is the only place a packet asks for them. PDFs it
makes go to `data/applications/files/<job>/`, named "<Your Name> - Resume.pdf" and
"<Your Name> - Cover letter.pdf". Approve a job's cover letter before building its packet, or
rebuild the packet after (`job-hunter apply <id> --rebuild`).

### Filling the real form in a browser

"Open and fill the application" on a review-queue card or a packet's page (or `job-hunter fill
<packet id>`) opens the posting's own form in a new tab of the job-hunter browser window, using
Playwright. The first fill opens that window, in your default browser. Playwright can drive
Chromium browsers only (Chrome, Edge, Brave, Vivaldi, Chromium); with another default, such as
Firefox, it uses Chrome, or Edge. `--browser chrome|msedge|<path>` picks one. Every later fill
opens a tab in the same window. The window has its own profile in `data/browser/`, kept between
runs, so a job-board sign-in made there lasts, and it stays open after a fill ends. It listens
for the fills on a debugging port on this machine only (9333).

It cannot be a tab of your everyday browser window: Chrome and Edge refuse remote control of your
main profile. Nor can the form be filled inside the dashboard: a browser does not let one site type
into another site's page.

The panel on the right shows as soon as the page opens and follows the filling field by field
("Filling in the form… 7 of 18 fields", then "Asking the local model…" if it is needed). It then:

1. Types every answer that has a value, picks options in drop-downs (including the searchable ones
   Greenhouse uses), ticks boxes, and attaches the resume and cover letter files.
2. Finds each field by the board's own name or id for it, then by its label. A field that can't be
   found that way goes to the local model (`llm.parse_model`). The model is shown the page's actual
   controls (labels, names, types, options) and says which control each leftover answer belongs in.
   Boards word and lay out their forms differently, and this is how the tool adjusts. The model only
   points at a control: the value is still the packet's. The code refuses a control of the wrong
   kind (a file into a text box), one already filled, or one used twice. `--no-model` turns this
   off.
3. Outlines filled fields in green and fields left for you in amber. The panel lists what is left
   for you first (click one to jump to it; each shows what you have entered so far), then the
   files, then what was filled (with where each answer came from).
   Each file has an **Open** button that shows it in a new tab beside the form.
   **Remember my answers** saves what you enter in the amber fields, and in any filled field you
   change, to `data/applicant.yaml`. Tick **save automatically** to have each answer saved once it
   has stayed the same for two seconds; that setting is kept in `data/browser/panel.json`.
   Voluntary questions (gender, race, veteran status, disability, pronouns) go under
   `demographics`. Others become `answers` entries that match that exact question only
   (`exact: true`), so a saved "Email" is not used for "Email me updates?". The next packet fills
   them in. Every field is ticked to be remembered except long written answers, which are often
   about one job. The file keeps its comments, and it is checked after saving (a bad save is
   undone).
4. Stops there. It never submits: no code clicks a submit button, presses Enter in a field, or
   sends a request of its own, and a test fails the build if that changes. These boards run bot
   checks (reCAPTCHA, Turnstile, hCaptcha). Those are yours, and nothing here touches them.

You read the filled form, answer what is left, and press Submit yourself. Then mark the packet
submitted on the dashboard.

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

### Cover letters

"Write cover letter" on a job's page has your local model (`llm.draft_model`) write a letter in a
fixed structure:

1. A header from `sender` in config.yaml: your name and `credentials` (for example "Ph.D."),
   email, phone, `github_url`, `linkedin_url` and `city`. Your street address (`sender.address`)
   is printed only with `cover_letter.include_address: true`. Keep it in config.yaml, which is
   git-ignored.
2. The date, and "Dear First Last and the Company Hiring Team," when a contact is chosen, or
   "Dear Hiring Team at Company,".
3. Five paragraphs: the role and company, with one line on what the company does, cited from a
   source; your strongest current proof against the posting's top requirements; a second proof;
   your Ph.D. and teaching, framed as explaining technical work to mixed audiences (never as
   engineering experience); and a short close. Then "Sincerely," and your name.

The code writes the header, date, greeting and sign-off. The model writes the five paragraphs
from this material only:

- the posting's requirement checklist, with each requirement's matched skill;
- for those skills, the `links` quotes in `data/skills.yaml` that appear in the resume chosen for
  the job;
- what the company does, from the `## The company` section of a lead brief in `data/leads/` when
  one exists, else the posting. The company website, the posting and the brief's cited sources are
  kept with the letter as its sources list (shown in the dashboard, not printed).

Checks, shown on the letter's page, which must be ticked before the letter can be approved:

- every resume line the model cites must be in the resume, and should be one linked to the matched skills;
- numbers only from the resume or the posting;
- the company line must cite one of the sources;
- paragraph 4 must not present teaching as engineering experience;
- no stock phrases ("express my interest", "excited", "passionate", "leverage", "perfect match",
  "innovative", ...) and no placeholders;
- about 350 words at most, and one page as a PDF.

Edit a letter with "Edit as a new version". The edit is checked again (numbers, wording, length),
keeps the sources, and is a new draft to approve. The newest approved letter for a job is what an
email attaches and what `documents.packet_for_job` gives an application.

### Gmail

When the account is Gmail (`SMTP_HOST=smtp.gmail.com`, or a gmail.com `sender.email`), the
dashboard adds:

- **Open in Gmail**: a sent email's thread, and all mail with that person, open in Gmail.
- **Save to Gmail Drafts**: instead of sending from the dashboard, put approved emails (with
  their attachments) in your Gmail Drafts over IMAP, with the same app password, and press Send in
  Gmail yourself. They leave the send queue, so a send run never also sends them. The same checks
  apply as for sending.
- **Sync with Gmail**: reads your Sent folder and inbox without changing anything. Drafts you
  sent from Gmail are recorded as sent, with Gmail's Message-ID and time, and replies are recorded
  as above. `job-hunter check-replies` does the same.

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

## Lead briefs: a cited look at one contact before you write

Before writing to someone, the tool can gather what that person has put out in public and turn it
into a short brief: who they are and their place in the company, what the company offers and what is new
there, what they have made or said, what you share, how they write, and two to four openers, each tied to
a source. Briefs feed the letter-writing step; nothing is sent.

```powershell
uv run python -m job_hunter.leads list --job 4      # contacts for job 4 and which have a brief
uv run python -m job_hunter.leads research 1        # gather and write the brief for contact 1
uv run python -m job_hunter.leads show 1            # the parts a letter uses, with each opener's source
uv run python -m job_hunter.leads check 1           # what is wrong with a brief, if anything
```

`research` runs on this machine, unattended:

1. **LinkedIn profile and recent posts**, through two Apify actors that read what LinkedIn shows
   signed-out visitors (`harvestapi~linkedin-profile-scraper` in its no-email mode and
   `harvestapi~linkedin-profile-posts`). Needs `APIFY_TOKEN`. About $0.004 a profile and $0.002 a
   post, so a contact with ten posts costs about 2.5 cents. Your own LinkedIn account is never used.
2. **Google and YouTube results** through SerpApi (`SERPAPI_KEY`): three Google searches and one
   YouTube search per contact. People-search and contact-data sites are never used, and LinkedIn pages
   in the results are skipped (the actors cover them).
3. **GitHub, Semantic Scholar and Apple's podcast directory**, free.
4. Up to four of the pages found are read directly, so the model sees the person's words, not only a
   search snippet. Pages that need a login (X, Threads) are not read.
5. **The company**, free: the posting already in the database, the company's front page (the job's
   `company_domain`, else the domain of the contact's work address, else a guess such as `ramp.com` that
   counts only if the page names the company), and Google News's RSS search for recent headlines naming the
   company and for articles naming the contact. The website is always listed in the sources.

Every item is checked against the contact's company (or a past employer from the profile). A result that
only shares the name is set aside under "Uncertain or left out", never used. Phone numbers and email
addresses are stripped from everything gathered.

Then the local model (`research.model`, else `llm.draft_model`) picks out what a letter could use. It must
cite item ids and copy a supporting quote for each point. Code drops any point whose quote is not in the item
it cites, any common-ground point whose quote from your files is not there, and any style point taken from a
repost. "Who they are", the sources list and plain matches of schools, employers and cities are written by
code, not the model. If the model fails, the brief is still written from those parts with two openers built
from checked facts.

What was gathered is saved next to the brief as `data/leads/<id>-<name>.sources.json`. Running `research`
again reuses it, so a rewrite costs nothing (material saved before the company part existed gets it added,
also free). `--refresh` gathers again. A brief written some other way (by
hand, or by the agent below) is not overwritten: the new one goes to `<id>-<name>.auto.md` unless you pass
`--force`.

Optional settings in `config.yaml` (these are the defaults):

```yaml
research:
  linkedin: true         # read the profile and posts through Apify
  max_posts: 10          # LinkedIn posts read per contact
  posts_since: year      # any | week | month | 3months | 6months | year
  web_searches: 3        # SerpApi Google searches per contact
  youtube_search: true   # one SerpApi YouTube search
  pages_to_read: 4
  company_news: 5        # recent headlines naming the company
  person_news: 3         # recent articles naming the contact
  news_days: 365
  model: ""              # blank: llm.draft_model
```

`GITHUB_TOKEN` in `.env` is optional and only raises GitHub's rate limit.

**Where briefs live, and how the letter step finds one.** `data/leads/<contact id>-<name>.md`, git-ignored
with the rest of `data/`. The front matter has `contact_id`, `contact_ids` (every contact row for the same
person), `identity` (`confirmed`, `likely` or `unconfirmed`) and `method`. `show <contact id>` finds the
brief through any of the person's contact ids and prints identity, openers with their source URLs, common
ground, style notes and a "do not use" list; `show <id> --json` gives the same as JSON. A letter uses at most
one opener, in your own words, and none if identity is `unconfirmed`.

**The lead-researcher agent.** `agents/lead-researcher.md` is a runbook any coding agent can follow (see
`AGENTS.md`): it runs `research`, checks each point of the brief against the gathered material, removes
anything unsupported or too personal, and fills gaps from open web pages. It never opens LinkedIn and never
contacts anyone. The research itself is plain Python, so the agent is optional.

**What is never collected:** home address or anything finer than a city, phone numbers, email addresses,
family, health, religion, politics, sexuality, finances, age, anything behind a login, and anything from
people-search or contact-data sites. "Communication style" is how the person writes in public (direct or
chatty, technical or big-picture, what they come back to), backed by their own words. It is not a personality
assessment.

**A note on terms.** The Apify actors read LinkedIn pages without an account, so your LinkedIn account
is not involved. LinkedIn's terms still forbid automated collection, and this is a third party scraping
LinkedIn on your behalf; decide whether you are comfortable with that. `research: {linkedin: false}` in `config.yaml`
researches from search results and open pages only.
