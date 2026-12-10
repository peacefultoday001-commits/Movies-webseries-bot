import os
import json
import random
import time
import threading
from flask import Flask
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ================= RENDER ENVIRONMENT VARIABLES =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "9285692184"))
PRIVATE_GROUP_ID = int(os.environ.get("PRIVATE_GROUP_ID", "-1005669047831"))
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", "-1005603158620"))
PUBLIC_CHANNEL_ID = int(os.environ.get("PUBLIC_CHANNEL_ID", "-1005716205706"))

PUBLIC_CHANNEL_LINK = os.environ.get("PUBLIC_CHANNEL_LINK", "https://t.me/NewHindiMovies_WebSeries26").strip()
BACKUP_CHANNEL_LINK = os.environ.get("BACKUP_CHANNEL_LINK", "https://t.me/backup_channel26").strip()

# Page 1 Posts (Website Human Verification Pages)
PAGE_1_POSTS = [
    "https://www.marwadgraphics.in/2026/12/canva-app-kaise-use-kare-hindi.html",
    "https://www.marwadgraphics.in/2026/12/pixellab-app-kaise-use-kare.html"
]

INDEX_FILE = "public_posts_index.json"
# ================================================================

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=4)
app = Flask(__name__)
index_lock = threading.Lock()


# Public channel posts ko load/save karne ke helper functions
def load_index():
    if os.path.exists(INDEX_FILE):
        try:
            with open(INDEX_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def save_post_to_index(msg_id, text_content):
    if not text_content:
        return
    clean_text = text_content.strip()
    title_line = clean_text.splitlines()[0][:80]
    with index_lock:
        data = load_index()
        data = [item for item in data if item.get("msg_id") != msg_id]
        data.append({
            "msg_id": msg_id,
            "title": title_line,
            "search_text": clean_text.lower()
        })
        with open(INDEX_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


# Cron-job.org ke ping ke liye route (Render 24x7 uptime)
@app.route("/")
def health_check():
    return "MarwadGraphics Funnel & Search Bot is Active 24x7!", 200


# Check karein ki user ne Public aur Backup dono channels join kiye hain ya nahi
def is_user_subscribed(user_id):
    for channel_id in (PUBLIC_CHANNEL_ID, BACKUP_CHANNEL_ID):
        try:
            member = bot.get_chat_member(channel_id, user_id)
            if member.status not in ("member", "administrator", "creator"):
                return False
        except Exception:
            return False
    return True


# 15 minute (900 seconds) baad messages delete karne ka background worker
def delete_messages_later(chat_id, message_ids, delay=900):
    time.sleep(delay)
    for msg_id in message_ids:
        try:
            bot.delete_message(chat_id, msg_id)
        except Exception:
            pass


# Private Group se bina forward tag ke file bhejne ka function
def deliver_movie_file(chat_id, file_param):
    try:
        msg_id = int(file_param.replace("file_", ""))
        sent_file = bot.copy_message(
            chat_id=chat_id,
            from_chat_id=PRIVATE_GROUP_ID,
            message_id=msg_id,
            protect_content=True
        )
        warn_msg = bot.send_message(
            chat_id,
            "⚠️ **Important:** Yeh file 15 minute me auto-delete ho jayegi. Kripya jaldi dekh lein ya save kar lein!",
            parse_mode="Markdown"
        )
        threading.Thread(
            target=delete_messages_later,
            args=(chat_id, [sent_file.message_id, warn_msg.message_id], 900),
            daemon=True
        ).start()
    except Exception:
        bot.send_message(
            chat_id,
            "❌ Sorry! Yeh file ab available nahi hai ya link expire ho chuka hai."
        )


# Force-Subscribe message + buttons bhejna
def send_force_sub_message(chat_id, file_param):
    markup = InlineKeyboardMarkup(row_width=1)
    markup.add(
        InlineKeyboardButton("📢 Join Main Channel", url=PUBLIC_CHANNEL_LINK),
        InlineKeyboardButton("🛡️ Join Backup Channel (Zaroori)", url=BACKUP_CHANNEL_LINK),
        InlineKeyboardButton("✅ Maine Join Kar Liya (Get File)", callback_data=f"verify_{file_param}")
    )
    bot.send_message(
        chat_id,
        "🔒 **File Locked!**\n\n"
        "Aapki movie/series taiyar hai, lekin file paane ke liye pehle hamare **Main Channel** aur **Backup Channel** dono ko join karna zaroori hai.\n\n"
        "👇 Dono join karne ke baad **'Maine Join Kar Liya'** button dabayein:",
        reply_markup=markup,
        parse_mode="Markdown"
    )


# 1. PRIVATE GROUP me movie/series dalne par website link banana aur Admin ko bhejna
@bot.message_handler(
    func=lambda m: m.chat.id == PRIVATE_GROUP_ID and (not m.from_user or not m.from_user.is_bot),
    content_types=["video", "document", "audio", "photo"]
)
def on_private_group_upload(message):
    try:
        # Agar kisi aur jagah se forward kiya hai to forward tag hatakar clean copy banayein
        if message.forward_date or message.forward_from or message.forward_from_chat:
            clean_msg = bot.copy_message(
                chat_id=PRIVATE_GROUP_ID,
                from_chat_id=PRIVATE_GROUP_ID,
                message_id=message.message_id
            )
            bot.delete_message(PRIVATE_GROUP_ID, message.message_id)
            target_id = clean_msg.message_id
        else:
            target_id = message.message_id

        chosen_post = random.choice(PAGE_1_POSTS)
        separator = "&" if "?" in chosen_post else "?"
        final_link = f"{chosen_post}{separator}id={target_id}"

        bot.send_message(
            ADMIN_ID,
            f"🎬 **New File Link Ready!**\n\n"
            f"Is link ko copy karke Public Channel ke poster/details post me lagayein:\n"
            f"`{final_link}`",
            parse_mode="Markdown"
        )
    except Exception as e:
        bot.send_message(ADMIN_ID, f"⚠️ Private Group Error: {e}")


# 2. PUBLIC CHANNEL me koi bhi naya post dalte hi use search index me save karna
@bot.channel_post_handler(content_types=["photo", "video", "document", "text"])
def on_public_channel_post(message):
    if message.chat.id != PUBLIC_CHANNEL_ID:
        return
    text_data = message.caption or message.text or ""
    if text_data:
        save_post_to_index(message.message_id, text_data)


# Admin agar purane Public Channel posts ko bot me forward kare to wo bhi index ho jayenge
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
        save_post_to_index(orig_id, text_data)
        bot.reply_to(message, f"✅ Public Post (ID: {orig_id}) search index me add ho gaya!")


# 3. /start COMMAND
@bot.message_handler(commands=["start"])
def on_start(message):
    parts = message.text.split(maxsplit=1)
    # Agar user website se ghumkar aaya hai (?start=file_123)
    if len(parts) > 1 and parts[1].startswith("file_"):
        file_param = parts[1].strip()
        if is_user_subscribed(message.from_user.id):
            deliver_movie_file(message.chat.id, file_param)
        else:
            send_force_sub_message(message.chat.id, file_param)
    else:
        # Agar user seedha search karke bot start karta hai
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("📢 Join Main Channel", url=PUBLIC_CHANNEL_LINK))
        bot.send_message(
            message.chat.id,
            "🎬 **Welcome to New Hindi Movies & Web Series Bot!**\n\n"
            "Kisi bhi **Movie ya Web Series** ko paane ke liye uska **naam likh kar yahan bhejein** (jaise: *Panchayat*, *Jailer 2*, *Dr Hassan*) 👇",
            reply_markup=markup,
            parse_mode="Markdown"
        )


# "Maine Join Kar Liya" button dabane par verification
@bot.callback_query_handler(func=lambda call: call.data.startswith("verify_"))
def on_verify_click(call):
    file_param = call.data.replace("verify_", "", 1)
    if is_user_subscribed(call.from_user.id):
        bot.answer_callback_query(call.id, "✅ Verified! File bheji ja rahi hai...")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        deliver_movie_file(call.message.chat.id, file_param)
    else:
        bot.answer_callback_query(
            call.id,
            "❌ Aapne abhi tak Main aur Backup dono channels join nahi kiye hain!",
            show_alert=True
        )


# Jab user search result ke button par click kare to Public Channel ki post bhejna
@bot.callback_query_handler(func=lambda call: call.data.startswith("pubpost_"))
def on_send_public_post(call):
    try:
        pub_msg_id = int(call.data.replace("pubpost_", "", 1))
        bot.answer_callback_query(call.id, "📩 Post bheji ja rahi hai...")
        bot.copy_message(
            chat_id=call.message.chat.id,
            from_chat_id=PUBLIC_CHANNEL_ID,
            message_id=pub_msg_id
        )
    except Exception:
        bot.answer_callback_query(call.id, "❌ Yeh post ab channel me available nahi hai.", show_alert=True)


# 4. USER SEARCH HANDLER (Jab user bot me movie/series ka naam type kare)
@bot.message_handler(
    func=lambda m: m.chat.type == "private" and m.text and not m.text.startswith("/"),
    content_types=["text"]
)
def on_user_search(message):
    query = message.text.strip().lower()
    if len(query) < 2:
        bot.reply_to(message, "✍️ Kripya movie ya web series ka poora naam likhein.")
        return

    keywords = query.split()
    all_posts = load_index()
    matches = []

    for item in reversed(all_posts):
        search_blob = item.get("search_text", "")
        if all(kw in search_blob for kw in keywords):
            matches.append(item)
        if len(matches) >= 6:
            break

    if not matches:
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("📢 Open Main Channel & Search", url=PUBLIC_CHANNEL_LINK))
        bot.reply_to(
            message,
            f"😕 **'{message.text}'** ke naam se abhi koi post nahi mili.\n\n"
            f"• Spelling check karke sirf movie ka main naam likhein.\n"
            f"• Ya hamare Main Channel par jaakar direct search karein:",
            reply_markup=markup,
            parse_mode="Markdown"
        )
        return

    # Agar exact 1 match mile to seedha Public Channel wala poster+details+website link bhej dein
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

    # Agar ek se zyada parts/seasons milen to buttons dikhayein
    markup = InlineKeyboardMarkup(row_width=1)
    for item in matches:
        btn_title = item.get("title", "Open Post")
        markup.add(InlineKeyboardButton(f"🎬 {btn_title}", callback_data=f"pubpost_{item['msg_id']}"))

    bot.reply_to(
        message,
        f"🔍 **'{message.text}'** ke liye yeh results mile hain — neeche click karke link lein:",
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
    threading.Thread(target=start_polling, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
