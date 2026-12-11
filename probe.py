import datetime
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


YOUTUBE = "https://www.youtube.com"
CHANNEL = r"UC[A-Za-z0-9_-]{22}"
VIDEO = r"[A-Za-z0-9_-]{11}"
LIMIT = 8 * 1024 * 1024
rows = []


def fetch(source, url):
    parts = urllib.parse.urlsplit(url)
    row = {"source": source, "url": parts.netloc + parts.path, "http_status": None}
    rows.append(row)
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; LakersCentralFeedProbe/1.0)",
        "Accept-Language": "en-US,en;q=0.8",
    })
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            row["http_status"] = response.status
            body = response.read(LIMIT + 1)
            if len(body) <= LIMIT:
                return row, body
            row["error"] = "response exceeds size limit"
    except urllib.error.HTTPError as exc:
        row.update(http_status=exc.code, error="HTTP request failed")
        exc.close()
    except (OSError, ValueError, EOFError):
        row["error"] = "request failed"
    except Exception:
        row["error"] = "response could not be read"
    return row, None


def published(value):
    value = (value or "").strip()
    try:
        stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%d %b %Y %H:%M:%S %z"):
            try:
                stamp = datetime.datetime.strptime(value.replace("GMT", "+0000"), fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(datetime.timezone.utc).isoformat()


def feed(source, url, homepage=False):
    row, body = fetch(source, url)
    row["feed_found"] = "unknown"
    if body is None:
        return None
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, LookupError, ValueError):
        if re.search(br"<(?:!doctype\s+html|html)\b", body[:4096], re.I):
            row["feed_found"] = "no"
        else:
            row["error"] = "unrecognized feed response"
        return None

    kind = root.tag.split("}")[-1]
    if kind == "rss" and root.find("channel") is not None:
        entries = root.findall("./channel/item")
        date_tag = "pubDate"
    elif root.tag == "{http://www.w3.org/2005/Atom}feed":
        entries = root.findall("{*}entry")
        date_tag = "{*}published"
    else:
        row["feed_found"] = "no"
        return None

    dated = [(published(entry.findtext(date_tag)), entry) for entry in entries]
    newest = max((pair for pair in dated if pair[0]), key=lambda p: p[0], default=None)
    row.update(feed_found="yes", item_count=len(entries),
               latest_published=newest[0] if newest else None)
    if entries and any(date is None for date, _ in dated):
        row.update(latest_published=None, error="missing or unreadable publication date")
        return None
    return newest[1] if newest else None


def inspect_video(source, video):
    url = YOUTUBE + "/watch?v=" + video
    row, body = fetch(source, url)
    row.update(captions="unknown", chapters_or_timestamps="unknown")
    if body is None:
        return
    page = body.decode("utf-8", "replace")
    match = re.search(r"\bytInitialPlayerResponse\s*=\s*", page)
    try:
        player = json.JSONDecoder().raw_decode(page, match.end())[0] if match else {}
    except ValueError:
        player = {}
    details = player.get("videoDetails", {})
    if (details.get("videoId") != video
            or player.get("playabilityStatus", {}).get("status") != "OK"):
        row["error"] = "playable video metadata unavailable"
        return

    tracks = player.get("captions", {}).get("playerCaptionsTracklistRenderer", {})
    if "captionTracks" in tracks:
        row["captions"] = "yes" if tracks["captionTracks"] else "no"
    if (re.search(r'"(?:chapterRenderer|macroMarkersListItemRenderer)"\s*:', page)
            or re.search(r"(?m)^\s*(?:\d{1,2}:)?\d{1,3}:[0-5]\d\b",
                         details.get("shortDescription", ""))):
        row["chapters_or_timestamps"] = "yes"


def youtube(source, handle):
    row, body = fetch(source, YOUTUBE + "/@" + handle)
    if body is None:
        return
    page = body.decode("utf-8", "replace")
    metadata = re.search(r'"channelMetadataRenderer"\s*:\s*', page)
    channel = None
    if metadata:
        try:
            obj = json.JSONDecoder().raw_decode(page, metadata.end())[0]
            channel = obj.get("externalId")
        except (ValueError, AttributeError):
            pass
    if not re.fullmatch(CHANNEL, channel or ""):
        match = re.search(
            rf'<link\b[^>]*\brel=["\']canonical["\'][^>]*\bhref=["\']'
            rf'https://www\.youtube\.com/channel/({CHANNEL})["\']', page, re.I)
        channel = match.group(1) if match else None
    if not channel:
        row["error"] = "channel ID unavailable"
        return
    entry = feed(source, YOUTUBE + "/feeds/videos.xml?channel_id=" + channel)
    if entry is not None:
        video = entry.findtext("{http://www.youtube.com/xml/schemas/2015}videoId", "")
        if re.fullmatch(VIDEO, video):
            inspect_video(source, video)
        else:
            rows[-1]["error"] = "newest entry lacks a valid video ID"


def main():
    for source, handle in (
        ("Locked On Lakers", "LockedOnLakers"),
        ("ESPN LA (Sedano & Kap, Mason & Ireland)", "ESPNLA"),
        ("First Take / ESPN", "ESPN"),
        ("The Herd / Colin Cowherd", "TheHerdOnFS1"),
    ):
        youtube(source, handle)

    for url in (
        "https://feeds.megaphone.fm/LKN7789296724",
        "https://feeds.simplecast.com/8hLLYbcf",
        "https://lockedonlakers.libsyn.com/rss",
    ):
        feed("Locked On Lakers podcast candidate", url)

    base = "https://spectrumsportsnet.com"
    for path in ("/", "/feed", "/rss"):
        feed("Access SportsNet", base + path)

    json.dump(rows, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
