# -*- coding: utf-8 -*-
"""
[GF ONLINE-SRC] Engine lay noi dung truyen tu web cho plugin library.

Viec cua module nay:
  - fetch_html(url): tai trang, lich su (cach nhau >= DELAY_PER_HOST giay
    cho moi host), UA trinh duyet thong thuong, gioi han dung luong.
  - parse_toc(html, base_url): trich MUC LUC chuong/hoi/tap tu trang muc
    luc cua mot truyen (link co mau "Chuong 12", "Hoi 40", "Tap 3"...),
    tra ve danh sach sap xep dung thu tu.
  - parse_story_links(html, base_url): trich danh sach TRUYEN tu trang
    danh muc (category) hoac trang chu nguon.
  - parse_chapter_text(html): trich TEXT SACH cua mot chuong (bo nav,
    quang cao, menu; uu tien container noi dung lon nhat).
  - get_toc(url) / get_story_list(url) / get_chapter_text(url): ban co
    CACHE tren dia (chi cache TEXT va cau truc muc luc, KHONG cache am
    thanh). get_toc tu leo len trang muc luc cua sach neu URL truyen
    vao la mot trang chuong le.

Chi dung thu vien chuan + bs4 (da co san trong container, giong
web_search.py). Moi ham deu la ham dong bo (blocking) - phia plugin
goi qua asyncio.to_thread.
"""
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
import urllib.request
from urllib.parse import urljoin, urlparse, parse_qsl, urlencode, urlunparse

CACHE_DIR = "/opt/xiaozhi-esp32-server/data/library_cache"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
TIMEOUT = 25
MAX_BYTES = 3_000_000
DELAY_PER_HOST = 1.2
MAX_TOC_PAGES = 12
MAX_LIST_PAGES = 5

_host_lock = threading.Lock()
_host_last = {}

_CHAP_WORD = r"(?:chương|chuong|hồi|hoi|tập|tap|phần|phan|quyển|quyen|chapter|chap|bài|bai)"
_CHAP_TEXT_RE = re.compile(_CHAP_WORD + r"\s*(\d{1,5})", re.I)
_CHAP_SLUG_RE = re.compile(
    r"(?:chuong|ho-i|hoi|tap|chap|chapter|phan|quyen)[-/]?(\d{1,5})(?:\b|[-/])", re.I)
_FINAL_TEXT_RE = re.compile(
    r"(hồi kết|chương cuối|tập cuối|phần cuối|kết thúc|hậu truyện|ngoại truyện.*kết)", re.I)
_JUNK_LINE_RE = re.compile(
    r"(đọc truyện tại|đọc truyện online|nguồn truyện|tải truyện|"
    r"advertisement|quảng cáo|all rights reserved|copyright ©|"
    r"đánh giá bài viết|chia sẻ bài viết|bình luận \(\d|facebook|zalo|telegram|"
    r"ngày đăng\s*:|lượt xem|phút đọc|phiên bản mang tên bé|miễn phí cổ tích|"
    r"lọc thêm trong thư viện|trang chủ\s+chủ đề)",
    re.I)
_SKIP_LINK_RE = re.compile(
    r"(dang-nhap|dang-ky|login|register|tim-kiem|search|the-loai|danh-muc|chu-de/|"
    r"category|tag/|tac-gia|author|rss|feed|sitemap|lien-he|contact|"
    r"gioi-thieu|about|dieu-khoan|chinh-sach|privacy|huong-dan)",
    re.I)
_CONTAINER_HINT_RE = re.compile(
    r"(chapter[-_]?content|chapter[-_]?c|entry[-_]?content|post[-_]?content|"
    r"detail[-_]?content|reading|article|main[-_]?text|content)",
    re.I)
_JUNK_CLASS_RE = re.compile(
    r"(sidebar|widget|advert|banner|popup|social|share|comment|recommend|"
    r"related|menu|navbar|breadcrumb|pagination|footer|header)",
    re.I)


def _nfc(s):
    return unicodedata.normalize("NFC", s or "")


def _polite_wait(host):
    with _host_lock:
        now = time.monotonic()
        wait = _host_last.get(host, 0.0) + DELAY_PER_HOST - now
        if wait > 0:
            time.sleep(wait)
        _host_last[host] = time.monotonic()


