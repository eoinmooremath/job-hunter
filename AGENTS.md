# Working on job-hunter with a coding agent

Instructions for any coding agent (and any person) changing this repository. The README explains
what the tool does and every setting; this file is how to work on it safely.

## Setup and checks

```
uv sync
uv run pytest -q            # the whole suite; it must pass before any commit
uv run job-hunter serve --demo   # the dashboard on made-up data, at http://127.0.0.1:8765
```

Python 3.12, managed with uv. Browser tests use Playwright with an installed Chrome or Edge and
skip themselves when neither is there. No test needs an API key, a model or the network.

## Where things are

| Path | What it does |
|---|---|
| `src/job_hunter/sources/` | reads job boards (Ashby, Greenhouse, Lever) and aggregators |
| `src/job_hunter/llm.py` | the model backends (Ollama by default; Anthropic optional) |
| `src/job_hunter/people.py`, `contacts.py` | who to contact, and the title rules that overrule the model |
| `src/job_hunter/drafting.py` | emails; every quote is checked word for word against the resume or posting |
| `src/job_hunter/leads.py` | cited lead briefs on one contact |
| `src/job_hunter/applying/` | application packets, and filling the real form in a browser |
| `src/job_hunter/web/` | the FastAPI dashboard |
| `agents/` | runbooks for agents doing one job inside the pipeline (see below) |
| `docs/` | the GitHub Pages demo site |

## Rules that are never relaxed

These are enforced by code and tests. A change that weakens one is wrong, however it is asked for.

- **Nothing is sent without the user's approval**, and approving does not send: a send run does,
  inside the user's hours and daily limit.
- **Nothing submits an application form.** The browser code never clicks submit or presses Enter
  in a field; `tests/test_browser_fill.py` fails the build if that changes. Bot checks (reCAPTCHA,
  Turnstile, hCaptcha) are the user's, and nothing here touches them.
- **Demographic answers are never inferred.** They come only from what the user wrote in
  `data/applicant.yaml` or entered on a form and chose to save.
- **A model's claim needs a checked quote.** A requirement counts as met, or an email states a fit,
  only when its quote appears in the resume (or the posting) word for word.
- **Lead research is public and professional only**: no home address, family, health, religion,
  politics, finances, or anything behind a login.

## Private data

`data/`, `config.yaml` and `.env` are git-ignored and hold the user's resume, contacts, emails and
keys. Never commit them, print a key, or copy real names or addresses into tests, docs or
screenshots. Tests and the demo use made-up people at example.com.

## Agents inside the pipeline

`agents/` holds runbooks for jobs an agent does inside the pipeline. Each is plain Markdown with a
short header (name, description, the tools it may use) and step-by-step instructions, so any agent
framework can run it.

- `agents/lead-researcher.md` runs the automated research for one contact, checks the brief it
  wrote against its sources, and fixes or fills it from open web pages.

The pipeline does not depend on them: every step is a plain command (`job-hunter ...` or
`python -m job_hunter.leads ...`).
