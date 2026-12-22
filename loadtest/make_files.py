"""Makes the notes every simulated student uploads. Each file carries that student's own marker."""
import io
import os
import random

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SUP = "/System/Library/Fonts/Supplemental/"
WORDS = ("ZEBRA MANGO TIGER VIOLIN COMET PEPPER ANCHOR FALCON CACTUS LEMON ROCKET WALRUS SADDLE IGLOO TULIP "
         "BANJO OTTER PLANET QUARTZ RIBBON SPIDER TROPHY UMPIRE VELVET WAFFLE YOGURT ACORN BEACON CANDLE DOLPHIN "
         "EMBER FIDDLE GARLIC HAMMER INSECT JACKET KETTLE LADDER MAGNET NAPKIN OYSTER PARROT QUIVER RADISH SALMON "
         "TEAPOT UNICORN VIKING WIZARD YACHT ZIPPER ALMOND BISCUIT CAMEL DAGGER EAGLE FERRY GOBLET HELMET ISLAND").split()

TEXT = """Photosynthesis. The reference code for these notes is {marker}.

Photosynthesis is how plants turn light energy into chemical energy. It happens in the chloroplasts, which contain the green pigment chlorophyll.
Word equation: carbon dioxide + water -> glucose + oxygen, using light energy.
Light-dependent reactions happen in the thylakoid membranes. Light splits water, releasing oxygen and making ATP and NADPH.
The Calvin cycle happens in the stroma. It uses ATP and NADPH to fix carbon dioxide into glucose. The enzyme RuBisCO catalyses the first step.
Limiting factors are light intensity, carbon dioxide concentration and temperature.
Glucose is used for respiration, starch, cellulose and amino acids."""


def marker(n):
    return f"MARKER-{n:02d}-{WORDS[n % len(WORDS)]}"


def typed_pdf(n, pages=1):
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for p in range(pages):
        pdf.add_page()
        pdf.multi_cell(0, 7, TEXT.format(marker=marker(n)) + f"\n\nPage {p + 1} of {pages}.")
    return bytes(pdf.output())


LINES = {
    "english": ("Bradley Hand Bold.ttf", ["Photosynthesis - Biology notes", "Plants turn light energy into chemical", "energy. It happens in the chloroplasts,",
                                          "which hold the green pigment chlorophyll.", "carbon dioxide + water ->", "glucose + oxygen"]),
    "hindi": ("ITFDevanagari.ttc", ["प्रकाश संश्लेषण", "पौधे सूर्य के प्रकाश से भोजन बनाते हैं।", "यह क्लोरोप्लास्ट में होता है।",
                                    "कार्बन डाइऑक्साइड और पानी से", "ग्लूकोज और ऑक्सीजन बनते हैं।"]),
    "arabic": ("Baghdad.ttc", ["التمثيل الضوئي", "تصنع النباتات غذاءها من ضوء الشمس.", "يحدث في البلاستيدات الخضراء.", "ثاني أكسيد الكربون والماء", "ينتجان الجلوكوز والأكسجين."]),
    "blank": ("Bradley Hand Bold.ttf", []),
}


def page(kind, n):
    """Lined paper with uneven writing, tilted and slightly blurred like a phone photo."""
    font_file, lines = LINES[kind]
    rnd = random.Random(f"{kind}{n}")
    w, h = 1400, 1800
    img = Image.new("RGB", (w, h), (246, 243, 232))
    d = ImageDraw.Draw(img)
    for y in range(180, h, 90):
        d.line([(60, y), (w - 60, y)], fill=(170, 195, 225), width=2)
    font = ImageFont.truetype(SUP + font_file, 64)
    kw = {"direction": "rtl", "language": "ar"} if kind == "arabic" else {}
    y = 120
    for line in lines + ([marker(n)] if kind == "english" else []):
        x = w - 120 - d.textlength(line, font=font, **kw) if kw else 180 + rnd.randint(-8, 8)
        d.text((x, y + rnd.randint(-6, 6)), line, font=font, fill=(25, 35, 90), **kw)
        y += 180
    img = img.rotate(rnd.uniform(-2.5, 2.5), expand=True, fillcolor=(90, 90, 90))
    return img.filter(ImageFilter.GaussianBlur(0.8))


def photo(kind, n, fmt="JPEG"):
    out = io.BytesIO()
    if fmt == "PDF":
        page(kind, n).save(out, "PDF", save_all=True, append_images=[page(kind, n)], resolution=150)
    else:
        page(kind, n).save(out, fmt, quality=82)
    return out.getvalue()


if __name__ == "__main__":
    os.makedirs("files", exist_ok=True)
    for name, data in {"typed.pdf": typed_pdf(7), "long.pdf": typed_pdf(7, 40), "english.jpg": photo("english", 7), "scan.pdf": photo("english", 7, "PDF"),
                       "hindi.jpg": photo("hindi", 7), "arabic.jpg": photo("arabic", 7), "blank.jpg": photo("blank", 7)}.items():
        with open(f"files/{name}", "wb") as f:
            f.write(data)
        print(name, len(data) // 1024, "KB")
