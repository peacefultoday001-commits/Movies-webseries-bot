import os
import re
import json
import base64
import random
import time
import threading
import urllib.parse
import requests
from bs4 import BeautifulSoup
from flask import Flask
from pymongo import MongoClient
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ================= RENDER ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
MONGO_URI = os.environ.get("MONGO_URI", "").strip()
OMDB_API_KEY = os.environ.get("OMDB_API_KEY", "").strip()
SCRAPE_SOURCE_URL = os.environ.get("SCRAPE_SOURCE_URL", "").strip()
HOW_TO_DOWNLOAD_LINK = os.environ.get("HOW_TO_DOWNLOAD_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()

ADMIN_ID = int(os.environ.get("ADMIN_ID", "9285692184"))
PRIVATE_GROUP_ID = int(os.environ.get("PRIVATE_GROUP_ID", "-1005669047831"))
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", "-1005603158620"))
PUBLIC_CHANNEL_ID = int(os.environ.get("PUBLIC_CHANNEL_ID", "-1005716205706"))

PUBLIC_CHANNEL_LINK = os.environ.get("PUBLIC_CHANNEL_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()
BACKUP_CHANNEL_LINK = os.environ.get("BACKUP_CHANNEL_LINK", "https://t.me/backup_channel26").strip()
PUBLIC_CHANNEL_USERNAME = "@NewHindiMovies_WebSeries26"
BACKUP_CHANNEL_USERNAME = "@backup_channel26"

WEBSITE_BASE_URL = "https://www.marwadgraphics.in/"
AUTO_DELETE_SECONDS = 6 * 3600  # 6 Hours
SECRET_SALT = "MG26SEC"
# ================================================================

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=4)
app = Flask(__name__)

try:
    SELF_BOT_ID = bot.get_me().id
except Exception:
    SELF_BOT_ID = int(BOT_TOKEN.split(":")[0]) if ":" in BOT_TOKEN else 0

# MongoDB Connection
mongo_client = MongoClient(MONGO_URI)
db = mongo_client["marwad_cinema_db"]
posts_col = db["public_posts"]
files_col = db["private_files"]
delete_col = db["pending_deletes"]
movies_col = db["grouped_channel_movies"]

posts_col.create_index("msg_id", unique=True)
files_col.create_index("msg_id", unique=True)
movies_col.create_index("movie_key", unique=True)


# ================= TOKEN ENCRYPTION & LINK MASKING =================
def encode_file_token(msg_id: int) -> str:
    raw = f"{SECRET_SALT}:{msg_id}:{random.randint(100, 999)}".encode("utf-8")
    key = SECRET_SALT.encode("utf-8")
    xored = bytes([b ^ key[i % len(key)] for i, b in enumerate(raw)])
    return base64.urlsafe_b64encode(xored).decode("utf-8").rstrip("=")


def decode_file_token(token: str):
    try:
        padded = token + "=" * (-len(token) % 4)
        xored = base64.urlsafe_b64decode(padded.encode("utf-8"))
        key = SECRET_SALT.encode("utf-8")
        raw = bytes([b ^ key[i % len(key)] for i, b in enumerate(xored)]).decode("utf-8")
        parts = raw.split(":")
        if len(parts) == 3 and parts[0] == SECRET_SALT:
            return int(parts[1])
    except Exception:
        pass
    if token.isdigit():
        return int(token)
    return None


def mask_url_with_shortener(long_url: str) -> str:
    encoded_url = urllib.parse.quote(long_url, safe="")
    try:
        resp = requests.get(
            f"https://is.gd/create.php?format=simple&url={encoded_url}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=8
        )
        short = resp.text.strip()
        if short.startswith("http"):
            return short
    except Exception:
        pass

    try:
        resp = requests.get(
            f"https://tinyurl.com/api-create.php?url={encoded_url}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=8
        )
        short = resp.text.strip()
        if short.startswith("http"):
            return short
    except Exception:
        pass

    return long_url


# ================= STRICT EXACT-MATCH 2ND WEBSITE SCRAPER =================
def html_escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_bytes(size_bytes):
    if not size_bytes:
        return "HD"
    mb = size_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{round(mb / 1024, 2)}GB"
    return f"{round(mb, 1)}MB"


STOPWORDS = {"the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "movie", "full", "hd", "hindi", "bollywood", "dubbed", "esub", "esubs"}


def get_core_words(title: str) -> list:
    raw_words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", title) if len(w) >= 2]
    core = [w for w in raw_words if w not in STOPWORDS]
    return core if core else raw_words


def is_title_strict_match(query_title: str, candidate_text: str, year: str = "") -> tuple:
    """Strictly check karta hai ki candidate link/title wahi exact movie hai ya nahi"""
    core_words = get_core_words(query_title)
    if not core_words:
        return False, 0

    cand_tokens = set(re.findall(r"[a-zA-Z0-9]+", candidate_text.lower()))
    matched_count = sum(1 for w in core_words if w in cand_tokens)
    ratio = matched_count / len(core_words)

    # Agar 1 word ka title hai (jaise 'Prahaar' ya 'Mirzapur') to 100% match zaroori hai
    # Agar multi-word title hai to kam se kam 75% core words match hone chahiye
    if len(core_words) == 1:
        if matched_count < 1:
            return False, 0
    else:
        if ratio < 0.75:
            return False, 0

    score = int(ratio * 100) + (matched_count * 10)
    if year and year in cand_tokens:
        score += 25
    return True, score


def get_browser_session(referer: str = ""):
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,hi;q=0.8",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    })
    if referer:
        session.headers["Referer"] = referer
    return session


def find_exact_movie_url(session, base_url: str, clean_title: str, year: str) -> str:
    """Sirf exact movie page ka URL dhoondhta hai—kabhi random homepage post nahi uthayega"""
    core_words = get_core_words(clean_title)
    if not core_words:
        return ""

    q_full = urllib.parse.quote(clean_title)
    q_core = urllib.parse.quote(" ".join(core_words[:4]))

    search_urls = [
        f"{base_url}/?s={q_full}",
        f"{base_url}/?s={q_core}",
        f"{base_url}/?search={q_full}",
        f"{base_url}/?q={q_full}",
        f"{base_url}/search?q={q_full}",
    ]

    best_url = ""
    best_score = 0

    for s_url in search_urls:
        try:
            resp = session.get(s_url, timeout=18)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")

            # Sidebar/footer/nav hata dein taaki "Trending/Latest" widgets se galat movie na pakde
            for side in soup(["nav", "footer", "aside", "header"]):
                side.decompose()

            main_area = soup.find(["main", "section"]) or soup

            for a_tag in main_area.find_all("a", href=True):
                href = urllib.parse.urljoin(base_url, a_tag["href"].strip())
                if not href.startswith(base_url):
                    continue
                low_href = href.lower()
                if any(skip in low_href for skip in ["/category/", "/tag/", "/author/", "/page/", "/wp-content/", "/login", "/register", "#"]):
                    continue
                if href.rstrip("/") == base_url:
                    continue

                cand_text = (
                    a_tag.get_text(" ", strip=True) + " " +
                    (a_tag.get("title") or "") + " " +
                    low_href.replace("-", " ").replace("_", " ").replace("/", " ")
                )

                ok, score = is_title_strict_match(clean_title, cand_text, year)
                if ok and score > best_score:
                    best_score = score
                    best_url = href

            if best_score >= 120:
                break
            time.sleep(1.5)
        except Exception:
            continue

    # Direct slug check (e.g. domain.com/prahaar-the-untold-story-of-ujjwal-nikam-2026/)
    if not best_url:
        slug = re.sub(r"[^a-z0-9]+", "-", clean_title.lower()).strip("-")
        for path in [f"/{slug}-{year}/", f"/{slug}/", f"/movie/{slug}-{year}/", f"/movie/{slug}/"]:
            try:
                test_u = base_url + path
                r = session.get(test_u, timeout=12)
                if r.status_code == 200:
                    ok, _ = is_title_strict_match(clean_title, r.text[:4000], year)
                    if ok:
                        return test_u
            except Exception:
                pass

    return best_url


def extract_field_by_label(lines: list, label_pattern: str, multiline: bool = False) -> str:
    stop_labels = re.compile(
        r"^(?:NAME|GENRE|DURATION|RELEASE\s*YEAR|YEAR|LANGUAGE|AUDIO|SIZE|QUALITY|STARCAST|CAST|DESCRIPTION|STORYLINE|SYNOPSIS|PLOT|DOWNLOAD)\s*[:\-–]",
        re.I
    )
    for idx, line in enumerate(lines):
        m = re.match(rf"^(?:{label_pattern})\s*[:\-–]+\s*(.*)$", line, flags=re.I)
        if m:
            inline_val = m.group(1).strip()
            collected = []
            if inline_val:
                collected.append(inline_val)

            lookahead = 8 if multiline else 2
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


def scrape_exact_website_details(clean_title: str, year: str) -> dict:
    if not SCRAPE_SOURCE_URL:
        return {}

    base_url = SCRAPE_SOURCE_URL.rstrip("/")
    session = get_browser_session(referer=base_url)

    try:
        movie_url = find_exact_movie_url(session, base_url, clean_title, year)
        if not movie_url:
            return {}

        time.sleep(2)
        res = session.get(movie_url, timeout=25)
        if res.status_code != 200:
            return {}

        soup = BeautifulSoup(res.text, "html.parser")
        domain_host = urllib.parse.urlparse(base_url).netloc

        # Verify page title/H1 actually matches our requested movie
        h1_tag = soup.find("h1")
        page_h1 = h1_tag.get_text(" ", strip=True) if h1_tag else ""
        page_title_tag = soup.title.string if (soup.title and soup.title.string) else ""
        title_ok, _ = is_title_strict_match(clean_title, f"{page_h1} {page_title_tag}", year)
        if not title_ok:
            return {}

        # Sidebar/footer/related posts hata dein taaki kisi doosri movie ka poster/text na uthe
        for junk in soup(["script", "style", "nav", "footer", "aside", "form"]):
            junk.decompose()

        content_box = (
            soup.find("div", class_=re.compile(r"(entry-content|post-content|movie-detail|single-content|article-content)", re.I))
            or soup.find("article")
            or soup.find("main")
            or soup
        )

        # 1. Poster sirf content_box ya og:image se uthayein
        poster_url = ""
        for prop in [("property", "og:image"), ("name", "twitter:image")]:
            meta_img = soup.find("meta", attrs={prop[0]: prop[1]})
            if meta_img and meta_img.get("content"):
                cand = urllib.parse.urljoin(base_url, meta_img["content"].strip())
                if cand.startswith("http") and "logo" not in cand.lower():
                    poster_url = cand
                    break

        if not poster_url:
            for img in content_box.find_all("img"):
                for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                    val = img.get(attr)
                    if not val or val.startswith("data:image"):
                        continue
                    cand = urllib.parse.urljoin(base_url, val.strip())
                    low = cand.lower()
                    if any(bad in low for bad in ["logo", "icon", "avatar", "banner", "ads", "telegram", "whatsapp", "spinner", "1x1"]):
                        continue
                    if any(ext in low for ext in [".jpg", ".jpeg", ".png", ".webp"]) or "poster" in low or "upload" in low or "image" in low:
                        poster_url = cand
                        break
                if poster_url:
                    break

        poster_bytes = None
        if poster_url:
            try:
                img_r = session.get(poster_url, headers={"Referer": movie_url}, timeout=20)
                if img_r.status_code == 200 and len(img_r.content) > 3000:
                    poster_bytes = img_r.content
            except Exception:
                poster_bytes = None

        raw_lines = [ln.strip() for ln in content_box.get_text("\n").splitlines() if ln.strip()]

        site_name = extract_field_by_label(raw_lines, r"NAME|MOVIE\s*NAME|TITLE", multiline=False) or page_h1
        genre = extract_field_by_label(raw_lines, r"GENRE|GENRES|CATEGORY", multiline=False)
        duration = extract_field_by_label(raw_lines, r"DURATION|RUNTIME|TIME", multiline=False)
        rel_year = extract_field_by_label(raw_lines, r"RELEASE\s*YEAR|YEAR", multiline=False)
        language = extract_field_by_label(raw_lines, r"LANGUAGE|AUDIO", multiline=False)
        starcast = extract_field_by_label(raw_lines, r"STARCAST|STAR\s*CAST|CAST|ACTORS", multiline=True)
        description = extract_field_by_label(raw_lines, r"DESCRIPTION|STORYLINE|SYNOPSIS|PLOT|STORY", multiline=True)
        rating = extract_field_by_label(raw_lines, r"IMDB\s*RATING|RATING|IMDB", multiline=False)

        if rating and "/10" not in rating and re.match(r"^\d+(\.\d+)?$", rating):
            rating = f"{rating}/10"

        if domain_host and description:
            description = re.sub(re.escape(domain_host), "", description, flags=re.I).strip()

        return {
            "site_name": site_name,
            "genre": genre,
            "duration": duration,
            "year": rel_year,
            "language": language,
            "starcast": starcast,
            "description": description,
            "rating": rating,
            "poster_url": poster_url,
            "poster_bytes": poster_bytes,
            "found": True
        }
    except Exception:
        return {}


def collect_first_time_metadata(clean_title: str, year: str) -> dict:
    meta = {
        "site_name": "",
        "rating": "8.4/10",
        "genre": "Action, Drama, Thriller",
        "duration": "",
        "language": "",
        "starcast": "",
        "description": "",
        "poster_url": "",
        "poster_bytes": None,
        "source": "Fallback Default"
    }

    # Layer 1: Exact match scrape from 2nd website
    scraped = scrape_exact_website_details(clean_title, year)
    if scraped and scraped.get("found"):
        for k in ("site_name", "genre", "duration", "language", "starcast", "description", "rating", "poster_url", "poster_bytes"):
            if scraped.get(k):
                meta[k] = scraped[k]
        meta["source"] = "2nd Website Exact Match ✅"

    # Layer 2: OMDb API (strict title check ke saath)
    if OMDB_API_KEY and (not meta["poster_url"] or not meta["description"] or not meta["starcast"]):
        try:
            q = urllib.parse.quote(clean_title)
            y_param = f"&y={year}" if year else ""
            res = requests.get(f"http://www.omdbapi.com/?t={q}{y_param}&plot=short&apikey={OMDB_API_KEY}", timeout=12)
            data = res.json()
            if data.get("Response") == "True":
                omdb_title = data.get("Title", "")
                ok, _ = is_title_strict_match(clean_title, omdb_title, "")
                if ok:
                    if not meta["site_name"] and omdb_title:
                        meta["site_name"] = f"{omdb_title} ({data.get('Year', year)})"
                    if meta["rating"] == "8.4/10" and data.get("imdbRating") not in (None, "N/A"):
                        meta["rating"] = f"{data['imdbRating']}/10"
                    if meta["genre"] == "Action, Drama, Thriller" and data.get("Genre") not in (None, "N/A"):
                        meta["genre"] = data["Genre"]
                    if not meta["duration"] and data.get("Runtime") not in (None, "N/A"):
                        meta["duration"] = data["Runtime"]
                    if not meta["starcast"] and data.get("Actors") not in (None, "N/A"):
                        meta["starcast"] = data["Actors"]
                    if not meta["description"] and data.get("Plot") not in (None, "N/A"):
                        meta["description"] = data["Plot"]
                    if not meta["poster_url"] and data.get("Poster") not in (None, "N/A"):
                        meta["poster_url"] = data["Poster"].replace("SX300", "SX800")
                    if meta["source"] == "Fallback Default":
                        meta["source"] = "OMDb Exact Match ✅"
        except Exception:
            pass

    if meta["poster_url"] and not meta["poster_bytes"]:
        try:
            r = requests.get(meta["poster_url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            if r.status_code == 200 and len(r.content) > 3000:
                meta["poster_bytes"] = r.content
        except Exception:
            pass

    return meta


# ================= MULTI-QUALITY PARSER & EXACT POST LAYOUT =================
QUALITY_ORDER = {"480p": 1, "720p": 2, "1080p": 3, "2160p": 4, "4K": 5, "HD": 6}


def parse_uploaded_file_info(message) -> dict:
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

    caption_line = message.caption.strip().splitlines()[0] if message.caption else ""
    source_text = raw_name if raw_name else (caption_line if caption_line else "Latest Movie Release")

    base_name = re.sub(r"\.(mkv|mp4|avi|mov|webm|zip|rar)$", "", source_text, flags=re.IGNORECASE)
    spaced = re.sub(r"[._]+", " ", base_name).strip()

    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", spaced)
    year = year_match.group(1) if year_match else "2026"

    season_match = re.search(r"\b(?:S|Season\s*)0?(\d{1,2})\b", spaced, flags=re.IGNORECASE)
    ep_match = re.search(r"\b(?:E|Ep|Episode\s*)0?(\d{1,3})\b", spaced, flags=re.IGNORECASE)

    season_tag = f"Season {season_match.group(1)}" if season_match else ""
    ep_tag = f"Ep {ep_match.group(1)}" if ep_match else ""
    is_series = bool(season_tag or ep_tag)

    q_match = re.search(r"\b(480p|720p|1080p|2160p|4K)\b", spaced, flags=re.IGNORECASE)
    if q_match:
        q_val = q_match.group(1)
        quality_label = "4K" if q_val.lower() in ("4k", "2160p") else q_val.lower()
    else:
        quality_label = "HD"

    langs = re.findall(r"\b(Hindi|English|Tamil|Telugu|Kannada|Malayalam|Dual Audio|Multi Audio|ESubs)\b", spaced, flags=re.IGNORECASE)
    file_audio = " + ".join(dict.fromkeys([l.title() for l in langs]))

    clean_title = re.split(
        r"\b(19\d{2}|20\d{2}|S\d{1,2}|Season|E\d{1,2}|Episode|480p|720p|1080p|2160p|4K|WEB-DL|HDRip|BluRay|Hindi|Dual|ESubs|Bollywood)\b",
        spaced,
        maxsplit=1,
        flags=re.IGNORECASE
    )[0].strip(" -[]()")
    if not clean_title:
        clean_title = spaced[:45]

    norm_title = re.sub(r"[^a-z0-9]+", "", clean_title.lower())
    movie_key = f"{norm_title}_{season_tag.replace(' ', '').lower()}_{year}"

    size_str = format_bytes(size_bytes)
    if ep_tag:
        option_label = f"{ep_tag} • {quality_label}"
        sort_rank = (int(ep_match.group(1)) * 10) + QUALITY_ORDER.get(quality_label, 6)
    else:
        option_label = quality_label
        sort_rank = QUALITY_ORDER.get(quality_label, 6)

    return {
        "clean_title": clean_title,
        "year": year,
        "season_tag": season_tag,
        "is_series": is_series,
        "movie_key": movie_key,
        "option_label": option_label,
        "size_str": size_str,
        "sort_rank": sort_rank,
        "file_audio": file_audio
    }


def render_multi_quality_caption(movie_doc: dict) -> tuple:
    display_title = movie_doc["display_title"]
    rating_str = movie_doc["rating"]
    genre_str = movie_doc["genre"]
    audio_str = movie_doc["audio"]
    duration_str = movie_doc.get("duration", "") or "2h 15min"
    starcast_str = movie_doc.get("starcast", "")
    story_str = movie_doc["story"]
    qualities_dict = movie_doc.get("qualities", {})

    sorted_items = sorted(qualities_dict.values(), key=lambda x: x.get("rank", 99))

    links_lines = []
    for item in sorted_items:
        lbl = html_escape(item["label"])
        sz = html_escape(item["size"])
        lnk = html_escape(item["link"])
        links_lines.append(
            f"🔹 <b>{lbl} [{sz}]</b>\n"
            f"  👉 <a href=\"{lnk}\"><b>Download Now</b></a>"
        )

    links_block = "\n\n".join(links_lines)

    starcast_block = ""
    if starcast_str:
        short_cast = starcast_str[:110].rsplit(",", 1)[0] if len(starcast_str) > 110 else starcast_str
        starcast_block = f"\n\n🌟 <b>Starcast:</b> {html_escape(short_cast)}"

    safe_story = story_str
    if len(safe_story) > 210:
        safe_story = safe_story[:207].rsplit(" ", 1)[0] + "..."

    guide_url = html_escape(HOW_TO_DOWNLOAD_LINK if HOW_TO_DOWNLOAD_LINK else PUBLIC_CHANNEL_LINK)
    main_ch_url = html_escape(PUBLIC_CHANNEL_LINK)
    backup_ch_url = html_escape(BACKUP_CHANNEL_LINK)

    html_caption = (
        f"🔥 <b>NEW EXCLUSIVE RELEASE • HD PRINT</b> 🔥\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎬 <b>{html_escape(display_title)}</b>\n"
        f"⭐ <b>IMDb:</b> {html_escape(rating_str)}  |\n"
        f"🎭 <b>Genre:</b> {html_escape(genre_str)}\n"
        f"🔊 <b>Language:</b> {html_escape(audio_str)}  |\n"
        f"⏱️ <b>Duration:</b> {html_escape(duration_str)}"
        f"{starcast_block}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📖 <b>Story:</b> <i>{html_escape(safe_story)}</i>\n\n"
        f"🚀 <b>SELECT QUALITY &amp; DOWNLOAD (FAST SERVER)</b>\n"
        f"👇 <b>Tap on Your Preferred Quality Below</b> 👇\n\n"
        f"{links_block}\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎥 <b>How to Download (वीडियो देखें):</b>\n"
        f"👇 <a href=\"{guide_url}\"><b>Click here for Watch Tutorial Video</b></a>\n\n"
        f"📢 <b>Main Channel:</b>👇\n"
        f"<a href=\"{main_ch_url}\"><b>{PUBLIC_CHANNEL_USERNAME}</b></a>\n\n"
        f"🛡️ <b>Backup Channel:</b>👇\n"
        f"<a href=\"{backup_ch_url}\"><b>{BACKUP_CHANNEL_USERNAME}</b></a>"
    )

    plain_search_text = f"{display_title}\n{genre_str}\n{starcast_str}\n{story_str}"
    return html_caption, plain_search_text
# ==============================================================================


@app.route("/")
def health_check():
    return "MarwadGraphics Strict Exact-Match Scraper Bot is Live 24x7!", 200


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
            expired_tasks = list(delete_col.find({"delete_at": {"$lte": now}}))
            for task in expired_tasks:
                chat_id = task["chat_id"]
                for m_id in task.get("message_ids", []):
                    try:
                        bot.delete_message(chat_id, m_id)
                    except Exception:
                        pass
                delete_col.delete_one({"_id": task["_id"]})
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
        delete_col.insert_one({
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


def save_public_post_mongo(msg_id, text_content):
    if not text_content:
        return
    clean_text = text_content.strip()
    title_line = clean_text.splitlines()[0][:85]
    posts_col.update_one(
        {"msg_id": msg_id},
        {"$set": {
            "msg_id": msg_id,
            "title": title_line,
            "search_text": clean_text.lower(),
            "updated_at": time.time()
        }},
        upsert=True
    )


# 1. PRIVATE GROUP HANDLER
def is_valid_private_upload(m):
    if m.chat.id != PRIVATE_GROUP_ID:
        return False
    if m.from_user and m.from_user.id == SELF_BOT_ID:
        return False
    return True


@bot.message_handler(
    func=is_valid_private_upload,
    content_types=["video", "document", "audio", "photo"]
)
def on_private_group_upload(message):
    try:
        if message.forward_date or message.forward_from or message.forward_from_chat:
            clean_msg = bot.copy_message(
                chat_id=PRIVATE_GROUP_ID,
                from_chat_id=PRIVATE_GROUP_ID,
                message_id=message.message_id
            )
            try:
                bot.delete_message(PRIVATE_GROUP_ID, message.message_id)
            except Exception:
                pass
            target_id = clean_msg.message_id
        else:
            target_id = message.message_id

        enc_token = encode_file_token(target_id)
        full_website_link = f"{WEBSITE_BASE_URL}?v={enc_token}"
        masked_link = mask_url_with_shortener(full_website_link)

        info = parse_uploaded_file_info(message)
        movie_key = info["movie_key"]
        opt_key = re.sub(r"[^a-z0-9]", "", info["option_label"].lower())

        new_quality_entry = {
            "label": info["option_label"],
            "size": info["size_str"],
            "link": masked_link,
            "rank": info["sort_rank"]
        }

        existing_movie = movies_col.find_one({"movie_key": movie_key})

        # FAST PATH (NO RE-SCRAPING)
        if existing_movie and existing_movie.get("public_msg_id"):
            qualities = existing_movie.get("qualities", {})
            qualities[opt_key] = new_quality_entry
            existing_movie["qualities"] = qualities

            html_caption, plain_search_text = render_multi_quality_caption(existing_movie)
            pub_msg_id = existing_movie["public_msg_id"]
            has_photo = existing_movie.get("has_photo", False)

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
            except Exception:
                edited_ok = False

            if edited_ok:
                movies_col.update_one(
                    {"movie_key": movie_key},
                    {"$set": {"qualities": qualities, "updated_at": time.time()}}
                )
                save_public_post_mongo(pub_msg_id, plain_search_text)

                files_col.update_one(
                    {"msg_id": target_id},
                    {"$set": {
                        "msg_id": target_id,
                        "public_msg_id": pub_msg_id,
                        "file_name": f"{existing_movie['display_title']} [{info['option_label']}]",
                        "token": enc_token,
                        "full_link": full_website_link,
                        "masked_link": masked_link,
                        "created_at": time.time()
                    }},
                    upsert=True
                )

                all_q_list = " | ".join([v["label"] for v in sorted(qualities.values(), key=lambda x: x["rank"])])
                bot.send_message(
                    ADMIN_ID,
                    f"⚡ **Fast Link Added (No Re-Scrape Needed)!**\n\n"
                    f"🎬 **Movie:** `{existing_movie['display_title']}`\n"
                    f"➕ **Added:** `{info['option_label']} ({info['size_str']})`\n"
                    f"📦 **All Qualities in Post:** `{all_q_list}`",
                    parse_mode="Markdown",
                    disable_web_page_preview=True
                )
                return

        # FIRST UPLOAD PATH
        meta = collect_first_time_metadata(info["clean_title"], info["year"])

        display_title = meta["site_name"] if meta["site_name"] else f"{info['clean_title']} {info['season_tag']} ({info['year']}) Bollywood Hindi Movie HD ESub".replace("  ", " ").strip()
        audio_str = meta["language"] if meta["language"] else (info["file_audio"] if info["file_audio"] else "Hindi")
        story_str = (
            meta["description"]
            if meta.get("description")
            else f"{info['clean_title']} अब फुल HD क्वालिटी और साफ़ ऑडियो के साथ उपलब्ध है। अपनी पसंद की क्वालिटी चुनकर डाउनलोड करें..."
        )

        movie_doc = {
            "movie_key": movie_key,
            "display_title": display_title,
            "rating": meta["rating"],
            "genre": meta["genre"],
            "duration": meta["duration"],
            "audio": audio_str,
            "starcast": meta["starcast"],
            "story": story_str,
            "qualities": {opt_key: new_quality_entry},
            "updated_at": time.time()
        }

        html_caption, plain_search_text = render_multi_quality_caption(movie_doc)

        posted_msg = None
        poster_attached = False

        if meta["poster_bytes"]:
            try:
                posted_msg = bot.send_photo(
                    chat_id=PUBLIC_CHANNEL_ID,
                    photo=meta["poster_bytes"],
                    caption=html_caption,
                    parse_mode="HTML"
                )
                poster_attached = True
            except Exception:
                poster_attached = False

        if not posted_msg and meta["poster_url"]:
            try:
                posted_msg = bot.send_photo(
                    chat_id=PUBLIC_CHANNEL_ID,
                    photo=meta["poster_url"],
                    caption=html_caption,
                    parse_mode="HTML"
                )
                poster_attached = True
            except Exception:
                poster_attached = False

        if not posted_msg:
            posted_msg = bot.send_message(
                chat_id=PUBLIC_CHANNEL_ID,
                text=html_caption,
                parse_mode="HTML",
                disable_web_page_preview=True
            )

        movie_doc["public_msg_id"] = posted_msg.message_id
        movie_doc["has_photo"] = poster_attached
        movies_col.update_one({"movie_key": movie_key}, {"$set": movie_doc}, upsert=True)
        save_public_post_mongo(posted_msg.message_id, plain_search_text)

        files_col.update_one(
            {"msg_id": target_id},
            {"$set": {
                "msg_id": target_id,
                "public_msg_id": posted_msg.message_id,
                "file_name": f"{display_title} [{info['option_label']}]",
                "token": enc_token,
                "full_link": full_website_link,
                "masked_link": masked_link,
                "created_at": time.time()
            }},
            upsert=True
        )

        poster_status = "Exact HD Poster Attached ✅" if poster_attached else "Without Poster ⚠️"
        bot.send_message(
            ADMIN_ID,
            f"🚀 **First Quality Scraped & Posted!**\n\n"
            f"🎬 **Detected Title:** `{info['clean_title']} ({info['year']})`\n"
            f"📌 **Posted Title:** `{display_title}`\n"
            f"🎞️ **Quality:** `{info['option_label']} ({info['size_str']})`\n"
            f"🌐 **Data Source:** {meta['source']}\n"
            f"🖼️ **Poster:** {poster_status}",
            parse_mode="Markdown",
            disable_web_page_preview=True
        )
    except Exception as e:
        try:
            bot.send_message(ADMIN_ID, f"⚠️ Auto-Post Error: {e}")
        except Exception:
            pass


# 2. PUBLIC CHANNEL me manual post dalne par bhi MongoDB me save karna
@bot.channel_post_handler(content_types=["photo", "video", "document", "text"])
def on_public_channel_post(message):
    if message.chat.id != PUBLIC_CHANNEL_ID:
        return
    text_data = message.caption or message.text or ""
    save_public_post_mongo(message.message_id, text_data)


@bot.message_handler(
    func=lambda m: m.chat.type == "private"
    and m.from_user.id == ADMIN_ID
    and m.forward_from_chat
    and m.forward_from_chat.id == PUBLIC_CHANNEL_ID,
    content_types=["photo", "video", "document", "text"]
)
def on_admin_forward_public_post(message):
    text_data = message.caption or message.text or ""
    orig_id = message.forward_from_message_id
    if orig_id and text_data:
        save_public_post_mongo(orig_id, text_data)
        total_indexed = posts_col.count_documents({})
        bot.reply_to(
            message,
            f"✅ **Post Saved to Search Index!** (Total: {total_indexed})\n"
            f"_यह पोस्ट अब सर्च रिज़ल्ट्स में दिखेगा।_",
            parse_mode="Markdown"
        )


# 3. /start COMMAND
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
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("📢 Join Main Channel", url=PUBLIC_CHANNEL_LINK))
        bot.send_message(
            message.chat.id,
            "🎬 **Welcome to New Hindi Movies & Web Series Bot**\n\n"
            "Type and send any **Movie or Web Series name** to search and get its link.\n"
            "_किसी भी मूवी या वेब सीरीज़ का नाम लिखकर भेजें और तुरंत लिंक पाएं।_",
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


@bot.callback_query_handler(func=lambda call: call.data.startswith("pubpost_"))
def on_send_public_post(call):
    try:
        pub_msg_id = int(call.data.replace("pubpost_", "", 1))
        bot.answer_callback_query(call.id, "📩 Sending post...")
        bot.copy_message(
            chat_id=call.message.chat.id,
            from_chat_id=PUBLIC_CHANNEL_ID,
            message_id=pub_msg_id
        )
    except Exception:
        bot.answer_callback_query(
            call.id,
            "❌ Post unavailable.\nयह पोस्ट अब चैनल में उपलब्ध नहीं है।",
            show_alert=True
        )


# 4. USER SEARCH HANDLER
@bot.message_handler(
    func=lambda m: m.chat.type == "private" and m.text and not m.text.startswith("/"),
    content_types=["text"]
)
def on_user_search(message):
    query = message.text.strip().lower()
    if len(query) < 2:
        bot.reply_to(
            message,
            "✍️ **Please enter a valid movie or series name.**\n"
            "_कृपया मूवी या वेब सीरीज़ का पूरा नाम लिखें।_",
            parse_mode="Markdown"
        )
        return

    keywords = [kw for kw in query.split() if len(kw) >= 2]
    if not keywords:
        keywords = [query]

    mongo_filter = {"$and": [{"search_text": {"$regex": kw, "$options": "i"}} for kw in keywords]}
    matches = list(posts_col.find(mongo_filter).sort("msg_id", -1).limit(6))

    if not matches:
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("📢 Browse Main Channel", url=PUBLIC_CHANNEL_LINK))
        bot.reply_to(
            message,
            f"😕 **No results found for '{message.text}'**\n"
            f"Check the spelling or browse our Main Channel directly.\n"
            f"_इस नाम से कोई पोस्ट नहीं मिली, स्पेलिंग चेक करें या चैनल पर देखें।_",
            reply_markup=markup,
            parse_mode="Markdown"
        )
        return

    if len(matches) == 1:
        try:
            bot.copy_message(
                chat_id=message.chat.id,
                from_chat_id=PUBLIC_CHANNEL_ID,
                message_id=matches[0]["msg_id"]
            )
            return
        except Exception:
            pass

    markup = InlineKeyboardMarkup(row_width=1)
    for item in matches:
        btn_title = item.get("title", "Open Post")
        markup.add(InlineKeyboardButton(f"🎬 {btn_title}", callback_data=f"pubpost_{item['msg_id']}"))

    bot.reply_to(
        message,
        f"🔍 **Search Results for '{message.text}'**\n"
        f"_नीचे क्लिक करके अपना पोस्ट और डाउनलोड लिंक लें:_",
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
