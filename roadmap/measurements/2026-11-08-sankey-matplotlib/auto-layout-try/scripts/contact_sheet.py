"""Write contact_sheet.png (all week figures) and the 12 side-by-side comparisons (automatic full year | hand layout)."""
import os, sys
from PIL import Image, ImageDraw, ImageFont
root = "WORK_DIR/sankey-auto-try"
proto = "WORK_DIR/sankey-matplotlib-proto/figures"
try:
    font = ImageFont.truetype("DejaVuSans-Bold.ttf", 28)
except OSError:
    font = ImageFont.load_default()
files = sorted(f for f in os.listdir(f"{root}/figures") if f.endswith(".png"))
cols, cell_w = 4, 1100
thumbs = []
for f in files:
    im = Image.open(f"{root}/figures/{f}").convert("RGB"); im.thumbnail((cell_w, 10000)); thumbs.append((f[:-4], im))
cell_h = max(t.height for _, t in thumbs) + 46
rows = (len(thumbs) + cols - 1) // cols
sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), "white"); draw = ImageDraw.Draw(sheet)
for k, (name, im) in enumerate(thumbs):
    x, y = (k % cols) * cell_w, (k // cols) * cell_h
    draw.text((x + 12, y + 6), name, fill="black", font=font); sheet.paste(im, (x, y + 46))
    draw.rectangle([x, y, x + cell_w - 1, y + cell_h - 1], outline="#cccccc", width=2)
sheet.save(f"{root}/contact_sheet.png"); print("sheet", sheet.size)
os.makedirs(f"{root}/comparisons", exist_ok=True)
for f in sorted(os.listdir(f"{root}/figures_year")):
    if not f.endswith(".png") or not os.path.exists(f"{proto}/{f}"):
        continue
    a = Image.open(f"{root}/figures_year/{f}").convert("RGB"); b = Image.open(f"{proto}/{f}").convert("RGB")
    w = 1800
    a.thumbnail((w, 10000)); b.thumbnail((w, 10000))
    out = Image.new("RGB", (2 * w + 30, max(a.height, b.height) + 60), "white"); d = ImageDraw.Draw(out)
    d.text((10, 10), "automatic layout (full year)", fill="black", font=font); d.text((w + 40, 10), "hand layout (prototype)", fill="black", font=font)
    out.paste(a, (0, 60)); out.paste(b, (w + 30, 60)); out.save(f"{root}/comparisons/{f}")
print("comparisons done")
