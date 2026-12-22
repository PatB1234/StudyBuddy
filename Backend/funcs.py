# Imports
import ast
import io
import logging
import os
import random
import re
import json
import threading
import time

import httpx
from google import genai
from google.api_core import exceptions as google_exceptions
from google.api_core import retry as google_retry
from google.auth import exceptions as google_auth_exceptions
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from google.cloud import vision
from dotenv import load_dotenv
from fpdf import FPDF
from PyPDF2 import PdfReader
import classes
import stats

load_dotenv()
CACHED_QUESTIONS = []  # [FILEID, CACHEDATA]
# Requests are now handled concurrently (see main.py), so CACHED_QUESTIONS -
# a module-level list shared across every in-flight request - needs a lock
# around its reads/writes to avoid two requests corrupting it at once.
CACHED_QUESTIONS_LOCK = threading.Lock()
# This represents the client link for the Google cloud vision API.
visionClient = vision.ImageAnnotatorClient()

MODEL_NAME = "gemini-3.5-flash-lite"

# Three tries plus the waits between them must end before nginx gives up at 180s
GEMINI_TIMEOUT_MS = 50_000
VISION_TIMEOUT_S = 40
VISION_RETRY = google_retry.Retry(
    predicate=google_retry.if_exception_type(
        google_exceptions.DeadlineExceeded, google_exceptions.ServiceUnavailable),
    timeout=VISION_TIMEOUT_S,
)

# Set GOOGLE_GENAI_USE_VERTEXAI=true to talk to Vertex AI (using the service
# account in GOOGLE_APPLICATION_CREDENTIALS) instead of the Gemini API key.
USE_VERTEX_AI = True

# Overridable per environment; the defaults are what the project actually
# uses, so a fresh checkout works without any env setup. The old code passed
# the project ID to os.getenv as if it were a variable name, which returned
# None and only worked because Vertex fell back to the local gcloud default.
GOOGLE_CLOUD_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "student-ai-st-chris")
GOOGLE_CLOUD_LOCATION = os.getenv("GOOGLE_CLOUD_LOCATION", "europe-west2")

if USE_VERTEX_AI:
    client = genai.Client(
        vertexai=True,
        project=GOOGLE_CLOUD_PROJECT,
        location=GOOGLE_CLOUD_LOCATION,
        http_options=genai_types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
    )
else:
    client = genai.Client(
        api_key=os.getenv("API_KEY"),
        http_options=genai_types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
    )

generation_config = genai_types.GenerateContentConfig(
    temperature=0.3,
    top_p=0.95,
    top_k=64,
    max_output_tokens=32768,
    response_mime_type="text/plain",
)

# Questions only lift facts from the notes, so skipping the model's
# thinking step makes them faster. Decks keep it, as accuracy matters more.
extraction_config = generation_config.model_copy(update={
    "thinking_config": genai_types.ThinkingConfig(thinking_budget=0),
})

# Timeouts and dropped connections, to Gemini or to Google's login service
NETWORK_ERRORS = (httpx.TransportError, google_auth_exceptions.TransportError)
MODEL_ERRORS = (
    classes.GenericException, genai_errors.APIError,
    google_auth_exceptions.GoogleAuthError, *NETWORK_ERRORS,
)


# Rate limits and brief outages usually clear within a few seconds
RETRYABLE_CODES = (429, 500, 502, 503, 504)
MAX_ATTEMPTS = 3
# Uploads make several calls in a row, so each gets fewer tries
UPLOAD_ATTEMPTS = 2

AI_BUSY_MESSAGE = "The AI is busy right now. Please try again in a minute."
AI_REFUSED_MESSAGE = (
    "The AI service rejected our credentials. Please let the site owner know."
)
AI_BAD_REQUEST_MESSAGE = (
    "The AI could not use these notes. Please try again, or use a different file."
)


def _error_code(e):
    return getattr(e, "code", None) or getattr(e, "status_code", None)


