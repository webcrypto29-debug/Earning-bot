import os
import time
import uuid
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
AD_GAP_TIMER_SEC = 10            # 10s verification timer AFTER returning from ad
MIN_AD_DWELL_SEC = 12            # Minimum seconds user must stay on external ad
ADS_PER_SLOT_PER_HOUR = 5        # 5 chances per slot per user per hour

# Referral verification (EITHER condition unlocks verified referral)
REF_VERIFY_MININGS = 2           # At least 2 completed mining cycles
REF_VERIFY_ADS = 10              # OR at least 10 watched ads
REF_VERIFY_REQUIRE_BOTH = False  # False = OR, True = AND

COIN_TO_INR_RATE = 100           # 100 coins = ₹1 (1000 coins = ₹10)

AD_SLOTS = [
    {"id": "slot_1", "title": "Slot 1 (+50 Coins)", "reward": 50, "ad_url": "https://example.com/ad1"},
    {"id": "slot_2", "title": "Slot 2 (+25 Coins)", "reward": 25, "ad_url": "https://example.com/ad2"},
    {"id": "slot_3", "title": "Slot 3 (+15 Coins)", "reward": 15, "ad_url": "https://example.com/ad3"},
]

MINING_AD_URLS = [
    "https://example.com/mining-ad-1",
    "https://example.com/mining-ad-2",
]

STREAK_REWARDS = {
    1: 20, 2: 30, 3: 45, 4: 60, 5: 80, 6: 110, 7: 200,
}

DEFAULT_SETTINGS = {
    "_id": "global",
    "refer_reward": 150,
    "mining_reward": 30,
    "min_exchange_coins": 1000,
    "max_ads_per_hour": 15,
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
ad_sessions_col = db["ad_sessions"]

pending_flows = {}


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
        safe_ref = referred_by if (referred_by and referred_by != user_id) else None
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
            "pending_refers_count": 0,
            "completed_minings_count": 0,
            "completed_tasks_count": 0,
            "ads_watched_total": 0,
            "ad_slot_counts": {},
            "ad_slot_resets": {},
            "mining_active": False,
            "mining_started_at": 0,
            "mining_ends_at": 0,
            "mining_ads_done": 0,
            "mining_ads_unlocked_until": 0,
            "last_daily_time": 0,
            "streak": 0,
            "referred_by": safe_ref,
            "refer_paid": False,
            "banned": False,
            "joined_at": datetime.utcnow().isoformat(),
        }
        users_col.insert_one(user)
        if safe_ref and users_col.find_one({"_id": safe_ref}):
            users_col.update_one({"_id": safe_ref}, {"$inc": {"pending_refers_count": 1}})
    elif not user.get("ref_code"):
        users_col.update_one({"_id": user_id}, {"$set": {"ref_code": ref_code}})
        user["ref_code"] = ref_code
    return user


def referral_condition_query():
    mine_ok = {"completed_minings_count": {"$gte": REF_VERIFY_MININGS}}
    ads_ok = {"ads_watched_total": {"$gte": REF_VERIFY_ADS}}
    return {"$and": [mine_ok, ads_ok]} if REF_VERIFY_REQUIRE_BOTH else {"$or": [mine_ok, ads_ok]}


def try_verify_referral(uid: int, cfg: dict):
    fresh = users_col.find_one({"_id": uid})
    if not fresh or fresh.get("refer_paid"):
        return
    referrer_id = fresh.get("referred_by")
    if not referrer_id or referrer_id == uid:
        return

    mine_done = int(fresh.get("completed_minings_count", 0) or 0)
    ads_done = int(fresh.get("ads_watched_total", 0) or 0)
    cond_met = (
        (mine_done >= REF_VERIFY_MININGS and ads_done >= REF_VERIFY_ADS)
        if REF_VERIFY_REQUIRE_BOTH
        else (mine_done >= REF_VERIFY_MININGS or ads_done >= REF_VERIFY_ADS)
    )
    if not cond_met:
        return

    claimed = users_col.find_one_and_update(
        {"_id": uid, "refer_paid": False, **referral_condition_query()},
        {"$set": {"refer_paid": True}},
    )
    if not claimed:
        return

    rb = int(cfg["refer_reward"])
    users_col.update_one(
        {"_id": referrer_id},
        {"$inc": {"balance": rb, "total_earned": rb, "refers_count": 1, "pending_refers_count": -1}},
    )
    try:
        bot.send_message(
            referrer_id,
            f"🎉 **Verified Referral!** Your friend completed the mining/ad goal. **+{rb} coins** added!",
            parse_mode="Markdown",
        )
    except Exception:
        pass


