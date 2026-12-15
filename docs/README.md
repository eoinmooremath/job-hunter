# The demo page

`index.html` is the GitHub Pages site for job-hunter (Settings → Pages → Deploy from branch → `main`, folder `/docs`).

The screenshots in `screenshots/` come from the built-in demo data only, never from a real database. To retake them:

1. Serve the demo from a folder named `data` beside a small script, so file paths on screen read `data\drafts\...`
   rather than a home folder:
   ```python
   from pathlib import Path
   import uvicorn
   from job_hunter.web import create_app
   from job_hunter.web.demo import NotConnected, demo_raw_config, demo_writer, seed_demo
   folder = Path("data")
   app = create_app(seed_demo(folder), raw_config=demo_raw_config(folder), env={}, banner="Demo data",
                    imap_factory=NotConnected, gmail_links=True, writer_factory=demo_writer)
   uvicorn.run(app, host="127.0.0.1", port=8798)
   ```
2. Capture each page with headless Edge or Chrome, 1440 px wide:
   `msedge --headless --hide-scrollbars --window-size=1440,1500 --screenshot=docs/screenshots/review.png http://127.0.0.1:8798/review`
   (add `--force-dark-mode` for the dark one).
3. Look at every image before committing it.