def fetch_html(url):
    """Tai mot trang, tra (final_url, html_text)."""
    host = urlparse(url).netloc
    _polite_wait(host)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,*/*",
        "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.5",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read(MAX_BYTES)
        charset = r.headers.get_content_charset() or "utf-8"
        final_url = r.geturl()
    return final_url, raw.decode(charset, errors="replace")


def _soup(html):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "form",
                     "nav", "header", "footer", "aside", "ins", "svg"]):
        tag.decompose()
    return soup


def _clean_title(raw, fallback=""):
    t = _nfc(re.sub(r"\s+", " ", raw or "")).strip()
    # Cat hau to ten site kieu "Tieu de | TenSite" / "Tieu de - TenSite.com"
    for sep in (" | ", " – ", " — "):
        if sep in t:
            head = t.split(sep)[0].strip()
            if len(head) >= 4:
                t = head
                break
    return t or fallback


def _page_title(soup, url):
    h1 = soup.find("h1")
    if h1:
        t = _clean_title(h1.get_text(" ", strip=True))
        if len(t) >= 3:
            return t
    if soup.title:
        return _clean_title(soup.title.get_text(" ", strip=True), url)
    return url


def _chapter_number(text, href):
    """So chuong tu nhan link hoac slug; None neu khong do duoc.
    Chuong cuoi (hoi ket...) tra ve so rat lon de sap xep cuoi cung."""
    t = _nfc(text or "")
    if _FINAL_TEXT_RE.search(t):
        return 10 ** 9
    m = _CHAP_TEXT_RE.search(t)
    if m:
        return int(m.group(1))
    m = _CHAP_SLUG_RE.search(href or "")
    if m:
        return int(m.group(1))
    if re.search(r"(hoi-ket|chuong-cuoi|ket-thuc)", href or "", re.I):
        return 10 ** 9
    return None


def _trailing_id(href):
    m = re.search(r"/(\d{2,})(?:\.html)?/?$", href or "")
    return int(m.group(1)) if m else None


def parse_toc(html, base_url):
    """Trich muc luc chuong/hoi/tap. Tra {"title":..., "chapters":[...]}."""
    soup = _soup(html)
    host = urlparse(base_url).netloc
    by_url = {}
    order = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        pr = urlparse(href)
        if pr.netloc != host:
            continue
        text = _nfc(a.get_text(" ", strip=True))
        n = _chapter_number(text, href)
        if n is None:
            continue
        if href not in by_url:
            by_url[href] = {"n": n, "title": text, "url": href}
            order.append(href)
        else:
            cur = by_url[href]
            # Giu nhan giong ten chuong nhat (tranh "Bat dau doc")
            if _CHAP_TEXT_RE.search(text) or _FINAL_TEXT_RE.search(text):
                if not (_CHAP_TEXT_RE.search(cur["title"]) or
                        _FINAL_TEXT_RE.search(cur["title"])):
                    cur["title"] = text
                if n != 10 ** 9:
                    cur["n"] = n
    chapters = [by_url[u] for u in order]
    if len(chapters) >= 2:
        nums = [c["n"] for c in chapters if c["n"] is not None]
        if len(nums) >= 2 and len(set(nums)) == len(nums):
            chapters.sort(key=lambda c: (c["n"] if c["n"] is not None else 10 ** 8))
        else:
            ids = [_trailing_id(c["url"]) for c in chapters]
            if all(i is not None for i in ids) and len(set(ids)) == len(ids):
                chapters.sort(key=lambda c: _trailing_id(c["url"]))
        for c in chapters:
            if not c["title"]:
                c["title"] = "Chuong %s" % (c["n"] if c["n"] not in (None, 10 ** 9) else "cuoi")
    return {"title": _page_title(soup, base_url), "chapters": chapters}


_PDF_LINK_RE = re.compile(r"\.pdf($|\?)", re.I)


def find_pdf_link(html, base_url):
    """Tim link PDF noi dung chinh cua trang sach. SachHayOnline: moi
    tua sach chi co 1 link PDF, ten file chua slug cua trang sach.
    Chi nhan dien chac chan khi ten file PDF chua slug trang (score>=2)
    de tranh bat nham link PDF le o trang danh muc."""
    soup = _soup(html)
    host = urlparse(base_url).netloc
    page_slug = urlparse(base_url).path.rstrip("/").split("/")[-1].lower()
    best = None
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        pr = urlparse(href)
        if pr.netloc != host or not _PDF_LINK_RE.search(pr.path):
            continue
        fname = pr.path.rstrip("/").split("/")[-1].lower()
        score = 0
        if page_slug and len(page_slug) >= 6 and page_slug in fname:
            score += 2
        if "/pdf/" in pr.path:
            score += 1
        if best is None or score > best[0]:
            best = (score, href)
    if best and best[0] >= 2:
        return best[1]
    return None


def parse_collection_items(html, base_url):
    """Trich danh sach truyen con tu trang TUYEN TAP dang HTML: cac link
    cung host nam DUOI duong dan cua trang sach (trang con cua sach),
    nhan la ten truyen rieng. Tra [] neu khong du so luong de chac chan."""
    soup = _soup(html)
    host = urlparse(base_url).netloc
    base_path = urlparse(base_url).path.rstrip("/")
    if not base_path:
        return []
    seen = {}
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        pr = urlparse(href)
        if pr.netloc != host:
            continue
        if not pr.path.startswith(base_path + "/"):
            continue
        if _SKIP_LINK_RE.search(pr.path):
            continue
        text = _nfc(a.get_text(" ", strip=True))
        if len(text) < 3:
            text = _nfc(a.get("title") or "")
        if len(text) < 3 or len(text) > 120:
            continue
        if href not in seen:
            seen[href] = {"title": text, "url": href}
    items = list(seen.values())
    return items if len(items) >= 3 else []


def parse_chapter_list_items(html, base_url):
    """SachHayOnline: trang sach HTML co danh sach truyen con nam trong
    ul.chapter-items (div.chapters-list), link dang /doc-online/<slug>/<id>.
    Chi lay link ben trong container nay de tranh nut 'Doc Online' va
    cac widget ngoai danh sach."""
    soup = _soup(html)
    host = urlparse(base_url).netloc
    containers = soup.select("ul.chapter-items") or soup.select(".chapters-list")
    seen = {}
    for box in containers:
        for a in box.find_all("a", href=True):
            href = urljoin(base_url, a["href"])
            pr = urlparse(href)
            if pr.netloc != host:
                continue
            if _SKIP_LINK_RE.search(pr.path):
                continue
            text = _nfc(a.get_text(" ", strip=True))
            if len(text) < 3:
                text = _nfc(a.get("title") or "")
            if len(text) < 3 or len(text) > 120:
                continue
            if href not in seen:
                seen[href] = {"title": text, "url": href}
    items = list(seen.values())
    return items if len(items) >= 3 else []


def _pagination_urls(html, base_url, limit):
    """Tim URL cac trang phan trang (cung path, them ?page=N / trang-N)."""
    soup = _soup(html)
    base = urlparse(base_url)
    found = []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        pr = urlparse(href)
        if pr.netloc != base.netloc or pr.path != base.path:
            continue
        q = dict(parse_qsl(pr.query))
        page = q.get("page")
        if page and page.isdigit() and int(page) >= 2:
            if href not in found:
                found.append(href)
    found.sort(key=lambda u: int(dict(parse_qsl(urlparse(u).query)).get("page", 0)))
    return found[:limit]


def parse_story_links(html, base_url):
    """Trich danh sach truyen tu trang danh muc / trang nguon.
    Chi lay link cung host, khong phai link chuong, khong phai link
    danh muc/tien ich; uu tien vung noi dung chinh neu nhan dien duoc."""
    soup = _soup(html)
    host = urlparse(base_url).netloc
    root = (soup.select_one("#content") or soup.find("main")
            or soup.find("article") or soup.body or soup)
    seen = {}
    for a in root.find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        pr = urlparse(href)
        if pr.netloc != host:
            continue
        if pr.path in ("", "/"):
            continue  # link trang chu
        if _SKIP_LINK_RE.search(pr.path):
            continue
        if _chapter_number("", href) is not None and _CHAP_SLUG_RE.search(pr.path):
            continue  # day la link chuong, khong phai link truyen
        text = _nfc(a.get_text(" ", strip=True))
        if len(text) < 3:
            text = _nfc(a.get("title") or "")
        # [GF CLEAN-TITLE] Cat phan mo ta dinh sau ten truyen o cac
        # nguon the-card (truyencotich.com.vn, vuoncotich, vanvn)
        text = re.sub(r"^EN\s+Miễn phí\s+Cổ tích Việt\s+", "", text)
        for sep in (" Truyện cổ tích ", " Truyện dân gian ", " Truyện ngụ ngôn ",
                    " – Truyện cổ tích", " - Truyện cổ tích"):
            if sep in text and len(text.split(sep)[0]) >= 4:
                text = text.split(sep)[0].strip()
                break
        text = re.sub(r"^Truyện cổ tích Việt Nam:\s*", "", text)
        if len(text) > 90:
            text = text[:90].rsplit(" ", 1)[0]
        if len(text) < 3:
            continue
        if text.lower() in ("trang chủ", "trang chu", "home", "xem thêm", "xem tiep",
                            "lọc thêm trong thư viện", "truyện ngắn dễ kể",
                            "truyện hay", "quà tặng cuộc sống") or text.startswith("Xem tất cả"):
            continue
        # Bo cac khoi phu (sidebar/widget) neu con sot lai sau _soup
        p = a
        junk = False
        for _ in range(5):
            p = p.parent
            if p is None or p is root:
                break
            cls = " ".join(p.get("class") or []) + "#" + (p.get("id") or "")
            if _JUNK_CLASS_RE.search(cls):
                junk = True
                break
        if junk:
            continue
        if href not in seen:
            seen[href] = {"title": text, "url": href}
    return list(seen.values())[:120]


def parse_chapter_text(html):
    """Trich text sach cua mot chuong/bai viet."""
    soup = _soup(html)
    body = soup.body or soup
    # Giu lai ung vien container: diem = tong do dai text trong cac the <p>
    best, best_score = None, 0
    for el in body.find_all(True):
        cls = " ".join(el.get("class") or []) + "#" + (el.get("id") or "")
        if not _CONTAINER_HINT_RE.search(cls):
            continue
        if _JUNK_CLASS_RE.search(cls):
            continue
        score = sum(len(p.get_text(strip=True)) for p in el.find_all("p"))
        if score > best_score:
            best, best_score = el, score
    root = best if best_score >= 300 else body
    paras = []
    for p in root.find_all("p"):
        txt = _nfc(re.sub(r"\s+", " ", p.get_text(" ", strip=True))).strip()
        if len(txt) < 2:
            continue
        if len(txt) < 120 and _JUNK_LINE_RE.search(txt):
            continue
        if p.find("a") and len(p.find_all("a")) >= 3 and len(txt) < 200:
            continue  # doan chua nhieu link -> thuong la menu/dieu huong
        paras.append(txt)
    if len("\n\n".join(paras)) < 300:
        # Fallback: gom text theo khoi div/section dai
        paras = []
        for el in root.find_all(["div", "section", "article"]):
            if el.find(["div", "section", "article", "p"]):
                continue
            txt = _nfc(re.sub(r"\s+", " ", el.get_text(" ", strip=True))).strip()
            if len(txt) >= 40:
                paras.append(txt)
    # Khử trung lap doan lien tiep (site hay lap lai doan dau o preview)
    out = []
    for t in paras:
        if not out or out[-1] != t:
            out.append(t)
    return "\n\n".join(out).strip()


# ------------------------- Cache tren dia -------------------------

def _cache_path(url, ext):
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return os.path.join(CACHE_DIR, h + ext)


def _cache_read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def _cache_write(path, data):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        pass


def get_toc(url, refresh=False):
    """Muc luc cua mot truyen: tu URL trang muc luc, hoac tu URL mot
    chuong le (tu leo len trang sach). Co cache + gop phan trang."""
    path = _cache_path(url, ".toc.json")
    if not refresh:
        raw = _cache_read(path)
        if raw:
            try:
                data = json.loads(raw)
                if data.get("chapters") or data.get("pdf_url"):
                    return data
            except Exception:
                pass
    final_url, html = fetch_html(url)
    toc = parse_toc(html, final_url)
    if len(toc["chapters"]) < 2:
        # URL co the la trang chuong le: leo len 1-2 bac duong dan
        pr = urlparse(final_url)
        segs = [s for s in pr.path.split("/") if s]
        for cut in (1, 2):
            if len(segs) <= cut:
                break
            parent = urlunparse(pr._replace(
                path="/" + "/".join(segs[:-cut]) + "/", query=""))
            try:
                p_final, p_html = fetch_html(parent)
            except Exception:
                continue
            p_toc = parse_toc(p_html, p_final)
            if len(p_toc["chapters"]) >= 2:
                toc = p_toc
                break
    if len(toc["chapters"]) < 2:
        # Khong co muc luc so chuong: thu muc luc TUYEN TAP — uu tien
        # danh sach truyen con trong container chapter-items cua trang
        # sach, sau do moi den link con duoi duong dan trang sach
        items = parse_chapter_list_items(html, final_url) or \
            parse_collection_items(html, final_url)
        if items:
            toc["chapters"] = [
                {"n": i + 1, "title": it["title"], "url": it["url"]}
                for i, it in enumerate(items)]
            toc["collection"] = True
    if len(toc["chapters"]) < 2:
        # Sach PDF gop (SachHayOnline): trang sach chi co mo ta + 1 file
        # PDF, khong co muc luc HTML. Danh dau ro de tang tren xu ly
        # trung thuc, khong gia chuong bang trang gioi thieu.
        pdf_url = find_pdf_link(html, final_url)
        if pdf_url:
            toc["pdf_url"] = pdf_url
            try:
                toc["description"] = parse_chapter_text(html)[:1500]
            except Exception:
                toc["description"] = ""
    if len(toc["chapters"]) >= 2:
        # Gop cac trang muc luc phan trang (?page=N)
        seen = {c["url"] for c in toc["chapters"]}
        for page_url in _pagination_urls(html, final_url, MAX_TOC_PAGES):
            try:
                _f, p_html = fetch_html(page_url)
            except Exception:
                continue
            for c in parse_toc(p_html, page_url)["chapters"]:
                if c["url"] not in seen:
                    seen.add(c["url"])
                    toc["chapters"].append(c)
        nums = [c["n"] for c in toc["chapters"] if c["n"] is not None]
        if len(nums) >= 2 and len(set(nums)) == len(nums):
            toc["chapters"].sort(
                key=lambda c: (c["n"] if c["n"] is not None else 10 ** 8))
    toc["source_url"] = url
    if toc["chapters"] or toc.get("pdf_url"):
        _cache_write(path, json.dumps(toc, ensure_ascii=False))
    return toc


def cached_tocs():
    """Doc lai moi TOC da cache (cac sach da tung mo): [{title,
    source_url, chapters}] — phuc vu tim truyen con theo ten ma khong
    can fetch lai trang sach."""
    out = []
    try:
        names = os.listdir(CACHE_DIR)
    except Exception:
        return out
    for name in names:
        if not name.endswith(".toc.json"):
            continue
        try:
            with open(os.path.join(CACHE_DIR, name), encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if data.get("chapters"):
            out.append(data)
    return out


def get_story_list(url, max_pages=MAX_LIST_PAGES):
    """Danh sach truyen cua mot trang danh muc/nguon (co phan trang)."""
    path = _cache_path(url, ".list.json")
    raw = _cache_read(path)
    if raw:
        try:
            data = json.loads(raw)
            if data:
                return data
        except Exception:
            pass
    final_url, html = fetch_html(url)
    stories = parse_story_links(html, final_url)
    seen = {s["url"] for s in stories}
    for page_url in _pagination_urls(html, final_url, max_pages - 1):
        try:
            _f, p_html = fetch_html(page_url)
        except Exception:
            continue
        for s in parse_story_links(p_html, page_url):
            if s["url"] not in seen:
                seen.add(s["url"])
                stories.append(s)
    if stories:
        _cache_write(path, json.dumps(stories, ensure_ascii=False))
    return stories


def get_chapter_text(url, refresh=False):
    """Text sach cua mot chuong; cache .txt tren dia."""
    path = _cache_path(url, ".txt")
    if not refresh:
        raw = _cache_read(path)
        if raw and len(raw) >= 100:
            return raw
    _final, html = fetch_html(url)
    text = parse_chapter_text(html)
    if len(text) >= 100:
        _cache_write(path, text)
    return text
