import os
import time
import hashlib
from datetime import datetime
from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
from bson import ObjectId
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from pymongo import MongoClient

# ================= CONFIGURATION =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9051100744:AAEOwOPV_hKckCbfHwDnmOMGNxUrws_lDzE")
MONGO_URI = os.environ.get(
    "MONGO_URI",
    "mongodb+srv://vinitshyoran87_db_user:CwLQ%40dzX4TQ5xHK@cluster0.nu5n6fl.mongodb.net/?retryWrites=true&w=majority",
)
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "ChangeThisStrongSecret_2026")
WEBHOOK_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()

REQUIRED_CHANNELS = [
    # "@YourChannelUsername1",
]

MINING_DURATION_SEC = 3600       # Exact 1 hour
REQUIRED_MINING_ADS = 2          # 2 ads required before starting mining
MINING_AD_WINDOW_SEC = 3600      # Ad unlock valid for 1 hour
AD_GAP_TIMER_SEC = 10            # 10s timer between Ad 1 and Ad 2
COIN_TO_INR_RATE = 100           # 100 coins = ₹1 (1000 coins = ₹10)

AD_SLOTS = [
    {"id": "slot_1", "title": "Watch & Earn +20 Coins", "reward": 20, "ad_url": "https://example.com/ad1"},
    {"id": "slot_2", "title": "Watch & Earn +25 Coins", "reward": 25, "ad_url": "https://example.com/ad2"},
    {"id": "slot_3", "title": "Watch & Earn +15 Coins", "reward": 15, "ad_url": "https://example.com/ad3"},
]

MINING_AD_URLS = [
    "https://example.com/mining-ad-1",  # Replace with Monetag / Direct Link 1
    "https://example.com/mining-ad-2",  # Replace with Monetag / Direct Link 2
]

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


def format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    if h > 0:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m:02d}m {s:02d}s"


def build_progress_bar(progress: float, length: int = 10) -> str:
    clamped = max(0.0, min(1.0, progress))
    filled = int(round(clamped * length))
    return "█" * filled + "░" * (length - filled)


def notify_admin(text: str):
    if not ADMIN_CHAT_ID:
        return
    try:
        bot.send_message(int(ADMIN_CHAT_ID), text, parse_mode="Markdown")
    except Exception:
        pass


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
            "approved_inr": 0.0,
            "pending_inr": 0.0,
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
            "mining_ads_done": 0,
            "mining_ads_unlocked_until": 0,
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


def webapp_url(uid: int, mode: str, extra: str = "") -> str:
    base = WEBHOOK_URL or "https://your-render-app.onrender.com"
    q = f"?uid={uid}&mode={mode}"
    if extra:
        q += f"&{extra}"
    return f"{base}/app{q}"


def has_valid_mining_ads(user: dict, now: float) -> bool:
    return (
        int(user.get("mining_ads_done", 0) or 0) >= REQUIRED_MINING_ADS
        and float(user.get("mining_ads_unlocked_until", 0) or 0) > now
    )