def student_message(e, context: str) -> str:
    """What to show a student. The real error goes to the log only."""
    logging.warning("The %s request failed: %r", context, e)
    if isinstance(e, classes.GenericException):
        return str(e)
    if isinstance(e, genai_errors.APIError):
        if _error_code(e) in (401, 403):
            return AI_REFUSED_MESSAGE
        if _error_code(e) in (400, 413):
            return AI_BAD_REQUEST_MESSAGE
    elif not isinstance(e, NETWORK_ERRORS):
        return AI_REFUSED_MESSAGE
    return AI_BUSY_MESSAGE


# Notes with a model call on a retry, so the app can tell the student
_RETRYING = {}
_RETRYING_LOCK = threading.Lock()


def _mark_retrying(note_id, change: int):
    with _RETRYING_LOCK:
        count = _RETRYING.get(str(note_id), 0) + change
        if count > 0:
            _RETRYING[str(note_id)] = count
        else:
            _RETRYING.pop(str(note_id), None)


def is_retrying(note_id) -> bool:
    with _RETRYING_LOCK:
        return str(note_id) in _RETRYING


def _with_retries(call, context: str, note_id=None, attempts=MAX_ATTEMPTS):
    marked = False
    try:
        for attempt in range(attempts):
            try:
                return call()
            except (genai_errors.APIError, *NETWORK_ERRORS) as e:
                retryable = (isinstance(e, NETWORK_ERRORS)
                             or _error_code(e) in RETRYABLE_CODES)
                if not retryable or attempt == attempts - 1:
                    raise
                logging.warning("Retrying %s after %r", context, e)
                if note_id is not None and not marked:
                    _mark_retrying(note_id, 1)
                    marked = True
                # Jitter stops a burst of requests all retrying at the same instant
                time.sleep(1.5 * 2 ** attempt + random.random())
    finally:
        if marked:
            _mark_retrying(note_id, -1)


def generate(contents, context: str, config=generation_config, note_id=None,
             attempts=MAX_ATTEMPTS):
    response = _with_retries(
        lambda: client.models.generate_content(
            model=MODEL_NAME, contents=contents, config=config),
        context, note_id, attempts)
    return _extract_response_text(response, context)


# One lock per note, so requests arriving together share a single model call
_NOTE_LOCKS = {}
_NOTE_LOCKS_GUARD = threading.Lock()


def _note_lock(kind: str, note_id):
    with _NOTE_LOCKS_GUARD:
        return _NOTE_LOCKS.setdefault((kind, str(note_id)), threading.Lock())


def _notes_stamp(note_id):
    """When the note's PDF was last written, or None if it is gone."""
    try:
        return os.stat(f"Data/{note_id}.pdf").st_mtime_ns
    except OSError:
        return None


def _extract_response_text(response, context: str):
    candidates = getattr(response, "candidates", None) or []
    text_parts = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) if content else None
        if not parts:
            continue
        for part in parts:
            text_val = getattr(part, "text", None)
            if text_val:
                text_parts.append(text_val)
    if text_parts:
        return "".join(text_parts).strip()

    feedback = getattr(response, "prompt_feedback", None)
    block_reason = getattr(feedback, "block_reason",
                           None) if feedback else None
    if block_reason:
        raise classes.GenericException(
            f"Model blocked the {context} request ({block_reason}). "
            + "Please try again with different wording or a smaller file."
        )
    raise classes.GenericException(
        f"Model returned an empty response for {context} generation."
    )


FILE_TOO_LARGE_MESSAGE = "File is too large, please try with a different file"
AI_UNAVAILABLE_MESSAGE = (
    "We could not process this file because the AI service is unavailable. "
    "Please try again in a few minutes."
)
AI_AUTH_MESSAGE = (
    "We could not process this file because the AI service rejected our "
    "credentials. Please let the site owner know."
)
PDF_LOCKED_MESSAGE = (
    "This PDF is password-protected. Please remove the password and try again"
)
PDF_UNREADABLE_MESSAGE = (
    "We could not read this PDF. It may be damaged, so please try a different file"
)
# Below these a rejected PDF is damaged rather than too big
LARGE_PDF_PAGES = 900
LARGE_PDF_BYTES = 15 * 1024 * 1024


