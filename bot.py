import os
import time
import urllib.parse
from datetime import datetime, timedelta
from flask import Flask, request, jsonify
from flask_cors import CORS
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from pymongo import MongoClient

# ================= CONFIGURATION =================
# Render में इन्हें Environment Variables में डालें (या नीचे डिफ़ॉल्ट बदलें)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9051100744:AAEOwOPV_hKckCbfHwDnmOMGNxUrws_lDzE")
# पासवर्ड में @ को %40 में बदला गया है ताकि MongoDB URI में एरर न आए
DEFAULT_MONGO = "mongodb+srv://vinitshyoran87_db_user:CwLQ%40dzX4TQ5xHK@cluster0.nu5n6fl.mongodb.net/?retryWrites=true&w=majority"
MONGO_URI = os.environ.get("MONGO_URI", DEFAULT_MONGO)

ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "VinitAdmin12345") # Blogger पैनल के लिए पासवर्ड
WEBHOOK_URL = os.environ.get("RENDER_EXTERNAL_URL", "") # Render ऑटोमैटिक सेट करता है

# Mandatory Channels (बोट को इन चैनल्स में Admin बनाना ज़रूरी है)
REQUIRED_CHANNELS = [
    "@YourChannelUsername1",  # अपना असली चैनल यूज़रनेम डालें
]

# Ad Networks Rotation (यहाँ अपने Monetag / RichAds / Adsterra डायरेक्ट लिंक डालें)
AD_LINKS = [
    {"name": "Monetag Ad", "url": "https://your-blogger-page.blogspot.com/p/ad1.html"},
    {"name": "RichAds", "url": "https://your-blogger-page.blogspot.com/p/ad2.html"},
    {"name": "Adsterra Ad", "url": "https://your-blogger-page.blogspot.com/p/ad3.html"},
]

# Rewards & Limits
REFER_REWARD = 200
AD_REWARD = 20
MINING_REWARD = 50
DAILY_BONUS = 100
MIN_WITHDRAW = 1000 # 1000 coins = ₹10
MAX_ADS_PER_HOUR = 5
AD_COOLDOWN_SECONDS = 10
# =================================================

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
app = Flask(__name__)
CORS(app)

# MongoDB Connection
client = MongoClient(MONGO_URI, maxPoolSize=10)
db = client["telegram_earn_bot"]
users_col = db["users"]
withdraws_col = db["withdrawals"]
tasks_col = db["tasks"]

# Helper: Display Name
def get_display_name(user):
    if user.first_name:
        return user.first_name
    elif user.username:
        return user.username
    return "User"

# Helper: Get or Create User
def get_user(user_id, name="", username="", referred_by=None):
    user = users_col.find_one({"_id": user_id})
    if not user:
        user = {
            "_id": user_id,
            "name": name,
            "username": username,
            "balance": 0,
            "total_earned": 0,
            "total_withdrawn": 0,
            "refers_count": 0,
            "ads_watched_total": 0,
            "ads_this_hour": 0,
            "ad_hour_reset": time.time(),
            "last_ad_time": 0,
            "last_mine_time": 0,
            "last_daily_time": 0,
            "streak": 0,
            "referred_by": referred_by,
            "refer_paid": False,
            "joined_at": datetime.utcnow().isoformat()
        }
        users_col.insert_one(user)
    return user

# Helper: Check Mandatory Channels
def is_subscribed(user_id):
    if not REQUIRED_CHANNELS:
        return True
    for ch in REQUIRED_CHANNELS:
        if ch.startswith("@YourChannel"):
            continue # प्लेसहोल्डर को इग्नोर करें ताकि टेस्टिंग में न अटके
        try:
            member = bot.get_chat_member(ch, user_id)
            if member.status not in ["member", "administrator", "creator"]:
                return False
        except Exception:
            return False
    return True

# Menus
def join_channels_markup():
    markup = InlineKeyboardMarkup()
    for i, ch in enumerate(REQUIRED_CHANNELS, 1):
        clean_ch = ch.replace("@", "")
        markup.add(InlineKeyboardButton(f"📢 Join Channel {i}", url=f"https://t.me/{clean_ch}"))
    markup.add(InlineKeyboardButton("✅ Joined / Check", callback_data="check_join"))
    return markup

