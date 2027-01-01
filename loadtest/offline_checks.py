"""What students see when Gemini misbehaves. Runs a copy of the backend here with a fake Gemini: no network, no real data.

Usage: ../Backend/env/bin/python offline_checks.py
"""
import asyncio, logging, os, shutil, sys, tempfile, threading, time, types, warnings
from unittest import mock

warnings.filterwarnings("ignore")
logging.disable(logging.CRITICAL)
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Backend")
APP = tempfile.mkdtemp(prefix="studdy-offline-")
for name in ("main.py", "db.py", "funcs.py", "classes.py", "stats.py"):
    shutil.copy(os.path.join(SRC, name), APP)
os.makedirs(APP + "/db"); os.makedirs(APP + "/Data")
shutil.copy(os.path.join(SRC, "Data", "-1.pdf"), APP + "/Data/")
os.chdir(APP); sys.path.insert(0, APP)
os.environ["SECRET_KEY"] = "offline-check-key-0123456789abcdef"

import httpx
from google import genai
from google.cloud import vision
from google.genai import errors as ge

DECK = "[{'Front':'What is it?','Back':'Photosynthesis'},{'Front':'b','Back':'c'},{'Front':'d','Back':'e'}]"
results = []


class Fake:
    reply = staticmethod(lambda kind, prompt: DECK)
    calls = 0

    def go(self, kind, contents):
        Fake.calls += 1
        out = Fake.reply(kind, str(contents[-1]))
        if isinstance(out, Exception):
            raise out
        if out in ("EMPTY", "BLOCKED"):
            return types.SimpleNamespace(candidates=[], prompt_feedback=types.SimpleNamespace(block_reason="SAFETY") if out == "BLOCKED" else None)
        part = types.SimpleNamespace(text=out)
        return types.SimpleNamespace(prompt_feedback=None, candidates=[types.SimpleNamespace(content=types.SimpleNamespace(parts=[part]))])

    def generate_content(self, model, contents, config):
        # The reply shape says what was asked for, so rewording a prompt can't break these checks
        shape = config.response_schema or {}
        items = shape.get("items", {}).get("type")
        kind = {"OBJECT": "deck", "STRING": "questions"}.get(items) or ("handwriting" if shape else "translate" if isinstance(contents, str) else "text")
        return self.go(kind, [contents] if isinstance(contents, str) else contents)
    def count_tokens(self, model, contents): return self.go("count", contents)


REAL_CLIENT, REAL_VISION = genai.Client, vision.ImageAnnotatorClient
with mock.patch.object(genai, "Client", lambda **k: types.SimpleNamespace(models=Fake())), \
     mock.patch.object(vision, "ImageAnnotatorClient", lambda *a, **k: mock.MagicMock()), \
     mock.patch("dotenv.load_dotenv", lambda *a, **k: False):
    import db, funcs, main
db.create_tables()


def set_reply(fn): Fake.reply = staticmethod(fn)
def err(code, status): return ge.APIError(code, {"error": {"code": code, "message": f"{status} for projects/some-project", "status": status}})
def client(token=None): return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, raise_app_exceptions=False), base_url="http://t", headers={"token": token} if token else {}, timeout=60)


async def post(token, path, **kw):
    async with client(token) as c: return await c.post("/api" + path, **kw)
async def get(token, path):
    async with client(token) as c: return await c.get("/api" + path)
async def signup(email): return (await post(None, "/check_student_login", json={"name": "n", "email": email, "password": "pw"})).json()["token"]
async def upload(token): return await post(token, "/add_notes", data={"section_name": "s", "handwritten": "0"}, files={"file": ("n.pdf", b"%PDF-1.4 x")})
async def newest(token): return max(k["id"] for s in (await post(token, "/get_all_user_notes_tree")).json() for k in s["children"])
async def student(email):
    t = await signup(email); await upload(t); i = await newest(t)
    await post(t, "/change_current_notes", json={"newNoteName": "", "fileID": i}); return t, i


def record(ok, name, seen):
    results.append(ok); print(("PASS  " if ok else "FAIL  ") + name + "\n        " + seen, flush=True)