def pdf_problem(file_path) -> str:
    """Say why a PDF was rejected. Only called once something has failed."""
    with open(file_path, "rb") as f:
        content = f.read()
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            return PDF_LOCKED_MESSAGE
        pages = len(reader.pages)
    except Exception:  # pylint: disable=broad-exception-caught
        # Newer encryption can't be opened here at all, only spotted
        return PDF_LOCKED_MESSAGE if b"/Encrypt" in content else PDF_UNREADABLE_MESSAGE
    if pages > LARGE_PDF_PAGES or len(content) > LARGE_PDF_BYTES:
        return FILE_TOO_LARGE_MESSAGE
    return PDF_UNREADABLE_MESSAGE


def check_token_no(file_path):
    """Return None when the notes are usable, else a user-facing message.

    Previously this returned a bare False for every failure, so an auth
    problem or a network blip was reported to the student as "file is too
    large" - which sent them off trying to shrink a perfectly fine PDF.
    """
    try:
        with open(file_path, "rb") as f:
            file_payload = genai_types.Part.from_bytes(
                data=f.read(), mime_type="application/pdf")
        _with_retries(
            lambda: client.models.count_tokens(
                model=MODEL_NAME, contents=[file_payload]),
            "file check", attempts=UPLOAD_ATTEMPTS)
        return None
    except genai_errors.APIError as e:
        code = _error_code(e)
        logging.warning(
            "count_tokens failed for %s (code=%s): %s", file_path, code, e)

        if code == 413:

            return FILE_TOO_LARGE_MESSAGE
        if code == 400:

            return pdf_problem(file_path)
        if code in (401, 403):

            return AI_AUTH_MESSAGE
        return AI_UNAVAILABLE_MESSAGE
    except (OSError, *MODEL_ERRORS):

        logging.exception("Could not read uploaded file %s", file_path)
        return AI_UNAVAILABLE_MESSAGE


def data_cleaner(value, remove_new_line: bool, is_json: bool):  # Just cleans the data

    value = value.strip()
    value = re.sub("[`]", "", value)
    if remove_new_line:

        value = value.replace("\n", "")

    if is_json:

        if "[" in value and "]" in value:

            try:

                # Extract the first JSON array found in the string
                start = value.index("[")
                end = value.rindex("]") + 1
                json_str = value[start:end]
                try:
                    value = ast.literal_eval(json_str)
                except (ValueError, SyntaxError) as e:
                    print(f"Literal eval error: {e}")
                    value = []
            except ValueError as e:
                print(f"JSON decode error: {e}")
                value = []
        else:
            value = []

    return value


def upload_notes(note_id: int):
    with open(f"Data/{note_id}.pdf", "rb") as f:

        file_payload = genai_types.Part.from_bytes(
            data=f.read(), mime_type="application/pdf")

    return file_payload


def run_prompt(files, prompt, metric=None, note_id=None):  # Base Function
    try:
        reply = generate([files, prompt], "prompt", note_id=note_id)
    except MODEL_ERRORS as e:
        return student_message(e, "prompt")
    if metric:
        stats.record(metric)
    return reply


NO_NOTES_SELECTED_DECK = [
    {
        "Front": "You forgot to select flashcards",
        "Back": "Select flashcards on the left-hand side to use this function",
    }
]

FLASHCARD_PROMPT = (
    "Make flashcards for the notes given. "
    + "Make these short flashcards witha back of no more than 20 words."
    + " Return the data as a  json object without"
    + " any additional formatting or rich text backticks/identifiers "
    + "LISTEN TO ME NO BACKTICS OR IDENTIFIERS do not put the json identifier."
    + " A good example of how you should do it is this: "
    + "[{'Front': 'I am the front of Card 1', 'Back': 'I am the back of Card 1'}, "
    + "{'Front': 'I am the front of Card 2', 'Back': 'I am the back of Card 2'}]"
)


def _deck_path(note_id) -> str:

    return os.path.join("card_decks", str(note_id) + ".json")


def _usable_cards(deck) -> list:
    if not isinstance(deck, list):
        return []
    return [c for c in deck if isinstance(c, dict) and "Front" in c and "Back" in c]


