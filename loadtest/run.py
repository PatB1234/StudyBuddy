"""StuddyBuddy test: 30 students hit every feature at the same instant, then act like a class.

Usage: python run.py warmup | burst | classroom | headroom
Creates its own accounts, deletes them at the end, and stops itself if the site struggles.
Create a file called STOP in this folder to end a run early.
"""
import asyncio
import itertools
import json
import os
import random
import re
import secrets
import ssl
import sys
import time

import httpx

import make_files as mf

SITE = os.getenv("SITE", "https://studdybuddy.pratyushbindal.com")
API = SITE + "/api"
LOCAL = "localhost" in SITE
HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = os.path.join(HERE, "results")
STOP_FILE = os.path.join(HERE, "STOP")
TIMEOUT = httpx.Timeout(240.0, connect=30.0)
TLS = ssl.create_default_context()

MARKER = re.compile(r"MARKER-(\d{2,})-([A-Z]+)")
AI_ERROR = re.compile(r"^\W*\d{3} [A-Z_]+|RESOURCE_EXHAUSTED|PERMISSION_DENIED|NOT_FOUND|UNAVAILABLE|DEADLINE_EXCEEDED|Error generating|"
                      r"Unable to generate|Model returned an empty|Model blocked|AI service|AI is busy|AI could not use")
# The marking prompt asks for one of these first
VERDICT = re.compile("Correct|Partly correct|Not quite")
TOPIC = ("photosynth", "chlorophyll", "glucose", "oxygen", "chloroplast")
PHOTO_MIX = (["english JPG"] * 10 + ["english PNG"] * 4 + ["2-page scan PDF"] * 6 + ["hindi JPG"] * 4 + ["arabic JPG"] * 4 + ["blank JPG"] * 2)


class Stop(Exception):
    pass


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, round(p / 100 * (len(values) - 1)))] if values else 0.0