async def main_checks():
    a, _ = await student("a@t.test")
    for label, reply in (("429 on every attempt", err(429, "RESOURCE_EXHAUSTED")), ("500", err(500, "INTERNAL")), ("503 on every attempt", err(503, "UNAVAILABLE")),
                         ("bad credentials (403)", err(403, "PERMISSION_DENIED")), ("dropped connection", httpx.ConnectError("x")), ("timeout", httpx.ReadTimeout("x")),
                         ("empty reply", "EMPTY"), ("safety block", "BLOCKED")):
        set_reply(lambda k, p, r=reply: r); n, t0 = Fake.calls, time.time()
        r = await get(a, "/summarise"); text = r.text
        friendly = r.status_code == 200 and "{'error'" not in text and "projects/" not in text
        record(friendly, f"summary when Gemini gives: {label}", f"HTTP {r.status_code} after {time.time() - t0:.1f}s and {Fake.calls - n} call(s): {text[:110]}")

    set_reply(lambda k, p: "[{'Front': 'cut off mid")
    b, _ = await student("b@t.test"); set_reply(lambda k, p: DECK)
    deck = (await get(b, "/get_flashcards")).json()
    record(len(deck) == 3, "deck recovers after one malformed reply", f"got {deck}")

    # 30 students rate-limited together, recovering after 4 seconds
    many = [(await student(f"s{i}@t.test"))[0] for i in range(30)]
    start = time.time(); stamps = []
    def limited(k, p):
        stamps.append(time.time() - start); return err(429, "RESOURCE_EXHAUSTED") if time.time() - start < 4 else "A fine summary of photosynthesis"
    set_reply(limited)
    good = sum("fine summary" in r.text for r in await asyncio.gather(*(get(t, "/summarise") for t in many)))
    record(good == 30, "30 students rate-limited together for 4 seconds", f"{good}/30 got their summary, {len(stamps)} calls in all, finished in {time.time() - start:.1f}s")

    async def retrying(): return (await get(a, "/ai_status")).json()["retrying"]
    tries = []
    def once_busy(k, p): tries.append(1); return err(503, "UNAVAILABLE") if len(tries) == 1 else "A fine summary of photosynthesis"
    set_reply(once_busy); told = [await retrying()]; task = asyncio.create_task(get(a, "/summarise"))
    while not tries: await asyncio.sleep(0.01)
    # The wait before the second try is at least 1.5s, so this lands inside it
    await asyncio.sleep(0.5); told.append(await retrying()); r = await task; told.append(await retrying())
    record(told == [False, True, False] and "fine summary" in r.text, "the page is told while Gemini is being retried", f"before, during, after: {told}")

    gate, started = threading.Event(), threading.Event()
    def slow_questions(k, p):
        if k == "questions": started.set(); gate.wait(10); return str([f"MARKER-A question {i}" for i in range(10)])
        return DECK
    set_reply(slow_questions)
    x, ix = await student("x@t.test"); y = await signup("y@t.test")
    task = asyncio.create_task(get(x, "/get_questions"))
    while not started.is_set(): await asyncio.sleep(0.01)
    await post(x, "/delete_note_by_name", json={"noteName": "", "fileID": ix}); await upload(y); iy = await newest(y)
    gate.set(); await task
    await post(y, "/change_current_notes", json={"newNoteName": "", "fileID": iy}); set_reply(lambda k, p: "['MARKER-Y question']" if k == "questions" else DECK)
    q = (await get(y, "/get_questions")).json()
    record("MARKER-A" not in q, "a deleted note's questions never reach another student", f"note {ix} deleted by X, Y's new note got ID {iy}, Y was asked: {q}")

    hang = threading.Event(); seen = []
    def one_hangs(k, p):
        if k == "count":
            seen.append(1)
            if len(seen) == 1: hang.wait(20)
        return DECK
    set_reply(one_hangs); t1 = asyncio.create_task(upload(a)); await asyncio.sleep(0.3)
    t2 = asyncio.create_task(upload(b)); done, _ = await asyncio.wait({t2}, timeout=3)
    record(bool(done), "one stuck upload doesn't block another student's", "finished" if done else "the second upload was still waiting after 3s")
    hang.set(); await asyncio.gather(t1, t2)
    set_reply(lambda k, p: DECK); n = Fake.calls
    await asyncio.gather(*(get(a, "/regenerate_flashcards") for _ in range(5)))
    record(Fake.calls - n == 1, "5 rapid 'new deck' clicks share one AI call", f"{Fake.calls - n} calls")

    gone, ig = await student("newdeck@t.test"); gate, started = threading.Event(), threading.Event()
    def slow_deck(k, p): started.set(); gate.wait(10); return DECK
    set_reply(slow_deck); first = asyncio.create_task(get(gone, "/regenerate_flashcards"))
    while not started.is_set(): await asyncio.sleep(0.01)
    # The second request queues behind the first, so it only looks for the notes once they're gone
    second = asyncio.create_task(get(gone, "/regenerate_flashcards")); await asyncio.sleep(0.3)
    await post(gone, "/delete_note_by_name", json={"noteName": "", "fileID": ig}); gate.set(); await first; r = await second
    record(r.status_code == 200 and "deleted" in r.text, "a new deck for a note deleted meanwhile gives a message", f"HTTP {r.status_code} {r.text[:110]}"); set_reply(lambda k, p: DECK)
    async def su(): return (await post(None, "/check_student_login", json={"name": "n", "email": "same@t.test", "password": "p"})).json()["created"]
    made = sum(await asyncio.gather(*(su() for _ in range(30))))
    record(made == 1, "30 sign-ups with one email at once make one account", f"{made} created")

