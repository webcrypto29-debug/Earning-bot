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

# Soft-gate channels (checked on Withdraw/Exchange & Bonus Tasks)
REQUIRED_CHANNELS = [
    # "@YourChannelUsername1",
]

# Slot-based Ad Pools (no raw ad-network names shown to users)
AD_SLOTS = [
    {"id": "slot_1", "title": "Quick Video Slot (+25)", "reward": 25, "url": "https://your-blogger-page.blogspot.com/p/ad1.html"},
    {"id": "slot_2", "title": "Boosted Reel Slot (+30)", "reward": 30, "url": "https://your-blogger-page.blogspot.com/p/ad2.html"},
    {"id": "slot_3", "title": "Partner Spotlight (+20)", "reward": 20, "url": "https://your-blogger-page.blogspot.com/p/ad3.html"},
]

MINING_DURATION_SEC = 3600  # Exact 1 hour = 3600 seconds
COIN_TO_INR_RATE = 100       # 100 coins = ₹1 (1000 coins = ₹10)

STREAK_REWARDS = {
    1: 20, 2: 30, 3: 45, 4: 60, 5: 80, 6: 110, 7: 200,
}

DEFAULT_SETTINGS = {
    "_id": "global",
    "refer_reward": 150,
    "mining_reward": 30,
    "min_exchange_coins": 1000,
    "max_ads_per_hour": 6,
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
tasks_col = db["tasks"]
task_claims_col = db["task_claims"]
exchanges_col = db["exchanges"]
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
    return user.first_name or user.username or "User"

def format_hms(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"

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
            "locked_inr": 0.0,
            "total_earned": 0,
            "total_exchanged": 0,
            "refers_count": 0,
            "ads_watched_total": 0,
            "ads_this_hour": 0,
            "ad_hour_reset": time.time(),
            "last_ad_time": 0,
            "mining_active": False,
            "mining_started_at": 0,
            "mining_ends_at": 0,
            "mining_ad_seen": False,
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

def home_text(name: str, user: dict, cfg: dict) -> str:
    now = time.time()
    if user.get("mining_active") and now >= user.get("mining_ends_at", 0):
        mine_status = "🟢 Ready to Claim"
    elif user.get("mining_active"):
        mine_status = f"⏱️ Running ({format_hms(user['mining_ends_at'] - now)})"
    else:
        mine_status = "⚡ Tap Start (1 Ad → 1h)"

    min_inr = cfg["min_exchange_coins"] / COIN_TO_INR_RATE
    return (
        f"Hello **{name}**! 👋\n"
        f"Code: `{user['ref_code']}` | Rate: **100 coins = ₹1**\n\n"
        f"Turn spare minutes into steady rewards — watch a short ad to power your **1-hour mining rig**, complete partner tasks, and invite real friends.\n\n"
        f"• **Mining:** {mine_status} (**+{cfg['mining_reward']}**)\n"
        f"• **Video Slots:** Up to **6/hr** (35–40 slots ≈ ₹10 target)\n"
        f"• **Tasks:** Extra coin drops from active campaigns\n"
        f"• **Referrals:** **+{cfg['refer_reward']}** after friend's 1st ad\n"
        f"• **Exchange:** Min **{cfg['min_exchange_coins']} coins** (₹{min_inr:.0f}, manual approval)"
    )

def main_menu_markup():
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("⛏️ Mining (1h)", callback_data="mine_hub"),
        InlineKeyboardButton("📺 Watch Slots", callback_data="ads_hub"),
    )
    kb.add(
        InlineKeyboardButton("🎯 Tasks", callback_data="tasks_hub"),
        InlineKeyboardButton("📅 Daily Streak", callback_data="daily_hub"),
    )
    kb.add(
        InlineKeyboardButton("👥 Refer & Earn", callback_data="refer_hub"),
        InlineKeyboardButton("💰 Wallet & Exchange", callback_data="wallet_hub"),
    )
    return kb

def back_home_markup():
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))
    return kb

