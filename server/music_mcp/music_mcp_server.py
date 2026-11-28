# -*- coding: utf-8 -*-
"""
Music MCP server cho Xiaozhi (test build).

Tool: resolve_music(query) -> JSON string
  {found: bool, reason: "ok"|"not_found"|"download_failed",
   title, uploader, file (duong dan tuyet doi trong container), cached: bool,
   duration, source_url}

Nguon (theo thu tu uu tien):
  1) YouTube: tim bai qua kara-resolver tren VPS mail (IP ISP khong bi
     bot-check; resolver chay yt-dlp search tren VPS mail). File audio lay
     qua endpoint stream cong khai cua chinh app karaoke (app resolve bang
     yt-dlp tren VPS mail roi proxy bytes; URL googlevideo troi IP nen AWS
     khong fetch thang duoc) - tai song song nhieu range cho nhanh, loi thi
     fallback nhan file tu resolver qua Tailscale. Convert MP3 tai day.
  2) SoundCloud qua yt-dlp (fallback khi YouTube khong co bai).
Cache: thu muc chia se voi container xiaozhi (data/music_cache), tran 150MB, LRU.
"""
import difflib
import json
import os
import re
import sys
import threading
import time
import unicodedata

sys.path.insert(0, "/opt/music_mcp/yt_dlp_lib")

from mcp.server.mcpserver import MCPServer  # noqa: E402

CACHE_DIR = os.environ.get(
    "MUSIC_CACHE_DIR", "/opt/xiaozhi-esp32-server/data/music_cache"
)
MAX_CACHE_BYTES = int(os.environ.get("MUSIC_CACHE_MAX_MB", "150")) * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024
INDEX_PATH = os.path.join(CACHE_DIR, "index.json")

os.makedirs(CACHE_DIR, exist_ok=True)

_lock = threading.Lock()
_index = {}  # norm_query -> {file,title,uploader,size,last_used,url}

# --- Nguon YouTube qua kara-resolver (VPS mail) ---
RESOLVER_URL = os.environ.get(
    "RESOLVER_URL", "http://100.112.124.91:8770"
).rstrip("/")
RESOLVER_TOKEN_FILE = os.environ.get(
    "RESOLVER_TOKEN_FILE", "/opt/xiaozhi-esp32-server/data/.resolver_token"
)


