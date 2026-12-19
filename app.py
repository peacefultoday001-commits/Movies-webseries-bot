import os
import re
import json
import random
import time
import threading
import urllib.parse
import requests
from bs4 import BeautifulSoup
from flask import Flask, redirect
from pymongo import MongoClient
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ================= RENDER ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()

# Ek ya multiple MongoDB URIs comma (,) se alag karke dalein (Auto-Failover ke liye)
MONGO_URIS_RAW = os.environ.get("MONGO_URIS", os.environ.get("MONGO_URI", "")).strip()
MONGO_URI_LIST = [u.strip() for u in MONGO_URIS_RAW.split(",") if u.strip()]

HOW_TO_DOWNLOAD_LINK = os.environ.get("HOW_TO_DOWNLOAD_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()
APK_HOW_TO_DOWNLOAD_LINK = os.environ.get("APK_HOW_TO_DOWNLOAD_LINK", HOW_TO_DOWNLOAD_LINK).strip()

# Render service rename karne ke baad yahan naya short URL dalein (e.g. https://getfilesontelegram.onrender.com)
MASK_BASE_URL = os.environ.get("MASK_BASE_URL", "https://movies-webseries-bot.onrender.com").strip().rstrip("/")

TRAFFIC_WEBSITES_RAW = os.environ.get("TRAFFIC_WEBSITES", "https://govtyojanamitra.blogspot.com/").strip()
TRAFFIC_WEBSITES = [u.strip().rstrip("/") + "/" for u in TRAFFIC_WEBSITES_RAW.split(",") if u.strip()]

ADMIN_ID = int(os.environ.get("ADMIN_ID", "9285692184"))
PRIVATE_GROUP_ID = int(os.environ.get("PRIVATE_GROUP_ID", "-1005669047831"))

# Channel 1: Movies & Web Series
PUBLIC_CHANNEL_ID = int(os.environ.get("PUBLIC_CHANNEL_ID", "-1005716205706"))
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", "-1005603158620"))
PUBLIC_CHANNEL_LINK = os.environ.get("PUBLIC_CHANNEL_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()
BACKUP_CHANNEL_LINK = os.environ.get("BACKUP_CHANNEL_LINK", "https://t.me/backup_channel26").strip()
PUBLIC_CHANNEL_USERNAME = os.environ.get("PUBLIC_CHANNEL_USERNAME", "@NewHindiMovies_WebSeries26").strip()
BACKUP_CHANNEL_USERNAME = os.environ.get("BACKUP_CHANNEL_USERNAME", "@backup_channel26").strip()

# Channel 2: Premium APKs Channel
APK_PUBLIC_CHANNEL_ID = int(os.environ.get("APK_PUBLIC_CHANNEL_ID", "0"))
APK_PUBLIC_CHANNEL_LINK = os.environ.get("APK_PUBLIC_CHANNEL_LINK", "https://t.me/premium_apk_files").strip()
APK_PUBLIC_CHANNEL_USERNAME = os.environ.get("APK_PUBLIC_CHANNEL_USERNAME", "@premium_apk_files").strip()

AUTO_DELETE_SECONDS = 6 * 3600  # 6 Hours
TOKEN_XOR_KEY = 739157  # Numeric obfuscation key for ultra-short links (NEVER CHANGE)
# ================================================================

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=4)
app = Flask(__name__)

try:
    SELF_BOT_ID = bot.get_me().id
except Exception:
    SELF_BOT_ID = int(BOT_TOKEN.split(":")[0]) if ":" in BOT_TOKEN else 0

# ================= MULTI-MONGODB CLUSTER MANAGER =================
MONGO_CLUSTERS = []
for idx, uri in enumerate(MONGO_URI_LIST):
    try:
        cli = MongoClient(uri, serverSelectionTimeoutMS=8000)
        d = cli["marwad_cinema_db"]
        c_col = d["master_catalog"]
        d_col = d["pending_deletes"]
        c_col.create_index("item_key", unique=True)
        c_col.create_index("pub_msg_id")
        MONGO_CLUSTERS.append({"idx": idx + 1, "db": d, "catalog": c_col, "deletes": d_col})
    except Exception as e:
        print(f"Mongo Cluster {idx + 1} init warning: {e}")


def get_writable_cluster():
    """450 MB bharne par ya error aane par automatically agle MongoDB cluster par switch karta hai"""
    if not MONGO_CLUSTERS:
        raise RuntimeError("Koi bhi MongoDB cluster connected nahi hai!")

    for cl in MONGO_CLUSTERS:
        try:
            stats = cl["db"].command("dbStats")
            used_mb = (stats.get("dataSize", 0) + stats.get("indexSize", 0)) / (1024 * 1024)
            if used_mb < 450.0:
                return cl
        except Exception:
            continue
    return MONGO_CLUSTERS[-1]


def db_find_one_all(query: dict):
    for cl in MONGO_CLUSTERS:
        try:
            doc = cl["catalog"].find_one(query)
            if doc:
                return doc, cl
        except Exception:
            continue
    return None, None


def db_find_many_all(query: dict, sort_field: str = "updated_at", limit: int = 10):
    merged = {}
    for cl in MONGO_CLUSTERS:
        try:
            docs = list(cl["catalog"].find(query).sort(sort_field, -1).limit(limit))
            for d in docs:
                k = d.get("item_key") or str(d.get("_id"))
                if k not in merged:
                    merged[k] = d
        except Exception:
            continue
    res = list(merged.values())
    res.sort(key=lambda x: x.get(sort_field, 0), reverse=True)
    return res[:limit]


def db_upsert_catalog(item_key: str, doc_data: dict):
    _, existing_cl = db_find_one_all({"item_key": item_key})
    if existing_cl:
        try:
            existing_cl["catalog"].update_one({"item_key": item_key}, {"$set": doc_data}, upsert=True)
            return
        except Exception:
            pass

    target_cl = get_writable_cluster()
    target_cl["catalog"].update_one({"item_key": item_key}, {"$set": doc_data}, upsert=True)
# =================================================================


UPLOAD_LOCK = threading.Lock()
PENDING_MOVIE_SCRAPE = {"url": "", "scraped": None, "ts": 0.0}
ACTIVE_MOVIE_STATE = {"item_key": "", "ts": 0.0}
PENDING_APK_POSTER = {"url": "", "bytes": None, "tg_file_id": "", "ts": 0.0}
POST_URL_CACHE = {}


def set_active_movie_lock(item_key: str):
    ACTIVE_MOVIE_STATE["item_key"] = item_key
    ACTIVE_MOVIE_STATE["ts"] = time.time()
    try:
        cl = get_writable_cluster()
        cl["db"]["bot_state"].update_one(
            {"_id": "active_movie_lock"},
            {"$set": {"item_key": item_key, "ts": time.time()}},
            upsert=True
        )
    except Exception:
        pass


def get_active_movie_lock() -> str:
    if ACTIVE_MOVIE_STATE.get("item_key"):
        return ACTIVE_MOVIE_STATE["item_key"]
    for cl in MONGO_CLUSTERS:
        try:
            st = cl["db"]["bot_state"].find_one({"_id": "active_movie_lock"})
            if st and st.get("item_key"):
                ACTIVE_MOVIE_STATE["item_key"] = st["item_key"]
                return st["item_key"]
        except Exception:
            continue
    return ""


# ================= DIRECT POST URL FETCHER (ZERO HOMEPAGE) =================
def get_random_post_url_for_site(site_base: str) -> str:
    now = time.time()
    cached = POST_URL_CACHE.get(site_base)
    if cached and cached["urls"] and (now - cached["ts"]) < 1800:
        return random.choice(cached["urls"])

    found_urls = []
    try:
        feed_url = f"{site_base.rstrip('/')}/feeds/posts/default?alt=json&max-results=25"
        r = requests.get(feed_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
        if r.status_code == 200:
            data = r.json()
            entries = data.get("feed", {}).get("entry", [])
            for ent in entries:
                for lnk in ent.get("link", []):
                    if lnk.get("rel") == "alternate" and lnk.get("href"):
                        found_urls.append(lnk["href"].split("?")[0])
    except Exception:
        pass

    if not found_urls:
        try:
            r = requests.get(site_base, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                for a in soup.find_all("a", href=True):
                    h = urllib.parse.urljoin(site_base, a["href"]).split("?")[0].split("#")[0]
                    if h.startswith(site_base.rstrip("/")) and h.endswith(".html") and "/search" not in h:
                        if h not in found_urls:
                            found_urls.append(h)
        except Exception:
            pass

    if found_urls:
        POST_URL_CACHE[site_base] = {"urls": found_urls, "ts": now}
        return random.choice(found_urls)

    return site_base


# ================= ULTRA-SHORT 5-CHAR MASKED LINK (FIXED) =================
def to_base36(num: int) -> str:
    chars = "0123456789abcdefghijklmnopqrstuvwxyz"
    if num == 0:
        return "0"
    res = ""
    while num > 0:
        num, rem = divmod(num, 36)
        res = chars[rem] + res
    return res


def encode_file_token(msg_id: int) -> str:
    """Sirf 4-5 characters ka ultra-short unique code banata hai (e.g. k9x2a)"""
    salt = random.randint(10, 99)
    packed = (msg_id * 100 + salt) ^ TOKEN_XOR_KEY
    return to_base36(packed)


def decode_file_token(token: str):
    try:
        unpacked = int(token.lower(), 36) ^ TOKEN_XOR_KEY
        msg_id = unpacked // 100
        if msg_id > 0:
            return msg_id
    except Exception:
        pass
    if token.isdigit():
        return int(token)
    return None


def build_dynamic_download_link(private_msg_id: int, use_shortener: bool = True) -> str:
    token = encode_file_token(private_msg_id)
    return f"{MASK_BASE_URL}/d/{token}"


@app.route("/d/<token>")
def masked_redirect_router(token):
    chosen_site = random.choice(TRAFFIC_WEBSITES) if TRAFFIC_WEBSITES else "https://govtyojanamitra.blogspot.com/"
    safe_token = re.sub(r"[^a-zA-Z0-9]", "", token)
    direct_post_url = get_random_post_url_for_site(chosen_site)
    sep = "&" if "?" in direct_post_url else "?"
    return redirect(f"{direct_post_url}{sep}m=1&v={safe_token}", code=302)


# ================= HELPER FUNCTIONS & STRICT IMAGE DETECTOR =================
def html_escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_bytes(size_bytes):
    if not size_bytes:
        return "HD"
    mb = size_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{round(mb / 1024, 2)}GB"
    return f"{round(mb, 1)}MB"


def get_browser_session(referer: str = ""):
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,hi;q=0.8",
    })
    if referer:
        session.headers["Referer"] = referer
    return session


def extract_real_image_url(raw_url: str) -> tuple:
    parsed = urllib.parse.urlparse(raw_url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    qs = urllib.parse.parse_qs(parsed.query)

    if "google." in host and "imgurl" in qs:
        real_img = urllib.parse.unquote(qs["imgurl"][0])
        return real_img, True, False

    if "google." in host and "/search" in path:
        return raw_url, False, True

    if "goo.gl" in host or "share.google" in host or "gstatic.com" in host or "googleusercontent.com" in host:
        try:
            session = get_browser_session()
            r = session.get(raw_url, allow_redirects=True, timeout=12)
            final_u = r.url
            f_parsed = urllib.parse.urlparse(final_u)
            f_qs = urllib.parse.parse_qs(f_parsed.query)
            if "imgurl" in f_qs:
                return urllib.parse.unquote(f_qs["imgurl"][0]), True, False
            if r.headers.get("Content-Type", "").lower().startswith("image/"):
                return final_u, True, False
            soup = BeautifulSoup(r.text, "html.parser")
            og = soup.find("meta", property="og:image")
            if og and og.get("content"):
                return og["content"].strip(), True, False
        except Exception:
            pass
        return raw_url, True, False

    if any(path.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif")):
        return raw_url, True, False
    if any(h in host for h in ("i.ibb.co", "postimg.cc", "telegra.ph", "imgur.com", "media-amazon.com", "play-lh.googleusercontent.com")):
        return raw_url, True, False

    return raw_url, False, False


def download_image_bytes(img_url: str):
    try:
        session = get_browser_session(referer=img_url)
        r = session.get(img_url, timeout=15)
        ctype = r.headers.get("Content-Type", "").lower()
        if r.status_code == 200 and len(r.content) > 1500 and ctype.startswith("image/"):
            return r.content
    except Exception:
        pass
    return None


# ================= APK CAPTION SANITIZER & EXACT RENDERER =================
def clean_apk_caption(raw_caption: str, fallback_filename: str) -> str:
    if not raw_caption or not raw_caption.strip():
        clean_name = re.sub(r"\.apk$", "", fallback_filename, flags=re.I).replace("_", " ").replace(".", " ").strip()
        return f"📱 {clean_name} [Premium]"

    text = re.sub(r"[\u0980-\u09FF\u0A00-\u0D7F]+", "", raw_caption)
    text = re.sub(r"https?://[^\s]+", "", text)
    text = re.sub(r"t\.me/[^\s]+", "", text, flags=re.I)
    text = re.sub(r"@[a-zA-Z0-9_]+", "", text)

    lines = text.splitlines()
    cleaned_lines = []
    skip_patterns = re.compile(
        r"(release\s*by|released\s*by|how\s*to\s*login|how\s*to\s*setup|watch\s*video|join\s*channel|credit\s*:|mod\s*by\s*:)",
        re.I
    )

    for line in lines:
        s = line.strip()
        if not s or skip_patterns.search(s):
            continue
        if re.fullmatch(r"[☆\*\-\s👉👈•]+", s):
            continue
        cleaned_lines.append(s)

    final_lines = []
    for ln in cleaned_lines:
        is_div = bool(re.fullmatch(r"[━─=\-_]{5,}", ln))
        if is_div and final_lines and bool(re.fullmatch(r"[━─=\-_]{5,}", final_lines[-1])):
            continue
        final_lines.append(ln)

    while final_lines and re.fullmatch(r"[━─=\-_]{5,}", final_lines[-1]):
        final_lines.pop()

    body_text = "\n".join(final_lines).strip()
    if not body_text:
        clean_name = re.sub(r"\.apk$", "", fallback_filename, flags=re.I).replace("_", " ").replace(".", " ").strip()
        body_text = f"📱 {clean_name} [Premium]"

    return body_text


def render_apk_caption(doc: dict, use_shortener: bool = True) -> str:
    body_html = html_escape(doc["body"])
    size_str = html_escape(doc.get("size", "APK"))
    file_msg_id = doc["file_id"]
    fresh_link = build_dynamic_download_link(file_msg_id, use_shortener=use_shortener)

    apk_guide_url = html_escape(APK_HOW_TO_DOWNLOAD_LINK if APK_HOW_TO_DOWNLOAD_LINK else APK_PUBLIC_CHANNEL_LINK)
    apk_ch_url = html_escape(APK_PUBLIC_CHANNEL_LINK)
    backup_ch_url = html_escape(BACKUP_CHANNEL_LINK)

    return (
        f"{body_html}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>App Size:</b> {size_str}\n"
        f"🛡️ <b>100% Safe &amp; Tested</b>\n\n"
        f"🚀 <b>DIRECT TELEGRAM APK FILE</b>\n"
        f"👇 <b>Tap Below to Download Now</b>\n\n"
        f"👉 <a href=\"{html_escape(fresh_link)}\"><b>DOWNLOAD NOW</b></a>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎥 <b>How to Download (वीडियो देखें):</b>\n"
        f"👇 <a href=\"{apk_guide_url}\"><b>Click here for Watch Tutorial Video</b></a>\n\n"
        f"📢 <b>Main APK Channel:</b>👇\n"
        f"<a href=\"{apk_ch_url}\"><b>{html_escape(APK_PUBLIC_CHANNEL_USERNAME)}</b></a>\n\n"
        f"🛡️ <b>Backup Channel:</b>👇\n"
        f"<a href=\"{backup_ch_url}\"><b>{BACKUP_CHANNEL_USERNAME}</b></a>"
    )


# ================= STORY CLEANER & SINGLE-URL MOVIE SCRAPER =================
def clean_scraped_story(text: str, domain_host: str = "") -> str:
    if not text:
        return ""
    if domain_host:
        text = re.sub(re.escape(domain_host), "", text, flags=re.I)
    junk_split = re.compile(
        r"\b(Download\s+this\s+movie|Download\s+\d{3,4}p|Screenshot|More\s+from|View\s+details|Watch\s+Online|Click\s+here\s+to\s+download)\b",
        re.I
    )
    text = junk_split.split(text, maxsplit=1)[0]
    text = re.sub(r"\s{2,}", " ", text).strip(" .-|")
    return text


def extract_field_by_label(lines: list, label_pattern: str, multiline: bool = False) -> str:
    stop_labels = re.compile(
        r"^(?:NAME|MOVIE\s*NAME|TITLE|GENRE|GENRES|DURATION|RUNTIME|RELEASE\s*YEAR|YEAR|LANGUAGE|AUDIO|SIZE|QUALITY|STARCAST|STAR\s*CAST|CAST|DESCRIPTION|STORYLINE|SYNOPSIS|PLOT|STORY|DOWNLOAD)\s*[:\-–]",
        re.I
    )
    for idx, line in enumerate(lines):
        m = re.match(rf"^(?:{label_pattern})\s*[:\-–]+\s*(.*)$", line, flags=re.I)
        if m:
            inline_val = m.group(1).strip()
            collected = []
            if inline_val:
                collected.append(inline_val)

            lookahead = 10 if multiline else 2
            for j in range(idx + 1, min(idx + 1 + lookahead, len(lines))):
                nxt = lines[j].strip()
                if not nxt or stop_labels.match(nxt):
                    break
                if not multiline and collected:
                    break
                collected.append(nxt)

            result = " ".join(collected).strip()
            if result:
                return result
    return ""


def scrape_only_given_url(page_url: str) -> dict:
    parsed_u = urllib.parse.urlparse(page_url)
    base_url = f"{parsed_u.scheme}://{parsed_u.netloc}"
    domain_host = parsed_u.netloc
    session = get_browser_session(referer=base_url)

    try:
        res = session.get(page_url, timeout=25)
        if res.status_code != 200:
            return {"ok": False, "error": f"HTTP {res.status_code}"}

        soup = BeautifulSoup(res.text, "html.parser")
        h1_tag = soup.find("h1")
        page_h1 = h1_tag.get_text(" ", strip=True) if h1_tag else ""

        poster_url = ""
        for prop in [("property", "og:image"), ("name", "twitter:image"), ("property", "og:image:secure_url")]:
            meta_img = soup.find("meta", attrs={prop[0]: prop[1]})
            if meta_img and meta_img.get("content"):
                cand = urllib.parse.urljoin(page_url, meta_img["content"].strip())
                if cand.startswith("http") and "logo" not in cand.lower() and "icon" not in cand.lower():
                    poster_url = cand
                    break

        if not poster_url:
            link_img = soup.find("link", rel="image_src")
            if link_img and link_img.get("href"):
                cand = urllib.parse.urljoin(page_url, link_img["href"].strip())
                if cand.startswith("http"):
                    poster_url = cand

        if not poster_url:
            content_box = soup.find(["article", "main"]) or soup.find("div", class_=re.compile(r"(entry-content|post-body|movie|content|single)", re.I)) or soup
            for img in content_box.find_all("img"):
                for attr in ("data-src", "data-lazy-src", "data-original", "data-full-url", "src"):
                    val = img.get(attr)
                    if not val or val.startswith("data:image"):
                        continue
                    cand = urllib.parse.urljoin(page_url, val.strip())
                    low = cand.lower()
                    if any(bad in low for bad in ["logo", "icon", "avatar", "banner", "ads", "telegram", "whatsapp", "spinner", "1x1", "flag", "share"]):
                        continue
                    if any(ext in low for ext in [".jpg", ".jpeg", ".png", ".webp"]) or "poster" in low or "upload" in low or "image" in low or "wp-content" in low:
                        poster_url = cand
                        break
                if poster_url:
                    break

        poster_bytes = None
        if poster_url:
            try:
                img_r = session.get(poster_url, headers={"Referer": page_url}, timeout=20)
                ctype = img_r.headers.get("Content-Type", "").lower()
                if img_r.status_code == 200 and len(img_r.content) > 2000 and ("image" in ctype or not img_r.text.strip().startswith("<!DOCTYPE")):
                    poster_bytes = img_r.content
            except Exception:
                poster_bytes = None

        for junk in soup(["script", "style", "nav", "footer"]):
            junk.decompose()

        raw_lines = [ln.strip() for ln in soup.get_text("\n").splitlines() if ln.strip()]

        site_name = extract_field_by_label(raw_lines, r"NAME|MOVIE\s*NAME|TITLE", multiline=False) or page_h1
        genre = extract_field_by_label(raw_lines, r"GENRE|GENRES|CATEGORY", multiline=False)
        duration = extract_field_by_label(raw_lines, r"DURATION|RUNTIME|TIME", multiline=False)
        rel_year = extract_field_by_label(raw_lines, r"RELEASE\s*YEAR|YEAR", multiline=False)
        language = extract_field_by_label(raw_lines, r"LANGUAGE|AUDIO", multiline=False)
        starcast = extract_field_by_label(raw_lines, r"STARCAST|STAR\s*CAST|CAST|ACTORS", multiline=True)
        description = extract_field_by_label(raw_lines, r"DESCRIPTION|STORYLINE|SYNOPSIS|PLOT|STORY", multiline=True)
        rating = extract_field_by_label(raw_lines, r"IMDB\s*RATING|RATING|IMDB", multiline=False)

        if not description:
            for p in soup.find_all(["p", "div"]):
                txt = p.get_text(" ", strip=True)
                if 65 <= len(txt) <= 700 and not any(bad in txt.lower() for bad in ["download", "telegram", "click here", "480p", "720p", "1080p", "copyright", "disclaimer"]):
                    description = txt
                    break

        if rating and "/10" not in rating and re.match(r"^\d+(\.\d+)?$", rating):
            rating = f"{rating}/10"

        description = clean_scraped_story(description, domain_host)

        return {
            "ok": True,
            "site_name": site_name,
            "genre": genre or "Action, Drama, Thriller",
            "duration": duration or "2h 15min",
            "year": rel_year or "2026",
            "language": language or "Hindi",
            "starcast": starcast,
            "description": description,
            "rating": rating or "8.4/10",
            "poster_url": poster_url,
            "poster_bytes": poster_bytes,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ================= SMART UNLIMITED QUALITY PARSER (MOVIES + WEB SERIES) =================
QUALITY_ORDER = {
    "144p": 1, "240p": 2, "360p": 3, "420p": 4, "480p": 5,
    "540p": 6, "576p": 7, "720p": 8, "1080p": 9, "1440p": 10,
    "2160p": 11, "4K": 12, "HD": 13
}
STOPWORDS = {"the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "movie", "full", "hd", "hindi", "bollywood", "dubbed", "esub", "esubs"}


def extract_quality_from_text(text: str) -> tuple:
    """
    File name ya caption se exact quality detect karta hai:
    e.g. 'HD 1080p' -> '1080p HD', 'HEVC 720p' -> '720p HEVC', 'HEVC 480p' -> '480p HEVC', '{720p-HD}' -> '720p HD'
    """
    if not text:
        return "HD", 13

    res_match = re.search(
        r"(?:^|\b|[^a-zA-Z0-9])(144|240|360|420|480|540|576|720|1080|1440|2160)p?(?:HD|hd)?(?:\b|[^a-zA-Z0-9]|$)|\b(4K|UHD)\b",
        text,
        flags=re.I
    )
    extra_match = re.search(
        r"\b(HEVC|x265|x264|10Bit|WEB-DL|WEBRip|HDRip|BluRay|BDRip|HDTC|HDCam|CamRip|PreDVD|HQ-HDTC|HQ|HD)\b",
        text,
        flags=re.I
    )

    base_q = ""
    rank = 13
    if res_match:
        num = res_match.group(1)
        uhd = res_match.group(2)
        if uhd or num == "2160":
            base_q = "4K"
            rank = 12
        elif num:
            base_q = f"{num}p"
            rank = QUALITY_ORDER.get(base_q, 13)

    extra_tag = ""
    if extra_match:
        raw_ext = extra_match.group(1).lower()
        if raw_ext in ("hevc", "x265"):
            extra_tag = "HEVC"
        elif raw_ext == "10bit":
            extra_tag = "10Bit"
        elif raw_ext == "web-dl":
            extra_tag = "WEB-DL"
        elif raw_ext == "bluray":
            extra_tag = "BluRay"
        elif raw_ext == "hdrip":
            extra_tag = "HDRip"
        else:
            extra_tag = extra_match.group(1).upper()

    if base_q and extra_tag:
        return f"{base_q} {extra_tag}", rank
    if base_q:
        return base_q, rank
    if extra_tag:
        return extra_tag, 13
    return "HD", 13


def get_core_words(title: str) -> list:
    raw_words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", title) if len(w) >= 2]
    core = [w for w in raw_words if w not in STOPWORDS]
    return core if core else raw_words


def compute_match_score(query_title: str, candidate_text: str, year: str = "") -> int:
    core_words = get_core_words(query_title)
    if not core_words:
        return 0
    cand_tokens = set(re.findall(r"[a-zA-Z0-9]+", candidate_text.lower()))
    matched = sum(1 for w in core_words if w in cand_tokens)
    if matched == 0 or (matched / len(core_words)) < 0.6:
        return 0
    score = int((matched / len(core_words)) * 100) + (matched * 10)
    if year and year in cand_tokens:
        score += 20
    return score


def parse_uploaded_movie_info(message) -> dict:
    raw_name = ""
    size_bytes = 0

    if message.document:
        raw_name = message.document.file_name or ""
        size_bytes = message.document.file_size or 0
    elif message.video:
        raw_name = message.video.file_name or ""
        size_bytes = message.video.file_size or 0
    elif message.audio:
        raw_name = message.audio.file_name or message.audio.title or ""
        size_bytes = message.audio.file_size or 0

    caption_full = message.caption.strip() if message.caption else ""
    url_match = re.search(r"(https?://[^\s]+)", caption_full)
    inline_url = url_match.group(1).strip() if url_match else ""

    caption_no_url = re.sub(r"https?://[^\s]+", "", caption_full).strip()
    caption_line = caption_no_url.splitlines()[0].strip() if caption_no_url else ""

    source_text = raw_name if raw_name else (caption_line if caption_line else "Latest Movie Release")
    combined_for_quality = f"{raw_name} {caption_no_url}"

    base_name = re.sub(r"\.(mkv|mp4|avi|mov|webm|zip|rar)$", "", source_text, flags=re.IGNORECASE)
    spaced = re.sub(r"[._]+", " ", base_name).strip()

    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", f"{spaced} {caption_no_url}")
    year = year_match.group(1) if year_match else "2026"

    season_match = re.search(r"\b(?:S|Season\s*)0?(\d{1,2})\b", combined_for_quality, flags=re.IGNORECASE)
    season_tag = f"Season {season_match.group(1)}" if season_match else ""

    # Web Series Parts & Episode Ranges: Part-01 (Ep.01-05), Ep.01-05, Part-01, Ep 1
    part_match = re.search(r"\b(?:Part|Pt)[\s._-]*0?(\d{1,2})\b", combined_for_quality, flags=re.I)
    ep_range_match = re.search(r"\b(?:Ep|Episode|E)[\s._-]*0?(\d{1,3})\s*[-to]+\s*0?(\d{1,3})\b", combined_for_quality, flags=re.I)
    ep_match = re.search(r"\b(?:E|Ep|Episode)[\s._-]*0?(\d{1,3})\b", combined_for_quality, flags=re.I)

    ep_tag = ""
    part_rank = 0
    if part_match and ep_range_match:
        p_num = int(part_match.group(1))
        ep_tag = f"Part-{p_num:02d} (Ep.{int(ep_range_match.group(1)):02d}-{int(ep_range_match.group(2)):02d})"
        part_rank = p_num * 100
    elif ep_range_match:
        e1, e2 = int(ep_range_match.group(1)), int(ep_range_match.group(2))
        ep_tag = f"Ep.{e1:02d}-{e2:02d}"
        part_rank = e1 * 20
    elif part_match:
        p_num = int(part_match.group(1))
        ep_tag = f"Part-{p_num:02d}"
        part_rank = p_num * 100
    elif ep_match:
        e1 = int(ep_match.group(1))
        ep_tag = f"Ep {e1}"
        part_rank = e1 * 20

    quality_label, q_rank = extract_quality_from_text(combined_for_quality)

    langs = re.findall(r"\b(Hindi|English|Tamil|Telugu|Kannada|Malayalam|Dual Audio|Multi Audio|ESubs)\b", combined_for_quality, flags=re.IGNORECASE)
    file_audio = " + ".join(dict.fromkeys([l.title() for l in langs]))

    clean_title = re.split(
        r"\b(19\d{2}|20\d{2}|S\d{1,2}|Season|Part|E\d{1,2}|Episode|144p|240p|360p|420p|480p|540p|720p|1080p|2160p|4K|WEB-DL|HDRip|BluRay|HEVC|x264|x265|Hindi|Dual|ESubs|Bollywood)\b",
        spaced,
        maxsplit=1,
        flags=re.IGNORECASE
    )[0].strip(" -[]()")
    if not clean_title:
        clean_title = spaced[:45]

    core_words = get_core_words(clean_title)
    norm_key_base = "".join(core_words) if core_words else re.sub(r"[^a-z0-9]+", "", clean_title.lower())
    movie_key = f"mov_{norm_key_base}_{season_tag.replace(' ', '').lower()}_{year}"

    size_str = format_bytes(size_bytes)
    if ep_tag:
        option_label = f"{ep_tag} • {quality_label}"
        sort_rank = part_rank + q_rank
    else:
        option_label = quality_label
        sort_rank = q_rank

    return {
        "clean_title": clean_title,
        "year": year,
        "season_tag": season_tag,
        "movie_key": movie_key,
        "option_label": option_label,
        "size_str": size_str,
        "sort_rank": sort_rank,
        "file_audio": file_audio,
        "inline_url": inline_url
    }


def find_existing_movie(info: dict):
    doc, cl = db_find_one_all({"item_key": info["movie_key"]})
    if doc:
        return doc, cl

    cutoff = time.time() - (48 * 3600)
    recent_docs = db_find_many_all({"type": "movie", "updated_at": {"$gte": cutoff}}, "updated_at", 15)
    for item in recent_docs:
        if item.get("season_tag", "") != info["season_tag"]:
            continue
        sc = compute_match_score(info["clean_title"], item.get("title", ""), info["year"])
        if sc >= 70:
            _, found_cl = db_find_one_all({"item_key": item["item_key"]})
            return item, found_cl
    return None, None


# ================= AUTO SEO HASHTAGS & CAPTION RENDERER =================
def build_seo_hashtags(title: str, genre: str = "", audio: str = "") -> str:
    tags = []
    title_clean = re.sub(r"\(.*?\)", "", title)
    title_slug = re.sub(r"[^a-zA-Z0-9]", "", title_clean.split("Bollywood")[0].split("Hindi")[0].strip())[:24]
    if title_slug and len(title_slug) >= 3:
        tags.append(f"#{title_slug}")

    tags.append("#NewHindiMovies")
    tags.append("#Movies2026")
    if "series" in title.lower() or "season" in title.lower():
        tags.append("#WebSeries")
    if "south" in title.lower() or "tamil" in audio.lower() or "telugu" in audio.lower():
        tags.append("#SouthHindiDubbed")
    tags.append("#FullHD")
    return " ".join(dict.fromkeys(tags[:6]))


def render_movie_caption(movie_doc: dict, use_shortener: bool = True) -> str:
    display_title = movie_doc["title"]
    rating_str = movie_doc.get("rating", "8.4/10")
    genre_str = movie_doc.get("genre", "Action, Drama, Thriller")
    audio_str = movie_doc.get("audio", "Hindi")
    duration_str = movie_doc.get("duration", "2h 15min")
    starcast_str = movie_doc.get("starcast", "")
    story_str = clean_scraped_story(movie_doc.get("story", ""))
    qualities_dict = movie_doc.get("qualities", {})

    sorted_items = sorted(qualities_dict.values(), key=lambda x: x.get("rank", 99))

    # Grouped formatting: Part-01 / Part-02 headings alag, aur qualities unke neeche
    links_blocks = []
    grouped_parts = {}
    part_order = []

    for item in sorted_items:
        raw_lbl = item["label"]
        sz = html_escape(item["size"])
        fresh_link = build_dynamic_download_link(item["file_id"], use_shortener=use_shortener)

        if " • " in raw_lbl:
            p_head, q_only = raw_lbl.split(" • ", 1)
            p_head = p_head.strip()
            q_only = q_only.strip()
        else:
            p_head = ""
            q_only = raw_lbl.strip()

        if p_head not in grouped_parts:
            grouped_parts[p_head] = []
            part_order.append(p_head)

        if p_head:
            grouped_parts[p_head].append(
                f"🔹 • <b>{html_escape(q_only)} [{sz}]</b>\n"
                f"  👉 <a href=\"{html_escape(fresh_link)}\"><b>Download Now</b></a>"
            )
        else:
            grouped_parts[p_head].append(
                f"🔹 <b>{html_escape(q_only)} [{sz}]</b>\n"
                f"  👉 <a href=\"{html_escape(fresh_link)}\"><b>Download Now</b></a>"
            )

    for p_head in part_order:
        items_text = "\n\n".join(grouped_parts[p_head])
        if p_head:
            links_blocks.append(f"⭐ <b>{html_escape(p_head)}</b>👇\n\n{items_text}")
        else:
            links_blocks.append(items_text)

    links_block = "\n\n\n".join(links_blocks)

    starcast_block = ""
    if starcast_str:
        short_cast = starcast_str[:105].rsplit(",", 1)[0] if len(starcast_str) > 105 else starcast_str
        starcast_block = f"\n🌟 <b>Starcast:</b> {html_escape(short_cast)}"

    story_block = ""
    if story_str:
        safe_story = story_str[:210].rsplit(" ", 1)[0] + "..." if len(story_str) > 210 else story_str
        story_block = f"\n\n📖 <b>Story:</b> <i>{html_escape(safe_story)}</i>"

    guide_url = html_escape(HOW_TO_DOWNLOAD_LINK if HOW_TO_DOWNLOAD_LINK else PUBLIC_CHANNEL_LINK)
    main_ch_url = html_escape(PUBLIC_CHANNEL_LINK)
    backup_ch_url = html_escape(BACKUP_CHANNEL_LINK)
    hashtags_line = build_seo_hashtags(display_title, genre_str, audio_str)

    full_caption = (
        f"🔥 <b>NEW EXCLUSIVE RELEASE • HD PRINT</b> 🔥\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎬 <b>{html_escape(display_title)}</b>\n"
        f"⭐ <b>IMDb:</b> {html_escape(rating_str)}  |\n"
        f"🎭 <b>Genre:</b> {html_escape(genre_str)}\n"
        f"🔊 <b>Language:</b> {html_escape(audio_str)}  |\n"
        f"⏱️ <b>Duration:</b> {html_escape(duration_str)}"
        f"{starcast_block}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━"
        f"{story_block}\n\n"
        f"🚀 <b>SELECT QUALITY &amp; DOWNLOAD (FAST SERVER)</b>\n"
        f"👇 <b>Tap on Your Preferred Quality Below</b> 👇\n\n"
        f"{links_block}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎥 <b>How to Download (वीडियो देखें):</b>\n"
        f"👇 <a href=\"{guide_url}\"><b>Click here for Watch Tutorial Video</b></a>\n\n"
        f"📢 <b>Main Channel:</b>👇\n"
        f"<a href=\"{main_ch_url}\"><b>{PUBLIC_CHANNEL_USERNAME}</b></a>\n\n"
        f"🛡️ <b>Backup Channel:</b>👇\n"
        f"<a href=\"{backup_ch_url}\"><b>{BACKUP_CHANNEL_USERNAME}</b></a>\n\n"
        f"{html_escape(hashtags_line)}"
    )

    # Telegram 1024-char photo caption limit safety guard
    if len(full_caption) > 1020 and story_block:
        full_caption = full_caption.replace(story_block, "")
    if len(full_caption) > 1020 and starcast_block:
        full_caption = full_caption.replace(starcast_block, "")
    return full_caption
# ==========================================================================


@app.route("/")
def health_check():
    return f"MarwadGraphics Multi-DB ({len(MONGO_CLUSTERS)} Clusters) & Short-Mask Bot is Live!", 200


def is_user_subscribed(user_id):
    for channel_id in (PUBLIC_CHANNEL_ID, BACKUP_CHANNEL_ID):
        try:
            member = bot.get_chat_member(channel_id, user_id)
            if member.status not in ("member", "administrator", "creator"):
                return False
        except Exception:
            return False
    return True


def persistent_delete_worker():
    while True:
        try:
            now = time.time()
            for cl in MONGO_CLUSTERS:
                try:
                    expired_tasks = list(cl["deletes"].find({"delete_at": {"$lte": now}}))
                    for task in expired_tasks:
                        chat_id = task["chat_id"]
                        for m_id in task.get("message_ids", []):
                            try:
                                bot.delete_message(chat_id, m_id)
                            except Exception:
                                pass
                        cl["deletes"].delete_one({"_id": task["_id"]})
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(60)


def deliver_movie_file(chat_id, token_param):
    clean_token = token_param.replace("file_", "", 1)
    msg_id = decode_file_token(clean_token)

    if not msg_id:
        bot.send_message(
            chat_id,
            "❌ **Invalid or Expired Link!**\n"
            "_यह लिंक एक्सपायर हो चुका है या गलत है, कृपया चैनल से दोबारा खोलें।_",
            parse_mode="Markdown"
        )
        return

    try:
        sent_file = bot.copy_message(
            chat_id=chat_id,
            from_chat_id=PRIVATE_GROUP_ID,
            message_id=msg_id,
            protect_content=True
        )
        warn_msg = bot.send_message(
            chat_id,
            "⏳ **Auto-Delete Notice:** This file will be deleted automatically in **6 Hours**.\n"
            "_यह फाइल 6 घंटे में अपने आप डिलीट हो जाएगी, कृपया जल्दी डाउनलोड या सेव कर लें।_",
            parse_mode="Markdown"
        )
        target_cl = get_writable_cluster()
        target_cl["deletes"].insert_one({
            "chat_id": chat_id,
            "message_ids": [sent_file.message_id, warn_msg.message_id],
            "delete_at": time.time() + AUTO_DELETE_SECONDS
        })
    except Exception:
        bot.send_message(
            chat_id,
            "❌ **File Not Found!**\n"
            "_माफ़ करें, यह फाइल अब उपलब्ध नहीं है या डिलीट हो चुकी है।_",
            parse_mode="Markdown"
        )


def send_force_sub_message(chat_id, token_param):
    markup = InlineKeyboardMarkup(row_width=1)
    markup.add(
        InlineKeyboardButton("📢 Join Main Channel", url=PUBLIC_CHANNEL_LINK),
        InlineKeyboardButton("🛡️ Join Backup Channel", url=BACKUP_CHANNEL_LINK),
        InlineKeyboardButton("✅ I Have Joined • Get File", callback_data=f"verify_{token_param}")
    )
    bot.send_message(
        chat_id,
        "🔒 **File Access Locked**\n\n"
        "Please join both our **Main Channel** and **Backup Channel** to unlock your file, then tap the button below.\n"
        "_फाइल पाने के लिए पहले मेन और बैकअप दोनों चैनल जॉइन करें और नीचे दिए बटन पर क्लिक करें।_",
        reply_markup=markup,
        parse_mode="Markdown"
    )


def is_valid_private_upload(m):
    if m.chat.id != PRIVATE_GROUP_ID:
        return False
    if m.from_user and m.from_user.id == SELF_BOT_ID:
        return False
    return True


# 1A. PRIVATE GROUP URL HANDLER
@bot.message_handler(
    func=lambda m: is_valid_private_upload(m) and bool(m.text) and "http" in m.text.lower(),
    content_types=["text"]
)
def on_private_group_link_message(message):
    url_match = re.search(r"(https?://[^\s]+)", message.text.strip())
    if not url_match:
        return
    raw_link = url_match.group(1).strip()

    try:
        bot.delete_message(PRIVATE_GROUP_ID, message.message_id)
    except Exception:
        pass

    real_url, is_img, is_gsearch = extract_real_image_url(raw_link)
    if is_gsearch:
        bot.send_message(
            ADMIN_ID,
            "⚠️ **Yeh Google Search Page ka link hai (direct image link nahi)!**\n"
            "👉 Google par image ko **long-press karke 'Open image in new tab'** se link copy karein, ya **seedha photo gallery se group me bhej dein**!",
            parse_mode="Markdown"
        )
        return

    if is_img:
        img_bytes = download_image_bytes(real_url)
        PENDING_APK_POSTER["url"] = real_url
        PENDING_APK_POSTER["bytes"] = img_bytes
        PENDING_APK_POSTER["tg_file_id"] = ""
        PENDING_APK_POSTER["ts"] = time.time()
        bot.send_message(
            ADMIN_ID,
            f"🖼️ **APK Poster Image Saved!**\n"
            f"Status: `{'Downloaded HD Image ✅' if img_bytes else 'Direct Image URL Ready ✅'}`\n\n"
            f"👉 _Ab 10 minute ke andar Private Group me caption ke saath .apk file bhejein!_",
            parse_mode="Markdown"
        )
        return

    status_msg = bot.send_message(
        ADMIN_ID,
        f"⏳ **Scraping Movie Page Details & Poster...**\n`{raw_link}`",
        parse_mode="Markdown",
        disable_web_page_preview=True
    )

    scraped = scrape_only_given_url(raw_link)
    if not scraped.get("ok"):
        bot.edit_message_text(
            chat_id=ADMIN_ID,
            message_id=status_msg.message_id,
            text=f"❌ **Link Scrape Failed!**\nURL: `{raw_link}`\nError: `{scraped.get('error')}`",
            parse_mode="Markdown",
            disable_web_page_preview=True
        )
        return

    PENDING_MOVIE_SCRAPE["url"] = raw_link
    PENDING_MOVIE_SCRAPE["scraped"] = scraped
    PENDING_MOVIE_SCRAPE["ts"] = time.time()
    set_active_movie_lock("")  # <-- Naya link aate hi purana lock tootega aur nayi post banegi

    poster_ok = "Yes ✅" if (scraped.get("poster_bytes") or scraped.get("poster_url")) else "No ⚠️"
    story_ok = "Yes ✅" if scraped.get("description") else "No ⚠️"

    bot.edit_message_text(
        chat_id=ADMIN_ID,
        message_id=status_msg.message_id,
        text=(
            f"✅ **Movie Link Scraped & Ready!**\n\n"
            f"🎬 **Title:** `{scraped.get('site_name') or 'Detected from file'}`\n"
            f"🖼️ **Poster:** {poster_ok}  |  📖 **Story:** {story_ok}\n\n"
            f"👉 _Ab Private Group me saari files forward kar dein — jab tak agla naya link nahi daloge, sab isi post me judengi!_"
        ),
        parse_mode="Markdown",
        disable_web_page_preview=True
    )


# 1B. PRIVATE GROUP PHOTO HANDLER
@bot.message_handler(
    func=is_valid_private_upload,
    content_types=["photo"]
)
def on_private_group_photo_poster(message):
    try:
        photo_fid = message.photo[-1].file_id
        PENDING_APK_POSTER["tg_file_id"] = photo_fid
        PENDING_APK_POSTER["url"] = ""
        PENDING_APK_POSTER["bytes"] = None
        PENDING_APK_POSTER["ts"] = time.time()

        try:
            bot.delete_message(PRIVATE_GROUP_ID, message.message_id)
        except Exception:
            pass

        bot.send_message(
            ADMIN_ID,
            "🖼️ **APK Poster Photo Saved!**\n"
            "👉 _Ab 10 minute ke andar Private Group me caption ke saath .apk file bhejein!_",
            parse_mode="Markdown"
        )
    except Exception:
        pass


# 1C. PRIVATE GROUP UPLOAD HANDLER (STRICT SINGLE-FILE LOCK)
@bot.message_handler(
    func=is_valid_private_upload,
    content_types=["video", "document", "audio"]
)
def on_private_group_upload(message):
    with UPLOAD_LOCK:
        try:
            file_name = ""
            size_bytes = 0
            if message.document:
                file_name = message.document.file_name or ""
                size_bytes = message.document.file_size or 0
            elif message.video:
                file_name = message.video.file_name or ""
                size_bytes = message.video.file_size or 0
            elif message.audio:
                file_name = message.audio.file_name or ""
                size_bytes = message.audio.file_size or 0

            is_apk = file_name.lower().endswith(".apk") or (
                message.document and (message.document.mime_type or "").lower() == "application/vnd.android.package-archive"
            )

            clean_msg = bot.copy_message(
                chat_id=PRIVATE_GROUP_ID,
                from_chat_id=PRIVATE_GROUP_ID,
                message_id=message.message_id,
                caption=""
            )
            try:
                bot.delete_message(PRIVATE_GROUP_ID, message.message_id)
            except Exception:
                pass
            target_id = clean_msg.message_id

            # ================= ROUTE 1: PREMIUM APK FILE =================
            if is_apk:
                if not APK_PUBLIC_CHANNEL_ID:
                    bot.send_message(ADMIN_ID, "⚠️ `APK_PUBLIC_CHANNEL_ID` Render variables me set nahi hai!")
                    return

                raw_cap = message.caption or ""
                cleaned_body = clean_apk_caption(raw_cap, file_name)
                first_line_title = cleaned_body.splitlines()[0][:85]
                size_str = format_bytes(size_bytes)

                apk_doc = {
                    "item_key": f"apk_{target_id}",
                    "type": "apk",
                    "title": first_line_title,
                    "body": cleaned_body,
                    "size": size_str,
                    "file_id": target_id,
                    "search_text": cleaned_body.lower(),
                    "updated_at": time.time()
                }

                apk_post_caption = render_apk_caption(apk_doc, use_shortener=True)

                poster_bytes = None
                poster_url = ""
                poster_tg_id = ""
                if (time.time() - PENDING_APK_POSTER["ts"]) <= 600:
                    poster_bytes = PENDING_APK_POSTER["bytes"]
                    poster_url = PENDING_APK_POSTER["url"]
                    poster_tg_id = PENDING_APK_POSTER["tg_file_id"]
                    PENDING_APK_POSTER["bytes"] = None
                    PENDING_APK_POSTER["url"] = ""
                    PENDING_APK_POSTER["tg_file_id"] = ""

                posted_msg = None
                saved_tg_photo_id = ""

                if poster_tg_id:
                    try:
                        posted_msg = bot.send_photo(
                            chat_id=APK_PUBLIC_CHANNEL_ID,
                            photo=poster_tg_id,
                            caption=apk_post_caption,
                            parse_mode="HTML"
                        )
                    except Exception:
                        posted_msg = None

                if not posted_msg and poster_bytes:
                    try:
                        posted_msg = bot.send_photo(
                            chat_id=APK_PUBLIC_CHANNEL_ID,
                            photo=poster_bytes,
                            caption=apk_post_caption,
                            parse_mode="HTML"
                        )
                    except Exception:
                        posted_msg = None

                if not posted_msg and poster_url:
                    try:
                        posted_msg = bot.send_photo(
                            chat_id=APK_PUBLIC_CHANNEL_ID,
                            photo=poster_url,
                            caption=apk_post_caption,
                            parse_mode="HTML"
                        )
                    except Exception:
                        posted_msg = None

                if not posted_msg:
                    posted_msg = bot.send_message(
                        chat_id=APK_PUBLIC_CHANNEL_ID,
                        text=apk_post_caption,
                        parse_mode="HTML",
                        disable_web_page_preview=True
                    )

                if posted_msg and posted_msg.photo:
                    saved_tg_photo_id = posted_msg.photo[-1].file_id

                apk_doc["pub_msg_id"] = posted_msg.message_id
                apk_doc["poster_file_id"] = saved_tg_photo_id
                db_upsert_catalog(apk_doc["item_key"], apk_doc)

                bot.send_message(
                    ADMIN_ID,
                    f"📱 **Premium APK Auto-Posted!**\n\n"
                    f"📦 **App:** `{first_line_title}`\n"
                    f"🆔 **Saved File ID:** `{target_id}`\n"
                    f"🖼️ **Poster:** `{'Attached ✅' if saved_tg_photo_id else 'Text Only'}`",
                    parse_mode="Markdown"
                )
                return

            # ================= ROUTE 2: MOVIES & WEB SERIES =================
            info = parse_uploaded_movie_info(message)
            base_opt_key = re.sub(r"[^a-z0-9]", "", info["option_label"].lower())
            opt_key = f"{base_opt_key}_{target_id}"

            new_quality_entry = {
                "label": info["option_label"],
                "size": info["size_str"],
                "file_id": target_id,
                "rank": info["sort_rank"]
            }

            # STRICT ACTIVE POST LOCK (MongoDB + RAM)
            existing_movie = None
            existing_cl = None

            locked_key = get_active_movie_lock()
            if locked_key:
                existing_movie, existing_cl = db_find_one_all({"item_key": locked_key})

            if not existing_movie:
                existing_movie, existing_cl = find_existing_movie(info)

            if existing_movie and existing_movie.get("pub_msg_id"):
                qualities = existing_movie.get("qualities", {})
                slot_to_use = base_opt_key if base_opt_key not in qualities else opt_key
                qualities[slot_to_use] = new_quality_entry
                existing_movie["qualities"] = qualities

                html_caption = render_movie_caption(existing_movie, use_shortener=True)
                pub_msg_id = existing_movie["pub_msg_id"]
                has_photo = bool(existing_movie.get("poster_file_id"))

                edited_ok = False
                try:
                    if has_photo:
                        bot.edit_message_caption(
                            chat_id=PUBLIC_CHANNEL_ID,
                            message_id=pub_msg_id,
                            caption=html_caption,
                            parse_mode="HTML"
                        )
                    else:
                        bot.edit_message_text(
                            chat_id=PUBLIC_CHANNEL_ID,
                            message_id=pub_msg_id,
                            text=html_caption,
                            parse_mode="HTML",
                            disable_web_page_preview=True
                        )
                    edited_ok = True
                except Exception as edit_err:
                    bot.send_message(ADMIN_ID, f"⚠️ Post Edit Error: {edit_err}")

                if edited_ok:
                    existing_cl["catalog"].update_one(
                        {"_id": existing_movie["_id"]},
                        {"$set": {"qualities": qualities, "updated_at": time.time()}}
                    )

                    all_q_list = " | ".join([v["label"] for v in sorted(qualities.values(), key=lambda x: x["rank"])])
                    bot.send_message(
                        ADMIN_ID,
                        f"🔄 **Same Movie Post Updated!**\n\n"
                        f"🎬 **Movie:** `{existing_movie['title']}`\n"
                        f"➕ **Added Quality:** `{info['option_label']} [{info['size_str']}]` (ID: `{target_id}`)\n"
                        f"📦 **All Qualities:** `{all_q_list}`",
                        parse_mode="Markdown"
                    )
                return  # <-- Strictly return so duplicate post is never created

            scraped = None
            if info["inline_url"]:
                scraped = scrape_only_given_url(info["inline_url"])
            elif PENDING_MOVIE_SCRAPE["scraped"] and (time.time() - PENDING_MOVIE_SCRAPE["ts"]) <= 600:
                scraped = PENDING_MOVIE_SCRAPE["scraped"]
                PENDING_MOVIE_SCRAPE["scraped"] = None
                PENDING_MOVIE_SCRAPE["url"] = ""

            if scraped and scraped.get("ok"):
                display_title = scraped.get("site_name") or f"{info['clean_title']} {info['season_tag']} ({info['year']})".replace("  ", " ").strip()
                rating_str = scraped.get("rating", "8.4/10")
                genre_str = scraped.get("genre", "Action, Drama, Thriller")
                duration_str = scraped.get("duration", "2h 15min")
                audio_str = scraped.get("language") or (info["file_audio"] if info["file_audio"] else "Hindi")
                starcast_str = scraped.get("starcast", "")
                story_str = scraped.get("description", "")
                poster_bytes = scraped.get("poster_bytes")
                poster_url = scraped.get("poster_url", "")
                data_source = "Single Link Scrape ✅"
            else:
                display_title = f"{info['clean_title']} {info['season_tag']} ({info['year']}) Bollywood Hindi Movie HD ESub".replace("  ", " ").strip()
                rating_str = "8.4/10"
                genre_str = "Action, Drama, Thriller"
                duration_str = "2h 15min"
                audio_str = info["file_audio"] if info["file_audio"] else "Hindi"
                starcast_str = ""
                story_str = ""
                poster_bytes = None
                poster_url = ""
                data_source = "File Info Only"

            movie_doc = {
                "item_key": info["movie_key"],
                "type": "movie",
                "season_tag": info["season_tag"],
                "title": display_title,
                "rating": rating_str,
                "genre": genre_str,
                "duration": duration_str,
                "audio": audio_str,
                "starcast": starcast_str,
                "story": story_str,
                "qualities": {base_opt_key: new_quality_entry},
                "search_text": f"{display_title}\n{genre_str}\n{starcast_str}\n{story_str}".lower(),
                "updated_at": time.time()
            }

            html_caption = render_movie_caption(movie_doc, use_shortener=True)

            posted_msg = None
            saved_tg_photo_id = ""

            if poster_bytes:
                try:
                    posted_msg = bot.send_photo(
                        chat_id=PUBLIC_CHANNEL_ID,
                        photo=poster_bytes,
                        caption=html_caption,
                        parse_mode="HTML"
                    )
                except Exception:
                    posted_msg = None

            if not posted_msg and poster_url:
                try:
                    posted_msg = bot.send_photo(
                        chat_id=PUBLIC_CHANNEL_ID,
                        photo=poster_url,
                        caption=html_caption,
                        parse_mode="HTML"
                    )
                except Exception:
                    posted_msg = None

            if not posted_msg:
                posted_msg = bot.send_message(
                    chat_id=PUBLIC_CHANNEL_ID,
                    text=html_caption,
                    parse_mode="HTML",
                    disable_web_page_preview=True
                )

            if posted_msg and posted_msg.photo:
                saved_tg_photo_id = posted_msg.photo[-1].file_id

            movie_doc["pub_msg_id"] = posted_msg.message_id
            movie_doc["poster_file_id"] = saved_tg_photo_id
            db_upsert_catalog(info["movie_key"], movie_doc)

            set_active_movie_lock(info["movie_key"])  # <-- MongoDB + RAM dono me lock save

            bot.send_message(
                ADMIN_ID,
                f"🚀 **New Movie Post Created & Locked!**\n\n"
                f"🎬 **Title:** `{display_title}`\n"
                f"🎞️ **Quality:** `{info['option_label']} [{info['size_str']}]` (ID: `{target_id}`)\n"
                f"📡 **Source:** `{data_source}`\n"
                f"🖼️ **Poster Backup:** `{'Saved ✅' if saved_tg_photo_id else 'None'}`",
                parse_mode="Markdown"
            )
        except Exception as e:
            try:
                bot.send_message(ADMIN_ID, f"⚠️ Auto-Post Error: {e}")
            except Exception:
                pass


# ================= DISASTER RECOVERY COMMAND: /restore =================
@bot.message_handler(commands=["restore"])
def on_restore_channel(message):
    if message.from_user.id != ADMIN_ID:
        return

    parts = message.text.strip().lower().split()
    target_type = parts[1] if len(parts) > 1 else "all"

    if target_type not in ("movies", "apks", "all"):
        bot.reply_to(
            message,
            "ℹ️ **Usage:**\n"
            "`/restore movies` — Saari movies naye Movies Channel me repost karein\n"
            "`/restore apks` — Saare APKs naye APK Channel me repost karein\n"
            "`/restore all` — Dono channels ke saare posts restore karein",
            parse_mode="Markdown"
        )
        return

    query_filter = {}
    if target_type == "movies":
        query_filter = {"type": "movie"}
    elif target_type == "apks":
        query_filter = {"type": "apk"}

    all_entries = []
    for cl in MONGO_CLUSTERS:
        try:
            for d in cl["catalog"].find(query_filter).sort("_id", 1):
                all_entries.append((d, cl))
        except Exception:
            pass

    if not all_entries:
        bot.reply_to(message, "⚠️ Database me restore karne ke liye koi post nahi mili.")
        return

    status = bot.reply_to(message, f"🔄 **Restoring {len(all_entries)} posts...** Kripya intezar karein.")

    success_count = 0
    for doc, cl in all_entries:
        try:
            if doc.get("type") == "apk":
                if not APK_PUBLIC_CHANNEL_ID:
                    continue
                target_ch = APK_PUBLIC_CHANNEL_ID
                caption_html = render_apk_caption(doc, use_shortener=True)
            else:
                target_ch = PUBLIC_CHANNEL_ID
                caption_html = render_movie_caption(doc, use_shortener=True)

            poster_fid = doc.get("poster_file_id", "")
            new_msg = None
            if poster_fid:
                try:
                    new_msg = bot.send_photo(chat_id=target_ch, photo=poster_fid, caption=caption_html, parse_mode="HTML")
                except Exception:
                    new_msg = None

            if not new_msg:
                new_msg = bot.send_message(chat_id=target_ch, text=caption_html, parse_mode="HTML", disable_web_page_preview=True)

            cl["catalog"].update_one({"_id": doc["_id"]}, {"$set": {"pub_msg_id": new_msg.message_id}})
            success_count += 1
            time.sleep(3)
        except Exception:
            time.sleep(3)

    bot.edit_message_text(
        chat_id=message.chat.id,
        message_id=status.message_id,
        text=f"✅ **Channel Restore Complete!**\nTotal Restored Posts: **{success_count}/{len(all_entries)}**",
        parse_mode="Markdown"
    )


# ================= USER SEARCH & DYNAMIC RE-GENERATION =================
@bot.message_handler(commands=["start"])
def on_start(message):
    parts = message.text.split(maxsplit=1)
    if len(parts) > 1 and parts[1].startswith("file_"):
        token_param = parts[1].strip()
        if is_user_subscribed(message.from_user.id):
            deliver_movie_file(message.chat.id, token_param)
        else:
            send_force_sub_message(message.chat.id, token_param)
    else:
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(InlineKeyboardButton("🎬 Join Movies & Series Channel", url=PUBLIC_CHANNEL_LINK))
        if APK_PUBLIC_CHANNEL_ID:
            markup.add(InlineKeyboardButton("📱 Join Premium APKs Channel", url=APK_PUBLIC_CHANNEL_LINK))
        bot.send_message(
            message.chat.id,
            "👋 **Welcome! Search Movies, Web Series & Premium APKs**\n\n"
            "Type and send any **Movie, Web Series, or App name** to search and get its link.\n"
            "_किसी भी मूवी, वेब सीरीज़ या प्रीमियम ऐप का नाम लिखकर भेजें और तुरंत लिंक पाएं।_",
            reply_markup=markup,
            parse_mode="Markdown"
        )


@bot.callback_query_handler(func=lambda call: call.data.startswith("verify_"))
def on_verify_click(call):
    token_param = call.data.replace("verify_", "", 1)
    if is_user_subscribed(call.from_user.id):
        bot.answer_callback_query(call.id, "✅ Verified! Sending file...")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        deliver_movie_file(call.message.chat.id, token_param)
    else:
        bot.answer_callback_query(
            call.id,
            "❌ Please join both Main & Backup channels first!\nपहले दोनों चैनल जॉइन करें।",
            show_alert=True
        )


def send_catalog_item_to_user(chat_id: int, doc: dict):
    if doc.get("type") == "apk":
        caption_html = render_apk_caption(doc, use_shortener=True)
    else:
        caption_html = render_movie_caption(doc, use_shortener=True)

    poster_fid = doc.get("poster_file_id", "")
    if poster_fid:
        try:
            bot.send_photo(chat_id=chat_id, photo=poster_fid, caption=caption_html, parse_mode="HTML")
            return
        except Exception:
            pass
    bot.send_message(chat_id=chat_id, text=caption_html, parse_mode="HTML", disable_web_page_preview=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith("cat_"))
def on_catalog_button_click(call):
    item_key = call.data.replace("cat_", "", 1)
    doc, _ = db_find_one_all({"item_key": item_key})
    if not doc:
        bot.answer_callback_query(call.id, "❌ Item not found.", show_alert=True)
        return
    bot.answer_callback_query(call.id, "📩 Generating fresh download links...")
    send_catalog_item_to_user(call.message.chat.id, doc)


@bot.message_handler(
    func=lambda m: m.chat.type == "private" and m.text and not m.text.startswith("/"),
    content_types=["text"]
)
def on_user_search(message):
    query = message.text.strip().lower()
    if len(query) < 2:
        bot.reply_to(
            message,
            "✍️ **Please enter a valid movie, series, or app name.**\n"
            "_कृपया मूवी, वेब सीरीज़ या ऐप का पूरा नाम लिखें।_",
            parse_mode="Markdown"
        )
        return

    keywords = [kw for kw in query.split() if len(kw) >= 2]
    if not keywords:
        keywords = [query]

    mongo_filter = {"$and": [{"search_text": {"$regex": re.escape(kw), "$options": "i"}} for kw in keywords]}
    matches = db_find_many_all(mongo_filter, "updated_at", 6)

    if not matches:
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(InlineKeyboardButton("🎬 Browse Movies Channel", url=PUBLIC_CHANNEL_LINK))
        if APK_PUBLIC_CHANNEL_ID:
            markup.add(InlineKeyboardButton("📱 Browse Premium APKs Channel", url=APK_PUBLIC_CHANNEL_LINK))
        bot.reply_to(
            message,
            f"😕 **No results found for '{message.text}'**\n"
            f"Check the spelling or browse our channels directly.\n"
            f"_इस नाम से कोई पोस्ट नहीं मिली, स्पेलिंग चेक करें या चैनल पर देखें।_",
            reply_markup=markup,
            parse_mode="Markdown"
        )
        return

    if len(matches) == 1:
        send_catalog_item_to_user(message.chat.id, matches[0])
        return

    markup = InlineKeyboardMarkup(row_width=1)
    for item in matches:
        icon = "📱" if item.get("type") == "apk" else "🎬"
        btn_title = item.get("title", "Open")[:55]
        markup.add(InlineKeyboardButton(f"{icon} {btn_title}", callback_data=f"cat_{item['item_key']}"))

    bot.reply_to(
        message,
        f"🔍 **Search Results for '{message.text}'**\n"
        f"_नीचे क्लिक करके ताज़ा डाउनलोड लिंक पाएं:_",
        reply_markup=markup,
        parse_mode="Markdown"
    )


def start_polling():
    while True:
        try:
            bot.infinity_polling(timeout=15, long_polling_timeout=10, skip_pending=True)
        except Exception:
            time.sleep(3)


if __name__ == "__main__":
    threading.Thread(target=persistent_delete_worker, daemon=True).start()
    threading.Thread(target=start_polling, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
