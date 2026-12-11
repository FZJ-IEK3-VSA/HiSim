"""Write figures/contact_sheet.png (all figures in a grid with their names) and index.html (the figures, linked relatively)."""
import glob, html, os
from PIL import Image, ImageDraw, ImageFont
os.chdir("WORK_DIR/sankey-matplotlib-proto")
files = sorted(f for f in glob.glob("figures/*.png") if not f.endswith("contact_sheet.png"))
cols, cell_w = 3, 1400
thumbs = []
for f in files:
    im = Image.open(f).convert("RGB")
    im.thumbnail((cell_w, 10000))
    thumbs.append((os.path.basename(f)[:-4], im))
cell_h = max(t.height for _, t in thumbs) + 50
rows = (len(thumbs) + cols - 1) // cols
sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), "white")
draw = ImageDraw.Draw(sheet)
try:
    font = ImageFont.truetype("DejaVuSans-Bold.ttf", 30)
except OSError:
    font = ImageFont.load_default()
for k, (name, im) in enumerate(thumbs):
    x, y = (k % cols) * cell_w, (k // cols) * cell_h
    draw.text((x + 20, y + 8), name, fill="black", font=font)
    sheet.paste(im, (x, y + 50))
    draw.rectangle([x, y, x + cell_w - 1, y + cell_h - 1], outline="#cccccc", width=2)
sheet.save("figures/contact_sheet.png")
cards = "\n".join(
    f'<section id="{n}"><h2>{html.escape(n)}</h2><a href="figures/{n}.png"><img src="figures/{n}.png" alt="{html.escape(n)}" loading="lazy"></a>'
    f'<p><a href="figures/{n}.pdf">PDF</a> · <a href="figures/{n}.svg">SVG</a> · <a href="layouts/{n}.yaml">layout</a></p></section>' for n, _ in thumbs)
toc = " · ".join(f'<a href="#{n}">{html.escape(n.replace("household_", "").replace("_building_sizer", ""))}</a>' for n, _ in thumbs)
open("index.html", "w").write(f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Building-sizer Sankeys</title><style>
body{{font-family:system-ui,sans-serif;margin:0 auto;max-width:1600px;padding:16px;background:#fff;color:#1a1a1a}}
nav{{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:1px solid #ddd;font-size:14px;line-height:1.8}}
section{{margin:28px 0}} h2{{font-size:18px;margin:0 0 8px}} img{{width:100%;height:auto;border:1px solid #ddd}} p{{font-size:13px;color:#555}}
</style></head><body><h1>Building-sizer energy systems: matplotlib Sankeys (hand layouts)</h1>
<p>Full year 2021 at 900 s on origin/main a6654a818; one layout per system in <code>layouts/</code>; see README.md. Click a picture for full size. Round 2 (owner review): PV drawn as its own element, second inputs joined cleanly, 2 px minimum band width (†), node metrics, run results in the caption, the undeclared gap as an error marker. The round-1 figures are in <a href="figures/round1/">figures/round1/</a>.</p>
<nav>{toc}</nav>
{cards}
</body></html>""")
print(len(thumbs), "figures;", sheet.size)