class Student:
    def __init__(self, run, n):
        self.run, self.n = run, n
        self.email = f"loadtest+{run.id}-{n:02d}@example.com"
        self.password = "Lt-" + secrets.token_urlsafe(12)
        self.name = f"Load Test {n:02d}"
        self.marker = mf.marker(n)
        self.token = self.note = self.hw_note = self.deck = self.question = self.kind = None
        self.deleted = False
        self.late = False
        self.client = self.new_client()

    def new_client(self):
        # The run ID and student number show up in the nginx access log
        return httpx.AsyncClient(timeout=TIMEOUT, verify=TLS, follow_redirects=True,
                                 headers={"User-Agent": f"studdy-loadtest/{self.run.id}/{self.n:02d}", "Origin": SITE})

    async def req(self, step, method, path, check=None, client=None, group="light", **kw):
        """One request, timed. A pass needs HTTP 200 and the right content."""
        t0, status, ok, detail, body = time.time(), None, False, "", None
        try:
            r = await (client or self.client).request(method, path if path.startswith("http") else API + path,
                                                      headers={"token": self.token} if self.token else {}, **kw)
            status = r.status_code
            body = r.json() if "json" in r.headers.get("content-type", "") else r.text
            for num, word in MARKER.findall(r.text):
                # A misread digit in a photo no longer matches its word, so it isn't a leak
                if int(num) != self.n and mf.marker(int(num)) == f"MARKER-{num}-{word}":
                    self.run.leaks.append({"student": self.n, "saw": f"MARKER-{num}-{word}", "step": step})
                    self.run.log(f"!!! LEAK: student {self.n} saw MARKER-{num}-{word} in {step}")
            ok = status == 200 and (check is None or bool(check(body)))
            detail = "" if ok else str(body)[:220]
        except Exception as e:
            detail = f"{type(e).__name__}: {e}"[:220]
        row = {"step": step, "student": self.n, "status": status, "ok": ok, "secs": round(time.time() - t0, 3), "t": t0, "detail": detail, "group": group}
        self.run.rows.append(row)
        return ok, body

    # ---- one method per button in the app ----
    async def signup(self, _=None):
        ok, b = await self.req("sign up", "POST", "/check_student_login", lambda b: b.get("token") and b.get("created"),
                               json={"name": self.name, "email": self.email, "password": self.password})
        if ok:
            self.token = b["token"]
        self.run.save_accounts()
        return ok

    async def login(self):
        ok, b = await self.req("log in", "POST", "/check_student_login", lambda b: b.get("token") and b.get("created") is False,
                               json={"name": self.name, "email": self.email, "password": self.password})
        if ok:
            self.token = b["token"]

    async def profile(self):
        await self.req("load profile", "GET", "/get_student_credentials", lambda b: b.get("email") == self.email)

    async def tree(self, step="notes list"):
        ok, b = await self.req(step, "POST", "/get_all_user_notes_tree", lambda b: isinstance(b, list), json={})
        return [c["id"] for s in b for c in s["children"]] if ok else []

    async def upload(self, step, name, data, handwritten="0", should_work=True):
        before = set(await self.tree())
        ok, b = await self.req(step, "POST", "/add_notes",
                               lambda b: str(b.get("message", "")).startswith("Upload successful") == should_work, group="upload",
                               data={"section_name": "Load test", "handwritten": handwritten}, files={"file": (name, data)})
        if not ok and not (isinstance(b, dict) and b.get("message")):
            self.late = True
        new = set(await self.tree()) - before
        return max(new) if new else None

    async def upload_typed(self, pages=1, step="upload typed PDF"):
        self.note = await self.upload(step, "Photosynthesis.pdf", self.run.typed(self.n, pages))
        if self.note is not None:
            await self.select(self.note)

    async def upload_photo(self):
        kind, fmt = self.kind.rsplit(" ", 1)[0].split(" ")[0], self.kind.rsplit(" ", 1)[1]
        real = "english" if kind == "2-page" else kind
        data = self.run.files[(self.n, self.kind)]
        self.hw_note = await self.upload("upload photo/handwriting", f"photo.{'jpg' if fmt == 'JPG' else fmt.lower()}", data, "1", real != "blank")

    async def select(self, note):
        await self.req("select note", "POST", "/change_current_notes", json={"newNoteName": "", "fileID": note})
        await self.req("confirm selection", "POST", "/get_currently_selected_note_id", lambda b: b == note, json={})

    async def ai(self, step, method, path, check, **kw):
        """An AI request with the app's own 2-second status polling beside it."""
        t0 = time.time()

        async def poll():
            while True:
                await asyncio.sleep(2)
                ok, b = await self.req("AI status poll", "GET", "/ai_status", lambda b: "retrying" in b, group="light")
                if ok and b["retrying"]:
                    self.run.retrying.add((self.n, step, round(t0)))
        polling = asyncio.create_task(poll())
        try:
            return await self.req(step, method, path, check, group="ai", **kw)
        finally:
            polling.cancel()

    @staticmethod
    def good_text(b):
        text = b if isinstance(b, str) else json.dumps(b)
        return len(text) > 15 and not AI_ERROR.search(text[:300])

    @staticmethod
    def good_deck(b):
        return isinstance(b, list) and len(b) >= 3 and "Front" in b[0] and "Back" in b[0] and "Unable to generate" not in str(b[0]["Front"])

    async def summary(self, step="summary"):
        return await self.ai(step, "GET", "/summarise", lambda b: self.good_text(b) and any(w in str(b).lower() for w in TOPIC))

    async def flashcards(self):
        ok, b = await self.ai("open flashcards", "GET", "/get_flashcards", self.good_deck)
        self.deck = b if ok else self.deck

    async def new_deck(self):
        ok, b = await self.ai("new flashcard deck", "GET", "/regenerate_flashcards", self.good_deck)
        self.deck = b if ok else self.deck

    async def ask_question(self):
        ok, b = await self.ai("get question", "GET", "/get_questions", self.good_text)
        self.question = b if ok else self.question

    async def answer(self):
        typed = "Plants use light to make glucose and oxygen."
        # The fake Gemini repeats the answer it was sent. The real one gives a verdict
        marked = lambda b: self.good_text(b) and (typed in str(b) if LOCAL else VERDICT.search(str(b)))
        await self.ai("check answer", "POST", "/check_question", marked,
                      json={"question": self.question or "What is photosynthesis?", "answer": typed})

    async def ask_notes(self):
        # The reply must quote this student's own code, which proves whose notes were used
        await self.ai("ask your notes", "POST", "/custom_prompt", lambda b: self.marker in str(b),
                      json={"customPrompt": "What is the reference code for these notes? Quote it exactly, then explain photosynthesis in two sentences."})

    async def mark_progress(self):
        if not self.deck:
            return
        known = [c["Front"] for c in random.sample(self.deck, min(3, len(self.deck)))]
        await self.req("save card progress", "POST", "/set_flashcard_progress", lambda b: b.get("saved") is True, json={"known": known})
        await self.req("load card progress", "GET", "/get_flashcard_progress", lambda b: sorted(b["known"]) == sorted(set(known)))

    async def export(self):
        await self.req("export Quizlet", "GET", "/export_flashcards/1", lambda b: isinstance(b, str) and ";" in b)
        await self.req("export CSV", "GET", "/export_flashcards/2", lambda b: "Front" in str(b))

    async def rename(self):
        await self.req("rename account", "POST", "/edit_user", lambda b: b == 1,
                       json={"newName": self.name + " R", "email": "", "oldPassword": self.password, "newPassword": ""})

    async def change_password(self):
        old, new = self.password, "Lt-" + secrets.token_urlsafe(12)
        ok, _ = await self.req("change password", "POST", "/edit_user", lambda b: b == 1,
                               json={"newName": "", "email": "", "oldPassword": old, "newPassword": new})
        if not ok:
            return
        self.password = new
        self.run.save_accounts()
        for step, password, check in (("old password refused", old, lambda b: not b.get("token") and not b.get("created")),
                                      ("log in with new password", new, lambda b: b.get("token") and b.get("created") is False)):
            await self.req(step, "POST", "/check_student_login", check, json={"name": self.name, "email": self.email, "password": password})

    async def page_load(self, cold=True):
        """The front page and every script, the way a browser fetches them."""
        t0, client = time.time(), self.new_client() if cold else self.client
        ok, size = True, 0
        try:
            r = await client.get(SITE + "/")
            size += len(r.content)
            assets = sorted(set(re.findall(r'(?:src|href)="([\w-]+\.(?:js|css))"', r.text)))
            for res in await asyncio.gather(*(client.get(f"{SITE}/{a}") for a in assets)):
                ok = ok and res.status_code == 200 and "html" not in res.headers.get("content-type", "")
                size += int(res.headers.get("content-length") or len(res.content))
            ok = ok and len(assets) >= 5
        except Exception as e:
            ok, size = False, str(e)[:100]
        finally:
            if cold:
                await client.aclose()
        self.run.rows.append({"step": "page load, first visit", "student": self.n, "status": 200 if ok else None, "ok": ok, "secs": round(time.time() - t0, 3),
                              "t": t0, "detail": "" if ok else str(size), "group": "page", "bytes": size})

    async def delete(self):
        """Removes only this student's own notes and account, using its own login."""
        if not self.token:
            return
        for note in await self.tree():
            await self.req("delete note", "POST", "/delete_note_by_name", json={"noteName": "", "fileID": note})
        left = await self.tree()
        ok, _ = await self.req("delete account", "POST", "/delete_user", lambda b: b == "Successfully deleted user", json={})
        self.deleted = ok and not left


