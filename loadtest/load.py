"""Every feature of the live site under load, ending in PASS or FAIL. Run it with ./test.sh load from the root.

./test.sh load         asks before it starts, as it makes real Gemini calls and counts in the live stats
./test.sh load --yes   starts straight away
SITE=http://localhost:<port> tries the suite out on a local_server.py that is already running.
"""
import glob
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import check
import run as r

LOCAL = urlsplit(r.SITE).hostname in ("localhost", "127.0.0.1")
# Taken out of the environment so the other test programs never hold it
STATS_KEY = os.environ.pop("STATS_KEY", "")
CLASS_SIZE = 40
MINUTES = float(os.getenv("FULL_MINUTES", "12"))
FRONTS = ("crowd", "files", "ai", "gui", "attacker", "chaos")
NEEDED = 99
TIMEOUTS = ("ReadTimeout", "ConnectTimeout", "WriteTimeout", "PoolTimeout")
# Already failing before this suite existed, so listed apart and not counted
KNOWN = ("attack: deeply nested JSON",)
WIND_DOWN = 180
BROWSERS = {"PLAYWRIGHT_BROWSERS_PATH": os.path.join(check.HERE, ".browsers"), "PYTHONUNBUFFERED": "1"}

timings = []


class Stopped(Exception):
    """The remaining stages are skipped. The final checks still run."""


class Tee:
    """Everything printed also goes in the report."""

    def __init__(self, path):
        self.screen, self.file = sys.stdout, open(path, "w")

    def write(self, text):
        self.screen.write(text)
        self.file.write(text)

    def flush(self):
        self.screen.flush()
        self.file.flush()


# ---- judging ----
def judge(data):
    """What is wrong with one results file, in words, and a one-line summary."""
    rows = [x for x in data["rows"] if x["step"] != "AI status poll" and x["group"] != "cleanup"]
    known = [x for x in rows if x["step"] in KNOWN and not x["ok"]]
    rows = [x for x in rows if x["step"] not in KNOWN]
    bad = [x for x in rows if not x["ok"]]
    share = 100 * (len(rows) - len(bad)) / len(rows) if rows else 0
    crashes = [x for x in rows if (x["status"] or 0) >= 500]
    slow = [x for x in rows if str(x["detail"]).startswith(TIMEOUTS)]
    problems = []
    if not rows:
        problems.append("nothing was tested")
    elif share < NEEDED:
        problems.append(f"only {share:.1f}% of steps worked, and {NEEDED}% is needed")
    if crashes:
        problems.append(f"{len(crashes)} server errors, first in {crashes[0]['step']} (HTTP {crashes[0]['status']})")
    if slow:
        problems.append(f"{len(slow)} requests timed out, first in {slow[0]['step']}")
    if data["leaks"]:
        problems.append(f"{len(data['leaks'])} times a student saw another student's notes")
    problems += [n.strip() for n in data["notes"] if n.startswith(("STOPPED", "TEST SCRIPT ERROR", "some work was still unfinished"))]
    summary = f"{len(rows) - len(bad)} of {len(rows)} steps worked" + (f", plus {len(known)} known failures" if known else "")
    return problems, summary, bad


class Judged(check.Job):
    """A load run, judged on its results file, since its own exit code allows no failures at all."""

    def __init__(self, name, command, pattern, limit, **env):
        self.pattern, self.data = pattern, None
        super().__init__(name, command, check.HERE, limit=limit, **BROWSERS, **env)

    def finish(self):
        late = self.process.poll() is None
        self.stop()
        problems, summary, bad = [], "", []
        paths = [p for p in glob.glob(os.path.join(check.RESULTS, self.pattern)) if os.path.getmtime(p) >= self.start]
        if late:
            problems.append(f"stopped after {self.limit:.0f}s")
        if paths:
            with open(max(paths, key=os.path.getmtime)) as f:
                self.data = json.load(f)
            found, summary, bad = judge(self.data)
            problems += found
        else:
            problems.append("it left no results file")
        # run.py only prints these, they aren't in its results file
        errors = sum("test script error: " in line for line in self.text().splitlines())
        if errors:
            problems.append(f"{errors} errors in the test script itself")
        check.say(not problems, self.name, time.time() - self.start, summary)
        for line in problems:
            print("        " + line[:170])
        steps = {}
        for x in bad:
            steps.setdefault(x["step"], []).append(x)
        for step, rows in sorted(steps.items(), key=lambda x: -len(x[1]))[:8]:
            print(f"        {len(rows)}x {step} [{rows[0]['status']}] {str(rows[0]['detail'])[:120]}")
        if problems:
            print("        full output: " + self.log)
        return not problems