def _resolver_token():
    try:
        with open(RESOLVER_TOKEN_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _resolver_post(path, payload, timeout):
    import urllib.request

    token = _resolver_token()
    if not token:
        raise RuntimeError("thieu token resolver")
    req = urllib.request.Request(
        RESOLVER_URL + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Resolver-Token": token,
        },
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _yt_search_candidates(query):
    with _resolver_post("/search", {"query": query}, timeout=45) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = []
    for c in data.get("candidates") or []:
        vid = c.get("id")
        if not vid:
            continue
        out.append({
            "id": vid,
            "title": c.get("title") or "",
            "uploader": c.get("uploader") or "",
            "duration": c.get("duration") or 0,
            "webpage_url": c.get("url")
            or f"https://www.youtube.com/watch?v={vid}",
        })
    return out


KARA_STREAM_BASE = os.environ.get(
    "KARA_STREAM_BASE", "https://khoavila.io.vn/api/stream"
)


def _pull_public_stream(video_id, m4a_path):
    """Tai m4a qua endpoint stream CONG KHAI cua chinh app karaoke
    (/api/stream/:id - yt-dlp resolve tren VPS mail + proxy bytes).

    Ly do: duong Tailscale AWS<->mail di qua DERP relay chi dat ~10KB/s,
    khong tai noi file nhac; duong public nhanh hon nhieu khi tai song song
    nhieu range (moi flow bi gioi han ~20-30KB/s nen phai ghep chunk).
    Loi thi nem exception de caller fallback ve resolver/Tailscale.
    """
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    url = f"{KARA_STREAM_BASE}/{video_id}"
    chunk_size = 512 * 1024

    def fetch_range(start, end):
        req = urllib.request.Request(
            url,
            headers={
                "Range": f"bytes={start}-{end}",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 "
                "Safari/537.36",
                "Referer": "https://www.youtube.com/",
            },
        )
        with urllib.request.urlopen(req, timeout=45) as r:
            if r.status != 206:
                raise RuntimeError(f"stream tra HTTP {r.status}, khong phai 206")
            cr = r.headers.get("Content-Range") or ""
            total = None
            if "/" in cr:
                try:
                    total = int(cr.rsplit("/", 1)[1])
                except ValueError:
                    total = None
            return r.read(), total

    first, total = fetch_range(0, chunk_size - 1)
    if not total or total <= 0:
        raise RuntimeError("khong lay duoc kich thuoc file stream")
    if total > MAX_FILE_BYTES:
        raise RuntimeError(f"file qua lon: {total} bytes")
    parts = {0: first}
    ranges = []
    start = chunk_size
    while start < total:
        ranges.append((start, min(start + chunk_size, total) - 1))
        start += chunk_size

    def job(rg):
        s, e = rg
        for attempt in range(2):
            try:
                data, _ = fetch_range(s, e)
                if len(data) == e - s + 1:
                    return s, data
            except Exception:
                if attempt == 1:
                    raise
        raise RuntimeError(f"range {s}-{e} sai kich thuoc")

    if ranges:
        with ThreadPoolExecutor(max_workers=12) as ex:
            for s, data in ex.map(job, ranges):
                parts[s] = data
    with open(m4a_path, "wb") as f:
        for s in sorted(parts):
            f.write(parts[s])
    if os.path.getsize(m4a_path) != total:
        raise RuntimeError("file ghep sai kich thuoc")


def _yt_download(video_id):
    """Tai m4a ve cache roi convert sang MP3 128k. Tra duong dan mp3.

    Thu tu: (1) stream cong khai cua app kara (nhanh, tai range song song);
    (2) fallback: resolver qua Tailscale (cham nhung doc lap voi app kara).
    """
    import subprocess

    m4a_path = os.path.join(CACHE_DIR, f"{video_id}.m4a")
    mp3_path = os.path.join(CACHE_DIR, f"{video_id}.mp3")
    try:
        _pull_public_stream(video_id, m4a_path)
    except Exception as e:
        print(f"[music-mcp] public stream loi {video_id}: "
              f"{type(e).__name__}: {e} -> fallback resolver",
              file=sys.stderr)
        with _resolver_post("/fetch", {"id": video_id}, timeout=45) as r:
            with open(m4a_path, "wb") as f:
                while True:
                    chunk = r.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", m4a_path,
             "-codec:a", "libmp3lame", "-b:a", "128k", mp3_path],
            check=True, timeout=120,
        )
    finally:
        try:
            os.remove(m4a_path)
        except OSError:
            pass
    return mp3_path


_YT_TITLE_CUT = re.compile(
    r"\s*[\|\u2013-]\s*official[^|\]]*$"
    r"|\s*[\(\[]\s*official[^\)\]]*[\)\]]\s*$"
    r"|\s+official\s+(music\s+)?video\s*$",
    re.IGNORECASE,
)


def _clean_yt_title(t):
    t = (t or "").strip()
    for _ in range(3):
        new = _YT_TITLE_CUT.sub("", t).strip(" |-")
        if new == t:
            break
        t = new
    return t


def _load_index():
    global _index
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            _index = json.load(f)
    except Exception:
        _index = {}
    # don cac entry tro toi file da bi xoa
    for k in list(_index.keys()):
        if not os.path.exists(_index[k].get("file", "")):
            del _index[k]


def _save_index():
    tmp = INDEX_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_index, f, ensure_ascii=False)
    os.replace(tmp, INDEX_PATH)