class Run:
    def __init__(self, label, n):
        self.id = f"{label}-{secrets.token_hex(3)}"
        self.label = label
        os.makedirs(RESULTS, exist_ok=True)
        self.rows, self.leaks, self.probe, self.files, self.notes = [], [], [], {}, []
        self.reason, self.retrying = None, set()
        self.script_errors = 0
        self.watch_failures = False
        self.live = os.path.join(RESULTS, "live.log")
        self.students = [Student(self, i) for i in range(1, n + 1)]
        self._typed = {}

    def log(self, msg):
        line = time.strftime("%H:%M:%S ") + msg
        print(line, flush=True)
        with open(self.live, "a") as f:
            f.write(line + "\n")

    def typed(self, n, pages):
        if (n, pages) not in self._typed:
            self._typed[(n, pages)] = mf.typed_pdf(n, pages)
        return self._typed[(n, pages)]

    def save_accounts(self):
        with open(os.path.join(RESULTS, f"accounts-{self.id}.json"), "w") as f:
            json.dump([{"email": s.email, "password": s.password, "deleted": s.deleted} for s in self.students if s.token], f)

    # ---- safety ----
    async def watch(self):
        """Health check twice a second. Three failures in a row, or too many errors, stops the run."""
        bad = 0
        async with httpx.AsyncClient(timeout=10, verify=TLS) as c:
            while True:
                t0 = time.time()
                try:
                    ok = (await c.get(API + "/cloud_check")).status_code == 200
                except Exception:
                    ok = False
                self.probe.append({"t": t0, "secs": time.time() - t0, "ok": ok})
                bad = 0 if ok else bad + 1
                if bad >= 3:
                    self.reason = "the health check failed 3 times in a row"
                if os.path.exists(STOP_FILE):
                    self.reason = "a STOP file was created"
                recent = [r for r in self.rows if r["t"] + r["secs"] > time.time() - 30]
                if self.watch_failures and len(recent) >= 20 and sum(not r["ok"] for r in recent) > 0.2 * len(recent):
                    self.reason = "more than 20% of requests failed for 30 seconds"
                await asyncio.sleep(0.5)

    def check(self):
        if self.reason:
            raise Stop(self.reason)

    async def together(self, name, action, who=None):
        """Every student does the same thing at the same instant."""
        self.check()
        who = [s for s in (self.students if who is None else who) if s.token or name.startswith(("sign up", "page"))]
        gate, start_row = asyncio.Event(), len(self.rows)

        async def one(s):
            await gate.wait()
            await action(s)
        tasks = [asyncio.create_task(one(s)) for s in who]
        await asyncio.sleep(0.3)
        t0 = time.time()
        gate.set()
        done = asyncio.gather(*tasks, return_exceptions=True)
        while not done.done():
            await asyncio.wait([done], timeout=0.5)
            if self.reason:
                done.cancel()
                self.check()
        for r in done.result():
            if isinstance(r, Exception):
                self.script_errors += 1
                self.log(f"    test script error: {type(r).__name__}: {r}")
        rows = [r for r in self.rows[start_row:] if r["step"] != "AI status poll"]
        main = [r for r in rows if r["step"] == name] or rows
        secs, probe = [r["secs"] for r in main], [p["secs"] for p in self.probe if p["t"] >= t0]
        bad = next((r for r in rows if not r["ok"]), None)
        self.log(f"{name}: {sum(r['ok'] for r in main)}/{len(main)} ok, typical {pct(secs, 50):.1f}s, slowest {max(secs or [0]):.1f}s, site response up to {max(probe or [0]):.2f}s"
                 + (f"  FIRST FAILURE [{bad['step']} {bad['status']}] {bad['detail'][:120]}" if bad else ""))
        await asyncio.sleep(2)

    async def side_traffic(self, stop):
        """Light requests from other students while heavy work is running."""
        while not stop.is_set():
            s = random.choice([s for s in self.students if s.token])
            for step, method, path in (("notes list (busy)", "POST", "/get_all_user_notes_tree"), ("load profile (busy)", "GET", "/get_student_credentials")):
                await s.req(step, method, path, group="busy")
            await asyncio.sleep(0.7)

    async def finish(self):
        self.log("cleaning up")
        self.reason = None
        # A wrong-type file waits behind every queued upload, so its reply means the queue is empty
        if any(s.late for s in self.students):
            s, t0 = next(s for s in self.students if s.token), time.time()
            while time.time() - t0 < 1800:
                ok, _ = await s.req("(waiting for upload queue)", "POST", "/add_notes", group="cleanup",
                                    data={"section_name": "x", "handwritten": "0"}, files={"file": ("queue.txt", b"x")})
                if ok:
                    break
                await asyncio.sleep(5)
            self.notes.append(f"server finished its upload queue {time.time() - t0:.0f}s after the test moved on")
            self.log(self.notes[-1])
        await asyncio.gather(*(s.delete() for s in self.students), return_exceptions=True)
        self.save_accounts()
        made = [s for s in self.students if s.token]
        self.log(f"accounts deleted: {sum(s.deleted for s in made)}/{len(made)}")

    def report(self):
        out = [f"=== {self.id} on {SITE} ===", f"{'step':30}{'passed':>10}{'p50':>8}{'p95':>8}{'p99':>8}{'max':>8}  first failure"]
        for step in dict.fromkeys(r["step"] for r in self.rows):
            rows = [r for r in self.rows if r["step"] == step]
            secs, bad = [r["secs"] for r in rows], next((r for r in rows if not r["ok"]), None)
            out.append(f"{step[:29]:30}{sum(r['ok'] for r in rows):>5}/{len(rows):<4}" + "".join(f"{pct(secs, p):7.1f}s" for p in (50, 95, 99, 100))
                       + (f"  [{bad['status']}] {bad['detail'][:90]}" if bad else ""))
        for name, groups in (("AI requests", ("ai",)), ("uploads", ("upload",)), ("everything else", ("light", "busy", "page"))):
            rows = [r for r in self.rows if r["group"] in groups]
            if rows:
                fail = sum(not r["ok"] for r in rows)
                out.append(f"{name}: {fail} of {len(rows)} failed ({100 * fail / len(rows):.2f}%), p95 {pct([r['secs'] for r in rows], 95):.2f}s")
        lat = [p["secs"] for p in self.probe]
        out.append(f"health check: {len(lat)} checks, {sum(not p['ok'] for p in self.probe)} failed, p50 {pct(lat, 50):.2f}s, p95 {pct(lat, 95):.2f}s, max {max(lat or [0]):.2f}s")
        out.append(f"leaks between students: {len(self.leaks)}")
        out += self.notes
        text = "\n".join(out)
        print("\n" + text)
        with open(os.path.join(RESULTS, f"{self.id}.txt"), "w") as f:
            f.write(text + "\n")
        with open(os.path.join(RESULTS, f"{self.id}.json"), "w") as f:
            json.dump({"rows": self.rows, "leaks": self.leaks, "probe": self.probe, "notes": self.notes}, f)

    def problems(self):
        """Everything that should fail the run, in words."""
        failed = sum(not r["ok"] for r in self.rows)
        stuck = sum(not s.deleted for s in self.students if s.token)
        early = any(n.startswith("STOPPED EARLY") for n in self.notes)
        found = [(failed, f"{failed} requests failed"), (self.leaks, f"{len(self.leaks)} leaks between students"), (early, "the run stopped early"),
                 (self.script_errors, f"{self.script_errors} test script errors"), (stuck, f"{stuck} accounts not deleted"),
                 (not self.rows, "nothing was tested")]
        return [text for bad, text in found if bad]

    async def go(self, scenario):
        """Runs the scenario, cleans up and reports. True if nothing went wrong."""
        open(self.live, "w").close()
        self.log(f"run {self.id}: {len(self.students)} students on {SITE}")
        watcher = asyncio.create_task(self.watch())
        try:
            await scenario(self)
            # A stop during the last step would otherwise go unrecorded
            self.check()
        except Stop as e:
            self.notes.append(f"STOPPED EARLY: {e}")
            self.log(self.notes[-1])
        finally:
            try:
                await self.finish()
            finally:
                watcher.cancel()
                self.report()
                for s in self.students:
                    await s.client.aclose()
        problems = self.problems()
        print(f"requests: {len(self.rows)} made, {'FAILED: ' + ', '.join(problems) if problems else 'no failures'}")
        return not problems


