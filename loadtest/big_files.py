"""Files over 10 MB, typed and handwritten, plus a few awkward ones. Usage: python big_files.py"""
import asyncio
import contextlib
import io
import sys
import time
from concurrent.futures import ProcessPoolExecutor

from PIL import Image

import make_files as mf
import swarm

MB = 1024 * 1024


def grainy(kind, n, side):
    """A page photographed by a phone: bigger and with camera grain."""
    page = mf.page(kind, n)
    canvas = page.resize((side, side * page.height // page.width))
    return Image.blend(canvas, Image.effect_noise(canvas.size, 40).convert("RGB"), 0.15)


def photo(kind, n, megabytes, fmt="JPEG", sideways=False):
    def make(side):
        img, out, extra = grainy(kind, n, side), io.BytesIO(), {}
        if sideways:
            # Phones store the photo turned and add a note saying which way is up
            img = img.rotate(90, expand=True)
            exif = Image.Exif()
            exif[274] = 6
            extra["exif"] = exif
        img.save(out, fmt, **({"quality": 95} if fmt == "JPEG" else {"compress_level": 1}), **extra)
        return out.getvalue()
    small = len(make(1000))
    return make(int(1000 * (megabytes * MB * 1.12 / small) ** 0.5))


def scan(n, megabytes, pages):
    def make(side):
        out = io.BytesIO()
        img = grainy("english", n, side)
        img.save(out, "PDF", save_all=True, append_images=[img] * (pages - 1), resolution=200, quality=92)
        return out.getvalue()
    small = len(make(800))
    return make(int(800 * (megabytes * MB * 1.12 / small) ** 0.5))


def slides(n, megabytes):
    return swarm.picture_pdf(n, megabytes, [swarm.noise_jpeg(k) for k in range(4)])


def locked(n):
    from pypdf import PdfReader, PdfWriter
    w, out = PdfWriter(clone_from=PdfReader(io.BytesIO(mf.typed_pdf(n, 2)))), io.BytesIO()
    w.encrypt("secret", algorithm="RC4-128")
    w.write(out)
    return out.getvalue()


# (label, file name, handwritten box, maker, its arguments after the student number)
LANES = [
    [(f"handwritten JPG {m} MB", "IMG.jpg", "1", "jpg", (m,)) for m in (12, 25, 40, 60, 95)] + [(f"handwritten PNG {m} MB", "IMG.png", "1", "png", (m,)) for m in (40, 90)],
    [(f"handwritten scan {m} MB, {p} pages", "scan.pdf", "1", "scan", (m, p)) for m, p in ((12, 5), (25, 8), (40, 12), (60, 20), (95, 30))],
    [(f"typed PDF with pictures {m} MB", "slides.pdf", "0", "slides", (m,)) for m in (15, 30, 50, 70, 95)],
    [("sideways photo 30 MB", "IMG.jpg", "1", "sideways", (30,)), ("Hindi photo 30 MB", "IMG.jpg", "1", "hindi", (30,)), ("Arabic photo 30 MB", "IMG.jpg", "1", "arabic", (30,)),
     ("scan 40 MB, box not ticked", "scan.pdf", "0", "scan", (40, 12)), ("typed 100 pages", "long.pdf", "0", "typed", (100,)), ("typed 500 pages", "book.pdf", "0", "typed", (500,)),
     ("password-locked PDF", "locked.pdf", "0", "locked", ()), ("iPhone HEIC photo", "IMG.heic", "1", "heic", ()), ("over the 100 MB limit", "huge.pdf", "0", "slides", (105,))],
]
RUSH = [("jpg", "IMG.jpg", "1", (50,)), ("scan", "scan.pdf", "1", (50, 16)), ("slides", "slides.pdf", "0", (50,)), ("jpg", "IMG.jpg", "1", (50,)), ("slides", "slides.pdf", "0", (50,))]
RUSHERS = (4, 5, 6, 7, 0)


def make(what, n, args):
    return {"jpg": lambda m: photo("english", n, m), "png": lambda m: photo("english", n, m, "PNG"), "sideways": lambda m: photo("english", n, m, sideways=True),
            "hindi": lambda m: photo("hindi", n, m), "arabic": lambda m: photo("arabic", n, m), "scan": lambda m, p: scan(n, m, p),
            "slides": lambda m: slides(n, m), "typed": lambda p: mf.typed_pdf(n, p), "locked": lambda: locked(n),
            "heic": lambda: b"\0\0\0\x18ftypheic" + b"0" * 2 * MB}[what](*args)


def prepare(run):
    jobs = {(lane, i): (c[3], run.students[lane].n, c[4]) for lane, cases in enumerate(LANES) for i, c in enumerate(cases)}
    jobs |= {("rush", k): (c[0], run.students[RUSHERS[k]].n, c[3]) for k, c in enumerate(RUSH)}
    with ProcessPoolExecutor(6) as pool:
        out = {k: pool.submit(make, *v) for k, v in jobs.items()}
        run.data = {k: f.result() for k, f in out.items()}
    run.log(f"{len(jobs)} files ready, {sum(map(len, run.data.values())) / MB:.0f} MB in all")


async def send(run, s, label, name, hand, data, read=True):
    """Any clear answer counts as handled; what it said is kept for the write-up."""
    t0, before = time.time(), set(await s.tree())
    ok, b = await s.req(f"upload {label}", "POST", "/add_notes", lambda b: isinstance(b, dict) and b.get("message"), group="upload",
                        data={"section_name": "Big files", "handwritten": hand}, files={"file": (name, data)})
    sent = next(x for x in reversed(run.rows) if x["step"] == f"upload {label}")
    said = (b.get("message") if isinstance(b, dict) else None) or f"NO CLEAR ANSWER {sent['status']}: {sent['detail'][:90]}"
    line = f"{len(data) / MB:.1f} MB, {sent['secs']:.1f}s: {said[:110]}"
    new = set(await s.tree()) - before
    for note in new:
        if read:
            await s.select(note)
            for step, method, path, kw in (("summary", "GET", "/summarise", {}), ("ask", "POST", "/custom_prompt", {"json": {"customPrompt": "What is the reference code for these notes? Quote it exactly."}}),
                                           ("cards", "GET", "/get_flashcards", {})):
                good = s.good_deck if step == "cards" else s.good_text
                done, text = await s.ai(f"{step}: {label}", method, path, good, **kw)
                line += f" | {step} {'ok' if done else 'FAILED'} {next(x for x in reversed(run.rows) if x['step'] == f'{step}: {label}')['secs']:.1f}s"
                if step == "ask":
                    line += " code right" if s.marker in str(text) else f" code not found ({' '.join(str(text).split())[:60]})"
                if step == "summary" and done and not any(w in str(text).lower() for w in swarm.r.TOPIC):
                    line += " but OFF TOPIC"
        await s.req("delete note", "POST", "/delete_note_by_name", json={"noteName": "", "fileID": note})
    if not new and said.startswith("Upload successful"):
        line += " | BUT NO NOTE APPEARED"
    run.log(f"{label}: {line}")
    run.outcomes.setdefault(label, {})[line] = 1


async def files(run):
    busy, alone = True, asyncio.Lock()

    async def ordinary(s):
        # A normal student working through it all, to see if big files slow anybody else down
        await s.upload_typed(2, "ordinary student uploads")
        while busy and run.going():
            await s.summary("ordinary student summary")
            await s.profile()
            await asyncio.sleep(3)

    async def lane(s, k):
        for i, (label, name, hand, _, _) in enumerate(LANES[k]):
            data = run.data[(k, i)]
            # The biggest go one at a time, so a failure can be blamed on one file
            async with alone if len(data) > 45 * MB else contextlib.nullcontext():
                if run.going():
                    await send(run, s, label, name, hand, data)
    await asyncio.gather(*(s.signup() for s in run.students))
    side = asyncio.create_task(ordinary(run.students[8]))
    await asyncio.gather(*(lane(run.students[k], k) for k in range(4)))
    if run.going():
        run.log("RUSH: five big files at the same instant")
        t0 = time.time()
        await asyncio.gather(*(send(run, run.students[RUSHERS[k]], f"rush {k + 1} {c[0]}", c[1], c[2], run.data[("rush", k)]) for k, c in enumerate(RUSH)))
        run.log(f"RUSH done in {time.time() - t0:.0f}s, site response up to {max([p['secs'] for p in run.probe if p['t'] >= t0] or [0]):.1f}s")
    busy = False
    await side


if __name__ == "__main__":
    if "try" in sys.argv:
        for cases in LANES:
            for label, _, _, what, args in cases[:1]:
                t0 = time.time()
                print(label, f"{len(make(what, 91001, args)) / MB:.1f} MB, made in {time.time() - t0:.1f}s")
        photo_file = make("sideways", 91001, (12,))
        Image.open(io.BytesIO(photo_file)).reduce(6).save("/private/tmp/claude-501/s/882386454192/scratchpad/sideways.jpg")
    else:
        run = swarm.Swarm("files", "big")
        asyncio.run(run.lead(files, prepare))