def _failed_deck(reason: str) -> list:
    return [{"Front": "Unable to generate flashcards right now", "Back": reason}]


def _deck_stamp(note_id):
    """When the note's deck was last written, or None if there isn't one."""
    try:
        return os.stat(_deck_path(note_id)).st_mtime_ns
    except OSError:
        return None


def _read_cached_deck(note_id):
    """Return the deck saved for this note, or None when there isn't a usable one."""
    file_path = _deck_path(note_id)
    if not os.path.exists(file_path):

        return None

    try:
        with open(file_path, "r") as file:
            # Decks saved empty by an earlier bad reply are made again
            return _usable_cards(json.load(file)) or None
    except (OSError, ValueError):

        # A truncated or corrupt cache file should just be regenerated.
        return None


def _generate_deck(note_id):
    """Ask the model for a fresh deck and cache it, replacing any existing one."""
    uploaded_notes = upload_notes(note_id)
    stamp = _notes_stamp(note_id)
    try:
        cards = generate(
            [uploaded_notes, FLASHCARD_PROMPT], "flashcard", note_id=note_id)
    except MODEL_ERRORS as e:
        return _failed_deck(student_message(e, "flashcard"))

    generated_flashcards = _usable_cards(data_cleaner(cards, False, True))
    # Not saved, so any older deck survives and the next try starts afresh
    if not generated_flashcards:

        logging.warning("Unusable flashcard reply for note %s", note_id)
        return _failed_deck("The AI's reply was incomplete. Please try again.")

    # The note was deleted or replaced meanwhile, so the deck must not be kept
    if _notes_stamp(note_id) != stamp:

        return generated_flashcards

    os.makedirs("card_decks", exist_ok=True)
    with open(_deck_path(note_id), "w") as f:
        f.write(json.dumps(generated_flashcards, indent=4))
    # The old cards are gone, so their progress is meaningless
    delete_progress(note_id)

    stats.record("flashcard_decks_made")
    stats.record("flashcards_made", len(generated_flashcards))

    return generated_flashcards


def flashcards(note_id):
    """Return the cached deck for these notes, generating one if needed."""
    if str(note_id) == "-1":

        return NO_NOTES_SELECTED_DECK

    cached = _read_cached_deck(note_id)
    if cached is not None:

        return cached

    with _note_lock("deck", note_id):
        # Another request may have built the deck while this one waited
        cached = _read_cached_deck(note_id)
        if cached is not None:

            return cached
        return _generate_deck(note_id)


def prebuild_deck(note_id):
    """Build the deck straight after an upload. Runs in the background."""
    try:
        flashcards(note_id)
    except Exception:  # pylint: disable=broad-exception-caught
        logging.exception("Could not prebuild the deck for note %s", note_id)


def regenerate_flashcards(note_id):
    """Always ask the model for a new deck, discarding any cached one."""
    if str(note_id) == "-1":

        return NO_NOTES_SELECTED_DECK

    stamp = _deck_stamp(note_id)
    with _note_lock("deck", note_id):
        # Repeat clicks share the deck that was made while they waited
        if _deck_stamp(note_id) != stamp:

            cached = _read_cached_deck(note_id)
            if cached is not None:

                return cached
        return _generate_deck(note_id)


# Flashcard progress: which cards a student knows, kept per note as JSON.
# Cards are identified by their front, which is stable until regeneration.

def _progress_path(note_id) -> str:

    return os.path.join("progress", str(note_id) + ".json")


def get_progress(note_id):
    """Return the saved progress for this note, or an empty one."""
    empty = {"known": []}
    if str(note_id) == "-1":

        return empty

    try:
        with open(_progress_path(note_id), "r") as file:
            data = json.load(file)
    except (OSError, ValueError):

        return empty

    known = data.get("known") if isinstance(data, dict) else None
    return {"known": known if isinstance(known, list) else []}


