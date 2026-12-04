"""Restore typography, announcement styling and navigation on the static archive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from os.path import relpath
from pathlib import Path
import re
from time import sleep
from urllib.parse import quote
from urllib.request import urlopen

from lxml import etree, html


FONT_SOURCE = "https://raw.githubusercontent.com/google/fonts/main/ofl/"
FONT_ASSETS = {
    "oswald.ttf": "oswald/Oswald[wght].ttf",
    "oswald-OFL.txt": "oswald/OFL.txt",
    "source-serif-4.ttf": "sourceserif4/SourceSerif4[opsz,wght].ttf",
    "source-serif-4-italic.ttf": "sourceserif4/SourceSerif4-Italic[opsz,wght].ttf",
    "source-serif-4-OFL.txt": "sourceserif4/OFL.txt",
}
FONT_NAMES = {
    "trump-gothic-pro": '"Oswald", "Arial Narrow", sans-serif',
    "ff-meta-serif-web-pro": '"Source Serif 4", Georgia, serif',
}
GALLERY_MARKER = "/* The archive serves the gallery markup directly"
POLISH_MARKER = "/* Cycling Cicerone archive typography and navigation */"
POLISH_CSS = POLISH_MARKER + """
@font-face {
  font-family: "Oswald"; src: url("assets/fonts/oswald.ttf") format("truetype");
  font-style: normal; font-weight: 200 700; font-display: swap;
}
@font-face {
  font-family: "Source Serif 4"; src: url("assets/fonts/source-serif-4.ttf") format("truetype");
  font-style: normal; font-weight: 200 900; font-display: swap;
}
@font-face {
  font-family: "Source Serif 4"; src: url("assets/fonts/source-serif-4-italic.ttf") format("truetype");
  font-style: italic; font-weight: 200 900; font-display: swap;
}
.Archive-note {
  justify-content: center; text-align: center; background: #1d1d1d; color: #fff;
  font: 500 .875rem/1.5 Heebo, Arial, sans-serif; min-height: 36px;
  padding: .45rem 1rem; box-sizing: border-box;
}
.Archive-note a { color: inherit; text-decoration: underline; text-underline-offset: .2em; }
.Archive-nav {
  background: #211d0e;
  gap: .5rem clamp(.65rem, 2vw, 1.5rem);
  font: 500 .8125rem/1.45 Heebo, Arial, sans-serif;
  letter-spacing: .10em; text-transform: uppercase;
}
.Archive-nav a { text-decoration: none; }
.Archive-nav a:hover, .Archive-nav [aria-current="page"] { color: #faa81a; }
.Archive-nav a:focus-visible, .Archive-note a:focus-visible { outline: 2px solid #faa81a; outline-offset: 4px; }
.Archive-inline-search { position: relative; }
.Archive-inline-search .search-input { padding-right: 6.5rem; }
.Archive-inline-search button {
  position: absolute; inset: .4rem .4rem .4rem auto; padding: 0 .8rem;
  border: 1px solid #5a5648; border-radius: 2px;
  background: #211d0e; color: #fff; font: 500 .875rem/1.2 Heebo, Arial, sans-serif;
  cursor: pointer;
}
"""


def install_font(folder, item):
    name, upstream = item
    local = folder / name
    if local.exists():
        return
    url = FONT_SOURCE + quote(upstream, safe="/")
    for delay in (0, 3, 8):
        if delay:
            sleep(delay)
        try:
            with urlopen(url, timeout=20) as response:
                data = response.read(2_000_000)
            if not data or (name.endswith(".ttf") and data[:4] != b"\0\1\0\0"):
                raise ValueError(f"Invalid font file: {name}")
            if name.endswith(".txt") and b"SIL OPEN FONT LICENSE" not in data:
                raise ValueError(f"Font license file was missing: {name}")
            local.write_bytes(data)
            return
        except OSError:
            if delay == 8:
                raise


def replace_font_names(css):
    for original, substitute in FONT_NAMES.items():
        pattern = rf"(?i)(font-family\s*:\s*)['\"]?{re.escape(original)}['\"]?(?=\s*[;!}}])"
        css = re.sub(pattern, lambda match: match[1] + substitute, css)
    return css


def relative(root, page, route):
    return Path(relpath(root / route, start=page.parent)).as_posix()


def update_navigation(doc, root, page):
    navs = doc.xpath('//nav[@class="Archive-nav"]')
    if not navs:
        return
    nav = navs[0]
    for note in doc.xpath('//p[@class="Archive-note"]'):
        note.drop_tree()
    note = html.Element("p", {"class": "Archive-note"})
    note.text = "Cycling Cicerone is now a read-only archive. "
    link = etree.SubElement(note, "a", href=relative(root, page, "archived-services/index.html"))
    link.text = "About tastings and shop orders"
    nav.addprevious(note)

    brand = nav.xpath('./a[@class="Archive-brand"]')[0]
    for item in list(nav):
        if item is not brand:
            nav.remove(item)
    for label, target in (
        ("Home", "index.html"), ("Podcast", "podcast/index.html"),
        ("Blog", "blog/index.html"), ("Virtual Tastings", "virtual-beer-tastings/index.html"),
        ("Search", "search/index.html"),
    ):
        link = etree.SubElement(nav, "a", href=relative(root, page, target))
        if page == root / target:
            link.set("aria-current", "page")
        link.text = label


def repair_search(doc, root, page):
    count = 0
    for search in doc.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," sqs-search-wrapper ")]'):
        fields = search.xpath('.//input[@type="search"]')
        if not fields:
            continue
        field = fields[0]
        field.set("name", "q")
        container = field.getparent()
        if container.tag == "form":
            continue
        container.tag = "form"
        container.set("class", container.get("class", "") + " Archive-inline-search")
        container.set("action", relative(root, page, "search/index.html"))
        container.set("method", "get")
        container.set("role", "search")
        etree.SubElement(container, "button", type="submit").text = "Search"
        count += 1
    return count


def main(site, gallery_css):
    font_dir = site / "assets" / "fonts"
    font_dir.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda item: install_font(font_dir, item), FONT_ASSETS.items()))
    for asset in (site / "assets").glob("*.css"):
        before = asset.read_text(encoding="utf-8")
        after = replace_font_names(before)
        if before != after:
            asset.write_text(after, encoding="utf-8")
    stylesheet = site / "archive.css"
    base_css = stylesheet.read_text(encoding="utf-8").split(GALLERY_MARKER, 1)[0].split(POLISH_MARKER, 1)[0]
    stylesheet.write_text(base_css.rstrip() + "\n\n" + gallery_css.read_text(encoding="utf-8").rstrip()
                          + "\n\n" + POLISH_CSS.lstrip(), encoding="utf-8")
    pages = search_boxes = repaired = 0
    for page in site.rglob("*.html"):
        doc = html.document_fromstring(page.read_bytes(), parser=html.HTMLParser(encoding="utf-8"))
        update_navigation(doc, site, page)
        search_boxes += repair_search(doc, site, page)
        for link in doc.xpath('//a[@href="https://www.cyclingcicerone.com/tours"]'):
            link.set("href", relative(site, page, "brew-trails/index.html"))
            link.text = "Browse Bike and Brew Routes"
            repaired += 1
        for link in doc.xpath('//a[@href="#" and normalize-space()="Download it now"]'):
            downloads = doc.xpath('//a[contains(@data-cke-saved-href, "Playtest-and-Proof-Read-AMMAIB.zip")]/@href')
            if downloads:
                link.set("href", downloads[0])
                repaired += 1
        for unused in doc.xpath('//a[@href="#" and contains(@class,"Share-buttons-item--like")]'):
            unused.drop_tree()
        if page == site / "index.html":
            for booking in doc.xpath('//section[.//h3[@id="book-your-virtual-tasting"]]'):
                if " ".join(booking.text_content().split()) == "Book your Virtual Tasting":
                    booking.drop_tree()
        for style in doc.xpath('//style'):
            if style.text:
                style.text = replace_font_names(style.text)
        page.write_text("<!doctype html>\n" + html.tostring(doc, encoding="unicode"), encoding="utf-8")
        pages += 1
    print(f"Polished {pages} pages, activated {search_boxes} search boxes and repaired {repaired} legacy links.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("site", type=Path)
    cli.add_argument("gallery_css", type=Path)
    args = cli.parse_args()
    main(args.site.resolve(), args.gallery_css)