# ---- scenarios ----
async def warmup(run):
    """Three students, every feature once: proves the AI works before 30 use it."""
    s = run.students
    for x in s:
        x.kind = "english JPG"
        run.files[(x.n, x.kind)] = mf.photo("english", x.n)
    await asyncio.gather(*(x.req("connect", "GET", "/cloud_check") for x in s))
    for name, act in STEPS:
        await run.together(name, act)
    await run.together("upload photo/handwriting", Student.upload_photo)
    await run.together("summary of handwriting", handwriting_summary, [x for x in s if x.hw_note is not None])


async def burst(run):
    """Everybody clicks the same button in the same instant, one feature after another."""
    for s, kind in zip(run.students, itertools.cycle(PHOTO_MIX)):
        s.kind = kind
        words, fmt = kind.split(" ")[0], kind.split(" ")[-1]
        run.files[(s.n, kind)] = mf.photo("english" if words == "2-page" else words, s.n, {"JPG": "JPEG"}.get(fmt, fmt))
    await run.together("page load, first visit", Student.page_load)
    await asyncio.gather(*(x.req("connect", "GET", "/cloud_check") for x in run.students))
    stop = asyncio.Event()
    side = None
    for name, act in STEPS:
        await run.together(name, act)
        if name == "sign up":
            side = asyncio.create_task(run.side_traffic(stop))
    await run.together("upload photo/handwriting", Student.upload_photo)
    await run.together("summary of handwriting", handwriting_summary, [s for s in run.students if s.hw_note is not None])
    await run.together("upload mix with 40 pages", lambda s: s.upload_typed(40 if s.n % 3 == 0 else 1, "upload mix with 40 pages"))
    stop.set()
    await side