def _normalize(s):
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D")
    return re.sub(r"\s+", " ", s.lower()).strip()


_BAD_WORDS = [
    "remix", "speed up", "sped up", "mashup", "cover", "karaoke",
    "nightcore", "8d", "lofi", "lo-fi", "slowed", "reverb", "beat",
    "instrumental", "piano", "guitar", "nhac che", "parody",
    "making", "behind the scenes", "hau truong", "teaser", "trailer",
    "reaction", "fanmade", "live", "loi viet",
]
_STOP_TOKENS = {
    "bai", "hat", "cua", "ca", "si", "nhac", "nghe", "mo", "phat",
    "cho", "anh", "em", "mot", "ban", "the", "song", "music",
}


def _score(q_norm, q_tokens, cand):
    title = cand.get("title") or ""
    uploader = cand.get("uploader") or ""
    t_norm = _normalize(title)
    hay = t_norm + " " + _normalize(uploader)
    hay_tokens = set(hay.split())
    inter = len(q_tokens & hay_tokens)
    coverage = inter / max(1, len(q_tokens))
    ratio = difflib.SequenceMatcher(None, q_norm, t_norm).ratio()
    score = 0.65 * coverage + 0.35 * ratio
    d = cand.get("duration") or 0
    if d and (d < 45 or d > 900):
        score *= 0.6
    for w in _BAD_WORDS:
        if w in t_norm and w not in q_norm:
            score *= 0.55
    # Uu tien kenh chinh chu: ten kenh trung ten ca si trong query
    # (tranh ban re-upload cua kenh la duoc diem ratio cao hon).
    up = _normalize(uploader)
    if up and len(up) >= 4 and (
        up in q_norm or any(t in up for t in q_tokens if len(t) >= 4)
    ):
        score *= 1.3
    return score, inter


def _evict_lru(protect_path):
    """Xoa cac file it dung nhat cho den khi tong dung luong <= tran."""
    total = 0
    files = []
    for name in os.listdir(CACHE_DIR):
        if name.endswith(".mp3"):
            p = os.path.join(CACHE_DIR, name)
            sz = os.path.getsize(p)
            total += sz
            files.append((p, sz))
    if total <= MAX_CACHE_BYTES:
        return
    last_used = {}
    for ent in _index.values():
        last_used[ent.get("file")] = ent.get("last_used", 0)
    files.sort(key=lambda x: last_used.get(x[0], os.path.getmtime(x[0])))
    for p, sz in files:
        if total <= MAX_CACHE_BYTES:
            break
        if p == protect_path:
            continue
        try:
            os.remove(p)
        except OSError:
            continue
        total -= sz
        for k in list(_index.keys()):
            if _index[k].get("file") == p:
                del _index[k]


def _search_candidates(query):
    import yt_dlp

    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "noplaylist": True, "socket_timeout": 15,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"scsearch8:{query}", download=False)
    return [e for e in (info.get("entries") or []) if e]


def _download(url, track_id):
    import yt_dlp

    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "format": "bestaudio/best",
        "outtmpl": os.path.join(CACHE_DIR, "%(id)s.%(ext)s"),
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
             "preferredquality": "128"}
        ],
        "socket_timeout": 15, "retries": 2,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    path = os.path.join(CACHE_DIR, f"{info.get('id', track_id)}.mp3")
    if not os.path.exists(path):
        # du phong: tim file mp3 bat dau bang id
        for name in os.listdir(CACHE_DIR):
            if name.startswith(str(info.get("id", track_id))) and name.endswith(".mp3"):
                path = os.path.join(CACHE_DIR, name)
                break
    return info, path


def _passes(q_tokens, s, inter, cand):
    """Nguong chap nhan ung vien - dung chung cho ca YouTube va SoundCloud."""
    coverage = inter / max(1, len(q_tokens))
    distinctive = {t for t in q_tokens if len(t) >= 3 and t not in _STOP_TOKENS}
    title_tokens = set(_normalize(cand.get("title") or "").split())
    has_distinctive = bool(distinctive & title_tokens) if distinctive else True
    return s >= 0.40 and coverage >= 0.5 and has_distinctive