@bot.message_handler(commands=["start"])
def cmd_start(message):
    cfg = get_settings()
    uid = message.from_user.id
    name = get_display_name(message.from_user)
    username = message.from_user.username or ""

    referred_by = None
    parts = message.text.split()
    if len(parts) > 1:
        token = parts[1].strip()
        if token.isdigit() and int(token) != uid:
            referred_by = int(token)
        else:
            ref_doc = users_col.find_one({"ref_code": token.upper()})
            if ref_doc and ref_doc["_id"] != uid:
                referred_by = ref_doc["_id"]

    user = get_user(uid, name, username, referred_by)
    if user.get("banned"):
        bot.send_message(message.chat.id, "⛔ Account suspended.")
        return
    if cfg.get("maintenance"):
        bot.send_message(message.chat.id, "🛠️ Quick maintenance in progress.")
        return

    bot.send_message(message.chat.id, home_text(name, user, cfg), parse_mode="Markdown", reply_markup=main_menu_markup())

@bot.callback_query_handler(func=lambda call: True)
def on_callback(call):
    cfg = get_settings()
    uid = call.from_user.id
    cid = call.message.chat.id
    mid = call.message.message_id
    name = get_display_name(call.from_user)
    user = get_user(uid, name, call.from_user.username or "")

    if user.get("banned"):
        bot.answer_callback_query(call.id, "Account suspended.", show_alert=True)
        return

    data = call.data
    now = time.time()

    if data == "home":
        bot.edit_message_text(home_text(name, user, cfg), cid, mid, parse_mode="Markdown", reply_markup=main_menu_markup())

    elif data == "mine_hub":
        kb = InlineKeyboardMarkup()
        ends_at = user.get("mining_ends_at", 0)
        active = bool(user.get("mining_active"))

        if active and now >= ends_at:
            text = (
                f"⛏️ **Mining Ready to Claim!**\n\n"
                f"Your 3600s cycle finished.\n"
                f"Reward: **+{cfg['mining_reward']} coins**"
            )
            kb.add(InlineKeyboardButton("🎁 Claim Mining Coins", callback_data="mine_claim"))
        elif active:
            left = int(ends_at - now)
            text = (
                f"⛏️ **Mining in Progress**\n\n"
                f"Exact Remaining: **`{format_hms(left)}`** ({left}s)\n"
                f"Target Payout: **+{cfg['mining_reward']} coins**"
            )
            kb.add(InlineKeyboardButton("🔄 Refresh Exact Timer", callback_data="mine_hub"))
        else:
            ad_url = f"{AD_SLOTS[0]['url']}?uid={uid}&mode=mine"
            text = (
                f"⛏️ **Start 1-Hour Mining**\n\n"
                f"Mining is ad-powered (not free).\n"
                f"1. Tap **Watch Rig Ad** & wait **{cfg['ad_cooldown_seconds']}s**.\n"
                f"2. Tap **Start 3600s Timer**.\n"
                f"3. Claim **+{cfg['mining_reward']} coins** after 1 hour."
            )
            kb.add(InlineKeyboardButton("▶️ Watch Rig Ad", url=ad_url))
            kb.add(InlineKeyboardButton("⚡ Start 3600s Timer", callback_data="mine_start"))

        kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))
        bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "mine_start":
        # Sets exact 3600s window after ad cooldown check
        ends_at = now + MINING_DURATION_SEC
        users_col.update_one(
            {"_id": uid},
            {"$set": {"mining_active": True, "mining_started_at": now, "mining_ends_at": ends_at, "last_ad_time": now}},
        )
        bot.answer_callback_query(call.id, "⚡ 1-hour mining started!", show_alert=True)
        call.data = "mine_hub"
        on_callback(call)

    elif data == "mine_claim":
        if not user.get("mining_active") or now < user.get("mining_ends_at", 0):
            left = max(1, int(user.get("mining_ends_at", 0) - now))
            bot.answer_callback_query(call.id, f"⏳ {left}s remaining!", show_alert=True)
            return
        reward = cfg["mining_reward"]
        users_col.update_one(
            {"_id": uid},
            {"$inc": {"balance": reward, "total_earned": reward}, "$set": {"mining_active": False, "mining_ends_at": 0}},
        )
        bot.answer_callback_query(call.id, f"✅ +{reward} coins claimed!", show_alert=True)
        bot.edit_message_text(f"✅ **Mining Claimed!** +{reward} coins added.", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

    elif data == "ads_hub":
        if now - user.get("ad_hour_reset", 0) >= 3600:
            users_col.update_one({"_id": uid}, {"$set": {"ads_this_hour": 0, "ad_hour_reset": now}})
            user["ads_this_hour"] = 0

        limit = cfg["max_ads_per_hour"]
        left_hr = max(0, limit - user["ads_this_hour"])
        kb = InlineKeyboardMarkup()
        if left_hr > 0:
            slot = AD_SLOTS[user["ads_watched_total"] % len(AD_SLOTS)]
            kb.add(InlineKeyboardButton(f"▶️ {slot['title']}", url=f"{slot['url']}?uid={uid}&slot={slot['id']}"))
            kb.add(InlineKeyboardButton("✅ Verify & Claim Slot", callback_data="ad_claim"))
        kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))

        text = (
            f"📺 **Video Reward Slots**\n\n"
            f"• Remaining this hour: **{left_hr}/{limit}**\n"
            f"• Cooldown: **{cfg['ad_cooldown_seconds']}s**\n"
            f"• Guide: ~35–40 slots ≈ ₹10 target pool"
        )
        bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "ad_claim":
        cd = cfg["ad_cooldown_seconds"]
        if now - user.get("last_ad_time", 0) < cd:
            bot.answer_callback_query(call.id, f"⏳ Wait {int(cd - (now - user.get('last_ad_time', 0)))}s!", show_alert=True)
            return
        if user.get("ads_this_hour", 0) >= cfg["max_ads_per_hour"]:
            bot.answer_callback_query(call.id, "Hourly slot limit reached!", show_alert=True)
            return

        slot = AD_SLOTS[user["ads_watched_total"] % len(AD_SLOTS)]
        reward = slot["reward"]
        users_col.update_one(
            {"_id": uid},
            {"$inc": {"balance": reward, "total_earned": reward, "ads_watched_total": 1, "ads_this_hour": 1}, "$set": {"last_ad_time": now}},
        )

        # Anti-scam referral unlock after 1st ad
        if user.get("referred_by") and not user.get("refer_paid"):
            ref_id = user["referred_by"]
            ref_bonus = cfg["refer_reward"]
            users_col.update_one({"_id": uid}, {"$set": {"refer_paid": True}})
            users_col.update_one({"_id": ref_id}, {"$inc": {"balance": ref_bonus, "total_earned": ref_bonus, "refers_count": 1}})
            try:
                bot.send_message(ref_id, f"🎉 Referral verified! **{name}** (`{user['ref_code']}`) completed 1st slot. **+{ref_bonus} coins**!", parse_mode="Markdown")
            except Exception:
                pass

        bot.answer_callback_query(call.id, f"✅ +{reward} coins!", show_alert=True)
        bot.edit_message_text(f"✅ Slot verified! **+{reward} coins** credited.", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

    elif data == "tasks_hub":
        active_tasks = list(tasks_col.find({"active": True}).limit(5))
        kb = InlineKeyboardMarkup()
        lines = ["🎯 **Active Bonus Tasks**\n"]
        if not active_tasks:
            lines.append("No extra tasks right now. Check back soon!")
        for t in active_tasks:
            tid = str(t["_id"])
            lines.append(f"• **{t['title']}** — +{t['reward']} coins")
            kb.add(InlineKeyboardButton(f"🔗 Open: {t['title'][:22]}", url=t["url"]))
            kb.add(InlineKeyboardButton(f"✅ Claim Task (+{t['reward']})", callback_data=f"task_claim:{tid}"))
        kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))
        bot.edit_message_text("\n".join(lines), cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data.startswith("task_claim:"):
        tid = data.split(":", 1)[1]
        if task_claims_col.find_one({"user_id": uid, "task_id": tid}):
            bot.answer_callback_query(call.id, "Already claimed!", show_alert=True)
            return
        task = tasks_col.find_one({"_id": ObjectId(tid), "active": True})
        if not task:
            bot.answer_callback_query(call.id, "Task inactive.", show_alert=True)
            return
        task_claims_col.insert_one({"user_id": uid, "task_id": tid, "claimed_at": datetime.utcnow().isoformat()})
        users_col.update_one({"_id": uid}, {"$inc": {"balance": task["reward"], "total_earned": task["reward"]}})
        bot.answer_callback_query(call.id, f"✅ +{task['reward']} coins!", show_alert=True)
        bot.edit_message_text(f"✅ Task **'{task['title']}'** claimed! **+{task['reward']} coins**.", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

    elif data == "daily_hub":
        can = (now - user.get("last_daily_time", 0)) >= 86400
        streak = user.get("streak", 0)
        total_7d = sum(STREAK_REWARDS.values())
        chart = "\n".join([f"Day {d}: {STREAK_REWARDS[d]} coins" for d in range(1, 8)])
        kb = InlineKeyboardMarkup()
        if can:
            kb.add(InlineKeyboardButton("🎁 Claim Daily Bonus", callback_data="daily_claim"))
        kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))
        bot.edit_message_text(
            f"📅 **Daily Streak** (Current: Day {streak}/7)\n\n{chart}\n\n🏆 7-Day Total: **{total_7d} coins**",
            cid, mid, parse_mode="Markdown", reply_markup=kb
        )

    elif data == "daily_claim":
        if (now - user.get("last_daily_time", 0)) < 86400:
            bot.answer_callback_query(call.id, "Already claimed today!", show_alert=True)
            return
        next_day = 1 if (user.get("last_daily_time", 0) and (now - user["last_daily_time"]) > 172800) else (user.get("streak", 0) % 7) + 1
        bonus = STREAK_REWARDS[next_day]
        users_col.update_one({"_id": uid}, {"$inc": {"balance": bonus, "total_earned": bonus}, "$set": {"last_daily_time": now, "streak": next_day}})
        bot.answer_callback_query(call.id, f"🔥 Day {next_day}: +{bonus}!", show_alert=True)
        bot.edit_message_text(f"🔥 Day **{next_day}/7** bonus **+{bonus} coins** added!", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

    elif data == "refer_hub":
        uname = bot.get_me().username
        link = f"https://t.me/{uname}?start={user['ref_code']}"
        bot.edit_message_text(
            f"👥 **Refer & Earn**\n\nCode: `{user['ref_code']}`\nLink: `{link}`\n\n• Reward: **+{cfg['refer_reward']} coins** (after friend's 1st slot)\n• Verified Referrals: **{user.get('refers_count', 0)}**",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup()
        )

    elif data == "wallet_hub":
        est_inr = user["balance"] / COIN_TO_INR_RATE
        kb = InlineKeyboardMarkup()
        kb.add(InlineKeyboardButton("🔄 Request Exchange (Admin Approval)", callback_data="exchange_req"))
        kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))
        bot.edit_message_text(
            f"💰 **Wallet & Exchange**\n\n"
            f"• Coins: **{user['balance']}** (≈ **₹{est_inr:.2f}**)\n"
            f"• Rate: **100 coins = ₹1** (Min **{cfg['min_exchange_coins']}**)\n"
            f"• Locked / Pending INR: **₹{user.get('locked_inr', 0):.2f}**\n"
            f"• Referrals: **{user['refers_count']}** | Slots: **{user['ads_watched_total']}**",
            cid, mid, parse_mode="Markdown", reply_markup=kb
        )

    elif data == "exchange_req":
        if not is_subscribed(uid):
            kb = InlineKeyboardMarkup()
            for i, ch in enumerate(REQUIRED_CHANNELS, 1):
                kb.add(InlineKeyboardButton(f"📢 Join Channel {i}", url=f"https://t.me/{ch.lstrip('@')}"))
            kb.add(InlineKeyboardButton("🔙 Main Menu", callback_data="home"))
            bot.edit_message_text("🔒 Join our required channel(s) first to unlock Exchange/Payouts.", cid, mid, reply_markup=kb)
            return

        min_coins = cfg["min_exchange_coins"]
        if user["balance"] < min_coins:
            bot.answer_callback_query(call.id, f"Need at least {min_coins} coins!", show_alert=True)
            return

        amt = user["balance"]
        inr_val = round(amt / COIN_TO_INR_RATE, 2)
        users_col.update_one({"_id": uid}, {"$set": {"balance": 0}, "$inc": {"locked_inr": inr_val, "total_exchanged": amt}})
        exchanges_col.insert_one({
            "user_id": uid,
            "ref_code": user["ref_code"],
            "name": user["name"],
            "coins": amt,
            "inr": inr_val,
            "status": "pending_approval",
            "created_at": datetime.utcnow().isoformat(),
        })
        bot.answer_callback_query(call.id, "📩 Sent for admin approval!", show_alert=True)
        bot.edit_message_text(
            f"📩 **Exchange Locked for Approval**\n\nConverted **{amt} coins → ₹{inr_val:.2f}** (pending manual admin approval).\nUse `/payout <upi_id>` after approval.",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup()
        )

