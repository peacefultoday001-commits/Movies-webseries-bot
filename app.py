import os
import re
import json
import base64
import random
import time
import threading
import urllib.parse
import urllib.request
from flask import Flask
from pymongo import MongoClient
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ================= RENDER ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
MONGO_URI = os.environ.get("MONGO_URI", "").strip()
OMDB_API_KEY = os.environ.get("OMDB_API_KEY", "").strip()

ADMIN_ID = int(os.environ.get("ADMIN_ID", "9285692184"))
PRIVATE_GROUP_ID = int(os.environ.get("PRIVATE_GROUP_ID", "-1005669047831"))
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", "-1005603158620"))
PUBLIC_CHANNEL_ID = int(os.environ.get("PUBLIC_CHANNEL_ID", "-1005716205706"))

PUBLIC_CHANNEL_LINK = os.environ.get("PUBLIC_CHANNEL_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()
BACKUP_CHANNEL_LINK = os.environ.get("BACKUP_CHANNEL_LINK", "https://t.me/backup_channel26").strip()
PUBLIC_CHANNEL_USERNAME = "@NewHindiMovies_WebSeries26"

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

posts_col.create_index("msg_id", unique=True)
files_col.create_index("msg_id", unique=True)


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
        api_url = f"https://is.gd/create.php?format=simple&url={encoded_url}"
        req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            short = resp.read().decode("utf-8").strip()
            if short.startswith("http"):
                return short
    except Exception:
        pass

    try:
        api_url = f"https://tinyurl.com/api-create.php?url={encoded_url}"
        req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            short = resp.read().decode("utf-8").strip()
            if short.startswith("http"):
                return short
    except Exception:
        pass

    return long_url


# ================= SMART METADATA, POSTER & HTML POST BUILDER =================
def html_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def format_bytes(size_bytes):
    if not size_bytes:
        return "HD File"
    mb = size_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{round(mb / 1024, 2)}GB"
    return f"{round(mb, 1)}MB"


def fetch_itunes_fallback_poster(clean_title: str) -> str:
    """Agar OMDb par poster na mile to iTunes Movies API se HD poster nikalta hai"""
    try:
        q = urllib.parse.quote(clean_title)
        url = f"https://itunes.apple.com/search?term={q}&media=movie&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            results = data.get("results", [])
            if results and results[0].get("artworkUrl100"):
                return results[0]["artworkUrl100"].replace("100x100bb", "600x900bb")
    except Exception:
        pass
    return ""


def fetch_movie_metadata(clean_title: str, year: str = "") -> dict:
    """OMDb API se Poster URL, IMDb Rating, Genre aur Storyline lata hai"""
    meta = {"rating": "8.4/10", "genre": "Action, Drama, Thriller", "plot": "", "poster": ""}
    if OMDB_API_KEY:
        try:
            q = urllib.parse.quote(clean_title)
            y_param = f"&y={year}" if year else ""
            url = f"http://www.omdbapi.com/?t={q}{y_param}&plot=short&apikey={OMDB_API_KEY}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("Response") == "True":
                    if data.get("imdbRating") and data.get("imdbRating") != "N/A":
                        meta["rating"] = f"{data['imdbRating']}/10"
                    if data.get("Genre") and data.get("Genre") != "N/A":
                        meta["genre"] = data["Genre"]
                    if data.get("Plot") and data.get("Plot") != "N/A":
                        meta["plot"] = data["Plot"]
                    if data.get("Poster") and data.get("Poster") != "N/A":
                        # High-res poster URL upgrade
                        meta["poster"] = data["Poster"].replace("SX300", "SX800")
        except Exception:
            pass

    if not meta["poster"]:
        meta["poster"] = fetch_itunes_fallback_poster(clean_title)

    return meta


def build_auto_channel_post(message, masked_link: str) -> tuple:
    """File se details + poster nikal kar HTML Public Channel Post banata hai"""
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

    se_match = re.search(r"\b(S\d{1,2}(?:E\d{1,2})?|Season\s*\d+)\b", spaced, flags=re.IGNORECASE)
    se_tag = se_match.group(1).upper() if se_match else ""

    qualities = re.findall(r"\b(480p|720p|1080p|2160p|4K|WEB-DL|HDRip|BluRay|HEVC)\b", spaced, flags=re.IGNORECASE)
    quality_str = " | ".join(dict.fromkeys([q.upper() if q.lower() in ("4k", "web-dl", "hdrip", "hevc") else q.lower() for q in qualities]))
    if not quality_str:
        quality_str = "480p | 720p | 1080p WEB-DL"

    langs = re.findall(r"\b(Hindi|English|Tamil|Telugu|Kannada|Malayalam|Dual Audio|Multi Audio|ESubs)\b", spaced, flags=re.IGNORECASE)
    audio_str = " + ".join(dict.fromkeys([l.title() for l in langs]))
    if not audio_str:
        audio_str = "Hindi (Original 5.1) + ESubs"

    clean_title = re.split(
        r"\b(19\d{2}|20\d{2}|S\d{1,2}|Season|480p|720p|1080p|2160p|4K|WEB-DL|HDRip|BluRay|Hindi|Dual|ESubs)\b",
        spaced,
        maxsplit=1,
        flags=re.IGNORECASE
    )[0].strip(" -[]()")
    if not clean_title:
        clean_title = spaced[:45]

    display_title = f"{clean_title} {se_tag} ({year})".replace("  ", " ").strip()
    tag_suffix = "Full Episodes" if se_tag else "Full Movie HD"
    size_str = format_bytes(size_bytes)

    meta = fetch_movie_metadata(clean_title, year)
    rating_str = meta["rating"]
    genre_str = meta["genre"] if meta["genre"] else ("Drama, Suspense, Thriller" if se_tag else "Action, Drama, Thriller")
    story_str = (
        meta["plot"]
        if meta.get("plot")
        else f"{clean_title} अब फुल HD क्वालिटी और साफ़ ऑडियो के साथ उपलब्ध है। अभी नीचे दिए लिंक से डाउनलोड करें..."
    )

    # Telegram Photo Caption limit 1024 characters hoti hai, isliye storyline safe length me rakhein
    if len(story_str) > 380:
        story_str = story_str[:377].rsplit(" ", 1)[0] + "..."

    plain_search_text = f"{display_title} — {tag_suffix}\n{genre_str}\n{story_str}"

    html_caption = (
        f"🎬 <b>{html_escape(display_title)} — {tag_suffix}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⭐ <b>IMDb Rating:</b> {html_escape(rating_str)}\n"
        f"🎭 <b>Genre:</b> {html_escape(genre_str)}\n"
        f"🔊 <b>Audio:</b> {html_escape(audio_str)}\n"
        f"🎞️ <b>Quality:</b> {html_escape(quality_str)}\n"
        f"📦 <b>Size:</b> {html_escape(size_str)}\n\n"
        f"🔥 <b>Storyline:</b> {html_escape(story_str)}\n\n"
        f"⚡ <b>Direct Fast Download Link 👇</b>\n"
        f"👉 <a href=\"{html_escape(masked_link)}\"><b>Click here</b></a>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ <i>Note: लिंक पर क्लिक करके 'Continue' दबाते ही सीधा टेलीग्राम पर फाइल मिल जाएगी।</i>\n\n"
        f"📢 <b>Join Main Channel:</b> {PUBLIC_CHANNEL_USERNAME}"
    )

    return display_title, meta["poster"], html_caption, plain_search_text
# ===================================================================


@app.route("/")
def health_check():
    return "MarwadGraphics Auto-Post Funnel Bot is Live 24x7!", 200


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


# 1. PRIVATE GROUP me file dalte hi AUTO-POST to PUBLIC CHANNEL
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

        display_title, poster_url, html_caption, plain_search_text = build_auto_channel_post(message, masked_link)

        # Public Channel me seedha Poster + Clickable Link Post karna
        posted_msg = None
        poster_attached = False

        if poster_url:
            try:
                posted_msg = bot.send_photo(
                    chat_id=PUBLIC_CHANNEL_ID,
                    photo=poster_url,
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

        # Search Index me save karein taaki user bot me search kar sake
        save_public_post_mongo(posted_msg.message_id, plain_search_text)

        files_col.update_one(
            {"msg_id": target_id},
            {"$set": {
                "msg_id": target_id,
                "public_msg_id": posted_msg.message_id,
                "file_name": display_title,
                "token": enc_token,
                "full_link": full_website_link,
                "masked_link": masked_link,
                "created_at": time.time()
            }},
            upsert=True
        )

        poster_status = "With Auto-Poster ✅" if poster_attached else "Without Poster ⚠️ (IMDb par poster nahi mila, aap channel me edit karke photo laga sakte hain)"

        bot.send_message(
            ADMIN_ID,
            f"🚀 **Auto-Posted to Public Channel!**\n\n"
            f"🎬 **Title:** `{display_title}`\n"
            f"🖼️ **Poster:** {poster_status}\n"
            f"🔗 **Masked Link:** `{masked_link}`",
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
