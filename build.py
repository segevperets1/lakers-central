import html
import json
import math
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import yt_dlp

PT = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc
SECTIONS = ("ESPN LA", "National", "Locked On Lakers")
SOURCES = (
    (0, "ESPN LA", "@ESPNLA"),
    (1, "ESPN", "@ESPN"),
    (1, "The Herd", "@TheHerdwithColinCowherd"),
    (2, "Locked On Lakers", "@LockedOnLakers"),
)
KEYWORDS = re.compile(r"lakers|luka|lebron|reaves|redick", re.I)
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "m": "http://search.yahoo.com/mrss/",
}
BASE = "https://www.youtube.com"
MAX_VIDEOS = 20
MAX_ENTRIES = 20


def esc(value):
    return html.escape(str(value), quote=True)


def fetch(url, limit):
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; LakersCentralFeedProbe/1.0)",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",
    })
    with urlopen(req, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response exceeds size limit")
    return data


def channel_id(handle):
    try:
        opts={"quiet":True,"no_warnings":True,"skip_download":True,"extract_flat":True,"playlistend":1,"socket_timeout":10,"retries":0,"extractor_retries":0,"cachedir":False}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info=ydl.extract_info(f"{BASE}/{handle}",download=False)
        for k in ("channel_id","id","uploader_id"):
            v=info.get(k) or ""
            if re.fullmatch(r"UC[\w-]{22}",v): return v
    except Exception as e:
        print(f"yt-dlp resolve {handle}: {type(e).__name__}",file=sys.stderr)
    page=fetch(f"{BASE}/{handle}",8_000_000).decode("utf-8","replace")
    m=re.search(r'"externalId"\s*:\s*"(UC[\w-]{22})"',page)
    if m: return m.group(1)
    raise ValueError("Channel ID unavailable")

def episodes_rss(section, name, handle, now):
    cid = channel_id(handle)
    feed = ET.fromstring(fetch(
        f"{BASE}/feeds/videos.xml?channel_id={cid}", 1_000_000
    ))
    if feed.tag != f"{{{NS['a']}}}feed":
        raise ValueError("Invalid feed")
    if feed.findtext("yt:channelId", "", NS) != cid:
        raise ValueError("Channel mismatch")

    cutoff = now - timedelta(hours=36)
    result = []
    for entry in feed.findall("a:entry", NS)[:MAX_ENTRIES]:
        vid = entry.findtext("yt:videoId", "", NS)
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            continue
        try:
            raw = entry.findtext("a:published", "", NS)
            posted = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if posted.tzinfo is None or not cutoff <= posted <= now:
                continue
        except ValueError:
            continue

        title = entry.findtext("a:title", "", NS)
        desc = entry.findtext("m:group/m:description", "", NS)
        if section != 2 and not KEYWORDS.search(f"{title} {desc}"):
            continue
        result.append((section, posted, name, vid))
    return result


def episodes(section,name,handle,now):
    try: return episodes_rss(section,name,handle,now)
    except Exception as e: print(f"RSS {name}: {e}; yt-dlp tab",file=sys.stderr)
    opts={"quiet":True,"no_warnings":True,"skip_download":True,"extract_flat":True,"playlistend":40,"socket_timeout":15,"retries":0,"extractor_retries":0,"cachedir":False,"ignoreerrors":True}
    with yt_dlp.YoutubeDL(opts) as ydl: info=ydl.extract_info(f"{BASE}/{handle}/videos",download=False)
    out=[]; cutoff=now-timedelta(hours=48)
    for e in (info.get("entries") or [])[:40]:
        if not e: continue
        vid=e.get("id") or ""
        if not re.fullmatch(r"[\w-]{11}",vid): continue
        if section!=2 and not KEYWORDS.search((e.get("title") or "")+" "+(e.get("description") or "")): continue
        ts=e.get("timestamp") or e.get("release_timestamp")
        posted=datetime.fromtimestamp(ts,UTC) if ts else now
        if ts and posted<cutoff: continue
        out.append((section,posted if ts else None,name,vid))
        if section==2 and len(out)>=3: break
    print(f"Tab {name}: {len(out)}",file=sys.stderr)
    return out

def seconds(value):
    if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
        return int(value)
    return None


def extract(vid):
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 10,
        "retries": 0,
        "extractor_retries": 0,
        "fragment_retries": 0,
        "file_access_retries": 0,
        "cachedir": False, "ignore_no_formats_error": True,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(
            f"{BASE}/watch?v={vid}", download=False
        )
    duration = seconds(info.get("duration"))
    chapters = []
    for chapter in (info.get("chapters") or [])[:200]:
        start = seconds(chapter.get("start_time"))
        if start is not None and (not duration or start < duration):
            chapters.append(start)
    return duration, chapters, info.get('timestamp') or info.get('release_timestamp')


def metadata(vid):
    try:
        proc = subprocess.run(
            [sys.executable, __file__, "--metadata", vid],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=True,
            text=True,
        )
        return json.loads(proc.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        return None, [], None


def timestamp(dt):
    return dt.astimezone(PT).strftime("%b %d, %Y · %I:%M %p PT")


def runtime(total):
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def card(posted, name, vid):
    duration, chapters, ts = metadata(vid)
    if ts: posted=datetime.fromtimestamp(ts,UTC)
    url = f"{BASE}/watch?v={vid}"
    details = timestamp(posted) if posted else "Recent"
    if duration:
        details += f" · {runtime(duration)}"
    parts = [
        "<article>",
        f'<a class="episode" href="{esc(url)}">{esc(name)} ↗</a>',
        f"<p>{esc(details)}</p>",
    ]
    if chapters:
        parts.append('<nav aria-label="Chapters">')
        for number, start in enumerate(chapters, 1):
            link = f"{url}&t={start}s"
            parts.append(f'<a href="{esc(link)}">Chapter {esc(number)}</a>')
        parts.append("</nav>")
    parts.append("</article>")
    return "\n".join(parts)


HEADER = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Lakers | Spoiler-Free Watchlist</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#100b19;color:#f8f4ff;
font:16px/1.55 system-ui,sans-serif}
main{max-width:700px;margin:auto;padding:28px 18px 48px}
header{border-top:4px solid #fdb927;padding-top:14px}
h1,h2,p{margin:0 0 10px}
h1{font-size:clamp(1.65rem,6vw,2.3rem);line-height:1.2}
h2{color:#fdb927;font-size:1.25rem;margin-top:28px}
p,footer{color:#cfc4df;font-size:.92rem}
article{background:#251637;border:1px solid #49305f;
border-radius:14px;padding:16px;margin-bottom:12px}
article p{margin:5px 0 0}
a{color:#ffcf61;text-decoration:none}
a:hover,a:focus-visible{text-decoration:underline}
.episode{color:white;font-size:1.1rem;font-weight:700;
display:block;padding:5px 0}
nav{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
nav a{background:#42245f;padding:10px 13px;border-radius:9px;
font-size:.9rem;font-weight:600}
.notice{padding:12px 15px;background:#35253e;
border-left:3px solid #fdb927;border-radius:5px}
footer{border-top:1px solid #49305f;margin-top:30px;padding-top:16px}
</style>
</head>
<body>
<main>
<header>
<h1>Lakers Watchlist</h1>
"""


def build():
    now = datetime.now(UTC)
    items = []
    failed = False
    for section, name, handle in SOURCES:
        try:
            items.extend(episodes(section, name, handle, now))
        except Exception as error:
            failed = True
            print(f"Skipped {name}: {type(error).__name__}: {error}", file=sys.stderr)

    items.sort(key=lambda item: (item[0], -(item[1].timestamp() if item[1] else 0)))
    seen = set()
    groups = [[] for _ in SECTIONS]
    for section, posted, name, vid in items:
        if vid in seen:
            continue
        seen.add(vid)
        groups[section].append((posted, name, vid))
        if len(seen) >= MAX_VIDEOS:
            break

    body = []
    for heading, group in zip(SECTIONS, groups):
        if group:
            group.sort(key=lambda item: item[0].timestamp() if item[0] else 0, reverse=True)
            body.append(f"<section><h2>{esc(heading)}</h2>")
            body.extend(card(*item) for item in group)
            body.append("</section>")

    page = [
        HEADER,
        f"<p>Updated {esc(timestamp(datetime.now(UTC)))}</p>",
        "<p>Titles are hidden to avoid spoilers. YouTube may show its own "
        "title after you tap a link.</p>",
        "</header>",
    ]
    if failed:
        page.append('<p class="notice">Some sources could not be checked. '
                    'This list may be incomplete.</p>')
    if not seen:
        page.append('<p class="notice">No matching videos found in the '
                    'last 36 hours.</p>')
    page.extend(body)
    page.append("""<footer>Showing videos from the last 36 hours.
If the Updated time is old, this page may be stale.</footer>
</main>
</body>
</html>
""")
    Path("index.html").write_text("\n".join(page), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--metadata":
        print(json.dumps(extract(sys.argv[2])))
    else:
        build()
