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

## Every feature under load

    ./test.sh load

This tests the live site with up to 80 users at once. It takes about 25 minutes, makes up to about 1,300 real Gemini calls, and asks before it starts (`--yes` skips the question).
Run it when no students are on, and not in the 24 hours before a demo.

| Stage | What runs |
|---|---|
| Local check | Everything in `./test.sh`. If it fails, the live site isn't touched |
| Every feature once | 3 students, the edge cases and 5 real browsers, side by side. If the 3 students fail, it stops here |
| Class of 40 | Everyone clicks each feature at the same instant |
| Mixed load | 80 users for 12 minutes (`FULL_MINUTES=5` shortens it): lessons, awkward files, heavy AI use, real browsers, attacks, and things happening in the wrong order |
| Final checks | Stats add up, and no test accounts are left |

To pass, every step in "Every feature once" has to work. The class and each part of the mixed load need:

- at least 99% of steps to work
- no server errors, and no requests that time out or never finish
- no student seeing another student's notes

Response times are reported but never fail the run. The "deeply nested JSON" attack has returned a server error since December, so it is listed as a known failure and not counted.

**Stats.** With `STATS_KEY` set in your terminal to the value the server uses, it also checks that the counters went up by what the class did, and that today's counts match the overall ones. Without it, this check is skipped.
The test accounts count in the live stats. To undo that, copy `Backend/db/stats.json` on the server before you start and put it back afterwards. Any real use in between is then lost from the stats.

**Stopping it.** Press Ctrl+C once and wait up to 3 minutes while the test accounts are deleted. Creating a file called `STOP` in this folder also works. It stops itself if the health check keeps failing or too many requests fail.

The report, with times for every step, is saved as `results/load-<time>.txt`.

It doesn't cover school Wi-Fi, real phones, real handwriting, a backend restart or Gemini being down on the live site. The problems listed in `CLAUDE.md` aren't checked either.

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
