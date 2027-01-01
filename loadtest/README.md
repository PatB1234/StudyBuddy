# StuddyBuddy tests

## Before you ship a change

From the root of the project:

    ./test.sh

It takes about 2 minutes and ends in PASS or FAIL. It tests the code on this Mac, uncommitted changes included, using a temporary copy of the backend, an empty database and a fake Gemini.
It never touches the live site or your own data, and costs nothing. The first run also downloads the test tools and browsers.

| Stage | What it catches |
|---|---|
| Quick checks | Failing backend tests, lint errors, a site that won't build, a localhost address left in `app.component.ts` |
| Offline checks | Gemini failures, bad files and time limits |
| Edge cases | Forged tokens, students reaching each other's notes, awkward uploads |
| Real browsers | Broken pages and buttons, in 5 browsers at laptop, tablet and phone sizes |
| Class of 30 | Anything that breaks when everyone clicks at the same instant |

Steps that are clearly slower than your last 5 passing runs are listed as warnings. If a change is meant to be slower, the warning goes after a few more passing runs. To start again, delete `results/check-history.json`.
Full output from each stage is in `results/check/`, and screenshots of browser failures are in `results/ui-*/`.

It can't tell you whether Gemini's answers are any good, or how fast the real server is. Once a change is deployed, this uses every feature once on the live site, with 3 throwaway accounts and a few real Gemini calls:

    ./test.sh live

## Longer tests on the live site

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
| `PLAYWRIGHT_BROWSERS_PATH="$PWD/.browsers" .venv/bin/python browsers.py` | 5 real browsers do the whole student journey | 2 min |
| `../Backend/env/bin/python offline_checks.py` | Gemini failures, bad files and time limits, using a local copy and a fake Gemini | 40 s |

Every command exits with an error if anything fails. Set `SITE` to test somewhere other than the live site.
Watch a run with `tail -n 50 -F results/live.log`. Create a file called `STOP` in this folder to end it early; accounts are still cleaned up.
A run also stops by itself if the health check fails 3 times in a row. The classroom run stops if more than 20% of requests fail for 30 seconds.

Results and account passwords go in `results/`, which git ignores.