def _try_youtube(query, q_norm, q_tokens):
    """Thu nguon YouTube qua resolver. Tra dict ket qua, hoac None de fallback."""
    try:
        cands = _yt_search_candidates(query)
    except Exception as e:
        print(f"[music-mcp] resolver search loi: {type(e).__name__}: {e}",
              file=sys.stderr)
        return None
    scored = []
    for c in cands:
        s, inter = _score(q_norm, q_tokens, c)
        scored.append((s, inter, c))

    def _artist_match(c):
        up = _normalize(c.get("uploader") or "")
        return 1 if (up and len(up) >= 4 and up in q_norm) else 0

    # Kenh trung ten ca si trong query (kenh chinh chu) len truoc,
    # sau do moi xet diem - tranh re-upload thang nho bien do diem hep.
    scored.sort(key=lambda x: (_artist_match(x[2]), x[0]), reverse=True)
    for s, inter, cand in scored[:4]:
        if not _passes(q_tokens, s, inter, cand):
            continue
        vid = cand.get("id")
        if not vid:
            continue
        url = cand.get("webpage_url")
        title = _clean_yt_title(cand.get("title"))
        uploader = cand.get("uploader") or ""
        duration = cand.get("duration") or 0
        cached_path = os.path.join(CACHE_DIR, f"{vid}.mp3")
        if os.path.exists(cached_path):
            _index[q_norm] = {
                "file": cached_path, "title": title, "uploader": uploader,
                "size": os.path.getsize(cached_path), "last_used": time.time(),
                "url": url, "duration": duration, "source": "youtube",
            }
            _save_index()
            return {
                "found": True, "reason": "ok", "cached": True,
                "source": "youtube", "title": title, "uploader": uploader,
                "file": cached_path, "duration": duration, "source_url": url,
            }
        try:
            path = _yt_download(vid)
        except Exception as e:
            print(f"[music-mcp] resolver fetch loi {vid}: "
                  f"{type(e).__name__}: {e}", file=sys.stderr)
            continue
        if not os.path.exists(path):
            continue
        size = os.path.getsize(path)
        if size > MAX_FILE_BYTES:
            try:
                os.remove(path)
            except OSError:
                pass
            continue
        _index[q_norm] = {
            "file": path, "title": title, "uploader": uploader,
            "size": size, "last_used": time.time(), "url": url,
            "duration": duration, "source": "youtube",
        }
        _evict_lru(protect_path=path)
        _save_index()
        return {
            "found": True, "reason": "ok", "cached": False,
            "source": "youtube", "title": title, "uploader": uploader,
            "file": path, "duration": duration, "source_url": url,
        }
    return None