def save_progress(note_id, known):
    """Replace the saved progress for this note."""
    if str(note_id) == "-1":

        return False

    os.makedirs("progress", exist_ok=True)
    file_path = _progress_path(note_id)
    temp_path = file_path + ".tmp"
    # Write then swap, so a crash mid-write can't leave a corrupt file
    with open(temp_path, "w") as f:
        json.dump({"known": known}, f)
    os.replace(temp_path, file_path)
    return True


def delete_progress(note_id):

    try:
        os.remove(_progress_path(note_id))
    except FileNotFoundError:
        pass


def summariser(note_id):  # Done

    uploaded_notes = upload_notes(note_id)
    return run_prompt(
        uploaded_notes, "Summarise the notes", "summaries_made", note_id)


def custom_prompt(prompt, note_id):  # Done

    uploaded_notes = upload_notes(note_id)
    print(note_id)
    return run_prompt(uploaded_notes, prompt, "custom_prompts_asked", note_id)


def _cached_questions_for(note_id):
    """Return the cached question list for note_id, creating it if absent.

    Always looked up by note_id rather than by a saved index: entries are
    removed by delete_notes_by_id, so an index captured earlier can go stale.
    Callers must hold CACHED_QUESTIONS_LOCK.
    """
    for entry in CACHED_QUESTIONS:
        if entry[0] == note_id:
            return entry[1]

    CACHED_QUESTIONS.append([note_id, []])
    return CACHED_QUESTIONS[-1][1]


def make_questions(note_id):  # Done
    with CACHED_QUESTIONS_LOCK:
        cached = _cached_questions_for(note_id)
        # Serve from the bank until it is empty. pop returns the question we
        # hand back, so nothing is silently dropped.
        if cached:
            return cached.pop(0)

    with _note_lock("questions", note_id):
        return _refill_questions(note_id)


def _refill_questions(note_id):
    with CACHED_QUESTIONS_LOCK:
        cached = _cached_questions_for(note_id)
        # Another request may have refilled the bank while this one waited
        if cached:
            return cached.pop(0)

    # The Gemini call happens outside the lock so that concurrent requests
    # for *different* notes aren't serialised behind a single network call.
    uploaded_notes = upload_notes(note_id)
    stamp = _notes_stamp(note_id)
    try:
        res = generate(
            [
                uploaded_notes,
                "Generate 10 questions on these notes. "
                + "Return the data as a python array without any "
                + "additional formatting or rich text backticks/identifiers. "
                + "ONLY GIVE THE QUESTIONS AND NO ANSWERS. "
                + "DONT REPEAT QUESTIONS YOU HVAE ASKED IN THE CURRENT SESSION",
            ],
            "question generation",
            extraction_config,
            note_id,
        )
        # data_cleaner slices out the first [...] array, so a stray markdown
        # fence or lead-in sentence around the list doesn't break parsing.
        res = data_cleaner(res, True, True)
        if not res:
            return "Error generating questions, please try again in a few minutes"
        stats.record("questions_generated", len(res))
        # The note was deleted meanwhile, so its questions must not be kept
        if _notes_stamp(note_id) != stamp:
            return res[0]
        with CACHED_QUESTIONS_LOCK:
            cached = _cached_questions_for(note_id)
            cached[:] = res
            return cached.pop(0)
    except MODEL_ERRORS:

        return "Error generating questions, please try again in a few minutes"


def check_question(question, answer, note_id):  # Done

    uploaded_notes = upload_notes(note_id)
    try:
        reply = generate(
            [
                uploaded_notes,
                f"is the answer {answer} correct for the question {question}",
            ],
            "answer check",
            note_id=note_id,
        )
    except MODEL_ERRORS as e:
        return student_message(e, "answer check")
    stats.record("questions_answered")
    return reply


def return_flashcard_exported_format(note_id, note_type):

    # 1 means quizlet 2 means Other
    data = flashcards(note_id)
    res = ""
    if note_type == 1:  # Quizlet, SELECT COMMA, SEMILCOLON

        for i in data:

            front = i["Front"]
            back = i["Back"]
            res += front + "," + back + ";"

        return res

    elif note_type == 2:  # Gizmo

        return data


# def convert_handwritten_to_pdf(file_path, file_id):
#     try:
#         with open(file_path, "rb") as image_file:
#             content = image_file.read()
#         image = vision.Image(content=content)
#         data = ""

