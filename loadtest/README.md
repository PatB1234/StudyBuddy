# StuddyBuddy load tests

These run against the live site with throwaway accounts named `loadtest+<run>-<nn>@example.com`, which delete themselves at the end.
The burst and classroom runs make real Gemini calls, so don't run them in the 24 hours before a demo.

## Set up once

    python3 -m venv .venv
    .venv/bin/pip install httpx fpdf2 pillow pypdf playwright
    PLAYWRIGHT_BROWSERS_PATH=.browsers .venv/bin/playwright install chromium webkit firefox

`make_files.py` uses fonts that come with macOS.

## Run

| Command | What it does | Time |
|---|---|---|
| `.venv/bin/python run.py warmup` | 3 students use every feature once. Good for the morning of a demo | 1 min |
| `.venv/bin/python run.py burst` | 30 students click each button in the same instant | 2 min |
| `.venv/bin/python run.py classroom` | A 30-minute lesson for 30 students (`MINUTES=5` shortens it) | 30 min |
| `.venv/bin/python run.py headroom` | Spikes of 30, 45 and 60 students, without AI | 2 min |
| `.venv/bin/python edge_cases.py` | Bad files, forged tokens, other students' notes and similar | 1 min |
| `PLAYWRIGHT_BROWSERS_PATH=.browsers .venv/bin/python browsers.py` | 5 real browsers do the whole student journey | 2 min |
| `../Backend/env/bin/python offline_checks.py` | Gemini failures, bad files and time limits, using a local copy and a fake Gemini | 40 s |

Watch a run with `tail -n 50 -F results/live.log`. Create a file called `STOP` in this folder to end it early; accounts are still cleaned up.
A run also stops by itself if the health check fails 3 times in a row. The classroom run stops if more than 20% of requests fail for 30 seconds.

Results and account passwords go in `results/`, which git ignores.
