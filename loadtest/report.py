"""Makes the one-page PDF summary of the load tests. Usage: python report.py"""
from fpdf import FPDF
from fpdf.enums import XPos, YPos

FINAL = ("80 real browsers using every feature", "10 min, 2,661 steps", "99% passed, two checks weak")
VERDICT = "StuddyBuddy can comfortably run a lesson of 30 students. It ran a 20-minute lesson with twice that number without a single failure. With 80 browsers at once the site stayed up, and 99% of steps passed, though two of the checks were weak."

TESTS = [
    ("30 students clicking at the same instant", "1,281 requests", "No failures"),
    ("60 students working at their own pace", "20 min, 4,930 requests", "No failures"),
    ("Non-stop AI use while 60 students worked", "7 min, 1,679 AI requests", "No failures in normal use"),
    ("Uploads: PDFs, photos, scans, 1 KB to 10 MB", "912 files", "All accepted"),
    ("Attacks: forged logins, SQL injection, others' notes", "1,722 attempts", "None got in"),
    ("Files of 12 to 99 MB, handwritten and typed", "31 files", "Photos to 25 MB, PDFs to 40 MB"),
    ("Several devices, deleting things while in use", "8,343 requests", "One small bug, no data lost"),
    FINAL,
]
LIMITS = [
    ("Students", "60 for a full lesson, with typical AI answers in 1 to 2 seconds. 80 for 10 minutes"),
    ("Everyone signing up at once", "30 at the same instant. The last one waits about 2.5 seconds"),
    ("AI requests", "About 240 a minute. A class of 30 asking once a minute needs 30"),
    ("Notes of up to 40 pages", "AI answers in about 2 seconds"),
    ("Notes of 200 pages", "Unreliable. Answers usually take 7 to 16 seconds, and sometimes fail after 2 to 3 minutes"),
    ("Files", "Photos up to 25 MB, and PDFs up to 40 MB, typed or handwritten. A 40 MB handwritten scan takes about 80 seconds. Five files are processed at a time and the rest queue"),
]
WEAK = [
    "If the connection drops for a moment, a student can be left on a login form, an empty flashcard page or a button that does nothing, with no message. Refreshing fixes it, though a student who was logging in has to do that again.",
    "On slow Wi-Fi the app takes about 20 seconds to open.",
    "A photo of 30 MB or more is refused with a message that blames the photo, not its size. Large uploads can also hold everyone up for a few seconds, 7 at worst.",
    "If the backend crashes it has to be restarted by hand. It never crashed during testing. After any restart, pages already open use a blank placeholder in place of the student's notes, so answers are wrong and card progress is not saved until they refresh and pick their notes again.",
    "Many people logging in at the same moment holds everyone up for 2 to 3 seconds with 30 people, and about 5 with 80.",
    "Asking for a new flashcard deck while deleting that note gives an error. Trying again on another note works.",
]
STOPPED = "This test was run twice. The first run stopped itself after 5 minutes because new pages stopped loading for about a minute. The site recovered without a restart. The cause was not confirmed, but the second run went through the same moment without a problem.\n\nThe second run lasted the full 10 minutes and the site passed all 265 health checks. 26 of 2,661 steps failed. Everything points to the test computer, whose network connection kept switching, and not the site: only Chrome was affected, and separate checks of the site made every few seconds never failed. It did show how the app behaves when a connection drops, which is the first weak spot below.\n\nTwo checks in this test were weak. The Copy for Quizlet check passed even if nothing was copied, and the practice question check would have accepted an error message as feedback. This test does not prove that those two worked in the browser."
UNTESTED = "The school's own Wi-Fi, real phones and iPads, more than 80 students, and a real Google outage. The server's processor and memory were not measured directly."

AMBER = (166, 84, 20)
INK, SOFT, GREEN, LINE, BAND = (31, 42, 46), (74, 90, 95), (31, 95, 91), (221, 213, 200), (244, 241, 234)


def build(path):
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(False)
    pdf.set_margins(16, 13, 16)
    pdf.add_page()
    wide = pdf.epw

    def text(size, body, style="", colour=INK, height=4.6, gap=0):
        pdf.set_font("Helvetica", style, size)
        pdf.set_text_color(*colour)
        pdf.multi_cell(wide, height, body, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(gap)

    def heading(body):
        pdf.ln(2.6)
        text(11.5, body, "B", GREEN, 5.5, 0.8)

    def table(rows, widths, head=None):
        pdf.set_draw_color(*LINE)
        for i, row in enumerate(([head] if head else []) + rows):
            top = head and i == 0
            cells = []
            for k, (cell, w) in enumerate(zip(row, widths)):
                pdf.set_font("Helvetica", "B" if top or (k == 0 and not head) or (head and k == len(row) - 1) else "", 8.8)
                cells.append(pdf.multi_cell(w - 3, 4.2, cell, dry_run=True, output="LINES"))
            tall = max(map(len, cells)) * 4.2 + 2.2
            x, y = pdf.l_margin, pdf.get_y()
            if top:
                pdf.set_fill_color(*BAND)
                pdf.rect(x, y, wide, tall, "F")
            for k, (cell, w) in enumerate(zip(row, widths)):
                pdf.set_font("Helvetica", "B" if top or (k == 0 and not head) or (head and k == len(row) - 1) else "", 8.8)
                pdf.set_text_color(*(SOFT if top else AMBER if row is FINAL and k == 2 else GREEN if head and k == len(row) - 1 else INK))
                pdf.set_xy(x + 1.5, y + 1.1)
                pdf.multi_cell(w - 3, 4.2, cell)
                x += w
            pdf.line(pdf.l_margin, y + tall, pdf.l_margin + wide, y + tall)
            pdf.set_xy(pdf.l_margin, y + tall)

    text(19, "StuddyBuddy load test", "B", INK, 8)
    text(9, "Live site, studdybuddy.pratyushbindal.com. Tested 22 to 24 December 2026.", "", SOFT, 4.6, 2)
    y = pdf.get_y()
    pdf.set_font("Helvetica", "B", 10.5)
    lines = pdf.multi_cell(wide - 8, 5.2, VERDICT, dry_run=True, output="LINES")
    pdf.set_fill_color(*GREEN)
    pdf.rect(pdf.l_margin, y, wide, len(lines) * 5.2 + 5, "F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_xy(pdf.l_margin + 4, y + 2.5)
    pdf.multi_cell(wide - 8, 5.2, VERDICT)
    pdf.set_xy(pdf.l_margin, y + len(lines) * 5.2 + 5)

    heading("What was tested")
    table(TESTS, (84, 44, wide - 128), ("Test", "Size", "Outcome"))
    pdf.ln(1.2)
    text(8.8, "No student ever saw another student's notes, in any test.", "B")
    heading("The 80-browser test")
    text(8.8, STOPPED, height=4.3)
    heading("What it can handle")
    table(LIMITS, (50, wide - 50))
    heading("Known weak spots")
    for item in WEAK:
        pdf.set_font("Helvetica", "", 8.8)
        pdf.set_text_color(*INK)
        pdf.cell(4, 4.3, "-")
        pdf.multi_cell(wide - 4, 4.3, item, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(0.5)
    heading("Not tested")
    text(8.8, UNTESTED, height=4.3)
    assert pdf.page == 1 and pdf.get_y() < 288, f"runs off the page at {pdf.get_y():.0f} mm"
    pdf.output(path)
    print(path, f"ends at {pdf.get_y():.0f} of 297 mm")


if __name__ == "__main__":
    build("../StuddyBuddy load test report.pdf")