#         response = visionClient.document_text_detection(image=image)
#         for page in response.full_text_annotation.pages:
#             for block in page.blocks:
#                 for paragraph in block.paragraphs:
#                     for word in paragraph.words:

#                         word_text = "".join(
#                             [symbol.text for symbol in word.symbols])
#                         data += word_text + " "

#         os.remove(file_path)
#         pdf = FPDF()
#         pdf.add_page()
#         pdf.set_font("Arial", "B", 12)
#         pdf.multi_cell(0, 10, txt=data)
#         pdf.output(f"Data/{file_id}.pdf")
#         return "Successfully converted your handwritten PDF to text, " \
#             + "please proceed with the app as normal"
#     except classes.GenericException:

#         return "Could not convert handwritten pdf to text"


# fpdf 1.7.2 writes latin-1 only. That covers Western European accents
# (cafe, naive, resume survive), but turns typographic punctuation,
# Greek letters and maths symbols into "?" - exactly what science notes are
# full of. Map those to readable ASCII before encoding.
PDF_CHARACTER_REPLACEMENTS = {
    "\u2014": "-", "\u2013": "-", "\u2212": "-",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2026": "...", "\u00b7": ".", "\u2022": "-",
    "\u2248": "~=", "\u2260": "!=", "\u2264": "<=", "\u2265": ">=",
    "\u00d7": "x", "\u00f7": "/", "\u221a": "sqrt", "\u221e": "infinity",
    "\u2211": "sum", "\u220f": "product", "\u222b": "integral",
    "\u2202": "d", "\u2207": "grad", "\u00b0": " degrees",
    "\u0394": "Delta", "\u03b4": "delta", "\u03bc": "u", "\u03c0": "pi",
    "\u03b1": "alpha", "\u03b2": "beta", "\u03b3": "gamma",
    "\u03bb": "lambda", "\u03c3": "sigma", "\u03a9": "Omega",
    "\u03b8": "theta", "\u03c6": "phi", "\u03c9": "omega",
    "\u2192": "->", "\u2190": "<-", "\u21d2": "=>", "\u00b1": "+/-",
}


def to_pdf_safe_text(data: str) -> str:
    """Make text writable by a latin-1 PDF without losing its meaning."""
    for source, replacement in PDF_CHARACTER_REPLACEMENTS.items():

        data = data.replace(source, replacement)
    return data.encode("latin-1", errors="replace").decode("latin-1")


SCRIPT_LETTERS = {
    "Arabic": re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]"),
    "Hindi": re.compile(r"[\u0900-\u097F]"),
}
LATIN_LETTERS = re.compile(r"[A-Za-z]")
MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".pdf": "application/pdf",
}
HANDWRITING_CONVERTED_MESSAGE = "Successfully converted your handwritten PDF to text, " \
    + "please proceed with the app as normal"
NOT_TRANSLATED_MESSAGE = "These notes could not be translated into English. Please try again with a clearer photo"
NO_TEXT_MESSAGE = "No text could be extracted from this image. Please try again with a new image or better handwriting :)"

# Translation only, so keep the prompt tiny to save tokens
translation_config = genai_types.GenerateContentConfig(
    temperature=0,
    max_output_tokens=8192,
    response_mime_type="text/plain",
)
# Named fields stop Gemini replying with only the language or only the original text
handwriting_config = translation_config.model_copy(update={
    "response_mime_type": "application/json",
    "response_schema": {
        "type": "OBJECT",
        "properties": {"language": {"type": "STRING"}, "english": {"type": "STRING"}},
        "required": ["language", "english"],
    },
})


def dominant_language(text):
    """Return Arabic or Hindi when that script outnumbers English letters."""
    counts = {name: len(p.findall(text)) for name, p in SCRIPT_LETTERS.items()}
    language = max(counts, key=counts.get)
    return language if counts[language] > len(LATIN_LETTERS.findall(text)) else None


