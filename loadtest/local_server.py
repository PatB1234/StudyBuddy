"""A private copy of the whole app for testing: this backend, the built site and a fake Gemini.

Started by check.py. Usage: ../Backend/env/bin/python local_server.py <empty folder> <built site> <port>
Nothing here reaches Google, the live site or the real database.
"""
import hashlib
import io
import json
import os
import shutil
import sys
import threading
import time
import types
from unittest import mock

APP, SITE, PORT = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]), int(sys.argv[3])
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Backend")
# Always the same, so timings can be compared between runs
AI_SECONDS = float(os.getenv("AI_SECONDS", "1"))

os.makedirs(os.path.join(APP, "Data"), exist_ok=True)
os.makedirs(os.path.join(APP, "db"), exist_ok=True)
for name in os.listdir(SRC):
    if name.endswith(".py"):
        shutil.copy(os.path.join(SRC, name), APP)
shutil.copytree(os.path.join(SRC, "fonts"), os.path.join(APP, "fonts"), dirs_exist_ok=True)
shutil.copy(os.path.join(SRC, "Data", "-1.pdf"), os.path.join(APP, "Data"))
os.chdir(APP)
sys.path.insert(0, APP)
os.environ["SECRET_KEY"] = "local-check-key-0123456789abcdef"

import uvicorn
from google import genai
from google.cloud import vision
from google.genai import errors
from PIL import Image
from PyPDF2 import PdfReader
from starlette.responses import FileResponse

HANDWRITING = "Photosynthesis - Biology notes. Plants turn light energy into chemical energy in the chloroplasts, which hold chlorophyll."
_texts, _lock = {}, threading.Lock()


def notes_text(data):
    """The words in a PDF, or the error Gemini gives for one it can't open."""
    key = hashlib.sha1(data).digest()
    if key not in _texts:
        try:
            pages = PdfReader(io.BytesIO(data)).pages
            text = " ".join(pages[0].extract_text().split())
        except Exception:  # PyPDF2 raises all sorts on a damaged file
            raise errors.APIError(400, {"error": {"code": 400, "message": "The document has no pages.", "status": "INVALID_ARGUMENT"}}) from None
        with _lock:
            _texts[key] = text
    return _texts[key]


def has_ink(data):
    """make_files.py writes in dark blue, so a photo with no dark blue is a blank page."""
    small = Image.open(io.BytesIO(data)).convert("RGB").resize((350, 450))
    return sum(b - r > 35 and r < 110 for r, _, b in small.getdata()) > 100


class FakeModels:
    """Replies from the notes it was sent, so a mix-up between students still shows."""

    def count_tokens(self, model, contents):
        notes_text(contents[0].inline_data.data)

    def generate_content(self, model, contents, config):
        time.sleep(AI_SECONDS)
        if isinstance(contents, str):
            return self.reply("Photosynthesis is how plants make glucose. " + contents[-100:])
        file, prompt = contents[0].inline_data, str(contents[-1])
        # Told apart by the reply shape asked for, so prompts can be reworded freely
        shape = config.response_schema or {}
        if shape.get("type") == "OBJECT":
            blank = file.mime_type.startswith("image/") and not has_ink(file.data)
            return self.reply(json.dumps({"language": "Arabic", "english": "" if blank else HANDWRITING}))
        text = notes_text(file.data)
        if shape.get("type") == "ARRAY" and shape["items"]["type"] == "OBJECT":
            return self.reply(json.dumps([{"Front": f"Card {i}: what do the notes say?", "Back": text[:80]} for i in range(1, 13)]))
        if shape.get("type") == "ARRAY":
            return self.reply(json.dumps([f"Question {i}: explain this part of the notes: {text[:80]}" for i in range(1, 11)]))
        return self.reply(f"The notes say: {text[:400]}\n\nThe request ended with: {prompt[-200:]}")

    @staticmethod
    def reply(text):
        part = types.SimpleNamespace(text=text)
        return types.SimpleNamespace(prompt_feedback=None, candidates=[types.SimpleNamespace(content=types.SimpleNamespace(parts=[part]))])


def page_result(text="", error=""):
    return types.SimpleNamespace(error=types.SimpleNamespace(message=error), full_text_annotation=types.SimpleNamespace(text=text))


class FakeVision:
    def document_text_detection(self, image, **_):
        time.sleep(AI_SECONDS)
        try:
            return page_result(HANDWRITING if has_ink(image.content) else "")
        except Exception:
            return page_result(error="Bad image data.")

    def batch_annotate_files(self, requests, **_):
        time.sleep(AI_SECONDS)
        pages = [page_result(HANDWRITING) for _ in requests[0].pages]
        return types.SimpleNamespace(responses=[types.SimpleNamespace(responses=pages)])


with mock.patch.object(genai, "Client", lambda **_: types.SimpleNamespace(models=FakeModels())), \
     mock.patch.object(vision, "ImageAnnotatorClient", lambda *_, **__: FakeVision()), \
     mock.patch("dotenv.load_dotenv", lambda *_, **__: False):
    import db
    import main

if not os.path.realpath(db.__file__).startswith(os.path.realpath(APP)):
    sys.exit("The test copy of the backend was not used, so nothing was started")
db.create_tables()


async def app(scope, receive, send):
    """Splits requests the way nginx does: /api to the backend, the rest to the built site."""
    if scope["type"] != "http" or scope["path"].startswith("/api/"):
        return await main.app(scope, receive, send)
    path = os.path.realpath(os.path.join(SITE, scope["path"].lstrip("/")))
    inside = path.startswith(os.path.realpath(SITE))
    for choice in (path, os.path.join(path, "index.html")):
        if inside and os.path.isfile(choice):
            return await FileResponse(choice)(scope, receive, send)
    return await FileResponse(os.path.join(SITE, "index.html"))(scope, receive, send)


if __name__ == "__main__":
    # One process, like production, because the selected note lives in memory
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
