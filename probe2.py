import html
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.networking import Request

CHANNELS = {
    "ESPN LA": ["@ESPNLA"],
    "Locked On Lakers": ["@LockedOnLakers"],
    "ESPN": ["@ESPN"],
    "The Herd": ["@TheHerd", "@TheHerdOnFS1", "@ColinCowherd",
                 "@HerdOnFS1", "@TheHerdwithColinCowherd"],
}
WORDS = {w: re.compile(rf"\b{w}\b", re.I) for w in ("Lakers", "Luka", "LeBron")}
STAMP = r"(?:\d{2,}:)?\d{2}:\d{2}\.\d{3}"
TIMING = re.compile(rf"(?m)^({STAMP})[ \t]+-->[ \t]+{STAMP}[^\n]*$")


class Quiet:
    def debug(self, *args): pass
    def warning(self, *args): pass
    def error(self, *args): pass


def seconds(stamp):
    total = 0.0
    for part in stamp.split(":"):
        total = total * 60 + float(part)
    return round(total, 3)


def summarize_vtt(data):
    vtt = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    if not re.match(r"^WEBVTT(?:[ \t\n]|$)", vtt):
        raise ValueError("invalid VTT")
    hits = {word: [] for word in WORDS}
    cues = 0
    for block in re.split(r"\n[ \t]*\n", vtt):
        if block.startswith(("NOTE", "STYLE", "REGION")):
            continue
        timing = TIMING.search(block)
        if timing is None:
            continue
        cues += 1
        payload = html.unescape(re.sub(r"<[^>]*>", "", block[timing.end():]))
        for word, pattern in WORDS.items():
            if pattern.search(payload):
                hits[word].append(seconds(timing[1]))
    return cues, {w: {"count": len(times), "timestamps_seconds": times}
                  for w, times in hits.items()}


def english_track(ydl, info, tracks):
    codes = sorted(c for c in tracks if c == "en" or c.startswith("en-"))
    codes.sort(key=lambda c: (c != "en-orig", c != "en"))
    attempted = False
    for code in codes:
        for fmt in tracks[code]:
            if fmt.get("ext") != "vtt" or not fmt.get("url"):
                continue
            attempted = True
            try:
                headers = {**(info.get("http_headers") or {}),
                           **(fmt.get("http_headers") or {})}
                with ydl.urlopen(Request(fmt["url"], headers=headers)) as response:
                    cues, hits = summarize_vtt(response.read())
                return True, "fetched", code, cues, hits
            except Exception:
                continue
    return False, "fetch_error" if attempted else "no_english_vtt", None, None, None


def resolve(ydl, name, attempts):
    for handle in CHANNELS[name]:
        attempt = {"handle": handle, "status": "error"}
        attempts.append(attempt)
        try:
            url = "https://www.youtube.com/" + handle + "/videos"
            with ydl.urlopen(Request(url)) as response:
                if response.status != 200:
                    continue
            tab = ydl.extract_info(url, download=False, process=False)
            channel_id = tab.get("channel_id")
            actual = urlsplit(tab.get("uploader_url") or "").path.strip("/")
            if not channel_id or actual.casefold() != handle.casefold():
                attempt["status"] = "identity_unverified"
                continue
            if name == "The Herd":
                label = tab.get("channel") or ""
                bio = label + " " + (tab.get("description") or "")
                if not (re.search(r"\bherd\b", label, re.I)
                        and re.search(r"\bColin\s+Cowherd\b", bio, re.I)):
                    attempt["status"] = "identity_unverified"
                    continue
            attempt["status"] = "resolved"
            return handle, channel_id, tab
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                attempt["status"] = "404"
    return None, None, None


def probe(ydl, name):
    attempts, videos = [], []
    handle, channel_id, tab = resolve(ydl, name, attempts)
    result = {"resolution": {"attempts": attempts, "verified_handle": handle},
              "videos": videos, "selection": "unresolved", "metadata_errors": 0}
    if tab is None:
        return result
    seen = set()
    try:
        for entry in tab["entries"]:
            try:
                vid = entry["id"]
                if not re.fullmatch(r"[\w-]{11}", vid, re.ASCII):
                    raise ValueError("invalid ID")
                if vid in seen:
                    continue
                seen.add(vid)
                if entry.get("duration") is not None and entry["duration"] < 1200:
                    continue
                info = ydl.extract_info("https://www.youtube.com/watch?v=" + vid,
                                        download=False)
                if info["channel_id"] != channel_id or info["id"] != vid:
                    raise ValueError("identity mismatch")
                if info.get("live_status") in ("is_live", "is_upcoming"):
                    continue
                if info["duration"] < 1200:
                    continue
                tracks = info.get("automatic_captions") or {}
                ok, status, code, cues, hits = english_track(ydl, info, tracks)
                videos.append({
                    "channel": name, "video_id": vid,
                    "duration_seconds": info["duration"],
                    "upload_date": info.get("upload_date"),
                    "chapters_count": len(info.get("chapters") or []),
                    "automatic_caption_languages": sorted(tracks),
                    "caption_track_fetched": ok, "caption_status": status,
                    "fetched_language": code, "cue_count": cues, "keywords": hits,
                })
            except Exception:
                result["metadata_errors"] += 1
            if len(videos) == 2:
                break
        result["selection"] = "partial" if result["metadata_errors"] else (
            "two_found" if len(videos) == 2 else "listing_exhausted")
    except Exception:
        result["selection"] = "listing_error"
    return result


if __name__ == "__main__":
    report = {
        "channels": {},
        "herd_podcast_transcript_link": "skipped_no_feed_known",
        "caveats": [
            "Selection follows the public Videos tab in default newest-first order.",
            "A metadata error can hide a newer qualifying upload.",
            "Only attempted handles have results. Resolution stops at the first match.",
            "Zero chapters means none were returned by the extractor.",
            "Fetch status covers automatic English VTT only. English may be translated.",
            "Each keyword counts once per matching cue at cue start time. Rolling "
            "captions can repeat speech across cues.",
            "The earlier probe summary supplied no Herd podcast feed address.",
        ],
    }
    opts = {"logger": Quiet(), "quiet": True, "no_warnings": True,
            "skip_download": True, "cachedir": False, "socket_timeout": 20,
            "ignore_no_formats_error": True}
    with yt_dlp.YoutubeDL(opts) as client:
        for channel in CHANNELS:
            report["channels"][channel] = probe(client, channel)
    Path("probe2.json").write_text(json.dumps(report, indent=2) + "\n",
                                   encoding="utf-8")