async def handwriting_summary(s):
    await s.select(s.hw_note)
    await s.summary("summary of handwriting")


async def classroom(run, minutes=float(os.getenv("MINUTES", "30"))):
    """A real lesson: everyone joins within 10 seconds, then works at their own pace."""
    end = time.time() + minutes * 60
    run.watch_failures = True

    async def lesson(s):
        think = lambda: asyncio.sleep(random.uniform(5, 40))
        await asyncio.sleep(random.uniform(0, 10))
        await s.page_load()
        await s.signup()
        await s.tree()
        await think()
        await s.upload_typed()
        plan = [s.summary, s.flashcards, s.mark_progress, s.ask_question, s.answer, s.ask_question, s.answer, s.ask_notes, s.export, s.new_deck, s.mark_progress]
        for act in plan:
            await think()
            await act()
        # Afterwards: revising cards and drawing from the question bank, which cost no AI calls
        while time.time() < end:
            await think()
            await random.choice([s.mark_progress, s.flashcards, s.tree, s.profile, s.export])()
    tasks = [asyncio.create_task(lesson(s)) for s in run.students]
    t0 = time.time()
    while any(not t.done() for t in tasks):
        await asyncio.sleep(30)
        bad = sum(not r["ok"] for r in run.rows)
        run.log(f"{(time.time() - t0) / 60:4.1f} min: {len(run.rows)} requests, {bad} failed, {len(run.leaks)} leaks")
        if run.reason:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            run.check()
    for t in tasks:
        if t.exception():
            run.script_errors += 1
            run.log(f"    test script error: {t.exception()!r}")


