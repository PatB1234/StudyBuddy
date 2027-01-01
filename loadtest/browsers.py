"""Five real browsers do the full student journey at once: Chrome, Safari's engine and Firefox. Set SITE to test somewhere other than the live site.

Usage: PLAYWRIGHT_BROWSERS_PATH=.browsers python browsers.py
"""
import asyncio
import os
import re
import secrets
import sys
import time

from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright, expect

import make_files as mf

SITE = os.getenv("SITE", "https://studdybuddy.pratyushbindal.com")
RUN = "ui-" + secrets.token_hex(3)
LOCAL = "localhost" in SITE
# The fake Gemini answers in a second, so a long wait there means something is broken
WAIT = 20000 if LOCAL else 60000
# The backend sends its error messages with a 200, so a filled-in page proves nothing by itself
ERROR_TEXT = re.compile(r"Error generating|Unable to generate|AI service|AI is busy|AI could not use|Model blocked|Model returned an empty")
SHOTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", RUN)
WHO = [("chromium", "laptop", 1366, 768), ("webkit", "phone", 390, 844), ("webkit", "tablet", 820, 1180), ("firefox", "laptop", 1366, 768), ("chromium", "phone", 412, 915)]


async def student(p, i, engine, device, w, h):
    who, marker, steps, problems = f"{engine} {device}", mf.marker(i), [], []
    browser = await getattr(p, engine).launch()
    ctx = await browser.new_context(viewport={"width": w, "height": h}, has_touch=device != "laptop", accept_downloads=True)
    page = await ctx.new_page()
    page.set_default_timeout(WAIT)
    if engine == "chromium":
        await ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=SITE)
    page.on("pageerror", lambda e: problems.append(f"page error: {str(e)[:150]}"))
    page.on("console", lambda m: problems.append(f"console: {m.text[:150]}") if m.type == "error" else None)
    page.on("response", lambda r: problems.append(f"HTTP {r.status} {r.url[-60:]}") if r.status >= 400 else None)
    email, password = f"loadtest+{RUN}-{i:02d}@example.com", "Lt-" + secrets.token_urlsafe(12)

    async def step(name, work):
        t0 = time.time()
        try:
            await work()
            steps.append((name, True, time.time() - t0, ""))
        except Exception as e:
            steps.append((name, False, time.time() - t0, str(e).split("\n")[0][:160]))
            await page.screenshot(path=f"{SHOTS}/{who.replace(' ', '-')}-{name.replace(' ', '-')}.png")

    async def no_tour():
        for _ in range(3):
            skip = page.locator(".introjs-skipbutton")
            if await skip.count():
                await skip.first.click(force=True)
            await page.wait_for_timeout(300)

    async def front():
        await page.goto(SITE + "/")
        await page.get_by_role("button", name="Get started").click()
        await page.wait_for_url("**/login")

    async def signup():
        await page.get_by_role("tab", name="Create account").click()
        form = page.locator("form").filter(has=page.locator("input[formcontrolname=name]"))
        await form.locator("input[formcontrolname=name]").fill(f"UI Test {i}")
        await form.locator("input[formcontrolname=email]").fill(email)
        await form.locator("input[formcontrolname=password]").fill(password)
        await form.get_by_role("button", name="Create account").click()
        await page.wait_for_url("**/home")
        await page.wait_for_timeout(1500)
        await no_tour()

    async def upload():
        await page.goto(SITE + "/add-section")
        await page.wait_for_timeout(1200)
        await no_tour()
        await page.set_input_files("#fileInput", {"name": "Photosynthesis.pdf", "mimeType": "application/pdf", "buffer": mf.typed_pdf(i)})
        await page.locator("#sectionName").fill("Biology")
        await page.keyboard.press("Escape")
        await page.locator("#uploadNotes").click(force=True)
        await page.wait_for_url("**/home")

    async def summary():
        await page.goto(SITE + "/summariser")
        await page.wait_for_timeout(1200)
        await no_tour()
        await page.locator("#summariseButton").click()
        await expect(page.locator(".markdown-output").first).to_contain_text("hotosynth", timeout=WAIT)

    async def pdf():
        async with page.expect_download() as d:
            await page.locator("#downloadSummary").click()
        assert (await d.value).suggested_filename.endswith(".pdf")

    async def cards():
        await page.goto(SITE + "/flashcards")
        await page.wait_for_timeout(1200)
        await no_tour()
        await expect(page.locator("#nextCard")).to_be_enabled(timeout=WAIT)
        await page.locator("#flashcard").click()
        await page.locator("#nextCard").click()
        await expect(page.locator("#cardCount")).to_contain_text("Card 2 of")
        assert not ERROR_TEXT.search(await page.locator("#flashcard").inner_text()), "the deck is an error message"

    async def csv():
        async with page.expect_download() as d:
            await page.locator("#exportExcel").click()
        download = await d.value
        assert download.suggested_filename.endswith(".csv"), download.suggested_filename
        with open(await download.path(), encoding="utf-8") as f:
            text = f.read()
        assert text.startswith("Front,Back") and len(text.splitlines()) > 3, f"the CSV holds: {text[:80]}"

    async def quizlet():
        await page.locator("#exportQuizlet").click()
        dialog = page.locator("mat-dialog-container")
        title = await dialog.locator("h2").inner_text()
        if engine == "chromium":
            assert "Importing into Quizlet" in title, title
            copied = await page.evaluate("navigator.clipboard.readText()")
            assert "," in copied and copied.endswith(";"), f"the clipboard holds: {copied[:80]}"
        elif "Nothing was copied" in title:
            problems.append("Copy for Quizlet: this browser refused the clipboard, and the app said so")
        await dialog.get_by_role("button", name="Got it").click()

    async def question():
        await page.goto(SITE + "/question-answer")
        # This page's tour can open a few seconds late, on top of the answer box
        try:
            await page.locator(".introjs-skipbutton").first.wait_for(timeout=6000)
        except PlaywrightTimeout:
            pass
        await no_tour()
        await expect(page.locator("#submitAnswer")).to_be_enabled(timeout=WAIT)
        asked = await page.locator(".question-text").inner_text()
        assert not ERROR_TEXT.search(asked), f"the question is an error message: {asked[:80]}"
        await page.locator("textarea").fill("Plants use light to make glucose.")
        await page.locator("#submitAnswer").click()
        # The fake Gemini repeats the answer it was sent. The real one starts with a verdict
        await expect(page.locator("#answerFeedback")).to_contain_text("Plants use light to make glucose." if LOCAL else re.compile("Correct|Partly correct|Not quite"), timeout=WAIT)
        await page.get_by_role("button", name="I got it right").click()
        await expect(page.locator("#sessionScore")).to_contain_text("1 / 1")

    async def show_answer():
        await page.locator("#nextQuestion").click()
        await expect(page.locator("#showAnswer")).to_be_enabled(timeout=WAIT)
        await page.locator("#showAnswer").click()
        await expect(page.locator("#answerFeedback")).to_contain_text("hotosynth" if LOCAL else re.compile(r"\w{4}"), timeout=WAIT)
        assert not ERROR_TEXT.search(await page.locator("#answerFeedback").inner_text()), "the answer is an error message"
        await expect(page.locator("#sessionScore")).to_contain_text("1 / 2")

    async def ask():
        await page.goto(SITE + "/custom-prompt")
        await page.wait_for_timeout(1200)
        await no_tour()
        await page.locator("textarea").fill("What is the reference code for these notes? Quote it exactly.")
        await page.locator("#promptSubmit").click()
        await expect(page.locator(".markdown-output").last).to_contain_text(marker, timeout=WAIT)

    async def refresh():
        await page.reload()
        await page.wait_for_timeout(1500)
        assert "/custom-prompt" in page.url, page.url

    async def offline():
        await ctx.set_offline(True)
        await no_tour()
        await page.locator("textarea").fill("hello")
        await page.locator("#promptSubmit").click()
        await expect(page.locator("mat-snack-bar-container")).to_contain_text("try again", timeout=15000)

    async def back_online():
        await ctx.set_offline(False)
        problems.append("(offline test ends)")
        await page.goto(SITE + "/home")
        await expect(page.locator("mat-toolbar").first).to_be_visible()

    async def delete_note():
        await no_tour()
        menu = page.get_by_role("button", name="Show your notes")
        if await menu.count():
            await menu.click()
        await page.get_by_role("button", name="Delete the note Photosynthesis").click()
        await page.locator("mat-dialog-container").get_by_role("button", name="Delete").click()
        await expect(page.get_by_role("button", name="Delete the note Photosynthesis")).to_have_count(0)

    for name, work in (("front page", front), ("create account", signup), ("upload notes", upload), ("summary", summary), ("summary PDF", pdf), ("flashcards", cards),
                       ("download CSV", csv), ("copy for Quizlet", quizlet), ("question and answer", question), ("show the answer", show_answer),
                       ("ask your notes", ask), ("refresh", refresh), ("offline message", offline), ("back online", back_online),
                       ("delete a note", delete_note)):
        await step(name, work)
    token = next((c["value"] for c in await ctx.cookies() if c["name"] == "token"), None)
    gone = False
    if token:
        r = await ctx.request.post(SITE + "/api/delete_user", headers={"token": token}, data={})
        gone = "Successfully" in await r.text()
    await browser.close()
    return who, steps, problems, gone