def resolve_music_impl(query):
    query = (query or "").strip()
    if not query:
        return {"found": False, "reason": "not_found"}
    q_norm = _normalize(query)
    q_tokens = set(q_norm.split())

    with _lock:
        _load_index()
        hit = _index.get(q_norm)
        if hit and os.path.exists(hit["file"]):
            hit["last_used"] = time.time()
            _save_index()
            return {
                "found": True, "reason": "ok", "cached": True,
                "source": hit.get("source", ""),
                "title": hit["title"], "uploader": hit.get("uploader", ""),
                "file": hit["file"], "duration": hit.get("duration", 0),
                "source_url": hit.get("url", ""),
            }

        # Uu tien 1: YouTube qua resolver tren VPS mail
        yt = _try_youtube(query, q_norm, q_tokens)
        if yt:
            return yt

        # Uu tien 2 (fallback): SoundCloud
        try:
            cands = _search_candidates(query)
        except Exception as e:
            return {"found": False, "reason": "download_failed",
                    "error": f"search: {type(e).__name__}: {str(e)[:200]}"}

        scored = []
        for c in cands:
            s, inter = _score(q_norm, q_tokens, c)
            scored.append((s, inter, c))
        scored.sort(key=lambda x: x[0], reverse=True)

        distinctive = {t for t in q_tokens if len(t) >= 3 and t not in _STOP_TOKENS}
        for s, inter, cand in scored[:3]:
            coverage = inter / max(1, len(q_tokens))
            title_tokens = set(_normalize(cand.get("title") or "").split())
            has_distinctive = bool(distinctive & title_tokens) if distinctive else True
            if s < 0.40 or coverage < 0.5 or not has_distinctive:
                continue
            url = cand.get("webpage_url")
            if not url:
                continue
            # Bai nay da co file trong cache (theo id) -> dung lai, khoi tai lai
            cached_path = os.path.join(CACHE_DIR, f"{cand.get('id')}.mp3")
            if cand.get("id") and os.path.exists(cached_path):
                info = {
                    "title": cand.get("title"),
                    "uploader": cand.get("uploader"),
                    "duration": cand.get("duration"),
                }
                path = cached_path
                _index[q_norm] = {
                    "file": path, "title": (info["title"] or "").strip(),
                    "uploader": info["uploader"] or "",
                    "size": os.path.getsize(path), "last_used": time.time(),
                    "url": url, "duration": info["duration"] or 0,
                }
                _index[q_norm]["source"] = "soundcloud"
                _save_index()
                return {
                    "found": True, "reason": "ok", "cached": True,
                    "source": "soundcloud",
                    "title": _index[q_norm]["title"],
                    "uploader": _index[q_norm]["uploader"], "file": path,
                    "duration": _index[q_norm]["duration"], "source_url": url,
                }
            try:
                info, path = _download(url, cand.get("id"))
            except Exception:
                continue
            if not os.path.exists(path):
                continue
            size = os.path.getsize(path)
            if size > MAX_FILE_BYTES:
                try:
                    os.remove(path)
                except OSError:
                    pass
                continue
            title = (info.get("title") or cand.get("title") or "").strip()
            uploader = info.get("uploader") or cand.get("uploader") or ""
            _index[q_norm] = {
                "file": path, "title": title, "uploader": uploader,
                "size": size, "last_used": time.time(), "url": url,
                "duration": info.get("duration") or cand.get("duration") or 0,
            }
            _index[q_norm]["source"] = "soundcloud"
            _evict_lru(protect_path=path)
            _save_index()
            return {
                "found": True, "reason": "ok", "cached": False,
                "source": "soundcloud",
                "title": title, "uploader": uploader, "file": path,
                "duration": info.get("duration") or cand.get("duration") or 0,
                "source_url": url,
            }
        return {"found": False, "reason": "not_found"}


mcp = MCPServer("music-mcp")


@mcp.tool()
def resolve_music(query: str) -> str:
    """Tim bai hat theo ten bai/ca si: uu tien YouTube (qua resolver tren VPS
    mail), fallback SoundCloud. Tai ve MP3 va cache lai.
    Tra ve JSON: found, title, uploader, file (duong dan file MP3 de phat),
    cached, duration, source_url, source (youtube|soundcloud)."""
    _t0 = time.time()
    try:
        _out = resolve_music_impl(query)
        print(f"[music-mcp] resolve {query!r} -> found={_out.get('found')} "
              f"source={_out.get('source')} cached={_out.get('cached')} "
              f"reason={_out.get('reason')} in {time.time() - _t0:.1f}s",
              file=sys.stderr, flush=True)
        return json.dumps(_out, ensure_ascii=False)
    except Exception as e:
        return json.dumps(
            {"found": False, "reason": "download_failed",
             "error": f"{type(e).__name__}: {str(e)[:200]}"},
            ensure_ascii=False,
        )


if __name__ == "__main__":
    _load_index()
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8765)