async def headroom(run):
    """Spike, then 45 and 60 students, without AI calls. Ends by timing the recovery."""
    everyone = run.students
    base = [p["secs"] for p in run.probe]
    for size in (30, 45, 60):
        group = everyone[:size]
        await run.together(f"sign up at {size}", lambda s: s.login() if s.token else s.signup(), group)
        for name, act in (("page load", Student.page_load), ("notes list", Student.tree), ("load profile", Student.profile)):
            await run.together(f"{name} at {size}", act, group)
    run.log("quiet for 15 seconds, then a second spike")
    await asyncio.sleep(15)
    await run.together("log in at 60", Student.login)
    t0 = time.time()
    while time.time() - t0 < 60:
        await asyncio.sleep(1)
        last = [p["secs"] for p in run.probe[-4:]]
        if max(last) < 2 * max(pct(base, 50), 0.2):
            break
    run.notes.append(f"back to normal response time {time.time() - t0:.0f}s after the last spike")


STEPS = [
    ("sign up", Student.signup), ("log in", Student.login), ("load profile", Student.profile), ("notes list", Student.tree),
    ("upload typed PDF", Student.upload_typed), ("open flashcards", Student.flashcards), ("new flashcard deck", Student.new_deck),
    ("summary", Student.summary), ("get question", Student.ask_question), ("check answer", Student.answer), ("ask your notes", Student.ask_notes),
    ("save card progress", Student.mark_progress), ("export CSV", Student.export), ("rename account", Student.rename),
    ("change password", Student.change_password),
]

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "warmup"
    size = {"warmup": 3, "burst": 30, "classroom": 30, "headroom": 60}[which]
    if os.path.exists(STOP_FILE):
        os.remove(STOP_FILE)
    scenario = {"warmup": warmup, "burst": burst, "classroom": classroom, "headroom": headroom}[which]
    sys.exit(0 if asyncio.run(Run(which, int(os.getenv("USERS", size))).go(scenario)) else 1)