def get_slot_quota(user: dict, slot_id: str, now: float):
    counts = dict(user.get("ad_slot_counts") or {})
    resets = dict(user.get("ad_slot_resets") or {})
    reset_at = float(resets.get(slot_id, 0) or 0)
    used = int(counts.get(slot_id, 0) or 0)

    if reset_at <= now:
        used = 0
        reset_at = now + 3600
        counts[slot_id] = 0
        resets[slot_id] = reset_at
        users_col.update_one(
            {"_id": user["_id"]},
            {"$set": {f"ad_slot_counts.{slot_id}": 0, f"ad_slot_resets.{slot_id}": reset_at}},
        )
    remaining = max(0, ADS_PER_SLOT_PER_HOUR - used)
    return used, remaining, reset_at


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
        kb.add(InlineKeyboardButton("📺 Watch Required Ad", web_app=WebAppInfo(url=webapp_url(uid, "mine_gate"))))
        kb.add(InlineKeyboardButton("⚡ Start Mining", callback_data="mine_start"))

    kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
    return text, kb


def home_text(name: str, user: dict) -> str:
    return (
        f"Hello **{name}**! 👋\n\n"
        f"Welcome to your personal reward hub.\n\n"
        f"⛏️ **Mining:** 1-hour in-bot cycle with live status bar.\n"
        f"📺 **Watch Ads:** 5 chances per slot every hour (per user).\n"
        f"🎯 **Tasks:** Complete partner campaigns for bonuses.\n"
        f"📅 **Daily Streak:** Day 1 → Day 7 cycle, then auto-reset.\n"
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


def get_next_streak_day(user: dict, now: float) -> int:
    last_t = float(user.get("last_daily_time", 0) or 0)
    cur = int(user.get("streak", 0) or 0)
    if last_t == 0:
        return 1
    if (now - last_t) > 172800:
        return 1
    if cur >= 7:
        return 1
    return cur + 1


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
    pending_flows.pop(uid, None)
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
        pending_flows.pop(uid, None)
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
            kb.add(InlineKeyboardButton("📺 Watch Required Ad", web_app=WebAppInfo(url=webapp_url(uid, "mine_gate"))))
            kb.add(InlineKeyboardButton("🔙 Back", callback_data="mine_hub"))
            bot.answer_callback_query(call.id, "Ad required! Please watch the required ads first before starting mining.", show_alert=True)
            bot.edit_message_text(
                "🔒 **Ad Required to Start Mining**\n\nPlease watch the required ads first before starting mining.",
                cid, mid, parse_mode="Markdown", reply_markup=kb,
            )
            return
        ends_at = now + MINING_DURATION_SEC
        users_col.update_one(
            {"_id": uid},
            {"$set": {"mining_active": True, "mining_started_at": now, "mining_ends_at": ends_at, "mining_ads_done": 0, "mining_ads_unlocked_until": 0}},
        )
        user.update({"mining_active": True, "mining_started_at": now, "mining_ends_at": ends_at, "mining_ads_done": 0, "mining_ads_unlocked_until": 0})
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
            {
                "$inc": {"balance": reward, "total_earned": reward, "completed_minings_count": 1},
                "$set": {"mining_active": False, "mining_started_at": 0, "mining_ends_at": 0},
            },
        )
        if res.modified_count == 0:
            bot.answer_callback_query(call.id, "Already claimed.", show_alert=True)
            return
        try_verify_referral(uid, cfg)
        user.update({"mining_active": False, "mining_started_at": 0, "mining_ends_at": 0})
        bot.answer_callback_query(call.id, f"✅ +{reward} coins claimed!", show_alert=True)
        text, kb = build_mining_screen(uid, user, reward, now)
        bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "ads_hub":
        kb = InlineKeyboardMarkup()
        lines = [
            "📺 **Watch Ads (Per-User Hourly Slots)**\n",
            "Each slot gives **5 chances per hour** for your account only. "
            f"Stay on the ad for at least **{MIN_AD_DWELL_SEC}s**, then wait **{AD_GAP_TIMER_SEC}s** after returning.\n",
        ]
        for slot in AD_SLOTS:
            used, rem, reset_at = get_slot_quota(user, slot["id"], now)
            lines.append(f"• **{slot['title']}** — `{rem}/{ADS_PER_SLOT_PER_HOUR}` left (resets in {format_duration(reset_at - now)})")
            if rem > 0:
                kb.add(
                    InlineKeyboardButton(
                        f"▶️ {slot['title']} ({rem}/{ADS_PER_SLOT_PER_HOUR})",
                        web_app=WebAppInfo(url=webapp_url(uid, "ad", f"slot={slot['id']}")),
                    )
                )
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        bot.edit_message_text("\n".join(lines), cid, mid, parse_mode="Markdown", reply_markup=kb)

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
        if not ObjectId.is_valid(tid) or task_claims_col.find_one({"user_id": uid, "task_id": tid}):
            bot.answer_callback_query(call.id, "Already claimed or invalid.", show_alert=True)
            return
        task = tasks_col.find_one({"_id": ObjectId(tid), "active": True})
        if not task:
            bot.answer_callback_query(call.id, "Task inactive.", show_alert=True)
            return
        task_claims_col.insert_one({"user_id": uid, "task_id": tid, "claimed_at": datetime.utcnow().isoformat()})
        users_col.update_one(
            {"_id": uid},
            {"$inc": {"balance": task["reward"], "total_earned": task["reward"], "completed_tasks_count": 1}},
        )
        bot.answer_callback_query(call.id, f"✅ +{task['reward']} coins added!", show_alert=True)
        bot.edit_message_text(f"✅ Task **'{task['title']}'** completed! **+{task['reward']} coins**.", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

    elif data == "daily_hub":
        can = (now - float(user.get("last_daily_time", 0) or 0)) >= 86400
        next_day = get_next_streak_day(user, now)
        next_reward = STREAK_REWARDS[next_day]
        chart = "\n".join([f"Day {d}: **{STREAK_REWARDS[d]} coins**" for d in range(1, 8)])
        kb = InlineKeyboardMarkup()
        if can:
            kb.add(
                InlineKeyboardButton(
                    f"🎁 Claim {next_reward} Coins (Day {next_day}/7)",
                    web_app=WebAppInfo(url=webapp_url(uid, "daily")),
                )
            )
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        status = f"🟢 Ready: **Claim {next_reward} Coins** (Day {next_day}/7)" if can else "⏳ Already claimed today. After Day 7, your streak resets automatically."
        bot.edit_message_text(f"📅 **Daily Streak**\n{status}\n\n{chart}", cid, mid, parse_mode="Markdown", reply_markup=kb)

    elif data == "refer_hub":
        uname = bot.get_me().username
        link = f"https://t.me/{uname}?start={user['ref_code']}"
        rule_text = (
            f"complete **{REF_VERIFY_MININGS} minings AND watch {REF_VERIFY_ADS} ads**"
            if REF_VERIFY_REQUIRE_BOTH
            else f"complete **{REF_VERIFY_MININGS} mining cycles OR watch {REF_VERIFY_ADS} ads**"
        )
        bot.edit_message_text(
            f"👥 **Refer & Earn**\n\n"
            f"Your Code: `{user['ref_code']}`\n"
            f"Invite Link:\n`{link}`\n\n"
            f"• Bonus: **+{cfg['refer_reward']} coins** per verified friend\n"
            f"• How to verify: Your friend must {rule_text}\n"
            f"• Verified Referrals: **{user.get('refers_count', 0)}**\n"
            f"• Waiting (Not Yet Active): **{user.get('pending_refers_count', 0)}**",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
        )

    elif data == "wallet_hub":
        pending_flows.pop(uid, None)
        est_inr = user["balance"] / COIN_TO_INR_RATE
        min_coins = cfg["min_exchange_coins"]
        min_inr = min_coins / COIN_TO_INR_RATE
        kb = InlineKeyboardMarkup()
        kb.add(InlineKeyboardButton("🔄 Exchange", callback_data="exchange_start"))
        kb.add(InlineKeyboardButton("💸 Withdraw", callback_data="withdraw_menu"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        bot.edit_message_text(
            f"💰 **Wallet & Exchange**\n\n"
            f"• Rate: **100 coins = ₹1** (Min Exchange: **{min_coins} coins = ₹{min_inr:.0f}**)\n"
            f"• Coins Balance: **{user['balance']}** (≈ ₹{est_inr:.2f})\n"
            f"• Pending Exchange: **₹{user.get('pending_inr', 0):.2f}**\n"
            f"• Approved Balance: **₹{user.get('approved_inr', 0):.2f}**",
            cid, mid, parse_mode="Markdown", reply_markup=kb,
        )

    elif data == "exchange_start":
        min_coins = cfg["min_exchange_coins"]
        if user["balance"] < min_coins:
            bot.answer_callback_query(call.id, f"Minimum {min_coins} coins required to exchange!", show_alert=True)
            return
        pending_flows[uid] = {"step": "exchange_coins"}
        bot.edit_message_text(
            f"🔄 **Exchange Coins**\n\nAvailable: **{user['balance']} coins**\nMinimum: **{min_coins} coins**\n\nSend how many coins you want to exchange (example: `{min_coins}`):",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
        )

    elif data == "withdraw_menu":
        min_inr = cfg["min_exchange_coins"] / COIN_TO_INR_RATE
        if not is_subscribed(uid):
            kb = InlineKeyboardMarkup()
            for i, ch in enumerate(REQUIRED_CHANNELS, 1):
                kb.add(InlineKeyboardButton(f"📢 Join Channel {i}", url=f"https://t.me/{ch.lstrip('@')}"))
            kb.add(InlineKeyboardButton("🔙 Back", callback_data="wallet_hub"))
            bot.edit_message_text("🔒 Please join our required channel(s) first to unlock withdrawals.", cid, mid, reply_markup=kb)
            return
        if int(user.get("approved_inr", 0)) < int(min_inr):
            bot.answer_callback_query(call.id, f"Threshold not met! You need at least ₹{min_inr:.0f} approved balance.", show_alert=True)
            return
        kb = InlineKeyboardMarkup(row_width=2)
        kb.add(
            InlineKeyboardButton("UPI", callback_data="wd_method:UPI"),
            InlineKeyboardButton("PayPal", callback_data="wd_method:PayPal"),
            InlineKeyboardButton("Crypto", callback_data="wd_method:CRYPTO"),
            InlineKeyboardButton("🔙 Back", callback_data="wallet_hub"),
        )
        bot.edit_message_text(
            f"💸 **Select Withdrawal Method**\n\nApproved Balance: **₹{user['approved_inr']:.2f}**\nWhole rupees only (no paise/decimals). Your details are never saved.",
            cid, mid, parse_mode="Markdown", reply_markup=kb,
        )

    elif data.startswith("wd_method:"):
        min_inr = cfg["min_exchange_coins"] / COIN_TO_INR_RATE
        if not is_subscribed(uid) or int(user.get("approved_inr", 0)) < int(min_inr):
            bot.answer_callback_query(call.id, "Complete the threshold and required channel first.", show_alert=True)
            return
        method = data.split(":", 1)[1]
        pending_flows[uid] = {"step": "wd_address", "method": method}
        bot.edit_message_text(
            f"💸 **{method} Withdrawal**\n\nEnter your **{method}** ID/address (not saved for future withdrawals):",
            cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
        )


@bot.message_handler(func=lambda m: m.from_user and m.from_user.id in pending_flows and not (m.text or "").startswith("/"))
def handle_pending_flow(message):
    uid = message.from_user.id
    flow = pending_flows.get(uid)
    if not flow:
        return
    cfg = get_settings()
    user = get_user(uid)
    text = (message.text or "").strip()

    if flow["step"] == "exchange_coins":
        min_coins = cfg["min_exchange_coins"]
        if not text.isdigit():
            bot.reply_to(message, "❌ Enter a valid whole number of coins.")
            return
        amt = int(text)
        if amt < min_coins or amt > user["balance"]:
            bot.reply_to(message, f"❌ Enter between **{min_coins}** and **{user['balance']}** coins.", parse_mode="Markdown")
            return
        inr_val = round(amt / COIN_TO_INR_RATE, 2)
        res = users_col.update_one(
            {"_id": uid, "balance": {"$gte": amt}},
            {"$inc": {"balance": -amt, "pending_inr": inr_val, "total_exchanged": amt}},
        )
        pending_flows.pop(uid, None)
        if res.modified_count == 0:
            bot.reply_to(message, "❌ Balance changed. Try again.")
            return
        exchanges_col.insert_one({
            "user_id": uid, "ref_code": user["ref_code"], "name": user["name"],
            "coins": amt, "inr": inr_val, "status": "pending", "created_at": datetime.utcnow().isoformat(),
        })
        notify_admin(f"📩 **Exchange Request**\nUser: `{uid}`\nCoins: **{amt}** → ₹{inr_val:.2f}")
        bot.reply_to(message, f"📩 **Exchange Pending!** **{amt} coins → ₹{inr_val:.2f}** sent to admin (24h review).", parse_mode="Markdown")

    elif flow["step"] == "wd_address":
        if len(text) < 4:
            bot.reply_to(message, "❌ Please enter a valid ID/address.")
            return
        pending_flows[uid] = {"step": "wd_amount", "method": flow["method"], "address": text}
        max_whole = int(user.get("approved_inr", 0))
        bot.reply_to(
            message,
            f"💵 Enter amount in **whole rupees only** (Max: **₹{max_whole}**).\nDecimals like `10.75` are not allowed.",
            parse_mode="Markdown",
        )

    elif flow["step"] == "wd_amount":
        if "." in text or "," in text or not text.isdigit():
            bot.reply_to(message, "❌ Decimal/paise values are not allowed. Enter whole rupees only (e.g. `10`).")
            return
        inr_amt = int(text)
        min_inr = int(cfg["min_exchange_coins"] / COIN_TO_INR_RATE)
        if inr_amt < min_inr:
            bot.reply_to(message, f"❌ Minimum withdrawal is **₹{min_inr}**.", parse_mode="Markdown")
            return
        res = users_col.update_one(
            {"_id": uid, "approved_inr": {"$gte": float(inr_amt)}},
            {"$inc": {"approved_inr": -float(inr_amt)}},
        )
        address = flow["address"]
        method = flow["method"]
        pending_flows.pop(uid, None)
        if res.modified_count == 0:
            bot.reply_to(message, "❌ Insufficient approved balance.")
            return
        exchanges_col.insert_one({
            "user_id": uid, "ref_code": user["ref_code"], "name": user["name"],
            "method": method, "address": address, "inr": float(inr_amt),
            "status": "payout_pending", "created_at": datetime.utcnow().isoformat(),
        })
        notify_admin(f"💸 **Withdrawal Pending**\nUser: `{uid}`\nMethod: **{method}**\nAmount: **₹{inr_amt}**\nAddress: `{address}`")
        bot.reply_to(message, f"⏳ **Withdrawal Pending!** **₹{inr_amt}** via **{method}** sent to admin.", parse_mode="Markdown")


# ================= WEB APP (MINING GATE, SLOTS & DAILY) =================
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
    used, rem, reset_at = get_slot_quota(user, slot["id"], now)
    next_day = get_next_streak_day(user, now)
    return jsonify({
        "balance": user["balance"],
        "cooldown": cfg["ad_cooldown_seconds"],
        "ad_gap_seconds": AD_GAP_TIMER_SEC,
        "min_dwell_seconds": MIN_AD_DWELL_SEC,
        "mining_ad_urls": MINING_AD_URLS,
        "slot_id": slot["id"],
        "slot_title": slot["title"],
        "slot_reward": slot["reward"],
        "slot_ad_url": slot["ad_url"],
        "slot_used": used,
        "slot_remaining": rem,
        "slot_limit": ADS_PER_SLOT_PER_HOUR,
        "slot_reset_in": max(0, int(reset_at - now)),
        "streak_day": next_day,
        "streak_reward": STREAK_REWARDS[next_day],
        "server_time": now,
    }), 200


@app.route("/api/app/ad_start", methods=["POST"])
def api_app_ad_start():
    d = request.json or {}
    uid = int(d.get("uid", 0))
    mode = d.get("mode", "ad")
    slot_id = d.get("slot", "slot_1")
    if not uid:
        return jsonify({"error": "Missing uid"}), 400
    now = time.time()
    session_id = str(uuid.uuid4())
    ad_sessions_col.insert_one({
        "_id": session_id,
        "uid": uid,
        "mode": mode,
        "slot": slot_id,
        "started_at": now,
        "used": False,
    })
    return jsonify({"ok": True, "session_id": session_id, "started_at": now}), 200


@app.route("/api/app/complete", methods=["POST"])
def api_app_complete():
    d = request.json or {}
    uid = int(d.get("uid", 0))
    mode = d.get("mode", "")
    slot_id = d.get("slot", "slot_1")
    session_id = str(d.get("session_id", "") or "")
    if not uid:
        return jsonify({"error": "Missing uid"}), 400

    user = get_user(uid)
    cfg = get_settings()
    now = time.time()

    sess = ad_sessions_col.find_one({"_id": session_id, "uid": uid, "used": False})
    if not sess:
        return jsonify({"error": "Invalid or expired ad session"}), 400
    required_elapsed = MIN_AD_DWELL_SEC + AD_GAP_TIMER_SEC
    if (now - float(sess.get("started_at", 0))) < required_elapsed:
        return jsonify({"error": "Ad was closed too early. Watch the full ad first."}), 400
    consumed = ad_sessions_col.find_one_and_update(
        {"_id": session_id, "uid": uid, "used": False},
        {"$set": {"used": True, "completed_at": now}},
    )
    if not consumed:
        return jsonify({"error": "Ad session already used"}), 400

    if mode == "mine_gate":
        users_col.update_one(
            {"_id": uid},
            {"$set": {"mining_ads_done": REQUIRED_MINING_ADS, "mining_ads_unlocked_until": now + MINING_AD_WINDOW_SEC}},
        )
        return jsonify({"ok": True, "message": "Mining unlocked for 1 hour!"}), 200

    if mode == "ad":
        slot = next((s for s in AD_SLOTS if s["id"] == slot_id), AD_SLOTS[0])
        used, rem, reset_at = get_slot_quota(user, slot["id"], now)
        if rem <= 0:
            return jsonify({"error": f"Hourly limit reached ({ADS_PER_SLOT_PER_HOUR}/{ADS_PER_SLOT_PER_HOUR})"}), 400
        new_used = used + 1
        new_rem = max(0, ADS_PER_SLOT_PER_HOUR - new_used)
        users_col.update_one(
            {"_id": uid},
            {
                "$inc": {"balance": slot["reward"], "total_earned": slot["reward"], "ads_watched_total": 1},
                "$set": {f"ad_slot_counts.{slot['id']}": new_used, f"ad_slot_resets.{slot['id']}": reset_at},
            },
        )
        try_verify_referral(uid, cfg)
        return jsonify({
            "ok": True,
            "reward": slot["reward"],
            "remaining": new_rem,
            "limit": ADS_PER_SLOT_PER_HOUR,
            "message": f"+{slot['reward']} coins credited! ({new_rem}/{ADS_PER_SLOT_PER_HOUR} left)",
        }), 200

    if mode == "daily":
        if (now - float(user.get("last_daily_time", 0) or 0)) < 86400:
            return jsonify({"error": "Already claimed today"}), 400
        day_num = get_next_streak_day(user, now)
        bonus = STREAK_REWARDS[day_num]
        users_col.update_one(
            {"_id": uid},
            {"$inc": {"balance": bonus, "total_earned": bonus}, "$set": {"last_daily_time": now, "streak": day_num}},
        )
        return jsonify({"ok": True, "reward": bonus, "message": f"Day {day_num}/7: +{bonus} coins credited!"}), 200

    return jsonify({"error": "Invalid mode"}), 400


# ================= FLASK WEBHOOK & ADMIN API =================
def auth_ok():
    secret = request.args.get("secret") or (request.json or {}).get("secret")
    return secret == ADMIN_SECRET


@app.route("/", methods=["GET"])
def index():
    return "Bot v9 Running!", 200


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
                bot.send_message(doc["user_id"], f"✅ **Exchange Approved!** ₹{doc['inr']:.2f} unlocked in Wallet.", parse_mode="Markdown")
            except Exception:
                pass
        else:
            exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": "rejected"}})
            users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"pending_inr": -doc["inr"], "balance": doc["coins"]}})
            try:
                bot.send_message(doc["user_id"], f"❌ Exchange rejected. {doc['coins']} coins refunded.", parse_mode="Markdown")
            except Exception:
                pass
    elif doc["status"] == "payout_pending":
        status = "paid" if d.get("action") == "approve" else "payout_rejected"
        exchanges_col.update_one({"_id": doc["_id"]}, {"$set": {"status": status}})
        if status == "payout_rejected":
            users_col.update_one({"_id": doc["user_id"]}, {"$inc": {"approved_inr": doc["inr"]}})
            msg = f"❌ Payout of ₹{doc['inr']:.0f} rejected & refunded."
        else:
            msg = f"🎉 **Payout Sent!** ₹{doc['inr']:.0f} via {doc.get('method')}."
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