def add_timings(title, files):
    """A table of every step's times. Slow steps are shown, but never fail the run."""
    steps = {}
    for data in files:
        for x in data["rows"]:
            if x["step"] != "AI status poll" and x["group"] != "cleanup":
                steps.setdefault(x["step"], []).append(x["secs"])
    if not steps:
        return
    table = sorted(((r.pct(v, 50), r.pct(v, 95), max(v), len(v), k) for k, v in steps.items()), key=lambda x: -x[1])
    lines = [f"  {k[:48]:<50}{n:>6}{a:8.1f}s{b:8.1f}s{c:8.1f}s" for a, b, c, n, k in table]
    head = f"  {'step':<50}{'times':>6}{'typical':>9}{'p95':>9}{'slowest':>9}"
    timings.append("\n".join([title, head, *lines]))
    print("  Slowest steps, for information:")
    print("\n".join("  " + x for x in [head, *lines[:5]]))


# ---- stats ----
def bahrain_date():
    return datetime.now(timezone(timedelta(hours=3))).date()


def read_stats():
    """The live counters, or an error message. None without a key."""
    if not STATS_KEY:
        return None
    request = urllib.request.Request(r.API + "/stats", headers={"stats-key": STATS_KEY, "User-Agent": "studdy-loadtest/stats"})
    try:
        with urllib.request.urlopen(request, timeout=30) as res:
            found = json.load(res)
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}" + (", so STATS_KEY is not the one the server uses" if e.code == 401 else "")
    except (OSError, ValueError) as e:
        return f"could not be read: {type(e).__name__}"
    if "periods" not in found:
        return "there are no daily counts, so the server is running an older version"
    return {"date": bahrain_date(), "all": found, "today": found["periods"]["today"]}


def burst_shows(rows):
    """The least each counter must have gone up by, from what the class did successfully."""
    def done(*steps):
        return sum(x["ok"] and x["step"] in steps for x in rows)
    return {
        "users_signed_up": done("sign up"),
        "summaries_made": done("summary", "summary of handwriting"),
        "questions_answered": done("check answer"),
        "custom_prompts_asked": done("ask your notes"),
        "total_interactions": sum(x["ok"] and x["group"] != "page" and x["step"] not in ("AI status poll", "connect") for x in rows),
    }


def say_stats(name, before, after, compare):
    """One line for a stats check. Compare returns what is wrong, in words."""
    unread = [str(x) for x in (before, after) if not isinstance(x, dict)]
    problems = unread[:1] or compare(before, after)
    check.say(not problems, name, 0, "; ".join(problems)[:300])
    return not problems


def class_counted(rows):
    def compare(before, after):
        need = burst_shows(rows)
        rise = {k: after["all"][k] - before["all"][k] for k in need}
        wrong = [f"{k} went up {rise[k]}, but the class did {need[k]}" for k in need if rise[k] < need[k]]
        active = after["today"]["active_users"]
        if before["date"] == after["date"] and active < need["users_signed_up"]:
            wrong.append(f"{active} active users today, but {need['users_signed_up']} signed up")
        return wrong
    return compare


def days_match(before, after):
    wrong = []
    for k in before["today"]:
        if k in before["all"]:
            day, total = after["today"][k] - before["today"][k], after["all"][k] - before["all"][k]
            if day != total:
                wrong.append(f"{k} went up {day} today but {total} overall")
    return wrong


# ---- stages ----
def check_stop():
    if os.path.exists(r.STOP_FILE):
        with open(r.STOP_FILE) as f:
            raise Stopped("a STOP file was created" + (f" ({why})" if (why := f.read().strip()) else ""))


def every_feature():
    print("\nEvery feature once")
    python, env = sys.executable, BROWSERS
    warmup = check.Job("3 students", [python, "run.py", "warmup"], check.HERE, r"requests: (.+)", 900, **env)
    good = check.finish_all([
        warmup,
        check.Job("live edge cases", [python, "edge_cases.py"], check.HERE, r"edge cases: (\d+ passed, \d+ failed)", 900, **env),
        check.Job("live browsers", [python, "browsers.py"], check.HERE, r"browsers: (.+)", 900, **env),
    ])
    if warmup.process.returncode != 0:
        raise Stopped("the basics don't work, so there is no point adding load")
    return good


def class_at_once():
    print(f"\nClass of {CLASS_SIZE}, clicking at the same instant")
    before = read_stats()
    job = Judged(f"class of {CLASS_SIZE}", [sys.executable, "run.py", "burst"], "burst-*.json", 1200, USERS=str(CLASS_SIZE))
    good = check.finish_all([job])
    if job.data:
        add_timings(f"Class of {CLASS_SIZE}", [job.data])
        if STATS_KEY:
            good = say_stats("stats counted the class", before, read_stats(), class_counted(job.data["rows"])) and good
    if not job.data or any(n.startswith("STOPPED") for n in job.data["notes"]):
        raise Stopped("the class of students didn't finish, so the bigger test was skipped")
    return good