def build_mining_screen(uid: int, user: dict, reward: int, now: float):
    kb = InlineKeyboardMarkup()
    active = bool(user.get("mining_active"))
    started_at = float(user.get("mining_started_at", 0) or 0)
    ends_at = float(user.get("mining_ends_at", 0) or 0)

    if active and now < ends_at:
        elapsed = max(0.0, now - started_at)
        remaining = max(0.0, ends_at - now)
        pct = (elapsed / MINING_DURATION_SEC) * 100
        bar = build_progress_bar(elapsed / MINING_DURATION_SEC)
        text = (
            "⛏️ **Mining Active (1-Hour Cycle)**\n\n"
            "Status: **Mining in progress...**\n"
            f"Reward: **+{reward} coins**\n"
            f"Progress: `[{bar}]` **{pct:.0f}%**\n"
            f"Remaining: **{format_duration(remaining)}**"
        )
        kb.add(InlineKeyboardButton("🔄 Refresh Status", callback_data="mine_hub"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        return text, kb

    if active and now >= ends_at:
        bar = build_progress_bar(1.0)
        text = (
            "⛏️ **Mining Complete!**\n\n"
            "Status: **Ready to Claim**\n"
            f"Reward: **+{reward} coins**\n"
            f"Progress: `[{bar}]` **100%**\n"
            "Remaining: **00m 00s**"
        )
        kb.add(InlineKeyboardButton(f"🎁 Claim +{reward} Coins", callback_data="mine_claim"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        return text, kb

    unlocked = has_valid_mining_ads(user, now)
    ads_done = int(user.get("mining_ads_done", 0) or 0) if float(user.get("mining_ads_unlocked_until", 0) or 0) > now else 0
    bar = build_progress_bar(ads_done / REQUIRED_MINING_ADS)

    if unlocked:
        text = (
            "⛏️ **Mining Rig Ready**\n\n"
            "Status: **Ads Verified (Unlocked for 1h)**\n"
            f"Reward: **+{reward} coins**\n"
            f"Ad Gate: `[{bar}]` **{REQUIRED_MINING_ADS}/{REQUIRED_MINING_ADS}**\n"
            "Duration: **1 hour**\n\n"
            "Tap **Start Mining** below to launch your 1-hour cycle."
        )
        kb.add(InlineKeyboardButton("⚡ Start Mining", callback_data="mine_start"))
    else:
        text = (
            "⛏️ **Watch Ad to Start Mining**\n\n"
            "Status: **Ad Required**\n"
            f"Reward: **+{reward} coins**\n"
            f"Ad Gate: `[{bar}]` **{ads_done}/{REQUIRED_MINING_ADS} ads**\n"
            "Flow: **Ad 1 → 10s Timer → Ad 2 → Unlock Mining**\n\n"
            "Watch the required ads first, then start your 1-hour mining rig."
        )
        kb.add(
            InlineKeyboardButton(
                "📺 Watch Required Ad",
                web_app=WebAppInfo(url=webapp_url(uid, "mine_gate")),
            )
        )
        kb.add(InlineKeyboardButton("⚡ Start Mining", callback_data="mine_start"))

    kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
    return text, kb


# ================= CLEAN ONBOARDING (NO RATE) =================
def home_text(name: str, user: dict) -> str:
    return (
        f"Hello **{name}**! 👋\n\n"
        f"Welcome to your personal reward hub.\n\n"
        f"⛏️ **Mining:** 1-hour in-bot cycle with live status bar.\n"
        f"📺 **Watch Ads:** Short sessions with automatic coin credit.\n"
        f"🎯 **Tasks:** Complete quick partner campaigns for bonuses.\n"
        f"📅 **Daily Streak:** Keep your 7-day streak alive for mega drops.\n"
        f"👥 **Refer & Earn:** Share your unique code `{user['ref_code']}`.\n"
        f"💰 **Wallet:** View rates, exchange coins & withdraw payouts."
    )


def main_menu_markup():
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("⛏️ Mining", callback_data="mine_hub"),
        InlineKeyboardButton("📺 Watch Ads", callback_data="ads_hub"),
    )
    kb.add(
        InlineKeyboardButton("🎯 Tasks", callback_data="tasks_hub"),
        InlineKeyboardButton("📅 Daily Streak", callback_data="daily_hub"),
    )
    kb.add(
        InlineKeyboardButton("👥 Refer & Earn", callback_data="refer_hub"),
        InlineKeyboardButton("💰 Wallet", callback_data="wallet_hub"),
    )
    return kb


def back_home_markup():
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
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
        bot.send_message(message.chat.id, "🛠️ System maintenance in progress.")
        return

    bot.send_message(
        message.chat.id,
        home_text(name, user),
        parse_mode="Markdown",
        reply_markup=main_menu_markup(),
    )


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
        bot.edit_message_text(home_text(name, user), cid, mid, parse_mode="Markdown", reply_markup=main_menu_markup())

    elif data == "mine_hub":
        text, kb = build_mining_screen(uid, user, cfg["mining_reward"], now)
        bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "mine_start":
        if user.get("mining_active") and now < float(user.get("mining_ends_at", 0) or 0):
            bot.answer_callback_query(call.id, "Mining is already running!", show_alert=True)
            return

        if not has_valid_mining_ads(user, now):
            kb = InlineKeyboardMarkup()
            kb.add(
                InlineKeyboardButton(
                    "📺 Watch Required Ad",
                    web_app=WebAppInfo(url=webapp_url(uid, "mine_gate")),
                )
            )
            kb.add(InlineKeyboardButton("🔙 Back", callback_data="mine_hub"))
            bot.answer_callback_query(
                call.id,
                "Ad required! Please watch the required ads first before starting mining.",
                show_alert=True,
            )
            bot.edit_message_text(
                "🔒 **Ad Required to Start Mining**\n\n"
                "Please watch the required ads first before starting mining. "
                "Once both ads and the 10-second timer complete, you can start your 1-hour cycle.",
                cid,
                mid,
                parse_mode="Markdown",
                reply_markup=kb,
            )
            return

        ends_at = now + MINING_DURATION_SEC
        users_col.update_one(
            {"_id": uid},
            {
                "$set": {
                    "mining_active": True,
                    "mining_started_at": now,
                    "mining_ends_at": ends_at,
                    "mining_ads_done": 0,
                    "mining_ads_unlocked_until": 0,
                }
            },
        )
        user["mining_active"] = True
        user["mining_started_at"] = now
        user["mining_ends_at"] = ends_at
        user["mining_ads_done"] = 0
        user["mining_ads_unlocked_until"] = 0
        bot.answer_callback_query(call.id, "⛏️ 1-hour mining started!")
        text, kb = build_mining_screen(uid, user, cfg["mining_reward"], now)
        bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "mine_claim":
        if not user.get("mining_active") or now < float(user.get("mining_ends_at", 0) or 0):
            bot.answer_callback_query(call.id, "Mining timer is not finished yet.", show_alert=True)
            return
        reward = cfg["mining_reward"]
        res = users_col.update_one(
            {"_id": uid, "mining_active": True, "mining_ends_at": {"$lte": now}},
            {"$inc": {"balance": reward, "total_earned": reward}, "$set": {"mining_active": False, "mining_started_at": 0, "mining_ends_at": 0}},
        )
        if res.modified_count == 0:
            bot.answer_callback_query(call.id, "Already claimed.", show_alert=True)
            return
        user["mining_active"] = False
        user["mining_started_at"] = 0
        user["mining_ends_at"] = 0
        bot.answer_callback_query(call.id, f"✅ +{reward} coins claimed!", show_alert=True)
        text, kb = build_mining_screen(uid, user, reward, now)
        bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "ads_hub":
        if now - user.get("ad_hour_reset", 0) >= 3600:
            users_col.update_one({"_id": uid}, {"$set": {"ads_this_hour": 0, "ad_hour_reset": now}})
            user["ads_this_hour"] = 0

        limit = cfg["max_ads_per_hour"]
        left_hr = max(0, limit - user["ads_this_hour"])
        kb = InlineKeyboardMarkup()
        if left_hr > 0:
            for slot in AD_SLOTS:
                kb.add(
                    InlineKeyboardButton(
                        f"▶️ {slot['title']}",
                        web_app=WebAppInfo(url=webapp_url(uid, "ad", f"slot={slot['id']}")),
                    )
                )
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        bot.edit_message_text(
            f"📺 **Watch Ads ({left_hr}/{limit} left this hour)**\n\nPick any slot below. Once completed, coins credit automatically.",
            cid, mid, parse_mode="Markdown", reply_markup=kb,
        )

    elif data == "tasks_hub":
        active_tasks = list(tasks_col.find({"active": True}).limit(6))
        kb = InlineKeyboardMarkup()
        lines = ["🎯 **Active Tasks**\n"]
        if not active_tasks:
            lines.append("No active tasks right now. Check back soon!")
        for t in active_tasks:
            tid = str(t["_id"])
            done = task_claims_col.find_one({"user_id": uid, "task_id": tid})
            mark = "✅" if done else "•"
            lines.append(f"{mark} **{t['title']}** — +{t['reward']} coins")
            if not done:
                kb.add(InlineKeyboardButton(f"🔗 {t['title'][:20]}", url=t["url"]))
                kb.add(InlineKeyboardButton(f"Claim +{t['reward']}", callback_data=f"task_claim:{tid}"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        bot.edit_message_text("\n".join(lines), cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data.startswith("task_claim:"):
        tid = data.split(":", 1)[1]
        if not ObjectId.is_valid(tid):
            bot.answer_callback_query(call.id, "Invalid task.", show_alert=True)
            return
        if task_claims_col.find_one({"user_id": uid, "task_id": tid}):
            bot.answer_callback_query(call.id, "Already claimed!", show_alert=True)
            return
        task = tasks_col.find_one({"_id": ObjectId(tid), "active": True})
        if not task:
            bot.answer_callback_query(call.id, "Task inactive.", show_alert=True)
            return
        task_claims_col.insert_one({"user_id": uid, "task_id": tid, "claimed_at": datetime.utcnow().isoformat()})
        users_col.update_one({"_id": uid}, {"$inc": {"balance": task["reward"], "total_earned": task["reward"]}})
        bot.answer_callback_query(call.id, f"✅ +{task['reward']} coins added!", show_alert=True)
        bot.edit_message_text(f"✅ Task **'{task['title']}'** completed! **+{task['reward']} coins**.", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

    elif data == "daily_hub":
        can = (now - user.get("last_daily_time", 0)) >= 86400
        streak = user.get("streak", 0)
        total_7d = sum(STREAK_REWARDS.values())
        chart = "\n".join([f"Day {d}: **{STREAK_REWARDS[d]} coins**" for d in range(1, 8)])
        kb = InlineKeyboardMarkup()
        if can:
            kb.add(InlineKeyboardButton("🎁 Watch & Claim Daily Bonus", web_app=WebAppInfo(url=webapp_url(uid, "daily"))))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        status = "🟢 Ready to claim today!" if can else "⏳ Already claimed today."
        bot.edit_message_text(
            f"📅 **Daily Streak (Day {streak}/7)**\n{status}\n\n{chart}\n\n🏆 Full 7-Day Total: **{total_7d} coins**",
            cid, mid, parse_mode="Markdown", reply_markup=kb,
        )

    elif data == "refer_hub":
        uname = bot.get_me().username
        link = f"https://t.me/{uname}?start={user['ref_code']}"
        bot.edit_message_text(
            f"👥 **Refer & Earn**\n\nYour Code: `{user['ref_code']}`\nInvite Link:\n`{link}`\n\n• Bonus: **+{cfg['refer_reward']} coins** per verified friend\n• Verified Referrals: **{user.get('refers_count', 0)}**",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
        )

    elif data == "wallet_hub":
        est_inr = user["balance"] / COIN_TO_INR_RATE
        min_coins = cfg["min_exchange_coins"]
        min_inr = min_coins / COIN_TO_INR_RATE
        kb = InlineKeyboardMarkup()
        kb.add(InlineKeyboardButton(f"🔄 Exchange ({min_coins} → ₹{min_inr:.0f})", callback_data="exchange_now"))
        kb.add(InlineKeyboardButton("💸 Withdraw", callback_data="withdraw_menu"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        bot.edit_message_text(
            f"💰 **Wallet & Exchange**\n\n"
            f"• Exchange Rate: **100 coins = ₹1** (**{min_coins} coins = ₹{min_inr:.0f}**)\n"
            f"• Coins Balance: **{user['balance']}** (≈ ₹{est_inr:.2f})\n"
            f"• Pending Exchange: **₹{user.get('pending_inr', 0):.2f}**\n"
            f"• Approved Balance: **₹{user.get('approved_inr', 0):.2f}**\n"
            f"• Referrals: **{user['refers_count']}** | Ads Watched: **{user['ads_watched_total']}**",
            cid, mid, parse_mode="Markdown", reply_markup=kb,
        )

    elif data == "exchange_now":
        min_coins = cfg["min_exchange_coins"]
        if user["balance"] < min_coins:
            bot.answer_callback_query(call.id, f"Minimum {min_coins} coins required to exchange!", show_alert=True)
            return
        amt = user["balance"]
        inr_val = round(amt / COIN_TO_INR_RATE, 2)
        users_col.update_one({"_id": uid}, {"$set": {"balance": 0}, "$inc": {"pending_inr": inr_val, "total_exchanged": amt}})
        exchanges_col.insert_one({
            "user_id": uid,
            "ref_code": user["ref_code"],
            "name": user["name"],
            "coins": amt,
            "inr": inr_val,
            "status": "pending",
            "created_at": datetime.utcnow().isoformat(),
        })
        notify_admin(f"📩 **Exchange Request**\nUser: `{uid}` ({user['name']})\nCoins: **{amt}** → ₹{inr_val:.2f}")
        bot.edit_message_text(
            f"📩 **Exchange Request Sent!**\n\nConverted: **{amt} coins → ₹{inr_val:.2f}**\nYour request is now **with Admin**. Within **24 hours**, it will be approved or rejected.",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
        )

    elif data == "withdraw_menu":
        min_inr = cfg["min_exchange_coins"] / COIN_TO_INR_RATE
        if not is_subscribed(uid):
            kb = InlineKeyboardMarkup()
            for i, ch in enumerate(REQUIRED_CHANNELS, 1):
                kb.add(InlineKeyboardButton(f"📢 Join Channel {i}", url=f"https://t.me/{ch.lstrip('@')}"))
            kb.add(InlineKeyboardButton("🔙 Wallet", callback_data="wallet_hub"))
            bot.edit_message_text("🔒 Please join our required channel(s) first to unlock withdrawals.", cid, mid, reply_markup=kb)
            return

        if user.get("approved_inr", 0) < min_inr:
            bot.answer_callback_query(
                call.id,
                f"Locked! You need at least ₹{min_inr:.0f} approved balance before withdrawing.",
                show_alert=True,
            )
            return

        kb = InlineKeyboardMarkup(row_width=3)
        kb.add(
            InlineKeyboardButton("UPI", callback_data="wd_method:UPI"),
            InlineKeyboardButton("PayPal", callback_data="wd_method:PayPal"),
            InlineKeyboardButton("USDT", callback_data="wd_method:USDT"),
        )
        kb.add(InlineKeyboardButton("🔙 Wallet", callback_data="wallet_hub"))
        bot.edit_message_text(
            f"💸 **Choose Withdrawal Method**\n\nApproved Balance: **₹{user['approved_inr']:.2f}**\nMinimum Payout: **₹{min_inr:.0f}**",
            cid, mid, parse_mode="Markdown", reply_markup=kb,
        )

    elif data.startswith("wd_method:"):
        method = data.split(":", 1)[1]
        bot.edit_message_text(
            f"💸 **{method} Withdrawal**\n\nSend your details in this format:\n`/withdraw {method} YOUR_ID_OR_ADDRESS`\n\nExample:\n`/withdraw UPI name@upi`",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
        )


@bot.message_handler(commands=["withdraw"])
def cmd_withdraw(message):
    cfg = get_settings()
    uid = message.from_user.id
    min_inr = cfg["min_exchange_coins"] / COIN_TO_INR_RATE
    user = get_user(uid)

    if not is_subscribed(uid):
        bot.reply_to(message, "🔒 Join our required channel(s) first to withdraw.")
        return

    if user.get("approved_inr", 0) < min_inr:
        bot.reply_to(message, f"🔒 Withdrawal locked! Minimum approved balance required: **₹{min_inr:.0f}**.", parse_mode="Markdown")
        return

    parts = message.text.split(maxsplit=2)
    if len(parts) < 3:
        bot.reply_to(message, "Usage: `/withdraw UPI|PayPal|USDT <address>`", parse_mode="Markdown")
        return

    method, address = parts[1].upper(), parts[2].strip()
    if method not in ["UPI", "PAYPAL", "USDT"]:
        bot.reply_to(message, "Supported methods: `UPI`, `PayPal`, `USDT`.", parse_mode="Markdown")
        return

    inr_amt = float(user["approved_inr"])
    res = users_col.update_one(
        {"_id": uid, "approved_inr": {"$gte": min_inr}},
        {"$set": {"approved_inr": 0.0}},
    )
    if res.modified_count == 0:
        bot.reply_to(message, "🔒 Balance check failed. Try again.")
        return

    exchanges_col.insert_one({
        "user_id": uid,
        "ref_code": user["ref_code"],
        "name": user["name"],
        "method": method,
        "address": address,
        "inr": inr_amt,
        "status": "payout_pending",
        "created_at": datetime.utcnow().isoformat(),
    })
    notify_admin(f"💸 **Withdrawal Request**\nUser: `{uid}` ({user['name']})\nMethod: **{method}**\nAmount: **₹{inr_amt:.2f}**\nAddress: `{address}`")
    bot.reply_to(
        message,
        f"✅ **{method} Withdrawal Submitted!**\nAmount: **₹{inr_amt:.2f}**\nDestination: `{address}`\nAdmin will process it within 24 hours.",
        parse_mode="Markdown",
    )


# ================= WEB APP (MINING GATE, ADS & DAILY STREAK) =================
@app.route("/app", methods=["GET"])
def serve_webapp():
    return send_file("index.html")


@app.route("/api/app/state", methods=["GET"])
def api_app_state():
    uid = int(request.args.get("uid", 0))
    if not uid:
        return jsonify({"error": "Missing uid"}), 400
    user = get_user(uid)
    cfg = get_settings()
    now = time.time()
    slot_id = request.args.get("slot", "slot_1")
    slot = next((s for s in AD_SLOTS if s["id"] == slot_id), AD_SLOTS[0])
    return jsonify({
        "balance": user["balance"],
        "cooldown": cfg["ad_cooldown_seconds"],
        "ad_gap_seconds": AD_GAP_TIMER_SEC,
        "required_mining_ads": REQUIRED_MINING_ADS,
        "mining_ads_done": int(user.get("mining_ads_done", 0) or 0) if float(user.get("mining_ads_unlocked_until", 0) or 0) > now else 0,
        "mining_unlocked": has_valid_mining_ads(user, now),
        "mining_ad_urls": MINING_AD_URLS,
        "slot_ad_url": slot["ad_url"],
        "streak": user.get("streak", 0),
        "server_time": now,
    }), 200


@app.route("/api/app/complete", methods=["POST"])
def api_app_complete():
    d = request.json or {}
    uid = int(d.get("uid", 0))
    mode = d.get("mode", "")
    slot_id = d.get("slot", "slot_1")
    if not uid:
        return jsonify({"error": "Missing uid"}), 400

    user = get_user(uid)
    cfg = get_settings()
    now = time.time()

    if mode == "mine_gate":
        unlock_until = now + MINING_AD_WINDOW_SEC
        users_col.update_one(
            {"_id": uid},
            {"$set": {"mining_ads_done": REQUIRED_MINING_ADS, "mining_ads_unlocked_until": unlock_until}},
        )
        try:
            bot.send_message(
                uid,
                "✅ **Mining Ads Verified!** Go back to **Mining** and tap **Start Mining** (valid for 1 hour).",
                parse_mode="Markdown",
            )
        except Exception:
            pass
        return jsonify({"ok": True, "message": "Mining unlocked for 1 hour!"}), 200

    if mode == "ad":
        if now - user.get("ad_hour_reset", 0) >= 3600:
            users_col.update_one({"_id": uid}, {"$set": {"ads_this_hour": 0, "ad_hour_reset": now}})
            user["ads_this_hour"] = 0
        if user["ads_this_hour"] >= cfg["max_ads_per_hour"]:
            return jsonify({"error": "Hourly ad limit reached"}), 400

        slot = next((s for s in AD_SLOTS if s["id"] == slot_id), AD_SLOTS[0])
        reward = slot["reward"]
        users_col.update_one(
            {"_id": uid},
            {"$inc": {"balance": reward, "total_earned": reward, "ads_watched_total": 1, "ads_this_hour": 1}, "$set": {"last_ad_time": now}},
        )
        if user.get("referred_by") and not user.get("refer_paid"):
            ref_id = user["referred_by"]
            rb = cfg["refer_reward"]
            users_col.update_one({"_id": uid}, {"$set": {"refer_paid": True}})
            users_col.update_one({"_id": ref_id}, {"$inc": {"balance": rb, "total_earned": rb, "refers_count": 1}})
        try:
            bot.send_message(uid, f"✅ **Ad Completed!** +{reward} coins credited automatically.", parse_mode="Markdown")
        except Exception:
            pass
        return jsonify({"ok": True, "reward": reward, "message": f"+{reward} coins credited!"}), 200

    if mode == "daily":
        if (now - user.get("last_daily_time", 0)) < 86400:
            return jsonify({"error": "Already claimed today"}), 400
        next_day = 1 if (user.get("last_daily_time", 0) and (now - user["last_daily_time"]) > 172800) else (user.get("streak", 0) % 7) + 1
        bonus = STREAK_REWARDS[next_day]
        users_col.update_one(
            {"_id": uid},
            {"$inc": {"balance": bonus, "total_earned": bonus}, "$set": {"last_daily_time": now, "streak": next_day}},
        )
        try:
            bot.send_message(uid, f"🔥 **Day {next_day}/7 Streak Claimed!** +{bonus} coins added.", parse_mode="Markdown")
        except Exception:
            pass
        return jsonify({"ok": True, "reward": bonus, "message": f"Day {next_day} bonus +{bonus} coins!"}), 200

    return jsonify({"error": "Invalid mode"}), 400


# ================= FLASK WEBHOOK & ADMIN API =================
def auth_ok():
    if not ADMIN_SECRET:
        return False
    secret = request.args.get("secret") or (request.json or {}).get("secret")
    return secret == ADMIN_SECRET


@app.route("/", methods=["GET"])
def index():
    return "Bot v5 Running!", 200


@app.route(f"/{BOT_TOKEN}", methods=["POST"])
def webhook():
    update = telebot.types.Update.de_json(request.get_data().decode("UTF-8"))
    bot.process_new_updates([update])
    return "", 200


@app.route("/api/admin/exchanges", methods=["GET"])
def admin_exchanges():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    rows = list(exchanges_col.find({"status": {"$in": ["pending", "payout_pending"]}}))
    for r in rows:
        r["_id"] = str(r["_id"])
    return jsonify(rows), 200


@app.route("/api/admin/exchange_action", methods=["POST"])
def admin_exchange_action():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    d = request.json or {}
    if not ObjectId.is_valid(str(d.get("id", ""))):
        return jsonify({"error": "Invalid id"}), 400
    doc = exchanges_col.find_one({"_id": ObjectId(d["id"])})
    if not doc:
        return jsonify({"error": "Not found"}), 404

    if doc["status"] == "pending":
        if d.get("action") == "approve":
            exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": "approved"}})
            users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"pending_inr": -doc["inr"], "approved_inr": doc["inr"]}})
            try:
                bot.send_message(doc["user_id"], f"✅ **Exchange Approved!**\n**₹{doc['inr']:.2f}** is now unlocked in your Wallet.", parse_mode="Markdown")
            except Exception:
                pass
        else:
            exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": "rejected"}})
            users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"pending_inr": -doc["inr"], "balance": doc["coins"]}})
            try:
                bot.send_message(doc["user_id"], f"❌ Exchange rejected. **{doc['coins']} coins** returned to your wallet.", parse_mode="Markdown")
            except Exception:
                pass
    elif doc["status"] == "payout_pending":
        status = "paid" if d.get("action") == "approve" else "payout_rejected"
        exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": status}})
        if status == "payout_rejected":
            users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"approved_inr": doc["inr"]}})
            msg = f"❌ Payout of ₹{doc['inr']:.2f} rejected & refunded to Wallet."
        else:
            msg = f"🎉 **Payout Sent!** ₹{doc['inr']:.2f} processed via {doc.get('method')}."
        try:
            bot.send_message(doc["user_id"], msg, parse_mode="Markdown")
        except Exception:
            pass

    return jsonify({"ok": True}), 200


def configure_webhook():
    if WEBHOOK_URL:
        try:
            bot.remove_webhook()
            bot.set_webhook(url=f"{WEBHOOK_URL}/{BOT_TOKEN}")
        except Exception:
            pass


configure_webhook()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
