import os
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

ADMIN_ID = int(os.environ.get("ADMIN_ID", "9285692184"))
PRIVATE_GROUP_ID = int(os.environ.get("PRIVATE_GROUP_ID", "-1005669047831"))
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", "-1005603158620"))
PUBLIC_CHANNEL_ID = int(os.environ.get("PUBLIC_CHANNEL_ID", "-1005716205706"))

PUBLIC_CHANNEL_LINK = os.environ.get("PUBLIC_CHANNEL_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()
BACKUP_CHANNEL_LINK = os.environ.get("BACKUP_CHANNEL_LINK", "https://t.me/backup_channel26").strip()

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


def extract_media_title(message) -> str:
    """Video, document, audio ya caption se exact file ka naam nikalta hai"""
    file_name = None
    file_size_mb = None

    if message.document:
        file_name = message.document.file_name
        if message.document.file_size:
            file_size_mb = round(message.document.file_size / (1024 * 1024), 1)
    elif message.video:
        file_name = message.video.file_name
        if message.video.file_size:
            file_size_mb = round(message.video.file_size / (1024 * 1024), 1)
    elif message.audio:
        file_name = message.audio.file_name or message.audio.title
        if message.audio.file_size:
            file_size_mb = round(message.audio.file_size / (1024 * 1024), 1)

    caption_first_line = ""
    if message.caption:
        caption_first_line = message.caption.strip().splitlines()[0][:100]

    if file_name and caption_first_line and file_name.lower() not in caption_first_line.lower():
        title = f"{file_name} ({caption_first_line})"
    elif file_name:
        title = file_name
    elif caption_first_line:
        title = caption_first_line
    else:
        title = "Unnamed Media File"

    if file_size_mb:
        title = f"{title} [{file_size_mb} MB]"

    return title
# ===================================================================


@app.route("/")
def health_check():
    return "MarwadGraphics Masked Funnel Bot is Live 24x7!", 200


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
            "_Yeh link expire ho chuka hai ya galat hai, kripya channel se dobara kholein._",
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
            "_Yeh file 6 ghante me apne aap delete ho jayegi, kripya jaldi download ya save kar lein._",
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
            "_Sorry, yeh file ab available nahi hai ya delete ho chuki hai._",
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
        "_File paane ke liye pehle Main aur Backup dono channels join karein aur neeche diye button par click karein._",
        reply_markup=markup,
        parse_mode="Markdown"
    )


# 1. PRIVATE GROUP me koi bhi admin file dale to File Name + Masked Link Admin ID par bhejna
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
        file_title = extract_media_title(message)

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

        files_col.update_one(
            {"msg_id": target_id},
            {"$set": {
                "msg_id": target_id,
                "file_name": file_title,
                "token": enc_token,
                "full_link": full_website_link,
                "masked_link": masked_link,
                "created_at": time.time()
            }},
            upsert=True
        )

        # Markdown characters (_, *, `) ko clean rakhne ke liye safe text formatting
        safe_title = file_title.replace("`", "'").replace("*", "").replace("_", " ")

        bot.send_message(
            ADMIN_ID,
            f"🎬 **File:** `{safe_title}`\n\n"
            f"🔗 **Public Channel Link:**\n"
            f"`{masked_link}`\n\n"
            f"_Backup Link:_ `{full_website_link}`",
            parse_mode="Markdown"
        )
    except Exception as e:
        try:
            bot.send_message(ADMIN_ID, f"⚠️ Private Group Error: {e}")
        except Exception:
            pass


# 2. PUBLIC CHANNEL me naya post dalte hi MongoDB me save karna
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
            f"_Yeh post ab search results me dikhega._",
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
            "_Kisi bhi movie ya web series ka naam likh kar bhejein aur turant link paayein._",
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
            "❌ Please join both Main & Backup channels first!\nPehle dono channels join karein.",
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
            "❌ Post unavailable.\nYeh post ab channel me available nahi hai.",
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
            "_Kripya movie ya web series ka poora naam likhein._",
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
            f"_Is naam se koi post nahi mili, spelling check karein ya channel par dekhein._",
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
        f"_Neeche click karke apna post aur download link lein:_",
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