def mixed_load():
    print(f"\nMixed load for {MINUTES:g} minutes")
    began, shown = time.time(), [time.time()]

    def progress():
        if time.time() - shown[0] < 60:
            return
        shown[0], found = time.time(), []
        for path in glob.glob(os.path.join(check.RESULTS, "swarm", "status-full-*.json")):
            try:
                with open(path) as f:
                    found.append(json.load(f))
            except (OSError, ValueError):
                continue
        found = [x for x in found if x["t"] >= began]
        total = {k: sum(x[k] for x in found) for k in ("students", "requests", "failed", "ai")}
        others = "".join(f", {x['front']} {x['state']}" for x in found if x["state"] != "running")
        print(f"        {(time.time() - began) / 60:4.0f} min  {total['students']} users, {total['requests']} steps, {total['failed']} failed, "
              f"{total['ai']} AI requests{others}", flush=True)

    jobs = [Judged(f"load: {front}", [sys.executable, "swarm.py", front, "full"], f"swarmfull-{front}-*.json", MINUTES * 60 + 900,
                   FULL_MINUTES=str(MINUTES)) for front in FRONTS]
    good = check.finish_all(jobs, progress)
    add_timings("Mixed load", [j.data for j in jobs if j.data])
    return good


def wind_down():
    """Ends the running jobs the slow way, as killing them would leave their accounts on the site."""
    open(r.STOP_FILE, "a").close()
    print(f"\nStopping. Waiting up to {WIND_DOWN // 60} minutes for the test accounts to be deleted. Ctrl+C again skips the wait.", flush=True)
    until = time.time() + WIND_DOWN
    try:
        while time.time() < until and any(j.process.poll() is None for j in check.running):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    late = [j.name for j in check.running if j.process.poll() is None]
    for job in check.running:
        job.stop()
    if "live browsers" in late:
        print("        the five browsers were cut off, so a few loadtest+ui- accounts may be left")


def leftovers(began):
    """Deletes any test account its own run didn't."""
    command = [sys.executable, "swarm.py", "cleanup", str(int(began))]
    try:
        return check.finish_all([check.Job("no accounts left behind", command, check.HERE, r"cleaned up .+", 900, **BROWSERS)])
    except KeyboardInterrupt:
        check.say(False, "no accounts left behind", 0, f"interrupted. From loadtest/, run: .venv/bin/python swarm.py cleanup {int(began)}")
        return False


def confirm():
    print(f"This tests {r.SITE} with up to 80 users at once for about {13 + MINUTES:.0f} minutes.\n"
          "It makes up to about 1,300 real Gemini calls. Its throwaway accounts are deleted at the end, but they count in the live stats,\n"
          "so copy db/stats.json on the server first if you want to put it back. Don't run it while students are on.")
    if not STATS_KEY:
        print("STATS_KEY isn't set, so the stats won't be checked.")
    if "--yes" in sys.argv[1:]:
        return
    try:
        answer = input('Type "yes" to start: ')
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != "yes":
        sys.exit("\nNothing was started.")


def interrupt(*_):
    raise KeyboardInterrupt


def main():
    if set(sys.argv[1:]) - {"--yes"}:
        sys.exit("Usage: ./test.sh load [--yes]")
    if not LOCAL:
        confirm()
    for kind in (signal.SIGINT, signal.SIGTERM):
        signal.signal(kind, interrupt)
    os.makedirs(check.LOGS, exist_ok=True)
    report = os.path.join(check.RESULTS, time.strftime("load-%Y%m%d-%H%M%S.txt"))
    sys.stdout = Tee(report)
    if os.path.exists(r.STOP_FILE):
        os.remove(r.STOP_FILE)
    started, live, good, first = time.time(), None, False, None
    try:
        print(f"Load test of {r.SITE}, started {time.strftime('%d %B %Y at %H:%M')}\n")
        if LOCAL:
            print("SITE is on this Mac, so the local check was skipped")
        elif not check.local():
            raise Stopped("the local check failed, so the live site wasn't touched")
        check_stop()
        live, first = time.time(), read_stats()
        good = True
        for stage in (every_feature, class_at_once, mixed_load):
            check_stop()
            good = stage() and good
        check_stop()
    except Stopped as e:
        good = False
        print(f"\nStopped early: {e}")
    except KeyboardInterrupt:
        good = False
        if live:
            wind_down()
    except Exception as e:
        good = False
        check.say(False, "the load test itself", time.time() - started, repr(e)[:200])
        if live:
            wind_down()
    finally:
        if live:
            print("\nFinal checks")
            good = leftovers(live) and good
            if STATS_KEY:
                last = read_stats()
                if isinstance(first, dict) and isinstance(last, dict) and first["date"] != last["date"]:
                    print("        the date changed in Bahrain during the run, so today's stats weren't compared")
                else:
                    good = say_stats("today's stats match the totals", first, last, days_match) and good
            else:
                print("        stats not checked, as STATS_KEY isn't set")
            if os.path.exists(r.STOP_FILE):
                os.remove(r.STOP_FILE)
        # Long, so only in the report
        for table in timings:
            sys.stdout.file.write("\n" + table + "\n")
        print("\nProblems already listed in CLAUDE.md aren't checked.\nFull report: " + report)
    check.close(good, started)


if __name__ == "__main__":
    main()