def read_handwriting(content, mime_type):
    if mime_type != "application/pdf":
        res = visionClient.document_text_detection(
            image=vision.Image(content=content),
            retry=VISION_RETRY, timeout=VISION_TIMEOUT_S)
        if res.error.message:
            raise RuntimeError(f"Error from Vision API: {res.error.message}")
        return res.full_text_annotation.text

    # The images endpoint rejects PDFs, and the file endpoint reads five pages per request
    page_count = len(PdfReader(io.BytesIO(content)).pages)
    texts = []
    for first in range(1, page_count + 1, 5):
        request = vision.AnnotateFileRequest(
            input_config=vision.InputConfig(
                content=content, mime_type=mime_type),
            features=[vision.Feature(
                type_=vision.Feature.Type.DOCUMENT_TEXT_DETECTION)],
            pages=list(range(first, min(first + 5, page_count + 1))),
        )
        response = visionClient.batch_annotate_files(
            requests=[request], retry=VISION_RETRY, timeout=VISION_TIMEOUT_S)
        for page in response.responses[0].responses:
            if page.error.message:
                raise RuntimeError(
                    f"Error from Vision API: {page.error.message}")
            texts.append(page.full_text_annotation.text)
    return "\n".join(texts)


def translate_to_english(text):
    return generate(
        f"Translate to English. Output only the translation.\n\n{text}",
        "translate_to_english",
        translation_config,
        attempts=UPLOAD_ATTEMPTS,
    )


def translate_handwriting_file(content, mime_type):
    """Have Gemini read handwriting Vision cannot, returning (language, English text)."""
    reply = json.loads(generate(
        [
            genai_types.Part.from_bytes(data=content, mime_type=mime_type),
            "Give the handwriting's language, and its full English translation "
            "(the text itself if already English). Leave english empty if there is no text.",
        ],
        "translate_handwriting_file",
        handwriting_config,
        attempts=UPLOAD_ATTEMPTS,
    ))
    return reply["language"].strip(), reply["english"].strip()


def translation_note(language):
    return (
        f"Note: These notes were handwritten in {language} "
        "and have been translated into English.\n\n"
    )


def _unreadable_upload(file_path) -> str:
    if file_path.endswith(".pdf") and os.path.exists(file_path):
        return pdf_problem(file_path)
    return "We could not read this photo. Please try again with a different one"


def convert_handwritten_to_pdf(file_path, file_id):

    try:

        with open(file_path, "rb") as image_file:
            content = image_file.read()
        mime_type = MIME_TYPES[os.path.splitext(file_path)[1].lower()]
        data = read_handwriting(content, mime_type)
        language = dominant_language(data)

        # Vision cannot read Arabic handwriting, so Gemini reads the page itself
        if language == "Arabic" or not data.strip():
            language, data = translate_handwriting_file(content, mime_type)
            if not data:
                return NO_TEXT_MESSAGE
            if language.lower() != "english":
                data = translation_note(language) + data
        elif language == "Hindi":
            data = translation_note(language) + translate_to_english(data)

        # Leftover Arabic or Hindi would print as question marks in the latin-1 PDF
        if any(p.search(data) for p in SCRIPT_LETTERS.values()):
            return NOT_TRANSLATED_MESSAGE

        os.remove(file_path)
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Arial", size=12)
        # Remove special characters to avoid an FPDF Crash
        safe_data = to_pdf_safe_text(data)
        pdf.multi_cell(0, 10, txt=safe_data)
        os.makedirs("Data", exist_ok=True)
        pdf.output(f"Data/{file_id}.pdf")
        return HANDWRITING_CONVERTED_MESSAGE
    except FileNotFoundError:
        return "Could not find the uploaded image file"
    except (RuntimeError, google_exceptions.InvalidArgument):
        logging.exception("Google could not open %s", file_path)
        return _unreadable_upload(file_path)
    except (google_exceptions.GoogleAPIError, *MODEL_ERRORS) as e:
        logging.warning("Could not read handwriting in %s: %r", file_path, e)
        return AI_UNAVAILABLE_MESSAGE
    except Exception:  # pylint: disable=broad-exception-caught
        logging.exception("Could not convert %s", file_path)
        return _unreadable_upload(file_path)
