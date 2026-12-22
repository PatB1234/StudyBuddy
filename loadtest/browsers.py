"""Five real browsers do the full student journey at once on the live site: Chrome, Safari's engine and Firefox.

Usage: PLAYWRIGHT_BROWSERS_PATH=.browsers python browsers.py
"""
import asyncio
import os
import secrets
import time

from playwright.async_api import async_playwright, expect

import make_files as mf

SITE = os.getenv("SITE", "https://studdybuddy.pratyushbindal.com")
RUN = "ui-" + secrets.token_hex(3)
SHOTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", RUN)
WHO = [("chromium", "laptop", 1366, 768), ("webkit", "phone", 390, 844), ("webkit", "tablet", 820, 1180), ("firefox", "laptop", 1366, 768), ("chromium", "phone", 412, 915)]


async def student(p, i, engine, device, w, h):
    who, marker, steps, problems = f"{engine} {device}", mf.marker(i), [], []
    browser = await getattr(p, engine).launch()
    ctx = await browser.new_context(viewport={"width": w, "height": h}, has_touch=device != "laptop", accept_downloads=True)
    page = await ctx.new_page()
    page.set_default_timeout(60000)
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
        await expect(page.locator(".markdown-output").first).to_contain_text("hotosynth", timeout=60000)

    async def pdf():
        async with page.expect_download() as d:
            await page.locator("#downloadSummary").click()
        assert (await d.value).suggested_filename.endswith(".pdf")

    async def cards():
        await page.goto(SITE + "/flashcards")
        await page.wait_for_timeout(1200)
        await no_tour()
        await expect(page.locator("#nextCard")).to_be_enabled(timeout=60000)
        await page.locator("#flashcard").click()
        await page.locator("#nextCard").click()

    async def question():
        await page.goto(SITE + "/question-answer")
        await page.wait_for_timeout(1200)
        await no_tour()
        await expect(page.locator("#submitAnswer")).to_be_enabled(timeout=60000)
        await page.locator("textarea").fill("Plants use light to make glucose.")
        await page.locator("#submitAnswer").click()
        await expect(page.locator("#answerFeedback")).not_to_be_empty(timeout=60000)

    async def ask():
        await page.goto(SITE + "/custom-prompt")
        await page.wait_for_timeout(1200)
        await no_tour()
        await page.locator("textarea").fill("What is the reference code for these notes? Quote it exactly.")
        await page.locator("#promptSubmit").click()
        await expect(page.locator(".markdown-output").last).to_contain_text(marker, timeout=60000)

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

    for name, work in (("front page", front), ("create account", signup), ("upload notes", upload), ("summary", summary), ("summary PDF", pdf), ("flashcards", cards),
                       ("question and answer", question), ("ask your notes", ask), ("refresh", refresh), ("offline message", offline), ("back online", back_online)):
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
    for res in out:
        if isinstance(res, Exception):
            print("BROWSER FAILED TO RUN:", repr(res)[:300])
            continue
        who, steps, problems, gone = res
        print(f"\n{who}: {sum(s[1] for s in steps)}/{len(steps)} steps passed, account deleted: {gone}")
        for name, ok, secs, why in steps:
            print(f"  {'PASS' if ok else 'FAIL'}  {name:22}{secs:6.1f}s  {why}")
        before = problems[:problems.index("(offline test ends)")] if "(offline test ends)" in problems else problems
        for text in dict.fromkeys(before):
            print("   note:", text)
    print("screenshots of any failures:", SHOTS)


asyncio.run(main())
