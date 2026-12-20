import os
import time
import hashlib
from datetime import datetime
from flask import Flask, request, jsonify
from flask_cors import CORS
from bson import ObjectId
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from pymongo import MongoClient

# ================= CONFIGURATION =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9051100744:AAEOwOPV_hKckCbfHwDnmOMGNxUrws_lDzE")
MONGO_URI = os.environ.get(
    "MONGO_URI",
    "mongodb+srv://vinitshyoran87_db_user:CwLQ%40dzX4TQ5xHK@cluster0.nu5n6fl.mongodb.net/?retryWrites=true&w=majority",
)
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "ChangeThisStrongSecret_2026")
WEBHOOK_URL = os.environ.get("RENDER_EXTERNAL_URL", "")

REQUIRED_CHANNELS = [
    # "@YourChannelUsername1",
]

AD_LINKS = [
    {"name": "Monetag Ad", "url": "https://your-blogger-page.blogspot.com/p/ad1.html"},
    {"name": "RichAds", "url": "https://your-blogger-page.blogspot.com/p/ad2.html"},
    {"name": "Adsterra Ad", "url": "https://your-blogger-page.blogspot.com/p/ad3.html"},
]

# Day 1 to Day 7 Streak Rewards
STREAK_REWARDS = {
    1: 50,
    2: 75,
    3: 100,
    4: 130,
    5: 160,
    6: 200,
    7: 350,  # Day 7 Mega Bonus
}

DEFAULT_SETTINGS = {
    "_id": "global",
    "refer_reward": 200,
    "ad_reward": 20,
    "mining_reward": 50,
    "min_withdraw": 1000,
    "max_ads_per_hour": 5,
    "ad_cooldown_seconds": 10,
    "maintenance": False,
}
# =================================================

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
app = Flask(__name__)
CORS(app)

client = MongoClient(MONGO_URI, maxPoolSize=10)
db = client["telegram_earn_bot"]
users_col = db["users"]
withdraws_col = db["withdrawals"]
settings_col = db["settings"]

def get_settings():
    doc = settings_col.find_one({"_id": "global"})
    if not doc:
        settings_col.insert_one(DEFAULT_SETTINGS.copy())
        return DEFAULT_SETTINGS.copy()
    return {**DEFAULT_SETTINGS, **doc}

def generate_ref_code(user_id: int) -> str:
    digest = hashlib.sha256(f"vinit-ref-{user_id}".encode()).hexdigest().upper()
    return f"VN-{digest[:6]}"

def get_display_name(user):
    if user.first_name:
        return user.first_name
    if user.username:
        return user.username
    return "User"

def get_user(user_id, name="", username="", referred_by=None):
    user = users_col.find_one({"_id": user_id})
    ref_code = generate_ref_code(user_id)
    if not user:
        user = {
            "_id": user_id,
            "ref_code": ref_code,
            "name": name or "User",
            "username": username or "",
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
            "banned": False,
            "joined_at": datetime.utcnow().isoformat(),
        }
        users_col.insert_one(user)
    elif not user.get("ref_code"):
        users_col.update_one({"_id": user_id}, {"$set": {"ref_code": ref_code}})
        user["ref_code"] = ref_code
    return user

def is_subscribed(user_id):
    if not REQUIRED_CHANNELS:
        return True
    for ch in REQUIRED_CHANNELS:
        try:
            member = bot.get_chat_member(ch, user_id)
            if member.status not in ["member", "administrator", "creator"]:
                return False
        except Exception:
            return False
    return True

def streak_preview_text(current_streak: int) -> str:
    lines = []
    total_week = sum(STREAK_REWARDS.values())
    for day in range(1, 8):
        mark = "✅" if day <= current_streak else ("👉" if day == (current_streak % 7) + 1 else "▫️")
        tag = " (Mega)" if day == 7 else ""
        lines.append(f"{mark} Day {day}: **{STREAK_REWARDS[day]} coins**{tag}")
    lines.append(f"\n🏆 Full 7-Day Cycle Total: **{total_week} coins**")
    return "\n".join(lines)

