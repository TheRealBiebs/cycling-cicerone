"""Rebuild and verify the read-only Cycling Cicerone archive for GitHub Pages."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from html import escape, unescape
import json
import os
from pathlib import Path, PurePosixPath
from posixpath import relpath
import re
import shutil
import subprocess
import sys
from time import sleep
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

from lxml import etree, html

WORK = Path(__file__).resolve().parent / ".archive-build"
CACHE = WORK / "pages"
AUDIO = WORK / "audio-cache"
ENCODER = "ffmpeg"

OUT = WORK / "pages-release"
ASSETS = WORK / "asset-cache"
PRIMARY = {"www.cyclingcicerone.com", "cyclingcicerone.com"}
CDN = {"images.squarespace-cdn.com", "file.squarespace-cdn.com",
       "static1.squarespace.com", "static.squarespace.com",
       "assets.squarespace.com", "definitions.sqspcdn.com",
       "images.squarespace.com", "cdn.sqspcdn.com"}
COMMERCIAL = {"online-tasting-payment", "tasting-products", "beer-tastings",
              "shop", "cart", "checkout", "account", "config"}
CSS_URL = re.compile(r"""url\(\s*(['"]?)([^)'"]+)\1\s*\)""", re.I)
MEDIA_EXT = {".jpg", ".jpeg", ".png", ".svg", ".gif", ".webp", ".ico", ".avif",
             ".mp3", ".m4a", ".wav", ".ogg", ".mp4", ".pdf", ".gpx", ".zip",
             ".woff", ".woff2", ".ttf", ".css"}
LARGE = {".mp3", ".m4a", ".wav", ".ogg", ".mp4"}
ALIASES = {"/bloghome": "/blog", "/brewery": "/brewery-1", "/brewtrails": "/brew-trails",
           "/virtualtastings": "/virtual-beer-tastings", "/welcome-home": "/"}
MYSTERY_SLIDES = {
    "5dzh1uprxq9c6b89wprs6eww0yuwaz": "58b765563e00be2a9a423864",
    "98vwfsp0tjcmfibz4po4bxfb3qrav0": "58b7655703596e78ac5fca4a",
    "byin9o3o4he2u5uuxi7oh2i5uwenuu": "58b7655729687f370ccd50ec",
    "kfx8gca65vm2mzzly7qoddlp0rr3v4": "58b76556c534a58cea04c11d",
    "ynj4pckfw49xoih4511bk6ms9g9rmr": "58b7655646c3c480fcc20557",
}
asset_paths = {}
missed_links = set()


def route(path):
    return "/" + unquote(path).strip("/")


def path_for(source_route):
    return source_route.strip("/") + "/index.html" if source_route != "/" else "index.html"


def safe_route(source_route):
    return not re.search(r'[<>:"\\|?*\x00-\x1f]', source_route) and all(
        segment not in {".", ".."} and not segment.endswith((" ", "."))
        for segment in source_route.strip("/").split("/")
    )


def href_for(target, current):
    return relpath(target, str(PurePosixPath(current).parent)).replace(" ", "%20").replace("#", "%23")


def eligible_asset(url):
    split = urlsplit(url)
    return split.hostname in CDN or (
        split.hostname in PRIMARY and (split.path.startswith(("/s/", "/assets/"))
                                       or PurePosixPath(split.path).suffix.lower() in MEDIA_EXT)
    )


def media_type(url):
    return PurePosixPath(urlsplit(url).path).suffix.lower()


def track_asset(value, base, photo=False, stylesheet=False):
    src = urljoin(base, unescape(value.strip()))
    if not eligible_asset(src):
        return src
    src = re.sub("^http:", "https:", src)
    ext = ".css" if stylesheet else media_type(src)
    if photo and urlsplit(src).hostname == "images.squarespace-cdn.com":
        src = src.split("?")[0] + "?format=1500w"
    if ext not in MEDIA_EXT:
        ext = ".jpg" if photo else ".bin"
    if src not in asset_paths:
        digest = hashlib.sha256(src.encode()).hexdigest()[:22]
        asset_paths[src] = f"assets/{digest}{ext}"
    return src


def css_assets(css, base, current, available):
    def rewrite(match):
        original = match[2].strip()
        if original.startswith(("data:", "#", "blob:")):
            return match[0]
        source = track_asset(original, base)
        if source in available:
            source = href_for(asset_paths[source], current)
        return f'url("{source}")'
    return CSS_URL.sub(rewrite, css)


def write(name, content):
    location = OUT / name
    location.parent.mkdir(parents=True, exist_ok=True)
    location.write_text(content, encoding="utf-8")


def read_doc(file):
    return html.document_fromstring((WORK / "pages" / file).read_bytes(),
                                    parser=html.HTMLParser(encoding="utf-8"))


def drop(node):
    if node.getparent() is not None:
        node.drop_tree()


def localize_link(raw, base, current, routes, available, element):
    if raw.startswith(("#", "mailto:", "tel:")):
        return raw
    absolute = urljoin(base, raw)
    target = urlsplit(absolute)
    if target.scheme not in {"https", "http"}:
        return None
    if eligible_asset(absolute):
        source = track_asset(absolute, base)
        return href_for(asset_paths[source], current) if source in available else source
    if target.hostname not in PRIMARY:
        return absolute
    target_route = route(target.path)
    if target_route.startswith("/future-mysteries/"):
        slide = MYSTERY_SLIDES.get(target_route.split("/")[-1])
        if slide and "/future-mysteries" in routes:
            return href_for(routes["/future-mysteries"], current) + "#" + slide
    target_route = ALIASES.get(target_route, target_route)
    if target_route.startswith("/blog/") and "/blog-posts/" + target_route[6:] in routes:
        target_route = "/blog-posts/" + target_route[6:]
    if target_route == "/https:/www.cyclingcicerone.com/virtual-beer-tastings":
        target_route = "/virtual-beer-tastings"
    first = target_route.strip("/").split("/")[0]
    if first in COMMERCIAL:
        return href_for("archived-services/index.html", current)
    if first == "search":
        return href_for("search/index.html", current) + ("?" + target.query if target.query else "")
    if "offset=" in target.query:
        return href_for("search/index.html", current)
    if target_route in routes:
        return href_for(routes[target_route], current) + ("#" + target.fragment if target.fragment else "")
    if "/tag/" in target_route or "/category/" in target_route or target_route.endswith("/tag"):
        return href_for("search/index.html", current)
    if element is not None and element.tag == "a":
        missed_links.add(absolute)
    return absolute


def clean(doc, source, current, routes, available):
    for node in doc.xpath("//script | //noscript | //base | //link[@rel='preconnect' or @rel='dns-prefetch' or @rel='alternate'] | //meta[@http-equiv]"):
        drop(node)
    for node in doc.xpath("//form | //*[contains(concat(' ',normalize-space(@class),' '),' sqs-block-newsletter ')] | //*[contains(@class,'sqs-add-to-cart') or contains(@class,'sqs-block-product')]"):
        if node.tag == "form" and "search" in node.get("action", "").lower():
            node.set("action", href_for("search/index.html", current))
            node.set("method", "get")
        else:
            drop(node)
    for node in doc.xpath("//*[@data-asset-url or @data-url]"):
        value = node.get("data-asset-url") or node.get("data-url")
        if value and media_type(value) in LARGE:
            src = track_asset(value, source)
            player = html.Element("audio", controls="", preload="none", src=src)
            player.set("aria-label", "Play episode")
            node.addnext(player)
            drop(node)
    for node in doc.xpath("//iframe"):
        raw = node.get("src") or node.get("data-src")
        absolute = urljoin(source, raw) if raw else ""
        hostname = urlsplit(absolute).hostname or ""
        embed_hosts = {"www.youtube.com", "www.youtube-nocookie.com", "player.vimeo.com",
                       "open.spotify.com", "www.google.com", "maps.google.com",
                       "strava.com", "www.strava.com", "w.soundcloud.com",
                       "embed.podcasts.apple.com", "www.relive.cc"}
        if hostname in embed_hosts:
            node.set("src", absolute)
            node.set("loading", "lazy")
        elif hostname:
            anchor = html.Element("a", href=absolute)
            anchor.text = node.get("title") or "Open embedded content"
            node.addnext(anchor)
            drop(node)
        else:
            drop(node)
    for node in doc.iter():
        if not isinstance(node.tag, str):
            continue
        if node.get("data-slide-id") in MYSTERY_SLIDES.values() and "slide" in node.classes:
            node.set("id", node.get("data-slide-id"))
        for attr in tuple(node.attrib):
            if attr.startswith("on") or attr in {"ping", "srcdoc", "integrity", "srcset", "data-srcset"}:
                del node.attrib[attr]
        if node.tag == "link":
            raw = node.get("href", "")
            relationship = node.get("rel", "")
            if relationship in {"stylesheet", "icon", "image_src"} and raw:
                src = track_asset(raw, source, stylesheet=relationship == "stylesheet")
                node.set("href", href_for(asset_paths[src], current) if src in available else src)
        if node.tag in {"img", "source", "video", "audio", "track"}:
            raw = node.get("data-src") or node.get("src") or node.get("data-image")
            if raw and not raw.startswith("data:"):
                src = track_asset(raw, source, photo=node.tag == "img")
                node.set("src", href_for(asset_paths[src], current) if src in available else src)
            if node.tag == "img":
                node.set("decoding", "async")
                if node.get("loading") is None and "branding" not in node.get("class", ""):
                    node.set("loading", "lazy")
                node.attrib.pop("data-load", None)
        if node.tag in {"a", "area"} and node.get("href"):
            result = localize_link(node.get("href"), source, current, routes, available, node)
            if result is None:
                node.attrib.pop("href", None)
            else:
                node.set("href", result)
        if node.tag == "use" and node.get("xlink:href", "").startswith("/assets/"):
            raw_path, _, fragment = node.get("xlink:href").partition("#")
            src = track_asset(raw_path, source)
            if src in available:
                node.set("xlink:href", href_for(asset_paths[src], current) + "#" + fragment)
        if node.get("style"):
            node.set("style", css_assets(node.get("style"), source, current, available))
        if node.tag == "style" and node.text:
            node.text = css_assets(node.text, source, current, available)
    head, body = doc.find("head"), doc.find("body")
    for name in ["enable-load-effects", "tweak-overlay-parallax-enabled",
                 "tweak-overlay-parallax-new-math"]:
        if name in body.classes:
            body.classes.remove(name)
    etree.SubElement(head, "link", rel="stylesheet", href=href_for("archive.css", current))
    logos = doc.xpath("//img[contains(@class, 'branding-logo')]/@src")
    brand = f'<img src="{escape(logos[0], quote=True)}" alt="Cycling Certified Cicerone">' if logos else "Home"
    nav = html.fragment_fromstring(
        '<nav class="Archive-nav" aria-label="Archive navigation">'
        f'<a class="Archive-brand" href="HOME">{brand}</a>'
        '<a href="BLOG">Blog</a><a href="POD">Podcast</a>'
        '<a href="SEARCH">Search the archive</a></nav>'
        .replace("HOME", href_for("index.html", current))
        .replace("BLOG", href_for(routes.get("/blog", "search/index.html"), current))
        .replace("POD", href_for(routes.get("/podcast", "search/index.html"), current))
        .replace("SEARCH", href_for("search/index.html", current)))
    body.insert(0, nav)
    if current == "index.html":
        for image in body.xpath(".//section[@id='hero']//img"):
            image.set("loading", "eager")
            image.set("fetchpriority", "high")
            if "header-image" in image.get("alt", ""):
                image.set("alt", "Beer is better with a bike. Cycling Certified Cicerone.")
        note = html.fragment_fromstring('<p class="Archive-note">This is the Cycling Cicerone archive. Tastings and shop orders are closed here.</p>')
        body.insert(1, note)


def download_asset(item):
    source, dest = item
    saved = ASSETS / PurePosixPath(dest).name
    if saved.exists():
        return source, saved, ""
    try:
        request = Request(source, headers={"User-Agent": "Mozilla/5.0 (site owner migration)"})
        with urlopen(request, timeout=22) as response:
            data = response.read(48_000_001)
            content_type = response.headers.get_content_type()
            if media_type(source) != ".html" and content_type == "text/html":
                raise ValueError("received HTML in place of asset")
            if len(data) > 48_000_000:
                raise ValueError("individual asset exceeds 48 MB")
        saved.write_bytes(data)
        return source, saved, ""
    except (OSError, ValueError) as error:
        return source, None, str(error)


def archive_page(title, body):
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} | Cycling Cicerone</title><link rel="stylesheet" href="../archive.css">
<main class="Archive-page"><a href="../index.html">Cycling Cicerone</a><h1>{title}</h1>
{body}</main></html>"""


def get_assets(items, workers, label):
    results = {}
    errors = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (source, file, error) in enumerate(pool.map(download, items), 1):
            if file:
                results[source] = file
            else:
                errors[source] = error
            if index % 200 == 0:
                print(f"Checked {index} {label} assets", flush=True)
    return results, errors


def build_archive():
    records = json.loads((WORK / "capture.json").read_text(encoding="utf-8"))
    pages = {}
    for source, file, error in records:
        source_route = route(urlsplit(source).path)
        if (file and safe_route(source_route)
                and source_route.strip("/").split("/")[0] not in COMMERCIAL):
            pages[source_route] = source, file
    unique_pages = {}
    routes = {}
    for key, record in pages.items():
        first_key, _ = unique_pages.setdefault(path_for(key).casefold(), (key, record))
        routes[key] = path_for(first_key)
    pages = dict(unique_pages.values())
    available = {}
    ASSETS.mkdir(exist_ok=True)
    entries = []
    for key, (source, file) in pages.items():
        doc = read_doc(file)
        clean(doc, source, routes[key], routes, available)
        title = " ".join(doc.xpath("string(//title)").split()).split(" — Cycling Certified")[0]
        headings = doc.xpath("//main//h1")
        if headings and len(title) < 3:
            title = headings[0].text_content().strip()
        description = doc.xpath("string(//meta[@name='description']/@content)")
        if not description:
            paragraphs = doc.xpath("//main//p[normalize-space()]")
            description = " ".join(paragraphs[0].text_content().split())[:230] if paragraphs else ""
        body = " ".join(doc.xpath("string(//main)").split())[:30000]
        entries.append({"path": href_for(routes[key], "search/index.html"), "title": title or key,
                        "description": description[:300], "body": body})
    print(f"Collected {len(asset_paths)} asset URLs across {len(pages)} archive pages", flush=True)
    if "--inventory" in sys.argv:
        (WORK / "asset-inventory.json").write_text(json.dumps(asset_paths, indent=2), encoding="utf-8")
        return
    small = [(key, value) for key, value in asset_paths.items() if media_type(key) not in LARGE]
    available, errors = get_assets(small, 8, "image, style and file")
    css_sources = set()
    for key, file in list(available.items()):
        if asset_paths[key].endswith(".css"):
            css_assets(file.read_text(encoding="utf-8", errors="replace"), key, asset_paths[key], {})
            css_sources.add(key)
    secondary = [(key, value) for key, value in asset_paths.items()
                 if key not in available and key not in errors and media_type(key) not in LARGE]
    secondary_files, secondary_errors = get_assets(secondary, 5, "stylesheet dependency")
    available.update(secondary_files)
    errors.update(secondary_errors)
    audio_paths = {}
    for key, current in asset_paths.items():
        if current.endswith(".mp3"):
            local = (WORK / "audio-cache" / PurePosixPath(current).name).with_suffix(".opus")
            if local.exists():
                available[key] = local
                audio_paths[key] = "assets/" + local.with_suffix(".ogg").name
    asset_paths.update(audio_paths)
    for key, file in available.items():
        current = asset_paths[key]
        if key in css_sources:
            css = file.read_text(encoding="utf-8", errors="replace")
            write(current, css_assets(css, key, current, available))
        else:
            destination = OUT / current
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(file.read_bytes())
    for key, (source, file) in pages.items():
        doc = read_doc(file)
        clean(doc, source, routes[key], routes, available)
        write(routes[key], "<!doctype html>\n" + html.tostring(doc, encoding="unicode"))
    write(".nojekyll", "")
    write("README.md", (WORK / "release-readme.md").read_text(encoding="utf-8"))
    write("archive.css", (WORK / "archive.css").read_text(encoding="utf-8"))
    write("search/search.js", (WORK / "search.js").read_text(encoding="utf-8"))
    write("search/pages.js", "const archivePages = " + json.dumps(entries, ensure_ascii=False) + ";\n")
    write("search/index.html", archive_page("Search the archive",
        '<label for="query">Search pages and posts</label><input type="search" id="query">'
        '<p id="count" role="status"></p><ul id="results"></ul>'
        '<script src="pages.js" defer></script><script src="search.js" defer></script>'))
    write("archived-services/index.html", archive_page("Archived services",
        "<p>This is a read-only archive. Tastings and shop orders are closed here.</p>"))
    report = {"archive_pages": len(pages), "mirrored_assets": len(available),
              "asset_errors": errors, "remote_large_media": sorted(
                  key for key in asset_paths if media_type(key) in LARGE and key not in available),
              "unmapped_same_site_links": sorted(missed_links),
              "failed_source_pages": {source: error for source, file, error in records if not file}}
    (WORK / "archive-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Built {len(pages)} archive pages with {len(available)} local assets", flush=True)


def capture(url):
    path = CACHE / (hashlib.sha256(url.encode()).hexdigest() + ".html")
    if path.exists():
        return [url, path.name, ""]
    try:
        request = Request(url, headers={"User-Agent": "Mozilla/5.0 (site owner migration)"})
        with urlopen(request, timeout=22) as response:
            if urlsplit(response.url).hostname not in {"www.cyclingcicerone.com", "cyclingcicerone.com"}:
                raise ValueError("redirect outside Cycling Cicerone")
            data = response.read()
        path.write_bytes(data)
        return [url, path.name, ""]
    except (OSError, ValueError) as error:
        return [url, "", str(error)]


def encode(url):
    key = hashlib.sha256(url.encode()).hexdigest()[:22]
    target = AUDIO / (key + ".opus")
    if target.exists():
        return url, target.stat().st_size, ""
    source = AUDIO / (key + ".source")
    partial = AUDIO / (key + ".part")
    try:
        request = Request(url, headers={"User-Agent": "Mozilla/5.0 (site owner migration)"})
        with urlopen(request, timeout=50) as response, source.open("wb") as file:
            if response.headers.get_content_type() in {"text/html", "application/json"}:
                raise ValueError("response was not audio")
            shutil.copyfileobj(response, file, 1024 * 1024)
            if response.headers.get("Content-Length") and int(response.headers["Content-Length"]) != file.tell():
                raise ValueError("incomplete source audio download")
        run = subprocess.run([
            str(ENCODER), "-nostdin", "-v", "error", "-xerror", "-y", "-i", str(source),
            "-map", "0:a:0", "-vn", "-ac", "1", "-c:a", "libopus", "-b:a", "24k",
            "-vbr", "constrained", "-map_metadata", "-1", "-f", "opus", str(partial),
        ], capture_output=True, text=True, timeout=300)
        if run.returncode or not partial.exists():
            raise ValueError(run.stderr.strip() or "FFmpeg did not produce audio")
        os.replace(partial, target)
        return url, target.stat().st_size, ""
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return url, 0, str(error)
    finally:
        partial.unlink(missing_ok=True)
        source.unlink(missing_ok=True)


def capture_page(url):
    for delay in (0, 5, 15, 40):
        if delay:
            sleep(delay)
        result = capture(url)
        if result[1]:
            return result
    return result


def capture_pages():
    CACHE.mkdir(exist_ok=True)
    urls = PUBLIC_PAGES.splitlines()
    with ThreadPoolExecutor(max_workers=5) as executor:
        records = list(executor.map(capture_page, urls))
    missing = [f"{url} ({error})" for url, file, error in records if not file]
    if missing:
        raise RuntimeError("Public source pages unavailable: " + ", ".join(missing[:10]))
    (WORK / "capture.json").write_text(json.dumps(records), encoding="utf-8")
    print(f"Captured {len(records)} source URLs", flush=True)


def retry(operation, item):
    for delay in (0, 4, 12):
        if delay:
            sleep(delay)
        result = operation(item)
        if result[1]:
            return result
    return result


def download(item):
    return retry(download_asset, item)


def collect_audio():
    AUDIO.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=5) as pool:
        for number, (url, size, error) in enumerate(pool.map(
            lambda address: retry(encode, address), PODCAST_AUDIO.splitlines()
        ), 1):
            if not size:
                raise RuntimeError(f"Audio unavailable: {url} ({error})")
            if number % 10 == 0:
                print(f"Encoded {number} recordings", flush=True)


def run():
    WORK.mkdir(exist_ok=True)
    for name, content in SUPPORT_FILES.items():
        (WORK / name).write_text(content, encoding="utf-8")
    with ThreadPoolExecutor(max_workers=2) as workers:
        pages = workers.submit(capture_pages)
        audio = workers.submit(collect_audio)
        pages.result()
        audio.result()
    build_archive()
    report = json.loads((WORK / "archive-report.json").read_text(encoding="utf-8"))
    if report["archive_pages"] != 390 or report["remote_large_media"] or report["asset_errors"]:
        raise RuntimeError(f"Unexpected archive inventory: {json.dumps(report)[:2400]}")
    verify()


def verify():
    root = OUT.resolve()
    errors = set()
    forms = 0
    players = 0
    local_players = 0
    html_files = sorted(root.rglob("*.html"))
    files = [file for file in root.rglob("*") if file.is_file() and ".git" not in file.relative_to(root).parts]
    total = sum(file.stat().st_size for file in files)

    for file in html_files:
        document = html.fromstring(file.read_bytes(), parser=html.HTMLParser(encoding="utf-8"))
        for node in document.xpath("//a[@href] | //link[@href] | //img[@src] | //script[@src] | //audio[@src] | //form[@action]"):
            raw = node.get("href", node.get("src", node.get("action", "")))
            address = urlsplit(raw)
            if node.tag == "form":
                forms += 1
                if node.get("method", "get").lower() != "get" or not address.path.endswith("search/index.html"):
                    errors.add(f"Unexpected form: {file.relative_to(root)}: {raw}")
            if node.tag == "audio":
                players += 1
                local_players += not bool(address.scheme or address.netloc)
            if address.scheme or address.netloc or not address.path:
                continue
            if address.path.startswith("/"):
                errors.add(f"Project-relative URL required: {file.relative_to(root)}: {raw}")
                continue
            target = (file.parent / unquote(address.path)).resolve()
            if root not in target.parents or not target.is_file():
                errors.add(f"Missing link: {file.relative_to(root)}: {raw}")

    if total >= 1_000_000_000:
        errors.add("Total files exceed the GitHub Pages size limit")
    if any(file.stat().st_size >= 100_000_000 for file in files):
        errors.add("An individual file exceeds 100 MB")

    print(f"{len(html_files)} HTML pages, {len(files)} files, {total:,} bytes")
    print(f"{forms} search forms; {local_players}/{players} audio players use local files")
    for error in sorted(errors)[:50]:
        print(error)
    print(f"{len(errors)} validation errors")
    if errors or len(html_files) != 392 or players != 77 or local_players != 77:
        raise RuntimeError("The rebuilt archive does not match the expected inventory")


# Public source URLs verified during the migration.
PUBLIC_PAGES = """https://www.cyclingcicerone.com/
https://www.cyclingcicerone.com/future-mysteries
https://www.cyclingcicerone.com/beers
https://www.cyclingcicerone.com/brewery-1
https://www.cyclingcicerone.com/blog-posts
https://www.cyclingcicerone.com/merch
https://www.cyclingcicerone.com/mystery
https://www.cyclingcicerone.com/home
https://www.cyclingcicerone.com/intrigue-brewing-blog
https://www.cyclingcicerone.com/podcast-130
https://www.cyclingcicerone.com/podcast
https://www.cyclingcicerone.com/virtual-beer-tastings
https://www.cyclingcicerone.com/blog
https://www.cyclingcicerone.com/about-the-cicerone
https://www.cyclingcicerone.com/dwdcb
https://www.cyclingcicerone.com/memoir
https://www.cyclingcicerone.com/tasting-of-the-month-club
https://www.cyclingcicerone.com/testimonials
https://www.cyclingcicerone.com/bjcp-style-guidlines
https://www.cyclingcicerone.com/new-cover-page
https://www.cyclingcicerone.com/drinking-murder-mystery
https://www.cyclingcicerone.com/mysteries
https://www.cyclingcicerone.com/content
https://www.cyclingcicerone.com/image
https://www.cyclingcicerone.com/map
https://www.cyclingcicerone.com/new-page
https://www.cyclingcicerone.com/new-page-1
https://www.cyclingcicerone.com/ship-canal-trail
https://www.cyclingcicerone.com/brew-trails
https://www.cyclingcicerone.com/new-page-2
https://www.cyclingcicerone.com/blog-posts/how-to-host-a-virtual-beer-tasting
https://www.cyclingcicerone.com/blog-posts/meet-the-cicerone
https://www.cyclingcicerone.com/blog-posts/boundarybay
https://www.cyclingcicerone.com/blog-posts/bellinghamcider
https://www.cyclingcicerone.com/blog-posts/flyingbike2
https://www.cyclingcicerone.com/blog-posts/20dosanddonts
https://www.cyclingcicerone.com/blog-posts/zeeks
https://www.cyclingcicerone.com/blog-posts/badjimmys
https://www.cyclingcicerone.com/blog-posts/reubens
https://www.cyclingcicerone.com/blog-posts/stoup
https://www.cyclingcicerone.com/blog-posts/greatburn
https://www.cyclingcicerone.com/blog-posts/metier3
https://www.cyclingcicerone.com/blog-posts/burkegilman
https://www.cyclingcicerone.com/blog-posts/metier
https://www.cyclingcicerone.com/blog-posts/nanimoon
https://www.cyclingcicerone.com/blog-posts/kbc
https://www.cyclingcicerone.com/blog-posts/washington-beer-talk-has-a-patreon
https://www.cyclingcicerone.com/blog-posts/bosk
https://www.cyclingcicerone.com/blog-posts/froth-beer-in-melbourne
https://www.cyclingcicerone.com/blog-posts/flycaster
https://www.cyclingcicerone.com/blog-posts/postdoc2
https://www.cyclingcicerone.com/blog-posts/postdoc1
https://www.cyclingcicerone.com/blog-posts/spindletap
https://www.cyclingcicerone.com/blog-posts/undertheradar
https://www.cyclingcicerone.com/blog-posts/fremont2
https://www.cyclingcicerone.com/blog-posts/fremont
https://www.cyclingcicerone.com/blog-posts/saintarnold
https://www.cyclingcicerone.com/blog-posts/nolabel
https://www.cyclingcicerone.com/blog-posts/peddler
https://www.cyclingcicerone.com/blog-posts/populuxe
https://www.cyclingcicerone.com/blog-posts/outlander
https://www.cyclingcicerone.com/blog-posts/weldwerks
https://www.cyclingcicerone.com/blog-posts/fulton
https://www.cyclingcicerone.com/blog-posts/chuckanut
https://www.cyclingcicerone.com/blog-posts/illuminati
https://www.cyclingcicerone.com/blog-posts/wander
https://www.cyclingcicerone.com/blog-posts/aslan
https://www.cyclingcicerone.com/blog-posts/surly
https://www.cyclingcicerone.com/blog-posts/headflyer
https://www.cyclingcicerone.com/blog-posts/burningbrothers
https://www.cyclingcicerone.com/blog-posts/sumerian
https://www.cyclingcicerone.com/blog-posts/lakemonster
https://www.cyclingcicerone.com/blog-posts/middletonbrewery
https://www.cyclingcicerone.com/blog-posts/lakesandlegends
https://www.cyclingcicerone.com/blog-posts/flatearth
https://www.cyclingcicerone.com/blog-posts/caseyneill
https://www.cyclingcicerone.com/blog-posts/wilridgewinery
https://www.cyclingcicerone.com/blog-posts/seattleandbeyond
https://www.cyclingcicerone.com/blog-posts/crucible
https://www.cyclingcicerone.com/blog-posts/indeed
https://www.cyclingcicerone.com/blog-posts/tinwhiskers
https://www.cyclingcicerone.com/blog-posts/cyclingciceronenews
https://www.cyclingcicerone.com/blog-posts/washingtonbeertalk7
https://www.cyclingcicerone.com/blog-posts/washingtonbeertalk3
https://www.cyclingcicerone.com/blog-posts/oktoberfest
https://www.cyclingcicerone.com/blog-posts/best-brewery-in-seattle
https://www.cyclingcicerone.com/dwdcb/episode-1-the-capacity-of-the-earth-and-the-best-snack
https://www.cyclingcicerone.com/dwdcb/e0
https://www.cyclingcicerone.com/memoir/possie1-n49nh
https://www.cyclingcicerone.com/memoir/possie1
https://www.cyclingcicerone.com/testimonials/k27pzmuq20a93rtds973rienvu2509
https://www.cyclingcicerone.com/testimonials/io8kwos8bdlfyuyp8dd0z2pc45aiav
https://www.cyclingcicerone.com/testimonials/kv9i4maherl0rs5k5p2hcprdlybzb8
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc-h35ba-bed7h-z7klg-pajkl-ekd5p-bep68
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc-h35ba-bed7h-z7klg-pajkl-ekd5p
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc-h35ba-bed7h-z7klg-pajkl
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc-h35ba-bed7h-z7klg
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc-h35ba-bed7h
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc-h35ba
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager-nezfc
https://www.cyclingcicerone.com/bjcp-style-guidlines/bjcp-2-international-lager
https://www.cyclingcicerone.com/bjcp-style-guidlines/e3-bjcp-1-standard-american-beer
https://www.cyclingcicerone.com/bjcp-style-guidlines/e2-bjcp-introduction-to-beer-styles
https://www.cyclingcicerone.com/bjcp-style-guidlines/e1-bjcp-introduction
https://www.cyclingcicerone.com/bjcp-style-guidlines/beer-judge-certification-program-style-guidelines-podcast-intro
https://www.cyclingcicerone.com/blog-posts/2018/9/14/woodinville-revisited-and-willows-lodge
https://www.cyclingcicerone.com/blog-posts/2018/9/7/everett-beer-week-bike-with-the-brewers
https://www.cyclingcicerone.com/blog-posts/2018/7/27/my-favorite-breweries-by-neighborhood
https://www.cyclingcicerone.com/blog-posts/2018/7/13/back-from-the-twin-cities
https://www.cyclingcicerone.com/blog-posts/2018/7/13/luckyenvelope
https://www.cyclingcicerone.com/blog-posts/2018/7/6/the-cycling-cicerone-hits-the-twin-cities
https://www.cyclingcicerone.com/blog-posts/2018/6/29/ginger-beer-cider-and-is-brewing-beer-too-hard
https://www.cyclingcicerone.com/blog-posts/2018/6/15/chainlinepart2
https://www.cyclingcicerone.com/blog-posts/2018/6/22/vashon-island-bike-and-brew
https://www.cyclingcicerone.com/blog-posts/2018/6/15/chainline
https://www.cyclingcicerone.com/blog-posts/2018/6/15/the-interurban-trail-or-washingtons-bike-and-brew-highway
https://www.cyclingcicerone.com/blog-posts/2018/6/15/lazy-boy-brewery-distribution-and-hop-contracts-washington-beer-talk-15
https://www.cyclingcicerone.com/blog-posts/2018/6/8/beer-bloggers-conference-2018
https://www.cyclingcicerone.com/blog-posts/2018/6/7/vashon-island-brewery-and-starting-a-brewery-washington-beer-talk-14
https://www.cyclingcicerone.com/blog-posts/2018/6/5/lantern-brewery-french-and-belgian-styles-washington-beer-talk-13
https://www.cyclingcicerone.com/blog-posts/2018/6/1/can-you-tell-the-difference-between-light-beers
https://www.cyclingcicerone.com/blog-posts/2018/5/11/gig-harbor-beer-fest-65kt4
https://www.cyclingcicerone.com/blog-posts/2018/5/24/ghost-fish-and-gluten-free-beer-washington-beer-talk-12
https://www.cyclingcicerone.com/blog-posts/2018/5/18/perfecthomebrewsetupfortheoffice
https://www.cyclingcicerone.com/blog-posts/2018/5/17/washington-brewers-guild-washington-beer-talk-11
https://www.cyclingcicerone.com/blog-posts/2018/5/11/gig-harbor-beer-fest
https://www.cyclingcicerone.com/blog-posts/2018/5/11/odd-otter-washington-beer-talk-10
https://www.cyclingcicerone.com/blog-posts/2018/5/4/taste-test-mexican-beer
https://www.cyclingcicerone.com/blog-posts/2018/5/4/dirtycouch
https://www.cyclingcicerone.com/blog-posts/2018/1/11/shipcanaltrailrevisited-mldgn
https://www.cyclingcicerone.com/blog-posts/2018/4/26/urban-family-washington-beer-talk-8
https://www.cyclingcicerone.com/blog-posts/2018/4/20/greenwood-phinney-ridge-bike-and-brew-route
https://www.cyclingcicerone.com/blog-posts/2018/4/13/washington-beer-talk-podcast
https://www.cyclingcicerone.com/blog-posts/2018/4/13/flyingbike
https://www.cyclingcicerone.com/blog-posts/2018/4/6/what-is-the-difference-between-porter-and-stout
https://www.cyclingcicerone.com/blog-posts/2018/4/5/scrappy-punk-washington-beer-talk-5
https://www.cyclingcicerone.com/blog-posts/2018/3/30/judging-beer-part-1-style-guidelines
https://www.cyclingcicerone.com/blog-posts/2018/3/29/washington-beer-talk-4-mollusk-and-dexter-brewhouse
https://www.cyclingcicerone.com/blog-posts/2018/3/23/cask-beers
https://www.cyclingcicerone.com/blog-posts/2018/3/16/mount-pleasant
https://www.cyclingcicerone.com/blog-posts/2018/3/9/diacetyl
https://www.cyclingcicerone.com/blog-posts/2018/3/8/figurehead-brewery-a-brewer-interview
https://www.cyclingcicerone.com/blog-posts/2018/3/2/glassware-beer-nerd-lecture
https://www.cyclingcicerone.com/blog-posts/2018/2/23/summer-of-biking
https://www.cyclingcicerone.com/blog-posts/2018/2/16/rooftopinterview
https://www.cyclingcicerone.com/blog-posts/2018/2/9/how-to-really-rank-a-brewery
https://www.cyclingcicerone.com/blog-posts/2018/1/31/whyidontrankbeer
https://www.cyclingcicerone.com/blog-posts/2018/1/26/drink-ride-everett
https://www.cyclingcicerone.com/blog-posts/2018/1/19/the-burke-gilman-2
https://www.cyclingcicerone.com/blog-posts/2018/1/11/shipcanaltrailrevisited
https://www.cyclingcicerone.com/blog-posts/2018/1/5/the-north-county-scene
https://www.cyclingcicerone.com/blog-posts/2017/12/14/constructing-a-beer-crate-care-package
https://www.cyclingcicerone.com/blog-posts/2017/12/8/ambqpj40n5t3q1u0ye2jiutvhlepqf
https://www.cyclingcicerone.com/blog-posts/2017/12/1/you-can-own-snohomish-if-you-have-a-bike
https://www.cyclingcicerone.com/blog-posts/2017/11/17/a-secret-brewery-expressway-only-for-bikes
https://www.cyclingcicerone.com/blog-posts/2017/11/9/the-kenmore-oasis
https://www.cyclingcicerone.com/blog-posts/2017/11/3/cvm6suprcja21pyc9iqfsk41lt6wub
https://www.cyclingcicerone.com/blog-posts/2017/10/27/the-eccentric-and-hopped-up-beers-of-fremont
https://www.cyclingcicerone.com/blog-posts/2017/10/20/seattles-densest-brewery-district
https://www.cyclingcicerone.com/blog-posts/2017/10/12/welcome-to-the-new-cycling-cicerone
https://www.cyclingcicerone.com/blog-posts/2017/10/6/german-beer-is-overrated-and-heres-why
https://www.cyclingcicerone.com/blog-posts/2017/9/21/in-defense-of-your-local-oktoberfest
https://www.cyclingcicerone.com/blog-posts/2017/9/8/not-all-breweries-are-created-equal-trash-beer-in-cap-hill
https://www.cyclingcicerone.com/blog-posts/2017/8/31/introducing-an-entire-world-of-bike-and-brew-routes
https://www.cyclingcicerone.com/blog-posts/2017/8/25/the-best-bike-route-in-lic-nyc-like-95-sure
https://www.cyclingcicerone.com/blog-posts/2017/5/10/bend-beer-trail-a-short-trip-away
https://www.cyclingcicerone.com/blog-posts/2017/8/11/the-story-of-ireland-and-the-three-tier-system
https://www.cyclingcicerone.com/blog-posts/2017/8/4/ireland-beer-scene-is-great-but-not-for-the-reasons-you-thought
https://www.cyclingcicerone.com/blog-posts/2017/7/27/iceland-and-norways-beer-scene-is-exactly-what-you-expected
https://www.cyclingcicerone.com/blog-posts/2017/7/20/im-thinking-of-starting-a-podcast
https://www.cyclingcicerone.com/blog-posts/2017/7/3/i-just-signed-up-for-my-first-bike-race-1
https://www.cyclingcicerone.com/blog-posts/2017/7/6/cycling-cicerone-flies-out
https://www.cyclingcicerone.com/blog-posts/2017/6/30/an-introduction-to-the-burke-gilman
https://www.cyclingcicerone.com/blog-posts/2017/6/16/how-to-build-the-perfect-brewery-part-2
https://www.cyclingcicerone.com/blog-posts/2017/6/9/how-to-build-the-perfect-brewery-that-everyone-will-love
https://www.cyclingcicerone.com/blog-posts/2017/5/16/torched-hop-a-brewery-optimized-for-staying-power
https://www.cyclingcicerone.com/blog-posts/2017/5/10/the-cycling-cicerone-rides-out
https://www.cyclingcicerone.com/blog-posts/2017/4/24/theres-a-new-route-in-town
https://www.cyclingcicerone.com/blog-posts/2017/5/8/pinkies-out-an-objective-brewery-categorization-system
https://www.cyclingcicerone.com/blog-posts/2016/9/21/ballard-roving-oktoberfest-a-brewery-review
https://www.cyclingcicerone.com/blog-posts/2016/6/1/you-can-skip-the-chilean-cervesa
https://www.cyclingcicerone.com/blog-posts/2016/2/3/small-beer-experiment-british-2-beer
https://www.cyclingcicerone.com/blog-posts/2016/1/27/the-smash-beer-experiment
https://www.cyclingcicerone.com/blog-posts/2016/1/20/intrigue-pepper-infusions-an-experiment
https://www.cyclingcicerone.com/blog-posts/2015/12/16/congrats-to-taylor-and-callie
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/8/16/4-ways-to-turn-a-murder-mystery-into-a-drinking-game
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/8/2/the-id-of-the-moon-soaked-lagoon
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/7/22/the-feast-of-horned-hall-a-viking-murder-mystery
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/4/28/the-twins-hiddler-and-hooder-boarhewer-and-hallhewer
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/4/11/leonardi-grandhaft-brewhewer-and-some-thoughts-on-inspiration
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/3/16/iduna-elsa-longstache
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/2/24/sven-ulfgar-and-hilgra
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/2/11/its-almost-ready-the-quintessential-intrigue-mystery
https://www.cyclingcicerone.com/intrigue-brewing-blog/2016/1/6/intrigue-brewings-new-years-resolutions
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/12/29/murder-overboard-a-drinking-party-mystery-teaser
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/12/28/life-and-death-real-estate-a-murder-mystery-teaser
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/12/10/mysterious-anthony-this-beer-is-based-on-true-events
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/12/7/the-final-bet-teaser
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/12/1/cohorts-and-cannibalism
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/11/25/sabotage-adrift-is-free
https://www.cyclingcicerone.com/intrigue-brewing-blog/2015/11/24/about-intrigue
https://www.cyclingcicerone.com/blog-posts/category/Murder+Mystery+Teaser
https://www.cyclingcicerone.com/blog-posts/category/Murder+Mystery
https://www.cyclingcicerone.com/blog-posts/category/Project
https://www.cyclingcicerone.com/blog-posts/category/Cycling+Cicerone
https://www.cyclingcicerone.com/blog-posts/category/Podcast+31-60
https://www.cyclingcicerone.com/blog-posts/category/Blog+30-59
https://www.cyclingcicerone.com/blog-posts/category/Brewery+News
https://www.cyclingcicerone.com/blog-posts/category/Podcast+61-90
https://www.cyclingcicerone.com/blog-posts/category/Podcast
https://www.cyclingcicerone.com/blog-posts/category/Beer+Snapshot
https://www.cyclingcicerone.com/blog-posts/category/Blog
https://www.cyclingcicerone.com/blog-posts/category/Virtual+Beer+Tastings
https://www.cyclingcicerone.com/blog-posts/tag/Cornhole
https://www.cyclingcicerone.com/blog-posts/tag/lazy+boy
https://www.cyclingcicerone.com/blog-posts/tag/Pepper
https://www.cyclingcicerone.com/blog-posts/tag/Vashon+Island
https://www.cyclingcicerone.com/blog-posts/tag/burke+gilman
https://www.cyclingcicerone.com/blog-posts/tag/Cask+Beer+Fest
https://www.cyclingcicerone.com/blog-posts/tag/Untappd
https://www.cyclingcicerone.com/blog-posts/tag/Seatte
https://www.cyclingcicerone.com/blog-posts/tag/texas
https://www.cyclingcicerone.com/blog-posts/tag/History
https://www.cyclingcicerone.com/blog-posts/tag/beer+tourism
https://www.cyclingcicerone.com/blog-posts/tag/small+breweries
https://www.cyclingcicerone.com/blog-posts/tag/Cicerone
https://www.cyclingcicerone.com/blog-posts/tag/Interview
https://www.cyclingcicerone.com/blog-posts/tag/music
https://www.cyclingcicerone.com/blog-posts/tag/Hale%27s+Ales
https://www.cyclingcicerone.com/blog-posts/tag/miller+lite
https://www.cyclingcicerone.com/blog-posts/tag/medium+sized+breweries
https://www.cyclingcicerone.com/blog-posts/tag/Flying+Bike
https://www.cyclingcicerone.com/blog-posts/tag/lite+rail
https://www.cyclingcicerone.com/blog-posts/tag/Beer+Nerds
https://www.cyclingcicerone.com/blog-posts/tag/Dexter
https://www.cyclingcicerone.com/blog-posts/tag/West+Seattle
https://www.cyclingcicerone.com/blog-posts/tag/Norway+Rats
https://www.cyclingcicerone.com/blog-posts/tag/beer
https://www.cyclingcicerone.com/blog-posts/tag/Seattle
https://www.cyclingcicerone.com/blog-posts/tag/blogging
https://www.cyclingcicerone.com/blog-posts/tag/bikes
https://www.cyclingcicerone.com/blog-posts/tag/Infusions
https://www.cyclingcicerone.com/blog-posts/tag/Cider
https://www.cyclingcicerone.com/blog-posts/tag/Magnolia
https://www.cyclingcicerone.com/blog-posts/tag/Smell
https://www.cyclingcicerone.com/blog-posts/tag/Brewpub
https://www.cyclingcicerone.com/blog-posts/tag/naked+city
https://www.cyclingcicerone.com/blog-posts/tag/czech+beer
https://www.cyclingcicerone.com/blog-posts/tag/everett
https://www.cyclingcicerone.com/blog-posts/tag/Reviews
https://www.cyclingcicerone.com/blog-posts/tag/route
https://www.cyclingcicerone.com/blog-posts/tag/minnesota
https://www.cyclingcicerone.com/blog-posts/tag/Galssware
https://www.cyclingcicerone.com/blog-posts/tag/ballard
https://www.cyclingcicerone.com/blog-posts/tag/Rankings
https://www.cyclingcicerone.com/blog-posts/tag/ginger+beer
https://www.cyclingcicerone.com/blog-posts/tag/sumerian
https://www.cyclingcicerone.com/blog-posts/tag/Champagne+of+beers
https://www.cyclingcicerone.com/blog-posts/tag/wine
https://www.cyclingcicerone.com/blog-posts/tag/Snohomish
https://www.cyclingcicerone.com/blog-posts/tag/mountain+biking
https://www.cyclingcicerone.com/blog-posts/tag/Vancouver
https://www.cyclingcicerone.com/blog-posts/tag/gig+harbor
https://www.cyclingcicerone.com/blog-posts/tag/brewery+dog
https://www.cyclingcicerone.com/blog-posts/tag/Andrew+Bieber
https://www.cyclingcicerone.com/blog-posts/tag/Coop
https://www.cyclingcicerone.com/blog-posts/tag/Washington
https://www.cyclingcicerone.com/blog-posts/tag/Beer
https://www.cyclingcicerone.com/blog-posts/tag/cider
https://www.cyclingcicerone.com/blog-posts/tag/at+large
https://www.cyclingcicerone.com/blog-posts/tag/podcast+teaser
https://www.cyclingcicerone.com/blog-posts/tag/ghost
https://www.cyclingcicerone.com/blog-posts/tag/Pint+Glass
https://www.cyclingcicerone.com/blog-posts/tag/Urban+Family
https://www.cyclingcicerone.com/blog-posts/tag/brewers
https://www.cyclingcicerone.com/blog-posts/tag/Homebrewing
https://www.cyclingcicerone.com/blog-posts/tag/drinklocaleverett
https://www.cyclingcicerone.com/blog-posts/tag/brewery
https://www.cyclingcicerone.com/blog-posts/tag/mexican+beer
https://www.cyclingcicerone.com/blog-posts/tag/minneapolis
https://www.cyclingcicerone.com/blog-posts/tag/map
https://www.cyclingcicerone.com/blog-posts/tag/Fremont
https://www.cyclingcicerone.com/blog-posts/tag/Strawberry+Festival
https://www.cyclingcicerone.com/blog-posts/tag/Columbia+City
https://www.cyclingcicerone.com/blog-posts/tag/diacetyl
https://www.cyclingcicerone.com/blog-posts/tag/Southern+Star
https://www.cyclingcicerone.com/blog-posts/tag/jobs
https://www.cyclingcicerone.com/blog-posts/tag/katy
https://www.cyclingcicerone.com/blog-posts/tag/SMaSH
https://www.cyclingcicerone.com/blog-posts/tag/breweries
https://www.cyclingcicerone.com/blog-posts/tag/Trivia
https://www.cyclingcicerone.com/blog-posts/tag/lantern
https://www.cyclingcicerone.com/blog-posts/tag/bud+light
https://www.cyclingcicerone.com/blog-posts/tag/Beer+Lecture
https://www.cyclingcicerone.com/blog-posts/tag/Vashon
https://www.cyclingcicerone.com/blog-posts/tag/greenwood
https://www.cyclingcicerone.com/blog-posts/tag/Beer+Bloggers+and+Writers+Conference
https://www.cyclingcicerone.com/blog-posts/tag/beer+lecture
https://www.cyclingcicerone.com/blog-posts/tag/Mountain+Toad
https://www.cyclingcicerone.com/blog-posts/tag/ravenna
https://www.cyclingcicerone.com/blog-posts/tag/taste+test
https://www.cyclingcicerone.com/blog-posts/tag/Ship+Canal+Trail
https://www.cyclingcicerone.com/blog-posts/tag/kenmore
https://www.cyclingcicerone.com/blog-posts/tag/Audio
https://www.cyclingcicerone.com/blog-posts/tag/scuttlebutt
https://www.cyclingcicerone.com/blog-posts/tag/Pam
https://www.cyclingcicerone.com/blog-posts/tag/casey+neill
https://www.cyclingcicerone.com/blog-posts/tag/Distilling
https://www.cyclingcicerone.com/blog-posts/tag/fremont
https://www.cyclingcicerone.com/blog-posts/tag/Everett
https://www.cyclingcicerone.com/blog-posts/tag/Brewery+Ranking
https://www.cyclingcicerone.com/blog-posts/tag/Nonic+Pint
https://www.cyclingcicerone.com/blog-posts/tag/blog
https://www.cyclingcicerone.com/blog-posts/tag/Iceland
https://www.cyclingcicerone.com/blog-posts/tag/callie+and+taylor
https://www.cyclingcicerone.com/blog-posts/tag/brew+map
https://www.cyclingcicerone.com/blog-posts/tag/magnolia
https://www.cyclingcicerone.com/blog-posts/tag/woodinville+beer
https://www.cyclingcicerone.com/blog-posts/tag/Intimacy
https://www.cyclingcicerone.com/blog-posts/tag/Rooftop
https://www.cyclingcicerone.com/blog-posts/tag/odd+otter
https://www.cyclingcicerone.com/blog-posts/tag/Elliott+Bay
https://www.cyclingcicerone.com/blog-posts/tag/Bombers
https://www.cyclingcicerone.com/blog-posts/tag/tacoma
https://www.cyclingcicerone.com/blog-posts/tag/Route
https://www.cyclingcicerone.com/blog-posts/tag/Short
https://www.cyclingcicerone.com/blog-posts/tag/porter
https://www.cyclingcicerone.com/blog-posts/tag/Brewery
https://www.cyclingcicerone.com/blog-posts/tag/Cycling+Cicerone
https://www.cyclingcicerone.com/blog-posts/tag/flying+bike
https://www.cyclingcicerone.com/blog-posts/tag/imports
https://www.cyclingcicerone.com/blog-posts/tag/Figurehead
https://www.cyclingcicerone.com/blog-posts/tag/Greenwood
https://www.cyclingcicerone.com/blog-posts/tag/Tontine
https://www.cyclingcicerone.com/blog-posts/tag/kirkland
https://www.cyclingcicerone.com/blog-posts/tag/middleton
https://www.cyclingcicerone.com/blog-posts/tag/bluebird
https://www.cyclingcicerone.com/blog-posts/tag/Vodka
https://www.cyclingcicerone.com/blog-posts/tag/chainline
https://www.cyclingcicerone.com/blog-posts/tag/washington+beer
https://www.cyclingcicerone.com/blog-posts/tag/Texas
https://www.cyclingcicerone.com/blog-posts/tag/willows+lodge
https://www.cyclingcicerone.com/blog-posts/tag/floating+bridge
https://www.cyclingcicerone.com/blog-posts/tag/hellbent
https://www.cyclingcicerone.com/blog-posts/tag/Murder+Mystery
https://www.cyclingcicerone.com/blog-posts/tag/indie
https://www.cyclingcicerone.com/blog-posts/tag/Christmas
https://www.cyclingcicerone.com/blog-posts/tag/lakes+and+legends
https://www.cyclingcicerone.com/blog-posts/tag/stout
https://www.cyclingcicerone.com/blog-posts/tag/%23DrinkLocalEverett
https://www.cyclingcicerone.com/blog-posts/tag/Guild
https://www.cyclingcicerone.com/blog-posts/tag/phinney+ridge
https://www.cyclingcicerone.com/blog-posts/tag/homebrewing
https://www.cyclingcicerone.com/blog-posts/tag/twin+cities
https://www.cyclingcicerone.com/blog-posts/tag/bike
https://www.cyclingcicerone.com/blog-posts/tag/Ballard
https://www.cyclingcicerone.com/blog-posts/tag/pizza
https://www.cyclingcicerone.com/blog-posts/tag/Brew+map
https://www.cyclingcicerone.com/blog-posts/tag/Leavenworth
https://www.cyclingcicerone.com/blog-posts/tag/houston
https://www.cyclingcicerone.com/blog-posts/tag/News
https://www.cyclingcicerone.com/blog-posts/tag/podcast
https://www.cyclingcicerone.com/blog-posts/tag/Shopping
https://www.cyclingcicerone.com/blog-posts/tag/twin
https://www.cyclingcicerone.com/blog-posts/tag/news
https://www.cyclingcicerone.com/blog-posts/tag/craft+beer
https://www.cyclingcicerone.com/blog-posts/tag/Virtual+Beer+Tastings
https://www.cyclingcicerone.com/blog-posts/tag/brewery+cat
https://www.cyclingcicerone.com/blog-posts/tag/Craft+Beer
https://www.cyclingcicerone.com/blog-posts/tag/Woodinville
https://www.cyclingcicerone.com/blog-posts/tag/Magnuson
https://www.cyclingcicerone.com/blog-posts/tag/Podcast
https://www.cyclingcicerone.com/blog-posts/tag/everett+beer
https://www.cyclingcicerone.com/blog-posts/tag/crucible
https://www.cyclingcicerone.com/blog-posts/tag/dirty+couch
https://www.cyclingcicerone.com/blog-posts/tag/light+beer
https://www.cyclingcicerone.com/blog-posts/tag/gigantic+bicycle+fest
https://www.cyclingcicerone.com/blog-posts/tag/Travel
https://www.cyclingcicerone.com/blog-posts/tag/st+paul
https://www.cyclingcicerone.com/blog-posts/tag/bike+and+brew
https://www.cyclingcicerone.com/blog-posts/tag/2018
https://www.cyclingcicerone.com/blog-posts/tag/Norway
https://www.cyclingcicerone.com/blog-posts/tag/Cask+Beer
https://www.cyclingcicerone.com/blog-posts/tag/Judging+Beer
https://www.cyclingcicerone.com/blog-posts/tag/Canana
https://www.cyclingcicerone.com/blog-posts/tag/podcast01
https://www.cyclingcicerone.com/blog-posts/tag/flat+earth
https://www.cyclingcicerone.com/blog-posts/tag/teaser
https://www.cyclingcicerone.com/intrigue-brewing-blog/category/Murder+Mystery
https://www.cyclingcicerone.com/intrigue-brewing-blog/category/Murder+Mystery+Teaser
https://www.cyclingcicerone.com/intrigue-brewing-blog/category/Project
https://www.cyclingcicerone.com/intrigue-brewing-blog/category/Cycling+Cicerone
https://www.cyclingcicerone.com/intrigue-brewing-blog/category/Brewery+News
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Murder+Mystery
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Inspiration
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Giveaway
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Tontine
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Murder+Mystery+at+Intrigue+Brewing
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Trademark
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Cicerone
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Vikings
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Keggerator
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Booze+Cruise
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/New+Year%27s+Resolutions
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Sabotage+Adrift
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/Argosy
https://www.cyclingcicerone.com/intrigue-brewing-blog/tag/teaser"""

PODCAST_AUDIO = """https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5db220396b0ad9299b3b7f56/1633734714041/Boundary+Bay_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5da7baf1b69a1b13994d79a0/1571954727665/Bellingham+Cider+Co_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d991b444f0db4141ddfbc9a/1571272433164/Flying+Bike+v2_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d7ad8ebaa8a98291241e3dd/1569630601924/Zeeks+Proper_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d672d9081187e00013c843e/1568331652719/Bad+Jimmies_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d54a7d1e9add40001801ce5/1567042778938/Reubens_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d42248bb9c8da0001c41875/1565828618449/StoupProper_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d02c375ace8120001ff8bef/1564615771655/Great+Burn.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5cef035f3b10330001755d9d/1560460646394/Metier+Business_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5cdcb3e1e2c483d5775ff6b6/1633734714037/Burke+Gilman.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5cca606a1905f41be879416d/1557967424607/MeetMetier.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5cb66d33e79c7008fe206be7/1556766791232/Nanimoon.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ca5549ff4e1fc4d3f86eb6c/1555458178218/Kauai+Beer+Company.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c9eab8408522911472b6120/1633734714033/CCAnnouncement.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c92c493104c7b75c3136fa4/1554338935454/Bosk_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c7ef1c715fcc01c68a4a977/1633734714029/Flycaster_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c4e1a454d7a9c9ad449f387/1551820968987/Post+Doc+2_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c4e093740ec9a53af44474b/1633734714021/Post+Doc_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c4e16830ebbe8fdff8b2538/1633734714025/Spindletap3_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c4bbc5cb8a04550fe8cb755/1633734714018/Under+The+Radar_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c4251e3032be4f5337eb416/1548452588089/Fremont22_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c39232faa4a99ede8f402d4/1547845526483/Fremont_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c27e24db8a0456c72ba3481/1547165770295/StArnold_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c1d6505898583352e1898e6/1546113360448/No+Label+1_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c144a68b8a0454b6ac3d257/1545429478011/Peddler1_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c0ae78303ce64a47b330211/1544830457514/Populuxe2_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c01d8130ebbe8bdba676661/1544209427352/Outlander_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bf85a9503ce64e76c0de955/1543618377949/Weldwerks_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bedfe9ec2241b1511f7e841/1542997222624/Fultons_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5be5b2d24ae23735cf052580/1542320461324/Chuckanut_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bdc95e66d2a73aceb1054e9/1541718531126/Illuminati_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bd3a644ec212d4d88f6917e/1541176023612/Wander.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bc906954192029578841c64/1540589057696/Aslan_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bc0c322ec212d8f5b865138/1539895140928/surly+workspace_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5bb7d60b085229f7a27e2c74/1539358786656/HeadFlyermixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5baeb114e79c706ee9366c52/1538769544154/Burning+Brothers.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ba561ffb208fc5b6d2ac7bc/1538166043110/Sumerian.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5c3d6a9e6d2a7340df031528/1633734714014/LakeMonster_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b92f7b4575d1fa6882e8a67/1633734714010/Middleton.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b871458758d4646668cfefe/1536358131554/Lakes+and+Legends.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b7f26f22b6a288e3a86e4c2/1535576410978/St+Pauls+Flat+Earth.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b76261fb8a045d0680507e0/1633734714006/Casey+Neill_podcast.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b6bc95e4fa51a5e189eac13/1534469156367/WilridgeWinery.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b64bf5eaa4a991c03a326aa/1533783259772/Crucible..mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b5ba97d0e2e7245f4f64c02/1533329105724/Indeed.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b544910352f530b8e360d97/1532732294519/Tin+Whiskers_mono.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ad935d50e2e72dfb8a0250a/1633734713974/FlyingLion_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ab2ad9470a6adbbebfff8f2/1633734713960/SouthernStar.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d7a95d1c06adc68c66fe57b/1633734257232/DrinkingWithUs.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ce8908b4785d3d02f10fa8a/1633734257227/Dirty+Couch+E1.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5d043280f09fb20001228974/1568409046096/Possie+Podcast.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/6164b2ca5d98642b40a4b2e8/1633989359343/BCJP+9+Strong+European+Beer_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/6164abb4dbb0eb68d44a537b/1633989239271/BJCP+8.+Dark+European+Lager+_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/61649b3f586759770e65460c/1633987442091/BJCP+7.+Amber+Bitter+European+Beer_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/61609e6fd99fc61291b8d1ff/1633734202242/BJCP+6.+Amber+Matly+European+Lager.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/616097d54481c73361dd5d9b/1633721840922/BJCP+5+Pale+Bitter+European+Beer.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/611e9bb35962333005da9567/1633713878039/BJCP+2+International+Lager_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/611aede4aa01702f17fd479a/1633734202221/E3+-+BJCP+1+Standard+American+Beer.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/611aece24f7b3051ff7e04dd/1633734202212/E2+-+Introduction+To+Beer+Styles.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/611aeb8063c7280f2026682d/1633734202207/E1+-+Guidelines+Intro.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/611a9581bccb751d7962af27/1633734202203/BJCP+Introwav.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b48ebaa8a922dba803ff085/1532113172706/Lucky+Envelope_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b368e46f950b77f0220f080/1531503091777/Chainline+Ep+2+%28sounded%29.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b2c3d2f1ae6cfd5a32c893a/1530296722004/Chainline+Ep1.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b2424ca758d46dd5f9778fa/1529620766710/Lazy+Boy.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b1a29308a922d261233d00d/1633734714003/Vashon+Island+Brewery_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b16d818352f539abbe360d4/1633734713998/Lantern1.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5b071647575d1f7ee655eac8/1633734713994/Ghost+Fish.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5afdf80b758d466fdfc5b85c/1633734713989/Brewers+Guild.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5af5e5356d2a736d3c505c2c/1633734713985/Odd+Otter_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5aecec306d2a73f6d2deb2e9/1633734713982/Dirty+Couch_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ae245aa562fa7d40d98168a/1633734713978/Urban+FamilyMono.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ad103a2f950b77bff2d216e/1633734713971/Flying+Bike_mixdown.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5ac66f96f950b7cc11210b5f/1633734713967/Scrappy+Punk.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5abd486c352f535a8ceb7ca0/1633734713963/Mollusk.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5aa1d5f18165f5c9ac892eda/1633734713956/Figurehead_CyclingCicerone.mp3
https://static1.squarespace.com/static/55196380e4b0ce927f168de2/t/5a876280652deaeaab86d004/1633734713952/RooftopBrewingmp3.mp3"""

SUPPORT_FILES = {
    "release-readme.md": """# Cycling Cicerone archive

Open `index.html` to browse the static copy. Search, site images, and the embedded archive audio can be served from the same site.

The archived copy keeps the public editorial content, including Washington Beer Talk, under the original page paths wherever possible. A static search index replaces Squarespace search. Podcast audio has been re-encoded to mono Opus for web playback. Some of the original third-party embeds still require an internet connection.

The archive is read-only. The Squarespace checkout, booking and contact forms, comments, and account features have been retired in this copy. Public tasting and shop references are historical.

For GitHub Pages, publish the root of the `main` branch. The `.nojekyll` file enables direct static publishing.

The existing podcast feed uses a query-based Squarespace URL. Its subscribers need a separate feed migration before the original hosting is retired. The archive's browser audio players are separate from that feed.
""",
    "archive.css": """.Archive-nav, .Archive-note {
  position: relative;
  z-index: 10;
  display: flex;
  justify-content: center;
  align-items: center;
  flex-wrap: wrap;
  gap: .5rem 1.25rem;
  margin: 0;
  padding: .65rem 1rem;
  font: 500 .9375rem/1.5 system-ui, sans-serif;
  color: #fff;
  background: #211d0e;
}
.Archive-nav a { color: inherit; text-decoration: underline; text-underline-offset: .2em; }
.Archive-nav .Archive-brand img { display: block; width: 112px; height: auto; }
.Archive-note { background: #f1f2e9; color: #263728; }
.Archive-page { max-width: 50rem; margin: 2.5rem auto; padding: 0 1.25rem; font: 1rem/1.5 system-ui, sans-serif; color: #202c23; }
.Archive-page label { display: block; }
.Archive-page input { box-sizing: border-box; width: 100%; margin: .5rem 0; padding: .7rem; font: inherit; }
.Archive-page li { margin-block: 1rem; }
.Archive-page li p { margin: .25rem 0; }
audio { display: block; width: min(100%, 34rem); }
.Index-page-image img { width: 100%; height: 100%; object-fit: cover; }
.Index-page-image { min-height: 100%; }
.Index-page--has-image, .Intro--has-image { position: relative; }
.Index-page-image, .Intro-image { visibility: visible !important; opacity: 1 !important; }
.Index-page-content, .Intro-content { animation: none !important; }
.image-block-outer-wrapper [data-animation-override],
.image-block-outer-wrapper :is(.image-block-wrapper, .image-caption-wrapper, .image-inset, .sqs-dynamic-text-container) {
  opacity: 1 !important;
  transform: none !important;
  transition: none !important;
}
.Header--top, .Header--bottom, .Mobile-bar, .Mobile-overlay, .Index-page-scroll-indicator { display: none !important; }
""",
    "search.js": """const field = document.querySelector("#query");
const results = document.querySelector("#results");
const count = document.querySelector("#count");

function renderResults() {
  const query = field.value.trim().toLowerCase();
  const words = query.split(/\\s+/).filter(Boolean);
  const matching = archivePages.filter(({ title, description, body }) => {
    const text = `${title} ${description} ${body}`.toLowerCase();
    return words.every(word => text.includes(word));
  });
  const items = document.createDocumentFragment();
  for (const page of matching) {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = page.path;
    link.textContent = page.title;
    item.append(link);
    if (page.description) {
      const description = document.createElement("p");
      description.textContent = page.description;
      item.append(description);
    }
    items.append(item);
  }
  results.replaceChildren(items);
  count.textContent = `${matching.length} ${matching.length === 1 ? "page" : "pages"}`;
}

const parameters = new URLSearchParams(location.search);
field.value = parameters.get("q") || parameters.get("query") || "";
field.addEventListener("input", renderResults);
renderResults();
""",
}

if __name__ == "__main__":
    run()