def make_pdf(text="Photosynthesis", password=None):
    import io
    from fpdf import FPDF
    from PyPDF2 import PdfReader, PdfWriter
    pdf = FPDF(); pdf.add_page(); pdf.set_font("Arial", size=12); pdf.multi_cell(0, 10, txt=text)
    data = pdf.output(dest="S").encode("latin-1")
    if not password: return data
    writer, out = PdfWriter(), io.BytesIO()
    writer.append_pages_from_reader(PdfReader(io.BytesIO(data))); writer.encrypt(password); writer.write(out)
    return out.getvalue()


async def send(token, data, name="n.pdf", handwritten="0"):
    return await post(token, "/add_notes", data={"section_name": "s", "handwritten": handwritten}, files={"file": (name, data)})


async def fix_checks():
    set_reply(lambda k, p: err(400, "INVALID_ARGUMENT") if k == "count" else DECK)
    t = await signup("pdf@t.test"); good = make_pdf()
    for label, data, want in (("password-protected", make_pdf(password="x"), "password-protected"), ("rubbish", b"%PDF-1.4 rubbish", "could not read"),
                              ("empty", b"", "could not read"), ("half a", good[:len(good) // 2], "could not read"), ("over 15 MB", good + b"\n" * (16 << 20), "too large")):
        r = await send(t, data); record(r.status_code == 200 and want in r.text, f"message for {label} PDF", r.text[:110])
    left = [f for f in os.listdir("Data") if f != "-1.pdf" and db.get_note_by_id(int(f.split(".")[0])).fileID == -1]
    record(not left, "rejected files are removed from the server", f"left behind: {left}")

    set_reply(lambda k, p: DECK)
    r = await send(t, good, handwritten="abc"); record(r.status_code == 400, "handwritten=abc is refused", f"HTTP {r.status_code} {r.text}")
    codes = [(await post(None, "/check_student_login", json={"name": "n", "email": "nul@t.test", "password": "a\0b"})).status_code,
             (await post(t, "/edit_user", json={"oldPassword": "pw", "newPassword": "a\0b"})).status_code]
    record(codes == [422, 422], "NUL in a password is refused", f"HTTP {codes}")

    gone = await signup("gone@t.test"); await post(gone, "/delete_user")
    r = await send(gone, good); record(r.status_code == 401, "a deleted account can't upload", f"HTTP {r.status_code}")
    gate, started = threading.Event(), threading.Event()
    def slow_count(k, p):
        if k == "count": started.set(); gate.wait(10)
        return DECK
    set_reply(slow_count); late = await signup("late@t.test"); task = asyncio.create_task(send(late, good))
    while not started.is_set(): await asyncio.sleep(0.01)
    await post(late, "/delete_user"); gate.set(); r = await task; notes = db.get_notes_by_email("late@t.test")
    record(r.status_code == 401 and not notes, "deleting an account mid-upload leaves nothing", f"HTTP {r.status_code}, notes left: {notes}")

    set_reply(lambda k, p: DECK); d, i = await student("deck@t.test"); await get(d, "/get_flashcards")
    await post(d, "/set_flashcard_progress", json={"known": ["b"]}); set_reply(lambda k, p: "sorry, no cards")
    await get(d, "/regenerate_flashcards"); deck, known = (await get(d, "/get_flashcards")).json(), (await get(d, "/get_flashcard_progress")).json()
    record(len(deck) == 3 and known == {"known": ["b"]}, "a failed new deck keeps the old deck and progress", f"{len(deck)} cards, {known}")
    set_reply(lambda k, p: DECK); await get(d, "/regenerate_flashcards"); known = (await get(d, "/get_flashcard_progress")).json()
    record(known == {"known": []}, "a successful new deck clears old progress", str(known))
    open(f"card_decks/{i}.json", "w").write("[]"); deck = (await get(d, "/get_flashcards")).json()
    record(len(deck) == 3, "a deck already stuck as empty is made again", f"{len(deck)} cards")

    page = types.SimpleNamespace(error=types.SimpleNamespace(message=""), full_text_annotation=types.SimpleNamespace(text="\u0928\u092e\u0938\u094d\u0924\u0947"))
    funcs.visionClient.document_text_detection.return_value = page; tries = []
    def flaky(k, p):
        if k == "translate": tries.append(1); return err(503, "UNAVAILABLE") if len(tries) == 1 else "Hello"
        return DECK
    set_reply(flaky); r = await send(d, b"img", "a.png"); record("Upload successful" in r.text and len(tries) == 2, "handwriting translation is retried", f"{len(tries)} tries: {r.text[:60]}")
    page.full_text_annotation.text = "\u0627\u0644\u062a\u0645\u062b\u064a\u0644"; kinds = []
    def arabic(k, p):
        kinds.append(k); return '{"language": "Arabic", "english": "Plants make food"}' if k == "handwriting" else DECK
    set_reply(arabic); r = await send(d, b"img", "a.png"); record("Upload successful" in r.text and "handwriting" in kinds, "Arabic handwriting is read by Gemini instead of Vision", r.text[:60])

    # What reaches the AI for the two features where the student types freely
    asked = []
    def listen(k, p): asked.append(p); return "Fine"
    set_reply(listen); await post(d, "/check_question", json={"question": "Why Q?", "answer": "Because A"})
    record("Why Q?" in asked[-1] and "<answer>\nBecause A\n</answer>" in asked[-1], "marking keeps the student's answer apart from the instructions", asked[-1][-80:])
    await post(d, "/custom_prompt", json={"customPrompt": "Second?", "history": [{"question": "First?", "answer": "One"}]})
    record(asked[-1].startswith(funcs.ASK_PROMPT) and "First?" in asked[-1] and asked[-1].endswith("Second?"), "Ask your notes sends the rules, the history, then the question", asked[-1][-80:])
    from google.api_core import exceptions as gx
    funcs.visionClient.document_text_detection.side_effect = gx.ServiceUnavailable("projects/some-project down")
    r = await send(d, b"img", "a.png"); record("AI service is unavailable" in r.text and "projects/" not in r.text, "Vision being down gives a friendly message", r.text[:110])
    funcs.visionClient.document_text_detection.side_effect = None; page.error.message = "Bad image data."
    r = await send(d, b"img", "a.png"); record("could not read this photo" in r.text, "a damaged photo is blamed on the photo", r.text[:110])
    r = await send(d, make_pdf(password="x"), handwritten="1"); record("password-protected" in r.text, "a locked handwritten PDF says so", r.text[:110])


def timeout_checks():
    """The real Google libraries against a local server that accepts connections and never answers."""
    import grpc, socket
    from google.cloud.vision_v1.services.image_annotator.transports import ImageAnnotatorGrpcTransport
    trap = socket.create_server(("127.0.0.1", 0), backlog=50); port = trap.getsockname()[1]
    real = REAL_CLIENT(api_key="x", http_options=funcs.genai_types.HttpOptions(timeout=1000, base_url=f"http://127.0.0.1:{port}"))
    t0 = time.time()
    try: real.models.generate_content(model="m", contents="hi"); seen = None
    except Exception as e: seen = e
    record(isinstance(seen, funcs.NETWORK_ERRORS) and time.time() - t0 < 4, "a hung Gemini call is cut off and counts as retryable", f"{type(seen).__name__} after {time.time() - t0:.1f}s with a 1s limit")
    vis = REAL_VISION(transport=ImageAnnotatorGrpcTransport(channel=grpc.insecure_channel(f"127.0.0.1:{port}")))
    t0 = time.time()
    try: vis.document_text_detection(image=vision.Image(content=b"x"), retry=funcs.VISION_RETRY.with_timeout(3), timeout=3); seen = None
    except Exception as e: seen = e
    record(isinstance(seen, funcs.google_exceptions.GoogleAPIError) and time.time() - t0 < 8, "a hung Vision call is cut off", f"{type(seen).__name__} after {time.time() - t0:.1f}s with a 3s limit")
    trap.close()


try:
    asyncio.run(main_checks())
    asyncio.run(fix_checks())
    timeout_checks()
finally:
    shutil.rmtree(APP, ignore_errors=True)
print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if results and all(results) else 1)