def home_caption(name: str, user: dict, cfg: dict) -> str:
    mine_ready = "Ready" if (time.time() - user.get("last_mine_time", 0)) >= 3600 else "Cooldown"
    ads_left = max(0, cfg["max_ads_per_hour"] - user.get("ads_this_hour", 0))
    return (
        f"Hello **{name}**! 👋✨\n"
        f"ID: `{user['_id']}` | Ref Code: `{user['ref_code']}`\n\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⛏️ **Mining ({mine_ready}):** Claim **+{cfg['mining_reward']} coins** every hour.\n"
        f"📺 **Watch Ads ({ads_left} left/hr):** View web ads & earn **+{cfg['ad_reward']} coins** each.\n"
        f"📅 **Daily Streak:** Up to **350 coins** on Day 7.\n"
        f"👥 **Refer & Earn:** **+{cfg['refer_reward']} coins** per verified friend.\n"
        f"💰 **Wallet & Withdraw:** Min **{cfg['min_withdraw']} coins** (₹10).\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )

def main_menu_markup():
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("⛏️ Mining", callback_data="mine"),
        InlineKeyboardButton("📺 Watch Ads", callback_data="watch_ads"),
    )
    markup.add(
        InlineKeyboardButton("📅 Daily Streak", callback_data="daily"),
        InlineKeyboardButton("👥 Refer & Earn", callback_data="refer"),
    )
    markup.add(
        InlineKeyboardButton("💰 Wallet", callback_data="wallet"),
        InlineKeyboardButton("💸 Withdraw", callback_data="withdraw_info"),
    )
    return markup

def join_channels_markup():
    markup = InlineKeyboardMarkup()
    for i, ch in enumerate(REQUIRED_CHANNELS, 1):
        clean_ch = ch.replace("@", "")
        markup.add(InlineKeyboardButton(f"📢 Join Channel {i}", url=f"https://t.me/{clean_ch}"))
    markup.add(InlineKeyboardButton("✅ Joined / Verify", callback_data="check_join"))
    return markup

def back_markup():
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("🔙 Back to Menu", callback_data="home"))
    return markup