def main_menu_markup():
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("👥 Refer & Earn", callback_data="refer"),
        InlineKeyboardButton("📺 Watch Ads", callback_data="watch_ads")
    )
    markup.add(
        InlineKeyboardButton("⛏️ Mining", callback_data="mine"),
        InlineKeyboardButton("📅 Daily Bonus", callback_data="daily")
    )
    markup.add(
        InlineKeyboardButton("💰 Wallet", callback_data="wallet"),
        InlineKeyboardButton("💸 Withdraw", callback_data="withdraw_info")
    )
    return markup

def back_markup():
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
    return markup

# /start Handler
@bot.message_handler(commands=["start"])
def send_welcome(message):
    user_id = message.from_user.id
    name = get_display_name(message.from_user)
    username = message.from_user.username or ""

    referred_by = None
    parts = message.text.split()
    if len(parts) > 1 and parts[1].isdigit():
        ref_id = int(parts[1])
        if ref_id != user_id:
            referred_by = ref_id

    get_user(user_id, name, username, referred_by)

    if not is_subscribed(user_id):
        bot.send_message(
            message.chat.id,
            f"Hello {name}! 👋\n\nPlease join our required channels to unlock the bot and start earning:",
            reply_markup=join_channels_markup()
        )
        return

    bot.send_message(
        message.chat.id,
        f"Hello {name}! 🎉\n\nWelcome to the Earning Bot. Choose an option below:",
        reply_markup=main_menu_markup()
    )