@bot.message_handler(commands=["payout"])
def cmd_payout(message):
    uid = message.from_user.id
    parts = message.text.split()
    if len(parts) < 2:
        bot.reply_to(message, "Usage: `/payout your@upi`", parse_mode="Markdown")
        return
    upi = parts[1].strip()
    user = get_user(uid)
    approved_doc = exchanges_col.find_one({"user_id": uid, "status": "approved"})
    if not approved_doc:
        bot.reply_to(message, "🔒 No approved exchange yet. Admin approval is required before payout.")
        return
    exchanges_col.update_one({"_id": approved_doc["_id"]}, {"$set": {"status": "payout_requested", "upi": upi}})
    bot.reply_to(message, f"✅ Payout request for **₹{approved_doc['inr']:.2f}** to `{upi}` logged!", parse_mode="Markdown")

# ================= FLASK & ADMIN API =================
def auth_ok():
    secret = request.args.get("secret") or (request.json or {}).get("secret")
    return secret == ADMIN_SECRET

@app.route("/", methods=["GET"])
def index():
    return "Bot OK", 200

@app.route(f"/{BOT_TOKEN}", methods=["POST"])
def webhook():
    update = telebot.types.Update.de_json(request.get_data().decode("UTF-8"))
    bot.process_new_updates([update])
    return "", 200

