#!/usr/bin/env python3
"""Fetch the three display fonts from Fontshare, their official source.

  python3 get_fonts.py

Their licence allows using them on your own site but not passing the files on, so they are
not in the repository. Without them the site still works, with plainer headings.
The landing-page font, Dirtyline 36 (dirtylinestudio.com), has to be added by hand:
static/fonts/Dirtyline36Daysoftype2022.woff2
"""
import re
import urllib.request
from pathlib import Path

FONTS = Path(__file__).resolve().parent / "static" / "fonts"
WANT = {"Panchang-Variable": "panchang@1", "Chubbo-Variable": "chubbo@1", "Gambarino-Regular": "gambarino@400"}


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


for name, family in WANT.items():
    out = FONTS / f"{name}.woff2"
    if out.exists():
        print("have    ", out.name)
        continue
    css = get(f"https://api.fontshare.com/v2/css?f[]={family}&display=swap").decode()
    url = re.search(r"url\(['\"]?((?:https:)?//cdn\.fontshare\.com/[^)'\"]+\.woff2)", css)
    data = get("https:" + url[1].removeprefix("https:")) if url else b""
    if data[:4] != b"wOF2":
        raise SystemExit(f"Could not get {name}. Download it from https://www.fontshare.com")
    out.write_bytes(data)
    print("fetched ", out.name)