async def main():
    os.makedirs(SHOTS, exist_ok=True)
    async with async_playwright() as p:
        out = await asyncio.gather(*(student(p, 80 + i, *w) for i, w in enumerate(WHO)), return_exceptions=True)
    good = total = broken = 0
    for res in out:
        if isinstance(res, Exception):
            print("BROWSER FAILED TO RUN:", repr(res)[:300])
            broken += 1
            continue
        who, steps, problems, gone = res
        print(f"\n{who}: {sum(s[1] for s in steps)}/{len(steps)} steps passed, account deleted: {gone}")
        for name, ok, secs, why in steps:
            print(f"  {'PASS' if ok else 'FAIL'}  {name:22}{secs:6.1f}s  {why}")
        before = problems[:problems.index("(offline test ends)")] if "(offline test ends)" in problems else problems
        for text in dict.fromkeys(before):
            serious = text.startswith(("page error", "HTTP 5"))
            broken += serious
            print("  FAIL " if serious else "   note:", text)
        good, total, broken = good + sum(s[1] for s in steps), total + len(steps), broken + (not gone)
    print("screenshots of any failures:", SHOTS)
    print(f"browsers: {good} of {total} steps passed" + (f", {broken} other problems" if broken else ""))
    return total > 0 and good == total and not broken


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