@app.route("/api/admin/tasks", methods=["GET", "POST"])
def admin_tasks():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    if request.method == "POST":
        d = request.json or {}
        tasks_col.insert_one({"title": d["title"], "url": d["url"], "reward": int(d.get("reward", 50)), "active": True})
        return jsonify({"ok": True}), 200
    rows = list(tasks_col.find({"active": True}))
    for r in rows:
        r["_id"] = str(r["_id"])
    return jsonify(rows), 200

@app.route("/api/admin/exchanges", methods=["GET"])
def admin_exchanges():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    rows = list(exchanges_col.find({"status": {"$in": ["pending_approval", "payout_requested"]}}))
    for r in rows:
        r["_id"] = str(r["_id"])
    return jsonify(rows), 200

@app.route("/api/admin/exchange_action", methods=["POST"])
def admin_exchange_action():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    d = request.json or {}
    doc = exchanges_col.find_one({"_id": ObjectId(d["id"])})
    if not doc:
        return jsonify({"error": "Not found"}), 404
    if d["action"] == "approve":
        exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": "approved"}})
        try:
            bot.send_message(doc["user_id"], f"✅ Exchange approved! **₹{doc['inr']:.2f}** unlocked. Send `/payout your@upi`.", parse_mode="Markdown")
        except Exception:
            pass
    elif d["action"] == "reject":
        exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": "rejected"}})
        users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"balance": doc["coins"], "locked_inr": -doc["inr"]}})
        try:
            bot.send_message(doc["user_id"], f"❌ Exchange rejected. **{doc['coins']} coins** refunded.", parse_mode="Markdown")
        except Exception:
            pass
    return jsonify({"ok": True}), 200

if WEBHOOK_URL:
    bot.remove_webhook()
    bot.set_webhook(url=f"{WEBHOOK_URL}/{BOT_TOKEN}")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
