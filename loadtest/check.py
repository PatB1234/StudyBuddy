"""Tests a change before it ships, or the live site after. Run it with ./test.sh from the root.

./test.sh        this Mac's code, uncommitted changes included, with a fake Gemini
./test.sh live   the real site: 3 throwaway accounts and a few real Gemini calls
./test.sh load   everything under load, in load.py
"""
import glob
import gzip
import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BACKEND, FRONTEND = os.path.join(ROOT, "Backend"), os.path.join(ROOT, "study-buddy")
RESULTS = os.path.join(HERE, "results")
LOGS = os.path.join(RESULTS, "check")
HISTORY = os.path.join(RESULTS, "check-history.json")
BACKEND_PYTHON = os.path.join(BACKEND, "env", "bin", "python")
LIVE_URL = "https://studdybuddy.pratyushbindal.com/api"
KEEP_RUNS = 5

results, running = [], []


def say(ok, name, secs, detail=""):
    results.append((ok, name))
    mark = "PASS" if ok else "FAIL"
    print(f"  {mark}  {name:<34}{secs:5.0f}s  {detail}", flush=True)


class Job:
    """A command running in the background, with its output kept in results/check/."""

    def __init__(self, name, command, cwd, summary=None, limit=300, **env):
        self.name, self.summary, self.limit, self.start = name, summary, limit, time.time()
        self.log = os.path.join(LOGS, name.replace(" ", "-") + ".log")
        with open(self.log, "w") as out:
            self.process = subprocess.Popen(command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            env={**os.environ, **env}, start_new_session=True)
        running.append(self)

    def stop(self):
        if self.process.poll() is None:
            # The whole group, so browsers and workers go too
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)

    def text(self):
        with open(self.log, errors="replace") as f:
            return f.read()

    def done(self):
        return self.process.poll() is not None or time.time() - self.start > self.limit

    def finish(self):
        """Print one line for a job that is done, and what went wrong if it failed."""
        late = self.process.poll() is None
        self.stop()
        ok = self.process.returncode == 0 and not late
        detail = f"stopped after {self.limit}s" if late else ""
        text = self.text()
        found = re.findall(self.summary, text) if self.summary else []
        say(ok, self.name, time.time() - self.start, detail or (found[-1] if found else ""))
        if not ok:
            # Without colour codes, notes or timings, so the same failure in five browsers shows once
            lines = [re.sub(r"\x1b\[[\d;]*m", "", x).strip() for x in text.splitlines()]
            lines = [re.sub(r"\s+\d+\.\d+s\s+", "  ", x) for x in lines if x and not x.startswith("note:")]
            bad = [x for x in lines if re.search(r"\bFAIL|\bFAILED\b|LEAK|STOPPED|\berror\b|Error|ERROR", x)] or lines[-12:]
            for line in list(dict.fromkeys(bad))[:12]:
                print("        " + line[:170])
            print("        full output: " + self.log)
        return ok


def finish_all(jobs, tick=None):
    """Report each job as it finishes. True if they all passed. tick is called while waiting."""
    good, waiting = True, list(jobs)
    while waiting:
        for job in [j for j in waiting if j.done()]:
            waiting.remove(job)
            good = job.finish() and good
        if tick and waiting:
            tick()
        time.sleep(0.2)
    return good


def copy_frontend(folder, port):
    """The site is built from a copy, as its API address has to point at the test server."""
    shutil.copytree(FRONTEND, folder, ignore=lambda path, _: {"node_modules", "dist", ".angular", "ios"} if path == FRONTEND else set())
    os.symlink(os.path.join(FRONTEND, "node_modules"), os.path.join(folder, "node_modules"))
    path = os.path.join(folder, "src", "app", "app.component.ts")
    with open(path) as f:
        text = f.read()
    new, count = re.subn(r"(static URL = )'[^']*'", rf"\1'http://localhost:{port}/api'", text)
    if count != 1:
        sys.exit("Could not find the URL constant in app.component.ts, so the site can't be pointed at the test server")
    with open(path, "w") as f:
        f.write(new)
    # Shipping a localhost address would take the real site down
    shippable = f"static URL = '{LIVE_URL}'" in text
    say(shippable, "production API address", 0, "" if shippable else "change URL in app.component.ts back to the live one before you push")


def page_weight(site):
    """Kilobytes of scripts and styles the first visit downloads, plain and gzipped."""
    with open(os.path.join(site, "index.html")) as f:
        names = set(re.findall(r'(?:src|href)="([\w-]+\.(?:js|css))"', f.read()))
    plain = zipped = 0
    for name in names:
        with open(os.path.join(site, name), "rb") as f:
            data = f.read()
        plain, zipped = plain + len(data), zipped + len(gzip.compress(data, 6))
    return plain // 1024, zipped // 1024


def wait_until_up(server, port):
    for _ in range(120):
        if server.process.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/cloud_check", timeout=2) as res:
                return res.status == 200
        except OSError:
            time.sleep(0.5)
    return False


def class_timings(since):
    """The typical time of each step in the class of 30."""
    paths = [p for p in glob.glob(os.path.join(RESULTS, "burst-*.json")) if os.path.getmtime(p) >= since]
    if not paths:
        return {}
    with open(max(paths, key=os.path.getmtime)) as f:
        rows = json.load(f)["rows"]
    steps = {}
    for row in rows:
        if row["group"] != "cleanup" and row["step"] != "AI status poll":
            steps.setdefault(row["step"], []).append(row["secs"])
    return {step: round(statistics.median(secs), 3) for step, secs in steps.items()}