@bot.message_handler(commands=["start"])
def send_welcome(message):
    cfg = get_settings()
    user_id = message.from_user.id
    name = get_display_name(message.from_user)
    username = message.from_user.username or ""

    referred_by = None
    parts = message.text.split()
    if len(parts) > 1:
        token = parts[1].strip()
        if token.isdigit():
            ref_id = int(token)
            if ref_id != user_id:
                referred_by = ref_id
        else:
            ref_user = users_col.find_one({"ref_code": token.upper()})
            if ref_user and ref_user["_id"] != user_id:
                referred_by = ref_user["_id"]

    user = get_user(user_id, name, username, referred_by)
    if user.get("banned"):
        bot.send_message(message.chat.id, "⛔ Your account has been suspended.")
        return

    if cfg.get("maintenance"):
        bot.send_message(message.chat.id, "🛠️ System is under quick maintenance. Please try again shortly.")
        return

    if not is_subscribed(user_id):
        bot.send_message(
            message.chat.id,
            f"Hello **{name}**! 👋\n\nPlease join our required channels to unlock Mining, Ads, and Referrals:",
            parse_mode="Markdown",
            reply_markup=join_channels_markup(),
        )
        return

    bot.send_message(
        message.chat.id,
        home_caption(name, user, cfg),
        parse_mode="Markdown",
        reply_markup=main_menu_markup(),
    )

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    cfg = get_settings()
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    msg_id = call.message.message_id
    name = get_display_name(call.from_user)
    user = get_user(user_id, name, call.from_user.username or "")

    if user.get("banned"):
        bot.answer_callback_query(call.id, "Account suspended.", show_alert=True)
        return

    if call.data == "check_join":
        if is_subscribed(user_id):
            bot.edit_message_text(
                home_caption(name, user, cfg),
                chat_id, msg_id, parse_mode="Markdown", reply_markup=main_menu_markup()
            )
        else:
            bot.answer_callback_query(call.id, "❌ Join all required channels first!", show_alert=True)
        return

    if not is_subscribed(user_id):
        bot.edit_message_text(
            f"Hello **{name}**! Join required channels first:",
            chat_id, msg_id, parse_mode="Markdown", reply_markup=join_channels_markup()
        )
        return

    if call.data == "home":
        bot.edit_message_text(
            home_caption(name, user, cfg),
            chat_id, msg_id, parse_mode="Markdown", reply_markup=main_menu_markup()
        )

    elif call.data == "mine":
        now = time.time()
        elapsed = now - user.get("last_mine_time", 0)
        if elapsed < 3600:
            left = int((3600 - elapsed) / 60) + 1
            bot.answer_callback_query(call.id, f"⛏️ Next mine in {left} mins!", show_alert=True)
            return

        reward = cfg["mining_reward"]
        users_col.update_one(
            {"_id": user_id},
            {"$inc": {"balance": reward, "total_earned": reward}, "$set": {"last_mine_time": now}}
        )
        bot.answer_callback_query(call.id, f"⛏️ +{reward} coins mined!", show_alert=True)
        bot.edit_message_text(
            f"⛏️ **Mining Complete!**\n\nAdded **+{reward} coins** to your balance.\nCome back in 1 hour for the next cycle.",
            chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup()
        )

    elif call.data == "watch_ads":
        now = time.time()
        if now - user.get("ad_hour_reset", 0) >= 3600:
            users_col.update_one({"_id": user_id}, {"$set": {"ads_this_hour": 0, "ad_hour_reset": now}})
            user["ads_this_hour"] = 0

        limit = cfg["max_ads_per_hour"]
        if user["ads_this_hour"] >= limit:
            left = int((3600 - (now - user["ad_hour_reset"])) / 60) + 1
            bot.answer_callback_query(call.id, f"Hourly ad limit reached! Wait {left} mins.", show_alert=True)
            return

        ad = AD_LINKS[user["ads_this_hour"] % len(AD_LINKS)]
        url = f"{ad['url']}?uid={user_id}&ref={user['ref_code']}"
        cd = cfg["ad_cooldown_seconds"]

        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton(f"▶️ Open {ad['name']}", url=url))
        markup.add(InlineKeyboardButton("✅ Claim Ad Reward", callback_data="claim_ad"))
        markup.add(InlineKeyboardButton("🔙 Back to Menu", callback_data="home"))

        text = (
            f"📺 **Watch Ads ({user['ads_this_hour']}/{limit} this hour)**\n\n"
            f"• Reward: **+{cfg['ad_reward']} coins**\n"
            f"• Cooldown: **{cd} seconds**\n\n"
            f"1. Open the ad link below.\n"
            f"2. Wait **{cd}s**, then tap **Claim Ad Reward**."
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=markup)

    elif call.data == "claim_ad":
        now = time.time()
        cd = cfg["ad_cooldown_seconds"]
        if now - user.get("last_ad_time", 0) < cd:
            left = int(cd - (now - user.get("last_ad_time", 0)))
            bot.answer_callback_query(call.id, f"⏳ Wait {left}s before claiming!", show_alert=True)
            return

        if user.get("ads_this_hour", 0) >= cfg["max_ads_per_hour"]:
            bot.answer_callback_query(call.id, "Hourly limit reached!", show_alert=True)
            return

        reward = cfg["ad_reward"]
        users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": reward, "total_earned": reward, "ads_watched_total": 1, "ads_this_hour": 1},
                "$set": {"last_ad_time": now},
            },
        )

        if user.get("referred_by") and not user.get("refer_paid", False):
            ref_id = user["referred_by"]
            ref_bonus = cfg["refer_reward"]
            users_col.update_one({"_id": user_id}, {"$set": {"refer_paid": True}})
            users_col.update_one(
                {"_id": ref_id},
                {"$inc": {"balance": ref_bonus, "total_earned": ref_bonus, "refers_count": 1}},
            )
            try:
                bot.send_message(
                    ref_id,
                    f"🎉 Referral verified! **{name}** (`{user['ref_code']}`) completed their first ad.\nYou earned **+{ref_bonus} coins**!",
                    parse_mode="Markdown",
                )
            except Exception:
                pass

        bot.answer_callback_query(call.id, f"✅ +{reward} coins added!", show_alert=True)
        bot.edit_message_text(
            f"✅ **Ad Verified!**\n\nEarned **+{reward} coins**.",
            chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup()
        )

    elif call.data == "daily":
        now = time.time()
        can_claim = (now - user.get("last_daily_time", 0)) >= 86400
        current_streak = user.get("streak", 0)

        markup = InlineKeyboardMarkup()
        if can_claim:
            markup.add(InlineKeyboardButton("🎁 Claim Today's Bonus", callback_data="claim_daily"))
        markup.add(InlineKeyboardButton("🔙 Back to Menu", callback_data="home"))

        status_line = "🟢 Ready to claim today!" if can_claim else "⏳ Already claimed today. Come back tomorrow."
        text = (
            f"📅 **Daily Check-In Streak**\n\n"
            f"{status_line}\n\n"
            f"{streak_preview_text(current_streak)}"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=markup)

    elif call.data == "claim_daily":
        now = time.time()
        if (now - user.get("last_daily_time", 0)) < 86400:
            bot.answer_callback_query(call.id, "Already claimed today!", show_alert=True)
            return

        if (now - user.get("last_daily_time", 0)) > 172800 and user.get("last_daily_time", 0) != 0:
            next_day = 1
        else:
            next_day = (user.get("streak", 0) % 7) + 1

        bonus = STREAK_REWARDS[next_day]
        users_col.update_one(
            {"_id": user_id},
            {
                "$inc": {"balance": bonus, "total_earned": bonus},
                "$set": {"last_daily_time": now, "streak": next_day},
            },
        )
        bot.answer_callback_query(call.id, f"🔥 Day {next_day}: +{bonus} coins!", show_alert=True)
        bot.edit_message_text(
            f"🔥 **Streak Claimed!**\n\nDay **{next_day}/7** → **+{bonus} coins**\n\n{streak_preview_text(next_day)}",
            chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup()
        )

    elif call.data == "refer":
        bot_username = bot.get_me().username
        ref_link = f"https://t.me/{bot_username}?start={user['ref_code']}"
        text = (
            f"👥 **Refer & Earn**\n\n"
            f"Your Unique Code: `{user['ref_code']}`\n"
            f"Your Invite Link:\n`{ref_link}`\n\n"
            f"• Reward: **+{cfg['refer_reward']} coins** per valid referral\n"
            f"• Verified Referrals: **{user.get('refers_count', 0)}**\n"
            f"• Referral Status: **{'Verified' if user.get('refer_paid') else 'Pending 1st Ad'}**"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "wallet":
        text = (
            f"💰 **Wallet Overview**\n\n"
            f"• Name: **{user.get('name', name)}**\n"
            f"• User ID: `{user['_id']}`\n"
            f"• Unique Ref Code: `{user['ref_code']}`\n"
            f"• Current Balance: **{user['balance']} coins**\n"
            f"• Total Earned: **{user['total_earned']} coins**\n"
            f"• Total Withdrawn: **{user['total_withdrawn']} coins**\n"
            f"• Verified Referrals: **{user['refers_count']}**\n"
            f"• Ads Watched: **{user['ads_watched_total']}**\n"
            f"• Streak Day: **{user['streak']}/7**"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

    elif call.data == "withdraw_info":
        text = (
            f"💸 **Withdraw Request**\n\n"
            f"• Minimum Withdraw: **{cfg['min_withdraw']} coins** (₹10)\n"
            f"• Available Balance: **{user['balance']} coins**\n\n"
            f"Send:\n`/withdraw <amount> <upi_id_or_wallet>`\n"
            f"Example: `/withdraw 1000 name@upi`"
        )
        bot.edit_message_text(text, chat_id, msg_id, parse_mode="Markdown", reply_markup=back_markup())

@bot.message_handler(commands=["withdraw"])
def handle_withdraw(message):
    cfg = get_settings()
    user_id = message.from_user.id
    parts = message.text.split()
    if len(parts) < 3 or not parts[1].isdigit():
        bot.reply_to(message, "Usage: `/withdraw <amount> <upi_id>`", parse_mode="Markdown")
        return

    amount = int(parts[1])
    address = parts[2]
    user = get_user(user_id)

    if user.get("banned"):
        bot.reply_to(message, "⛔ Account suspended.")
        return
    if amount < cfg["min_withdraw"]:
        bot.reply_to(message, f"Minimum withdrawal is **{cfg['min_withdraw']} coins**.", parse_mode="Markdown")
        return
    if user["balance"] < amount:
        bot.reply_to(message, "❌ Insufficient balance.")
        return

    users_col.update_one({"_id": user_id}, {"$inc": {"balance": -amount, "total_withdrawn": amount}})
    withdraws_col.insert_one({
        "user_id": user_id,
        "ref_code": user["ref_code"],
        "name": user["name"],
        "amount": amount,
        "address": address,
        "status": "pending",
        "created_at": datetime.utcnow().isoformat(),
    })
    bot.reply_to(message, f"✅ Withdrawal of **{amount} coins** (`{address}`) submitted for review.", parse_mode="Markdown")

# ================= FLASK & ADMIN API =================
def auth_ok():
    secret = request.args.get("secret") or (request.json or {}).get("secret")
    return secret == ADMIN_SECRET

@app.route("/", methods=["GET"])
def index():
    return "Bot & Admin API running!", 200

@app.route(f"/{BOT_TOKEN}", methods=["POST"])
def webhook():
    update = telebot.types.Update.de_json(request.get_data().decode("UTF-8"))
    bot.process_new_updates([update])
    return "", 200

@app.route("/api/admin/stats", methods=["GET"])
def api_stats():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({
        "users": users_col.count_documents({}),
        "pending_withdrawals": withdraws_col.count_documents({"status": "pending"}),
        "settings": get_settings(),
    }), 200

@app.route("/api/admin/user", methods=["GET"])
def api_get_user():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    q = (request.args.get("q") or "").strip()
    doc = None
    if q.isdigit():
        doc = users_col.find_one({"_id": int(q)})
    if not doc:
        doc = users_col.find_one({"ref_code": q.upper()})
    if not doc:
        return jsonify({"error": "User not found"}), 404
    return jsonify(doc), 200

@app.route("/api/admin/coins", methods=["POST"])
def api_update_coins():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json or {}
    uid = int(data.get("user_id"))
    mode = data.get("mode", "add")
    amount = int(data.get("amount", 0))
    reason = data.get("reason", "Admin adjustment")

    user = users_col.find_one({"_id": uid})
    if not user:
        return jsonify({"error": "User not found"}), 404

    if mode == "add":
        users_col.update_one({"_id": uid}, {"$inc": {"balance": amount, "total_earned": amount}})
        msg = f"💎 Admin added **+{amount} coins** ({reason})."
    elif mode == "sub":
        new_bal = max(0, user["balance"] - amount)
        users_col.update_one({"_id": uid}, {"$set": {"balance": new_bal}})
        msg = f"⚠️ Admin deducted **-{amount} coins** ({reason})."
    else:
        users_col.update_one({"_id": uid}, {"$set": {"balance": max(0, amount)}})
        msg = f"🔧 Admin set your balance to **{max(0, amount)} coins** ({reason})."

    try:
        bot.send_message(uid, msg, parse_mode="Markdown")
    except Exception:
        pass

    updated = users_col.find_one({"_id": uid})
    return jsonify({"ok": True, "user": updated}), 200

@app.route("/api/admin/ban", methods=["POST"])
def api_ban_user():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json or {}
    uid = int(data.get("user_id"))
    banned = bool(data.get("banned", True))
    users_col.update_one({"_id": uid}, {"$set": {"banned": banned}})
    return jsonify({"ok": True, "banned": banned}), 200

@app.route("/api/admin/settings", methods=["POST"])
def api_save_settings():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json or {}
    patch = {
        "refer_reward": int(data.get("refer_reward", 200)),
        "ad_reward": int(data.get("ad_reward", 20)),
        "mining_reward": int(data.get("mining_reward", 50)),
        "min_withdraw": int(data.get("min_withdraw", 1000)),
        "max_ads_per_hour": int(data.get("max_ads_per_hour", 5)),
        "ad_cooldown_seconds": int(data.get("ad_cooldown_seconds", 10)),
        "maintenance": bool(data.get("maintenance", False)),
    }
    settings_col.update_one({"_id": "global"}, {"$set": patch}, upsert=True)
    return jsonify({"ok": True, "settings": get_settings()}), 200

@app.route("/api/admin/broadcast", methods=["POST"])
def api_broadcast():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    text = (request.json or {}).get("message", "").strip()
    if not text:
        return jsonify({"error": "Empty message"}), 400
    sent, failed = 0, 0
    for u in users_col.find({"banned": {"$ne": True}}, {"_id": 1}):
        try:
            bot.send_message(u["_id"], f"📣 **Announcement**\n\n{text}", parse_mode="Markdown")
            sent += 1
        except Exception:
            failed += 1
    return jsonify({"ok": True, "sent": sent, "failed": failed}), 200

@app.route("/api/admin/withdrawals", methods=["GET"])
def api_withdrawals():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    rows = list(withdraws_col.find({"status": "pending"}))
    for r in rows:
        r["_id"] = str(r["_id"])
    return jsonify(rows), 200

@app.route("/api/admin/approve", methods=["POST"])
def api_approve():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.json or {}
    w_id = data.get("id")
    action = data.get("action")
    doc = withdraws_col.find_one({"_id": ObjectId(w_id)})
    if not doc or doc["status"] != "pending":
        return jsonify({"error": "Not found"}), 404

    if action == "approve":
        withdraws_col.update_one({"_id": ObjectId(w_id)}, {"$set": {"status": "approved"}})
        try:
            bot.send_message(doc["user_id"], f"✅ Withdrawal of **{doc['amount']} coins** approved!", parse_mode="Markdown")
        except Exception:
            pass
    elif action == "reject":
        withdraws_col.update_one({"_id": ObjectId(w_id)}, {"$set": {"status": "rejected"}})
        users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"balance": doc["amount"], "total_withdrawn": -doc["amount"]}})
        try:
            bot.send_message(doc["user_id"], f"❌ Withdrawal of **{doc['amount']} coins** rejected & refunded.", parse_mode="Markdown")
        except Exception:
            pass
    return jsonify({"ok": True}), 200

if WEBHOOK_URL:
    bot.remove_webhook()
    bot.set_webhook(url=f"{WEBHOOK_URL}/{BOT_TOKEN}")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