# Callback Handlers
@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    msg_id = call.message.message_id
    name = get_display_name(call.from_user)
    user = get_user(user_id, name, call.from_user.username or "")

    if call.data == "check_join":
        if is_subscribed(user_id):
            bot.edit_message_text(
                f"Hello {name}! ✅\n\nVerification successful. Choose an option below:",
                chat_id, msg_id, reply_markup=main_menu_markup()
            )
        else:
            bot.answer_callback_query(call.id, "❌ Please join all channels first!", show_alert=True)
        return

    if not is_subscribed(user_id):
        bot.edit_message_text(
            f"Hello {name}! Please join our channels first:",
            chat_id, msg_id, reply_markup=join_channels_markup()
        )
        return

    if call.data == "home":
        bot.edit_message_text(
            f"Hello {name}! 🎉\n\nMain Menu:",
            chat_id, msg_id, reply_markup=main_menu_markup()
        )

    elif call.data == "refer":
        bot_username = bot.get_me().username
        ref_link = f"https://t.me/{bot_username}?start={user_id}"
        text = (
            f"👥 **Refer & Earn**\n\n"
            f"Share your unique link and earn **{REFER_REWARD} coins** per valid referral!\n"
            f"_(Reward is added when your friend joins channels & watches at least 1 ad.)_\n\n"
            f"Your Referral Link:\n`{ref_link}`\n\n"
            f"Total Valid Refers: **{user.get('refers_count', 0)}**"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "wallet":
        text = (
            f"💰 **Your Wallet**\n\n"
            f"Current Balance: **{user['balance']} coins**\n"
            f"Total Earned: **{user['total_earned']} coins**\n"
            f"Total Withdrawn: **{user['total_withdrawn']} coins**\n"
            f"Valid Referrals: **{user['refers_count']}**\n"
            f"Ads Watched: **{user['ads_watched_total']}**\n"
            f"Daily Streak: **{user['streak']} days**"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "watch_ads":
        now = time.time()
        # Reset hourly counter if 1 hour passed
        if now - user.get("ad_hour_reset", 0) >= 3600:
            users_col.update_one({"_id": user_id}, {"$set": {"ads_this_hour": 0, "ad_hour_reset": now}})
            user["ads_this_hour"] = 0

        if user["ads_this_hour"] >= MAX_ADS_PER_HOUR:
            wait_min = int((3600 - (now - user["ad_hour_reset"])) / 60) + 1
            bot.answer_callback_query(call.id, f"Hourly limit reached! Come back in {wait_min} mins.", show_alert=True)
            return

        ad_idx = user["ads_this_hour"] % len(AD_LINKS)
        ad = AD_LINKS[ad_idx]
        verify_url = f"{ad['url']}?uid={user_id}"

        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton(f"▶️ Open {ad['name']}", url=verify_url))
        markup.add(InlineKeyboardButton("✅ Claim Ad Reward", callback_data="claim_ad"))
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="home"))

        text = (
            f"📺 **Watch Ads ({user['ads_this_hour']}/{MAX_ADS_PER_HOUR} this hour)**\n\n"
            f"1. Click **Open {ad['name']}** below.\n"
            f"2. Wait **{AD_COOLDOWN_SECONDS} seconds** on the page.\n"
            f"3. Come back and click **Claim Ad Reward** to get **+{AD_REWARD} coins**."
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=markup)

    elif call.data == "claim_ad":
        now = time.time()
        if now - user.get("last_ad_time", 0) < AD_COOLDOWN_SECONDS:
            left = int(AD_COOLDOWN_SECONDS - (now - user.get("last_ad_time", 0)))
            bot.answer_callback_query(call.id, f"⏳ Please wait {left} more seconds!", show_alert=True)
            return

        if user.get("ads_this_hour", 0) >= MAX_ADS_PER_HOUR:
            bot.answer_callback_query(call.id, "Hourly limit reached!", show_alert=True)
            return

        users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": AD_REWARD, "total_earned": AD_REWARD, "ads_watched_total": 1, "ads_this_hour": 1},
                "$set": {"last_ad_time": now}
            }
        )

        # Anti-scam Referral Unlock: Pay referrer after first valid ad!
        if user.get("referred_by") and not user.get("refer_paid", False):
            ref_id = user["referred_by"]
            users_col.update_one({"_id": user_id}, {"$set": {"refer_paid": True}})
            users_col.update_one(
                {"_id": ref_id},
                {"$inc": {"balance": REFER_REWARD, "total_earned": REFER_REWARD, "refers_count": 1}}
            )
            try:
                bot.send_message(ref_id, f"🎉 Your referral completed their first task! You earned **+{REFER_REWARD} coins**.", parse_mode="Markdown")
            except Exception:
                pass

        bot.answer_callback_query(call.id, f"✅ +{AD_REWARD} coins added!", show_alert=True)
        bot.edit_message_text(f"✅ Ad completed! **+{AD_REWARD} coins** added to your wallet.", chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "mine":
        now = time.time()
        if now - user.get("last_mine_time", 0) < 3600:
            left_min = int((3600 - (now - user.get("last_mine_time", 0))) / 60) + 1
            bot.answer_callback_query(call.id, f"⛏️ Mining in progress! Claim in {left_min} mins.", show_alert=True)
            return

        users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": MINING_REWARD, "total_earned": MINING_REWARD},
                "$set": {"last_mine_time": now}
            }
        )
        bot.answer_callback_query(call.id, f"⛏️ Mined +{MINING_REWARD} coins!", show_alert=True)
        bot.edit_message_text(f"⛏️ **Mining Success!**\n\nYou claimed **+{MINING_REWARD} coins**. Come back in 1 hour to mine again!", chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "daily":
        now = time.time()
        if now - user.get("last_daily_time", 0) < 86400:
            bot.answer_callback_query(call.id, "📅 Already claimed today! Come back tomorrow.", show_alert=True)
            return

        new_streak = user.get("streak", 0) + 1
        bonus = DAILY_BONUS + (min(new_streak, 7) * 10)
        users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": bonus, "total_earned": bonus},
                "$set": {"last_daily_time": now, "streak": new_streak}
            }
        )
        bot.answer_callback_query(call.id, f"🔥 Day {new_streak} Streak! +{bonus} coins!", show_alert=True)
        bot.edit_message_text(f"📅 **Daily Check-in Claimed!**\n\nStreak: **Day {new_streak}**\nBonus: **+{bonus} coins**", chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "withdraw_info":
        text = (
            f"💸 **Withdraw Funds**\n\n"
            f"Minimum Withdraw: **{MIN_WITHDRAW} coins** (₹10)\n"
            f"Your Balance: **{user['balance']} coins**\n\n"
            f"To request a payout, send a message in this format:\n"
            f"`/withdraw amount your_upi_id`\n"
            f"Example: `/withdraw 1000 name@upi`"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

# /withdraw Handler
@bot.message_handler(commands=["withdraw"])
def handle_withdraw(message):
    user_id = message.from_user.id
    parts = message.text.split()
    if len(parts) < 3 or not parts[1].isdigit():
        bot.reply_to(message, "Usage: `/withdraw <amount> <upi_id_or_address>`", parse_mode="Markdown")
        return

    amount = int(parts[1])
    address = parts[2]
    user = get_user(user_id)

    if amount < MIN_WITHDRAW:
        bot.reply_to(message, f"Minimum withdrawal is **{MIN_WITHDRAW} coins**.", parse_mode="Markdown")
        return
    if user["balance"] < amount:
        bot.reply_to(message, "Insufficient balance!")
        return

    users_col.update_one(
        {"_id": user_id},
        {"$inc": {"balance": -amount, "total_withdrawn": amount}}
    )
    withdraws_col.insert_one({
        "user_id": user_id,
        "name": user["name"],
        "amount": amount,
        "address": address,
        "status": "pending",
        "created_at": datetime.utcnow().isoformat()
    })
    bot.reply_to(message, f"✅ Withdrawal request of **{amount} coins** to `{address}` submitted! Admin will approve it soon.", parse_mode="Markdown")

# ================= FLASK & WEBHOOK =================
@app.route("/", methods=["GET"])
def index():
    return "Bot is running!", 200

@app.route(f"/{BOT_TOKEN}", methods=["POST"])
def webhook():
    json_str = request.get_data().decode("UTF-8")
    update = telebot.types.Update.de_json(json_str)
    bot.process_new_updates([update])
    return "", 200

# ================= BLOGGER ADMIN API =================
@app.route("/api/admin/withdrawals", methods=["GET"])
def api_get_withdrawals():
    if request.args.get("secret") != ADMIN_SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    pending = list(withdraws_col.find({"status": "pending"}))
    for p in pending:
        p["_id"] = str(p["_id"])
    return jsonify(pending), 200

@app.route("/api/admin/approve", methods=["POST"])
def api_approve_withdraw():
    data = request.json or {}
    if data.get("secret") != ADMIN_SECRET:
        return jsonify({"error": "Unauthorized"}), 401
    from bson import ObjectId
    w_id = data.get("id")
    action = data.get("action") # "approve" or "reject"
    req_doc = withdraws_col.find_one({"_id": ObjectId(w_id)})
    if not req_doc or req_doc["status"] != "pending":
        return jsonify({"error": "Not found or already processed"}), 404

    if action == "approve":
        withdraws_col.update_one({"_id": ObjectId(w_id)}, {"$set": {"status": "approved"}})
        try:
            bot.send_message(req_doc["user_id"], f"✅ Your withdrawal of **{req_doc['amount']} coins** to `{req_doc['address']}` has been **APPROVED**!", parse_mode="Markdown")
        except Exception:
            pass
    elif action == "reject":
        withdraws_col.update_one({"_id": ObjectId(w_id)}, {"$set": {"status": "rejected"}})
        users_col.update_one({"_id": req_doc["user_id"]}, {"$inc": {"balance": req_doc["amount"], "total_withdrawn": -req_doc["amount"]}})
        try:
            bot.send_message(req_doc["user_id"], f"❌ Your withdrawal of **{req_doc['amount']} coins** was **REJECTED** and refunded to your wallet.", parse_mode="Markdown")
        except Exception:
            pass

    return jsonify({"ok": True}), 200

# Setup Webhook on Startup
if WEBHOOK_URL:
    bot.remove_webhook()
    bot.set_webhook(url=f"{WEBHOOK_URL}/{BOT_TOKEN}")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