def compare(now, passed):
    """Warn about anything clearly slower or heavier than recent passing runs."""
    try:
        with open(HISTORY) as f:
            history = json.load(f)
    except (OSError, ValueError):
        history = []
    slower = []
    for name, value in now.items():
        past = [run[name] for run in history if name in run]
        if not past:
            continue
        usual = statistics.median(past)
        if name == "page weight (KB)":
            if value > usual * 1.1:
                slower.append(f"{name}: {value:.0f}, usually {usual:.0f}")
        elif value > usual * 1.5 and value - usual > 0.25:
            slower.append(f"{name}: {value:.1f}s, usually {usual:.1f}s")
    if slower:
        print("\nSlower than your last passing runs (a warning, not a failure):")
        for line in slower:
            print("  " + line)
    elif history:
        print("\nNothing is slower than your last passing runs.")
    if passed:
        with open(HISTORY, "w") as f:
            json.dump((history + [now])[-KEEP_RUNS:], f, indent=1)


def local():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # "localhost" rather than 127.0.0.1, so the login cookie and the API share one address
    env = {"SITE": f"http://localhost:{port}", "PLAYWRIGHT_BROWSERS_PATH": os.path.join(HERE, ".browsers"), "PYTHONUNBUFFERED": "1"}
    python, now = sys.executable, {}
    with tempfile.TemporaryDirectory(prefix="studdy-check-", ignore_cleanup_errors=True) as temp:
        try:
            print("Quick checks")
            copy_frontend(os.path.join(temp, "site"), port)
            offline = Job("offline checks", [BACKEND_PYTHON, "offline_checks.py"], HERE, r"\d+ passed, \d+ failed")
            quick = [
                Job("backend tests", [BACKEND_PYTHON, "-m", "pytest", "-q"], BACKEND, r"\d+ passed[^,\n]*"),
                Job("frontend lint", ["node_modules/.bin/eslint", "src/**/*.ts"], FRONTEND),
            ]
            build = Job("production build", ["node_modules/.bin/ng", "build"], os.path.join(temp, "site"), NG_CLI_ANALYTICS="false")
            finish_all([*quick, build])
            site = os.path.join(temp, "site", "dist", "study-buddy", "browser")
            if build.process.returncode != 0:
                finish_all([offline])
                print("\nThe site didn't build, so the remaining stages were skipped.")
                return False

            plain, now["page weight (KB)"] = page_weight(site)
            print(f"        first visit downloads {plain} KB of scripts and styles, or {now['page weight (KB)']} KB if gzipped")

            print("\nWhole app, with a fake Gemini")
            start = time.time()
            server = Job("test server", [BACKEND_PYTHON, os.path.join(HERE, "local_server.py"), os.path.join(temp, "app"), site, str(port)], HERE)
            if not wait_until_up(server, port):
                server.stop()
                say(False, "backend starts", time.time() - start)
                print("        " + "\n        ".join(server.text().splitlines()[-12:]))
                return False
            say(True, "backend starts", time.time() - start)

            finish_all([
                Job("edge cases", [python, "edge_cases.py"], HERE, r"edge cases: (\d+ passed, \d+ failed)", **env),
                Job("real browsers", [python, "browsers.py"], HERE, r"browsers: (.+)", **env),
                offline,
            ])
            # On its own, so nothing else affects the timings
            start = time.time()
            finish_all([Job("class of 30", [python, "run.py", "burst"], HERE, r"requests: (.+)", **env)])
            now.update(class_timings(start))

            crashes = server.text().count("Exception in ASGI application")
            alive = server.process.poll() is None
            say(alive and not crashes, "no server crashes", 0, "" if alive and not crashes else
                f"{crashes} unhandled errors, see {server.log}" if alive else f"the server stopped, see {server.log}")
        finally:
            for job in running:
                job.stop()
    passed = all(ok for ok, _ in results)
    compare(now, passed)
    return passed


def live():
    print("The live site, with 3 throwaway accounts and real Gemini calls")
    job = Job("every feature once", [sys.executable, "run.py", "warmup"], HERE, r"requests: (.+)", PYTHONUNBUFFERED="1")
    try:
        return finish_all([job])
    finally:
        job.stop()


def close(good, began):
    """The last line of every command, and its exit code."""
    failed = [name for ok, name in results if not ok]
    took = f"{int((time.time() - began) // 60)}m {int((time.time() - began) % 60)}s"
    print(f"\n{'PASS' if good else 'FAIL'} in {took}" + (f": {', '.join(failed)}" if failed else ""))
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    # A closed terminal should tidy up like Ctrl+C does
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    if sys.argv[1:] not in ([], ["live"]):
        sys.exit("Usage: ./test.sh, ./test.sh live or ./test.sh load")
    os.makedirs(LOGS, exist_ok=True)
    began = time.time()
    try:
        good = live() if sys.argv[1:] else local()
    except KeyboardInterrupt:
        sys.exit("\nStopped. Everything it started has been closed.")
    close(good, began)
