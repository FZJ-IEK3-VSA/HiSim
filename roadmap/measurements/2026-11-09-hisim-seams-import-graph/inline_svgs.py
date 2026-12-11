#!/usr/bin/env python3
"""Inline the two layer-map SVGs into roadmap/hisim_seams_spec.html (idempotent: replaces the diagram divs' content)."""
import re, sys
from pathlib import Path
here = Path(__file__).resolve().parent
html_path = Path(sys.argv[1])
text = html_path.read_text(encoding="utf-8")
for div_id, stem in (("svg-current", "current_layer_map"), ("svg-proposed", "proposed_layer_map")):
    svg = (here / f"{stem}.svg").read_text(encoding="utf-8")
    svg = re.sub(r'\s+width="\d+" height="\d+"', "", svg, count=1)  # scale with the page; the viewBox keeps the aspect
    pattern = re.compile(rf'(<div class="diagram" id="{div_id}">).*?(</div>)', re.S)
    assert pattern.search(text), div_id
    text = pattern.sub(lambda m: m.group(1) + "\n" + svg + "\n" + m.group(2), text, count=1)
html_path.write_text(text, encoding="utf-8")
print("inlined", html_path, len(text), "bytes")
