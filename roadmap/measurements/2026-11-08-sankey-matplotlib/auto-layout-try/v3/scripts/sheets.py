"""Write v2/contact_sheet.png (all week figures, at most 7000 px on its longer side) and the comparisons:
v2/comparisons/<stem>.png (automatic full year | hand layout) and v2/comparisons_pins/<stem>.png (pinned | hand layout)."""
import os
from PIL import Image, ImageDraw, ImageFont
v2 = "WORK_DIR/sankey-auto-try/v3"
proto = "WORK_DIR/sankey-matplotlib-proto/figures"
font = ImageFont.truetype("DejaVuSans-Bold.ttf", 26)
files = sorted(f for f in os.listdir(f"{v2}/figures") if f.endswith(".png"))
cols, cell_w = 6, 1100
thumbs = []
for f in files:
    im = Image.open(f"{v2}/figures/{f}").convert("RGB"); im.thumbnail((cell_w, 900)); thumbs.append((f[:-4], im))
cell_h = max(t.height for _, t in thumbs) + 40
rows = (len(thumbs) + cols - 1) // cols
sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), "white"); draw = ImageDraw.Draw(sheet)
for k, (name, im) in enumerate(thumbs):
    x, y = (k % cols) * cell_w, (k // cols) * cell_h
    draw.text((x + 10, y + 6), name, fill="black", font=font); sheet.paste(im, (x, y + 40))
    draw.rectangle([x, y, x + cell_w - 1, y + cell_h - 1], outline="#cccccc", width=2)
sheet.thumbnail((7000, 7000)); sheet.save(f"{v2}/contact_sheet.png"); print("sheet", sheet.size)
for left_dir, out_dir, left_title in (("figures_year", "comparisons", "automatic layout, matplotlib.sankey (full year)"), ("figures_pins", "comparisons_pins", "hand layout as pin file, this renderer (full year)")):
    os.makedirs(f"{v2}/{out_dir}", exist_ok=True)
    for f in sorted(os.listdir(f"{v2}/{left_dir}")):
        if not f.endswith(".png") or not os.path.exists(f"{proto}/{f}"):
            continue
        a = Image.open(f"{v2}/{left_dir}/{f}").convert("RGB"); b = Image.open(f"{proto}/{f}").convert("RGB")
        w = 2000
        a.thumbnail((w, 10000)); b.thumbnail((w, 10000))
        out = Image.new("RGB", (2 * w + 30, max(a.height, b.height) + 60), "white"); d = ImageDraw.Draw(out)
        d.text((10, 10), left_title, fill="black", font=font); d.text((w + 40, 10), "hand layout (prototype figure)", fill="black", font=font)
        out.paste(a, (0, 60)); out.paste(b, (w + 30, 60)); out.save(f"{v2}/{out_dir}/{f}")
print("comparisons done")
