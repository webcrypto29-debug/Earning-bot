import os
import time
import uuid
import hmac
import hashlib
from urllib.parse import urlencode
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
HUB_SIGN_SECRET = os.environ.get("HUB_SIGN_SECRET", ADMIN_SECRET)
WEBHOOK_URL = os.environ.get("RENDER_EXTERNAL_URL", "https://earning-bot-0xv1.onrender.com").rstrip("/")
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
ADMIN_USER_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_USER_IDS", ADMIN_CHAT_ID or "").split(",")
    if x.strip().isdigit()
}

BLOGGER_HUB_URL = os.environ.get(
    "BLOGGER_HUB_URL",
    "https://myadimpanel.blogspot.com/p/bot-admin-panel-load-pending-async.html",
).rstrip("/")

ALLOWED_ORIGINS = [
    "https://myadimpanel.blogspot.com",
    "https://www.blogger.com",
]

REQUIRED_CHANNELS = [
    # "@YourChannelUsername1",
]

TASK_DEFAULT_STAY_SEC = 25

DEFAULT_AD_SLOTS = [
    {"id": "slot_1", "title": "Slot 1", "reward": 50, "ad_url": "https://monetag.com/zone/12534890", "enabled": True},
    {"id": "slot_2", "title": "Slot 2", "reward": 25, "ad_url": "https://example.com/ad2", "enabled": False},
    {"id": "slot_3", "title": "Slot 3", "reward": 15, "ad_url": "https://example.com/ad3", "enabled": False},
]

DEFAULT_STREAK_REWARDS = {
    "1": 20, "2": 30, "3": 45, "4": 60, "5": 80, "6": 110, "7": 200,
}

DEFAULT_SETTINGS = {
    "_id": "global",
    "refer_reward": 150,
    "ref_verify_minings": 2,
    "ref_verify_ads": 10,
    "ref_verify_require_both": False,
    "mining_reward": 30,
    "mining_hours": 24,
    "mining_ads_enabled": True,
    "required_mining_ads": 2,
    "mining_ad_window_sec": 3600,
    "ad_gap_timer_sec": 10,
    "min_ad_dwell_sec": 12,
    "ads_per_slot_per_hour": 5,
    "monetag_zone_id": "12534890",
    "daily_ad_url": "https://monetag.com/zone/12534890",
    "mining_ad_urls": [
        "https://example.com/mining-ad-1",
        "https://example.com/mining-ad-2",
    ],
    "ad_slots": DEFAULT_AD_SLOTS,
    "streak_rewards": DEFAULT_STREAK_REWARDS,
    "required_channels": [],
    "coin_to_inr_rate": 100,
    "min_exchange_coins": 1000,
    "min_withdraw_inr": 10,
    "ad_cooldown_seconds": 10,
    "maintenance": False,
}
# =================================================

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)
app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": ALLOWED_ORIGINS}})

client = MongoClient(MONGO_URI, maxPoolSize=10)
db = client["telegram_earn_bot"]
users_col = db["users"]
tasks_col = db["tasks"]
task_claims_col = db["task_claims"]
task_starts_col = db["task_starts"]
exchanges_col = db["exchanges"]
settings_col = db["settings"]
ad_sessions_col = db["ad_sessions"]
logs_col = db["activity_logs"]

pending_flows = {}


def is_valid_http_url(raw_url: str) -> bool:
    u = (raw_url or "").strip()
    return u.startswith(("https://", "http://")) and " " not in u


def escape_md(text: str) -> str:
    return str(text or "").replace("*", "").replace("_", "").replace("`", "").replace("[", "")


def extract_tg_username(raw_url: str):
    u = (raw_url or "").strip()
    if "t.me/" not in u or "/c/" in u or "/+" in u or "joinchat" in u:
        return None
    handle = u.split("t.me/", 1)[1].split("?", 1)[0].strip("/").split("/")[0]
    return f"@{handle}" if handle else None


def normalize_task_type(task: dict) -> str:
    t_type = str(task.get("task_type", "")).strip().lower()
    if t_type in ("channel", "website"):
        return t_type
    return "channel" if extract_tg_username(task.get("url", "")) else "website"


def normalize_ad_slots(raw_slots) -> list:
    normalized = []
    if isinstance(raw_slots, list):
        for i, s in enumerate(raw_slots[:6], 1):
            if isinstance(s, dict):
                normalized.append({
                    "id": str(s.get("id") or f"slot_{i}"),
                    "title": str(s.get("title") or f"Slot {i}"),
                    "reward": max(0, int(s.get("reward", 0) or 0)),
                    "ad_url": str(s.get("ad_url") or "https://example.com/ad"),
                    "enabled": bool(s.get("enabled", True)),
                })
    return normalized or [dict(x) for x in DEFAULT_AD_SLOTS]


def log_activity(uid: int, kind: str, detail: str, coins: int = 0, meta: dict | None = None):
    u = users_col.find_one({"_id": uid}, {"name": 1, "username": 1}) or {}
    logs_col.insert_one({
        "user_id": uid,
        "name": u.get("name", "User"),
        "username": u.get("username", ""),
        "kind": kind,
        "detail": detail,
        "coins": int(coins),
        "meta": meta or {},
        "ts": time.time(),
        "created_at": datetime.utcnow().isoformat(),
    })


def touch_user(uid: int, name: str = "", username: str | None = None):
    upd = {"$set": {"last_seen_at": time.time()}}
    if name:
        upd["$set"]["name"] = name
    if username is not None:
        upd["$set"]["username"] = username
    users_col.update_one({"_id": uid}, upd)


def get_settings():
    doc = settings_col.find_one({"_id": "global"})
    if not doc:
        settings_col.insert_one(DEFAULT_SETTINGS.copy())
        return DEFAULT_SETTINGS.copy()
    merged = {**DEFAULT_SETTINGS, **doc}
    merged["mining_ads_enabled"] = bool(doc.get("mining_ads_enabled", True))
    merged["monetag_zone_id"] = str(doc.get("monetag_zone_id") or "12534890").strip()
    merged["daily_ad_url"] = str(doc.get("daily_ad_url") or "https://monetag.com/zone/12534890").strip()
    merged["ad_slots"] = normalize_ad_slots(merged.get("ad_slots"))
    sr = dict(DEFAULT_STREAK_REWARDS)
    if isinstance(doc.get("streak_rewards"), dict):
        for k, v in doc["streak_rewards"].items():
            sr[str(k)] = int(v)
    merged["streak_rewards"] = sr
    ch = merged.get("required_channels")
    merged["required_channels"] = [str(c).strip() for c in ch if str(c).strip()][:2] if isinstance(ch, list) else []
    return merged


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


def is_bot_admin(user_id: int) -> bool:
    return user_id in ADMIN_USER_IDS


def sign_hub_params(uid: int, mode: str, slot: str = "slot_1", ttl_sec: int = 900) -> dict:
    exp = int(time.time()) + ttl_sec
    payload = f"{uid}:{mode}:{slot}:{exp}".encode()
    sig = hmac.new(HUB_SIGN_SECRET.encode(), payload, hashlib.sha256).hexdigest()
    return {"uid": uid, "mode": mode, "slot": slot, "exp": exp, "sig": sig}


def verify_hub_params(uid: int, mode: str, slot: str, exp: int, sig: str) -> bool:
    if not uid or not sig or exp < int(time.time()):
        return False
    payload = f"{uid}:{mode}:{slot}:{exp}".encode()
    expected = hmac.new(HUB_SIGN_SECRET.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def webapp_url(uid: int, mode: str, extra: str = "") -> str:
    slot = "slot_1"
    if "slot=" in extra:
        slot = extra.split("slot=", 1)[1].split("&", 1)[0]
    params = sign_hub_params(uid, mode, slot=slot)
    return f"{BLOGGER_HUB_URL}?{urlencode(params)}"


def make_task_track_url(uid: int, tid: str) -> str:
    exp = int(time.time()) + 900
    payload = f"task:{uid}:{tid}:{exp}".encode()
    sig = hmac.new(HUB_SIGN_SECRET.encode(), payload, hashlib.sha256).hexdigest()[:24]
    return f"{WEBHOOK_URL}/t?uid={uid}&tid={tid}&exp={exp}&sig={sig}"


def get_user(user_id, name="", username="", referred_by=None):
    user = users_col.find_one({"_id": user_id})
    ref_code = generate_ref_code(user_id)
    now = time.time()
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
            "last_seen_at": now,
            "joined_at": datetime.utcnow().isoformat(),
        }
        users_col.insert_one(user)
        if safe_ref and users_col.find_one({"_id": safe_ref}):
            users_col.update_one({"_id": safe_ref}, {"$inc": {"pending_refers_count": 1}})
    else:
        upd = {"last_seen_at": now}
        if not user.get("ref_code"):
            upd["ref_code"] = ref_code
            user["ref_code"] = ref_code
        if name:
            upd["name"] = name
            user["name"] = name
        if username:
            upd["username"] = username
            user["username"] = username
        users_col.update_one({"_id": user_id}, {"$set": upd})
    return user


def try_verify_referral(uid: int, cfg: dict):
    fresh = users_col.find_one({"_id": uid})
    if not fresh or fresh.get("refer_paid"):
        return
    referrer_id = fresh.get("referred_by")
    if not referrer_id or referrer_id == uid:
        return

    req_mine = int(cfg.get("ref_verify_minings", 2) or 2)
    req_ads = int(cfg.get("ref_verify_ads", 10) or 10)
    both = bool(cfg.get("ref_verify_require_both", False))

    mine_done = int(fresh.get("completed_minings_count", 0) or 0)
    ads_done = int(fresh.get("ads_watched_total", 0) or 0)
    cond_met = (mine_done >= req_mine and ads_done >= req_ads) if both else (mine_done >= req_mine or ads_done >= req_ads)
    if not cond_met:
        return

    q_mine = {"completed_minings_count": {"$gte": req_mine}}
    q_ads = {"ads_watched_total": {"$gte": req_ads}}
    cond_query = {"$and": [q_mine, q_ads]} if both else {"$or": [q_mine, q_ads]}

    claimed = users_col.find_one_and_update(
        {"_id": uid, "refer_paid": False, **cond_query},
        {"$set": {"refer_paid": True}},
    )
    if not claimed:
        return

    rb = int(cfg["refer_reward"])
    users_col.update_one(
        {"_id": referrer_id},
        {"$inc": {"balance": rb, "total_earned": rb, "refers_count": 1, "pending_refers_count": -1}},
    )
    log_activity(referrer_id, "referral", f"Verified referral from {uid}", coins=rb)
    try:
        bot.send_message(referrer_id, f"🎉 **Verified Referral!** **+{rb} coins** added!", parse_mode="Markdown")
    except Exception:
        pass


def get_slot_quota(user: dict, slot_id: str, cfg: dict, now: float):
    limit_hr = int(cfg.get("ads_per_slot_per_hour", 5) or 5)
    counts = dict(user.get("ad_slot_counts") or {})
    resets = dict(user.get("ad_slot_resets") or {})
    reset_at = float(resets.get(slot_id, 0) or 0)
    used = int(counts.get(slot_id, 0) or 0)
    if reset_at <= now:
        used = 0
        reset_at = now + 3600
        users_col.update_one(
            {"_id": user["_id"]},
            {"$set": {f"ad_slot_counts.{slot_id}": 0, f"ad_slot_resets.{slot_id}": reset_at}},
        )
    return used, max(0, limit_hr - used), reset_at, limit_hr


def is_subscribed_dynamic(user_id: int, cfg: dict):
    channels = cfg.get("required_channels") or [str(c).strip() for c in REQUIRED_CHANNELS if str(c).strip()][:2]
    if not channels:
        return True, []
    missing = []
    for ch in channels[:2]:
        handle = ch if ch.startswith("@") else f"@{ch}"
        try:
            member = bot.get_chat_member(handle, user_id)
            if member.status not in ["member", "administrator", "creator"]:
                missing.append(handle)
        except Exception:
            missing.append(handle)
    return (len(missing) == 0), missing


def has_valid_mining_ads(user: dict, cfg: dict, now: float) -> bool:
    if not bool(cfg.get("mining_ads_enabled", True)):
        return True
    req_ads = int(cfg.get("required_mining_ads", 2) or 2)
    return (
        int(user.get("mining_ads_done", 0) or 0) >= req_ads
        and float(user.get("mining_ads_unlocked_until", 0) or 0) > now
    )


def build_mining_screen(uid: int, user: dict, cfg: dict, now: float):
    reward = int(cfg["mining_reward"])
    req_ads = int(cfg.get("required_mining_ads", 2) or 2)
    gap_sec = int(cfg.get("ad_gap_timer_sec", 10) or 10)
    mining_ads_enabled = bool(cfg.get("mining_ads_enabled", True))
    kb = InlineKeyboardMarkup()
    active = bool(user.get("mining_active"))
    started_at = float(user.get("mining_started_at", 0) or 0)
    ends_at = float(user.get("mining_ends_at", 0) or 0)

    if active and now < ends_at:
        total_cycle = max(1.0, ends_at - started_at)
        elapsed = max(0.0, now - started_at)
        remaining = max(0.0, ends_at - now)
        bar = build_progress_bar(elapsed / total_cycle)
        text = (
            f"⛏️ **Mining Active ({int(cfg.get('mining_hours', 24))}h Cycle)**\n\n"
            f"Reward: **+{reward} coins**\n"
            f"Progress: `[{bar}]` **{(elapsed/total_cycle)*100:.0f}%**\n"
            f"Remaining: **{format_duration(remaining)}**"
        )
        kb.add(InlineKeyboardButton("🔄 Refresh Status", callback_data="mine_hub"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        return text, kb

    if active and now >= ends_at:
        bar = build_progress_bar(1.0)
        text = f"⛏️ **Mining Complete!**\n\nReward: **+{reward} coins**\nProgress: `[{bar}]` **100%**"
        kb.add(InlineKeyboardButton(f"🎁 Claim +{reward} Coins", callback_data="mine_claim"))
        kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
        return text, kb

    unlocked = has_valid_mining_ads(user, cfg, now)
    ads_done = int(user.get("mining_ads_done", 0) or 0) if float(user.get("mining_ads_unlocked_until", 0) or 0) > now else 0
    bar = build_progress_bar(ads_done / max(1, req_ads))
    if unlocked:
        gate_label = "Disabled (Direct Start)" if not mining_ads_enabled else f"`[{bar}]` **{req_ads}/{req_ads}**"
        text = f"⛏️ **Mining Rig Ready**\n\nCycle: **{int(cfg.get('mining_hours', 24))}h** • Reward: **+{reward} coins**\nAd Gate: {gate_label}"
        kb.add(InlineKeyboardButton("⚡ Start Mining", callback_data="mine_start"))
    else:
        text = (
            f"⛏️ **Watch Ad to Start Mining**\n\n"
            f"Cycle: **{int(cfg.get('mining_hours', 24))}h** • Reward: **+{reward} coins**\n"
            f"Ad Gate: `[{bar}]` **{ads_done}/{req_ads} ads**\n"
            f"Flow: **Full Ad → {gap_sec}s Timer → Unlock**"
        )
        kb.add(InlineKeyboardButton("📺 Watch Required Ad", web_app=WebAppInfo(url=webapp_url(uid, "mine_gate"))))
        kb.add(InlineKeyboardButton("⚡ Start Mining", callback_data="mine_start"))
    kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
    return text, kb


def home_text(name: str, user: dict, cfg: dict) -> str:
    rate = int(cfg.get("coin_to_inr_rate", 100) or 100)
    return (
        f"Hello **{escape_md(name)}**! 👋\n\n"
        f"⛏️ **Mining:** {int(cfg.get('mining_hours', 24))}h (+{cfg['mining_reward']} coins)\n"
        f"📺 **Watch Ads:** {cfg['ads_per_slot_per_hour']}/hr per slot\n"
        f"🎯 **Tasks:** Channel & Website campaigns\n"
        f"📅 **Daily Streak:** Day 1 → Day 7\n"
        f"👥 **Refer:** `{user['ref_code']}` (+{cfg['refer_reward']} coins)\n"
        f"💰 **Wallet:** {rate} coins = ₹1"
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
    if last_t == 0 or (now - last_t) > 172800 or cur >= 7:
        return 1
    return cur + 1


def render_withdraw_channel_gate(cid: int, mid: int, missing: list):
    kb = InlineKeyboardMarkup()
    for idx, ch in enumerate(missing, 1):
        clean = ch.lstrip("@")
        kb.add(InlineKeyboardButton(f"📢 Join Channel {idx} ({ch})", url=f"https://t.me/{clean}"))
    kb.add(InlineKeyboardButton("✅ I Joined — Verify & Withdraw", callback_data="withdraw_verify_join"))
    kb.add(InlineKeyboardButton("🔙 Back", callback_data="wallet_hub"))
    bot.edit_message_text(
        "🔒 **Channel Join Required Before Withdrawal**\n\n"
        f"Join the required channel(s) below ({len(missing)} left), then tap **Verify & Withdraw**:",
        cid, mid, parse_mode="Markdown", reply_markup=kb,
    )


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
    bot.send_message(message.chat.id, home_text(name, user, cfg), parse_mode="Markdown", reply_markup=main_menu_markup())


@bot.message_handler(commands=["addcoins", "subcoins", "setcoins"])
def cmd_admin_coins(message):
    if not is_bot_admin(message.from_user.id):
        bot.reply_to(message, "⛔ Admin only command.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].lstrip("-").isdigit() or not parts[2].lstrip("-").isdigit():
        bot.reply_to(message, "Usage: `/addcoins <uid> <amt>` | `/subcoins <uid> <amt>` | `/setcoins <uid> <amt>`", parse_mode="Markdown")
        return
    cmd = parts[0].lstrip("/").lower()
    target_uid, amt = int(parts[1]), int(parts[2])
    target = users_col.find_one({"_id": target_uid})
    if not target:
        bot.reply_to(message, f"❌ User `{target_uid}` not found.", parse_mode="Markdown")
        return
    cur = int(target.get("balance", 0))
    if cmd == "addcoins":
        d = abs(amt)
        users_col.update_one({"_id": target_uid}, {"$inc": {"balance": d, "total_earned": d}})
        log_activity(target_uid, "admin_adjust", f"Bot /addcoins by {message.from_user.id}", coins=d)
        bot.reply_to(message, f"✅ Added **+{d}** coins to `{target_uid}`. Balance: **{cur + d}**", parse_mode="Markdown")
    elif cmd == "subcoins":
        d = abs(amt)
        new_bal = max(0, cur - d)
        users_col.update_one({"_id": target_uid}, {"$set": {"balance": new_bal}})
        log_activity(target_uid, "admin_adjust", f"Bot /subcoins by {message.from_user.id}", coins=-(cur - new_bal))
        bot.reply_to(message, f"✅ Deducted **-{cur - new_bal}** from `{target_uid}`. Balance: **{new_bal}**", parse_mode="Markdown")
    else:
        new_bal = max(0, amt)
        users_col.update_one({"_id": target_uid}, {"$set": {"balance": new_bal}})
        log_activity(target_uid, "admin_adjust", f"Bot /setcoins by {message.from_user.id}", coins=new_bal - cur)
        bot.reply_to(message, f"✅ Set `{target_uid}` balance to **{new_bal}**", parse_mode="Markdown")


@bot.callback_query_handler(func=lambda call: True)
def on_callback(call):
    uid = call.from_user.id
    cid = call.message.chat.id
    mid = call.message.message_id
    name = get_display_name(call.from_user)
    data = call.data or ""
    now = time.time()
    answered = False

    def alert(msg: str, show_alert: bool = True):
        nonlocal answered
        if answered:
            return
        answered = True
        try:
            bot.answer_callback_query(call.id, msg, show_alert=show_alert)
        except Exception:
            pass

    try:
        cfg = get_settings()
        user = get_user(uid, name, call.from_user.username or "")
        if user.get("banned"):
            alert("Account suspended.")
            return

        if data == "home":
            pending_flows.pop(uid, None)
            bot.edit_message_text(home_text(name, user, cfg), cid, mid, parse_mode="Markdown", reply_markup=main_menu_markup())
            alert("", show_alert=False)

        elif data == "mine_hub":
            text, kb = build_mining_screen(uid, user, cfg, now)
            bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)
            alert("", show_alert=False)

        elif data == "mine_start":
            if user.get("mining_active") and now < float(user.get("mining_ends_at", 0) or 0):
                alert("Mining is already running!")
                return
            if not has_valid_mining_ads(user, cfg, now):
                kb = InlineKeyboardMarkup()
                kb.add(InlineKeyboardButton("📺 Watch Required Ad", web_app=WebAppInfo(url=webapp_url(uid, "mine_gate"))))
                kb.add(InlineKeyboardButton("🔙 Back", callback_data="mine_hub"))
                alert("Watch the required ads first!")
                bot.edit_message_text("🔒 **Ad Required to Start Mining**", cid, mid, parse_mode="Markdown", reply_markup=kb)
                return
            ends_at = now + int(cfg.get("mining_hours", 24) or 24) * 3600
            users_col.update_one({"_id": uid}, {"$set": {"mining_active": True, "mining_started_at": now, "mining_ends_at": ends_at, "mining_ads_done": 0, "mining_ads_unlocked_until": 0}})
            user.update({"mining_active": True, "mining_started_at": now, "mining_ends_at": ends_at, "mining_ads_done": 0, "mining_ads_unlocked_until": 0})
            alert("⛏️ Mining started!")
            text, kb = build_mining_screen(uid, user, cfg, now)
            bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

        elif data == "mine_claim":
            if not user.get("mining_active") or now < float(user.get("mining_ends_at", 0) or 0):
                alert("Mining timer is not finished yet.")
                return
            reward = int(cfg["mining_reward"])
            res = users_col.update_one(
                {"_id": uid, "mining_active": True, "mining_ends_at": {"$lte": now}},
                {"$inc": {"balance": reward, "total_earned": reward, "completed_minings_count": 1}, "$set": {"mining_active": False, "mining_started_at": 0, "mining_ends_at": 0}},
            )
            if res.modified_count == 0:
                alert("Already claimed.")
                return
            log_activity(uid, "mining", f"Mining cycle claim (+{reward})", coins=reward)
            try_verify_referral(uid, cfg)
            user.update({"mining_active": False, "mining_started_at": 0, "mining_ends_at": 0})
            alert(f"✅ +{reward} coins claimed!")
            text, kb = build_mining_screen(uid, user, cfg, now)
            bot.edit_message_text(text, cid, mid, parse_mode="Markdown", reply_markup=kb)

        elif data == "ads_hub":
            kb = InlineKeyboardMarkup()
            lines = ["📺 **Watch Ads**\n", f"Min stay: **{cfg['min_ad_dwell_sec']}s** • Return: **{cfg['ad_gap_timer_sec']}s**\n"]
            enabled_slots = [s for s in cfg["ad_slots"] if s.get("enabled", True)]
            if not enabled_slots:
                lines.append("No ad slots are active right now.")
            for slot in enabled_slots:
                used, rem, reset_at, limit_hr = get_slot_quota(user, slot["id"], cfg, now)
                label = f"{slot['title']} (+{slot['reward']} Coins)"
                lines.append(f"• **{label}** — `{rem}/{limit_hr}` left ({format_duration(reset_at - now)})")
                if rem > 0:
                    kb.add(InlineKeyboardButton(f"▶️ {label} ({rem}/{limit_hr})", web_app=WebAppInfo(url=webapp_url(uid, "ad", f"slot={slot['id']}"))))
            kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
            bot.edit_message_text("\n".join(lines), cid, mid, parse_mode="Markdown", reply_markup=kb)
            alert("", show_alert=False)

        elif data == "tasks_hub":
            active_tasks = list(tasks_col.find({"active": True}).limit(8))
            claimed_ids = {str(c.get("task_id")) for c in task_claims_col.find({"user_id": uid}, {"task_id": 1})}
            started_map = {
                str(s.get("task_id")): float(s.get("started_at", s.get("opened_at", 0)) or 0)
                for s in task_starts_col.find({"user_id": uid})
            }
            kb = InlineKeyboardMarkup()
            lines = ["🎯 **Active Tasks**\n• Channel tasks: Join & verify\n• Website tasks: Open via tracker & stay till timer ends\n"]
            if not active_tasks:
                lines.append("No active tasks right now.")
            for t in active_tasks:
                tid = str(t["_id"])
                reward = int(t.get("reward", 0) or 0)
                t_type = normalize_task_type(t)
                stay_sec = int(t.get("min_stay_sec", TASK_DEFAULT_STAY_SEC) or TASK_DEFAULT_STAY_SEC)
                safe_title = escape_md(t.get("title", "Task"))

                if tid in claimed_ids:
                    lines.append(f"✅ **{safe_title}** — +{reward} coins")
                    continue

                badge = "📢 Channel" if t_type == "channel" else f"🌐 Visit ({stay_sec}s)"
                lines.append(f"• **{safe_title}** [{badge}] — +{reward} coins")

                raw_url = str(t.get("url", "")).strip()
                if is_valid_http_url(raw_url):
                    btn_url = raw_url if t_type == "channel" else make_task_track_url(uid, tid)
                    kb.add(InlineKeyboardButton(f"🔗 Open {safe_title[:18]}", url=btn_url))

                if t_type == "channel":
                    kb.add(InlineKeyboardButton(f"✅ Verify Join & Claim +{reward}", callback_data=f"task_claim:{tid}"))
                else:
                    started_at = started_map.get(tid, 0.0)
                    if not started_at:
                        kb.add(InlineKeyboardButton("🔄 Refresh After Opening", callback_data="tasks_hub"))
                    else:
                        left = max(0, int(stay_sec - (now - started_at)))
                        label = f"⏳ Stay {left}s More" if left > 0 else f"✅ Claim +{reward}"
                        kb.add(InlineKeyboardButton(label, callback_data=f"task_claim:{tid}"))

            kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
            bot.edit_message_text("\n".join(lines), cid, mid, parse_mode="Markdown", reply_markup=kb)
            alert("", show_alert=False)

        elif data.startswith("task_claim:"):
            tid = data.split(":", 1)[1]
            if not ObjectId.is_valid(tid) or task_claims_col.find_one({"user_id": uid, "task_id": tid}):
                alert("Already claimed or invalid.")
                return
            task = tasks_col.find_one({"_id": ObjectId(tid), "active": True})
            if not task:
                alert("Task inactive.")
                return

            t_type = normalize_task_type(task)
            if t_type == "channel":
                tg_channel = extract_tg_username(task.get("url", ""))
                if not tg_channel:
                    alert("Valid public t.me channel URL required.")
                    return
                try:
                    member = bot.get_chat_member(tg_channel, uid)
                    if member.status not in ["member", "administrator", "creator"]:
                        alert(f"Please join {tg_channel} first!")
                        return
                except Exception:
                    alert("Could not verify membership. Make sure the bot is an admin in the channel.")
                    return
            else:
                stay_sec = int(task.get("min_stay_sec", TASK_DEFAULT_STAY_SEC) or TASK_DEFAULT_STAY_SEC)
                start_doc = task_starts_col.find_one({"user_id": uid, "task_id": tid})
                started_at = float((start_doc or {}).get("started_at", 0) or 0)
                if not started_at:
                    alert("Please open the task link first, then tap Refresh.")
                    return
                elapsed = now - started_at
                if elapsed < stay_sec:
                    alert(f"Criteria not met: stay {int(stay_sec - elapsed)}s more.")
                    return

            reward = int(task.get("reward", 0) or 0)
            task_claims_col.insert_one({
                "user_id": uid, "task_id": tid, "title": task["title"],
                "task_type": t_type, "reward": reward, "claimed_at": datetime.utcnow().isoformat(),
            })
            users_col.update_one({"_id": uid}, {"$inc": {"balance": reward, "total_earned": reward, "completed_tasks_count": 1}})
            log_activity(uid, "task", f"Task verified ({t_type}): {task['title']}", coins=reward, meta={"task_id": tid})
            alert(f"✅ +{reward} coins added!")
            bot.edit_message_text(f"✅ Task **'{escape_md(task['title'])}'** verified! **+{reward} coins**.", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())

        elif data == "daily_hub":
            can = (now - float(user.get("last_daily_time", 0) or 0)) >= 86400
            next_day = get_next_streak_day(user, now)
            sr = cfg["streak_rewards"]
            next_reward = int(sr.get(str(next_day), 20))
            chart = "\n".join([f"Day {d}: **{sr.get(str(d), 20)} coins**" for d in range(1, 8)])
            kb = InlineKeyboardMarkup()
            if can:
                kb.add(InlineKeyboardButton(f"🎁 Claim {next_reward} Coins (Day {next_day}/7)", web_app=WebAppInfo(url=webapp_url(uid, "daily"))))
            kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
            status = f"🟢 Ready: **Day {next_day}/7 (+{next_reward} coins)**" if can else "⏳ Already claimed today."
            bot.edit_message_text(f"📅 **Daily Streak**\n{status}\n\n{chart}", cid, mid, parse_mode="Markdown", reply_markup=kb)
            alert("", show_alert=False)

        elif data == "refer_hub":
            uname = bot.get_me().username
            link = f"https://t.me/{uname}?start={user['ref_code']}"
            joiner = "AND" if cfg.get("ref_verify_require_both") else "OR"
            bot.edit_message_text(
                f"👥 **Refer & Earn**\n\nCode: `{user['ref_code']}`\nLink:\n`{link}`\n\n"
                f"• Bonus: **+{cfg['refer_reward']} coins**\n"
                f"• Verify: **{cfg['ref_verify_minings']} minings {joiner} {cfg['ref_verify_ads']} ads**\n"
                f"• Verified: **{user.get('refers_count', 0)}** • Waiting: **{user.get('pending_refers_count', 0)}**",
                cid, mid, parse_mode="Markdown", reply_markup=back_home_markup(),
            )
            alert("", show_alert=False)

        elif data == "wallet_hub":
            pending_flows.pop(uid, None)
            rate = int(cfg.get("coin_to_inr_rate", 100) or 100)
            est_inr = user["balance"] / rate
            min_coins = int(cfg["min_exchange_coins"])
            min_wd = int(cfg.get("min_withdraw_inr", 10) or 10)
            kb = InlineKeyboardMarkup()
            kb.add(InlineKeyboardButton("🔄 Exchange", callback_data="exchange_start"))
            kb.add(InlineKeyboardButton("💸 Withdraw", callback_data="withdraw_menu"))
            kb.add(InlineKeyboardButton("🔙 Back", callback_data="home"))
            bot.edit_message_text(
                f"💰 **Wallet**\n\nRate: **{rate} coins = ₹1**\nMin Exchange: **{min_coins}** • Min Withdraw: **₹{min_wd}**\n"
                f"Coins: **{user['balance']}** (≈ ₹{est_inr:.2f})\nPending: **₹{user.get('pending_inr', 0):.2f}** • Approved: **₹{user.get('approved_inr', 0):.2f}**",
                cid, mid, parse_mode="Markdown", reply_markup=kb,
            )
            alert("", show_alert=False)

        elif data == "exchange_start":
            min_coins = int(cfg["min_exchange_coins"])
            if user["balance"] < min_coins:
                alert(f"Minimum {min_coins} coins required!")
                return
            pending_flows[uid] = {"step": "exchange_coins"}
            bot.edit_message_text(f"🔄 **Exchange Coins**\nAvailable: **{user['balance']}** • Min: **{min_coins}**\nSend coin amount:", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())
            alert("", show_alert=False)

        elif data in ("withdraw_menu", "withdraw_verify_join"):
            min_wd = int(cfg.get("min_withdraw_inr", 10) or 10)
            ok_sub, missing = is_subscribed_dynamic(uid, cfg)
            if not ok_sub:
                if data == "withdraw_verify_join":
                    alert("Please join all required channels first.")
                render_withdraw_channel_gate(cid, mid, missing)
                return
            if int(user.get("approved_inr", 0)) < min_wd:
                alert(f"Need at least ₹{min_wd} approved balance!")
                return
            kb = InlineKeyboardMarkup(row_width=2)
            kb.add(
                InlineKeyboardButton("UPI", callback_data="wd_method:UPI"),
                InlineKeyboardButton("PayPal", callback_data="wd_method:PayPal"),
                InlineKeyboardButton("Crypto", callback_data="wd_method:CRYPTO"),
                InlineKeyboardButton("🔙 Back", callback_data="wallet_hub"),
            )
            bot.edit_message_text(f"💸 **Select Withdrawal Method**\nApproved: **₹{user['approved_inr']:.2f}** (Whole ₹ only)", cid, mid, parse_mode="Markdown", reply_markup=kb)
            alert("", show_alert=False)

        elif data.startswith("wd_method:"):
            min_wd = int(cfg.get("min_withdraw_inr", 10) or 10)
            ok_sub, missing = is_subscribed_dynamic(uid, cfg)
            if not ok_sub:
                render_withdraw_channel_gate(cid, mid, missing)
                return
            if int(user.get("approved_inr", 0)) < min_wd:
                alert("Threshold not met.")
                return
            method = data.split(":", 1)[1]
            pending_flows[uid] = {"step": "wd_address", "method": method}
            bot.edit_message_text(f"💸 **{method} Withdrawal**\nEnter your **{method}** ID/address:", cid, mid, parse_mode="Markdown", reply_markup=back_home_markup())
            alert("", show_alert=False)

    except Exception as e:
        print(f"[on_callback error] uid={uid} data={data}: {e}")
        alert(f"Error: {str(e)[:120]}")


@bot.message_handler(func=lambda m: m.from_user and m.from_user.id in pending_flows and not (m.text or "").startswith("/"))
def handle_pending_flow(message):
    uid = message.from_user.id
    touch_user(uid, get_display_name(message.from_user), message.from_user.username or "")
    flow = pending_flows.get(uid)
    if not flow:
        return
    cfg = get_settings()
    user = get_user(uid)
    text = (message.text or "").strip()

    if flow["step"] == "exchange_coins":
        min_coins = int(cfg["min_exchange_coins"])
        if not text.isdigit():
            bot.reply_to(message, "❌ Enter a valid whole number.")
            return
        amt = int(text)
        if amt < min_coins or amt > user["balance"]:
            bot.reply_to(message, f"❌ Enter between **{min_coins}** and **{user['balance']}**.", parse_mode="Markdown")
            return
        rate = int(cfg.get("coin_to_inr_rate", 100) or 100)
        inr_val = round(amt / rate, 2)
        res = users_col.update_one({"_id": uid, "balance": {"$gte": amt}}, {"$inc": {"balance": -amt, "pending_inr": inr_val, "total_exchanged": amt}})
        pending_flows.pop(uid, None)
        if res.modified_count == 0:
            bot.reply_to(message, "❌ Balance changed.")
            return
        exchanges_col.insert_one({"user_id": uid, "ref_code": user["ref_code"], "name": user["name"], "username": user.get("username", ""), "coins": amt, "inr": inr_val, "status": "pending", "created_at": datetime.utcnow().isoformat()})
        log_activity(uid, "exchange", f"Exchange request ({amt} coins → ₹{inr_val:.2f})", coins=-amt)
        notify_admin(f"📩 **Exchange Pending**\nUser: `{uid}` • **{amt} coins → ₹{inr_val:.2f}**")
        bot.reply_to(message, f"📩 **Exchange Pending!** {amt} coins → ₹{inr_val:.2f}.", parse_mode="Markdown")

    elif flow["step"] == "wd_address":
        if len(text) < 4:
            bot.reply_to(message, "❌ Enter a valid ID/address.")
            return
        pending_flows[uid] = {"step": "wd_amount", "method": flow["method"], "address": text}
        bot.reply_to(message, f"💵 Enter whole ₹ amount (Max: **₹{int(user.get('approved_inr', 0))}**).", parse_mode="Markdown")

    elif flow["step"] == "wd_amount":
        if "." in text or "," in text or not text.isdigit():
            bot.reply_to(message, "❌ Whole rupees only.")
            return
        inr_amt = int(text)
        min_wd = int(cfg.get("min_withdraw_inr", 10) or 10)
        if inr_amt < min_wd:
            bot.reply_to(message, f"❌ Minimum withdrawal is **₹{min_wd}**.", parse_mode="Markdown")
            return
        res = users_col.update_one({"_id": uid, "approved_inr": {"$gte": float(inr_amt)}}, {"$inc": {"approved_inr": -float(inr_amt)}})
        address, method = flow["address"], flow["method"]
        pending_flows.pop(uid, None)
        if res.modified_count == 0:
            bot.reply_to(message, "❌ Insufficient approved balance.")
            return
        exchanges_col.insert_one({"user_id": uid, "ref_code": user["ref_code"], "name": user["name"], "username": user.get("username", ""), "method": method, "address": address, "inr": float(inr_amt), "status": "payout_pending", "created_at": datetime.utcnow().isoformat()})
        log_activity(uid, "withdraw", f"{method} withdrawal ₹{inr_amt}")
        notify_admin(f"💸 **Withdrawal Pending**\nUser: `{uid}` • **{method}** • **₹{inr_amt}** • `{address}`")
        bot.reply_to(message, f"⏳ **Withdrawal Pending!** ₹{inr_amt} via {method}.", parse_mode="Markdown")


# ================= TASK REDIRECT TRACKER =================
@app.route("/t", methods=["GET"])
def task_redirect_tracker():
    uid = int(request.args.get("uid", 0) or 0)
    tid = str(request.args.get("tid", "") or "")
    exp = int(request.args.get("exp", 0) or 0)
    sig = str(request.args.get("sig", "") or "")

    payload = f"task:{uid}:{tid}:{exp}".encode()
    expected = hmac.new(HUB_SIGN_SECRET.encode(), payload, hashlib.sha256).hexdigest()[:24]
    if not uid or not ObjectId.is_valid(tid) or exp < int(time.time()) or not hmac.compare_digest(expected, sig):
        return "Invalid or expired task link", 403

    task = tasks_col.find_one({"_id": ObjectId(tid), "active": True})
    if not task:
        return "Task not found", 404

    raw_url = str(task.get("url", "")).strip()
    if not is_valid_http_url(raw_url):
        return "Invalid destination URL", 400

    now = time.time()
    task_starts_col.update_one(
        {"user_id": uid, "task_id": tid},
        {"$set": {"started_at": now, "tracked_via": "redirect"}},
        upsert=True,
    )
    log_activity(uid, "task_open", f"Opened task: {task.get('title', 'Task')}", meta={"task_id": tid})
    return "", 302, {"Location": raw_url}


# ================= BLOGGER HUB APIS =================
@app.route("/app", methods=["GET"])
def serve_webapp():
    return send_file("index.html")


@app.route("/api/app/state", methods=["GET"])
def api_app_state():
    uid = int(request.args.get("uid", 0) or 0)
    mode = request.args.get("mode", "ad")
    slot_id = request.args.get("slot", "slot_1")
    exp = int(request.args.get("exp", 0) or 0)
    sig = request.args.get("sig", "")
    if not verify_hub_params(uid, mode, slot_id, exp, sig):
        return jsonify({"error": "Invalid or expired signature"}), 403
    user = get_user(uid)
    cfg = get_settings()
    now = time.time()
    slots = [s for s in cfg["ad_slots"] if s.get("enabled", True)] or cfg["ad_slots"]
    slot = next((s for s in slots if s["id"] == slot_id), slots[0])
    used, rem, reset_at, limit_hr = get_slot_quota(user, slot["id"], cfg, now)
    next_day = get_next_streak_day(user, now)
    return jsonify({
        "balance": user["balance"], "cooldown": cfg["ad_cooldown_seconds"],
        "ad_gap_seconds": cfg["ad_gap_timer_sec"], "min_dwell_seconds": cfg["min_ad_dwell_sec"],
        "mining_ads_enabled": bool(cfg.get("mining_ads_enabled", True)),
        "monetag_zone_id": cfg.get("monetag_zone_id", "12534890"),
        "daily_ad_url": cfg.get("daily_ad_url") or slot["ad_url"],
        "mining_ad_urls": cfg["mining_ad_urls"], "slot_id": slot["id"], "slot_title": slot["title"],
        "slot_reward": slot["reward"], "slot_ad_url": slot["ad_url"], "slot_used": used,
        "slot_remaining": rem, "slot_limit": limit_hr, "slot_reset_in": max(0, int(reset_at - now)),
        "streak_day": next_day, "streak_reward": int(cfg["streak_rewards"].get(str(next_day), 20)),
        "server_time": now,
    }), 200


@app.route("/api/app/ad_start", methods=["POST"])
def api_app_ad_start():
    d = request.json or {}
    uid = int(d.get("uid", 0) or 0)
    mode = d.get("mode", "ad")
    slot_id = d.get("slot", "slot_1")
    exp = int(d.get("exp", 0) or 0)
    sig = str(d.get("sig", "") or "")
    if not verify_hub_params(uid, mode, slot_id, exp, sig):
        return jsonify({"error": "Invalid or expired signature"}), 403
    touch_user(uid)
    now = time.time()
    session_id = str(uuid.uuid4())
    ad_sessions_col.insert_one({"_id": session_id, "uid": uid, "mode": mode, "slot": slot_id, "started_at": now, "used": False})
    return jsonify({"ok": True, "session_id": session_id, "started_at": now}), 200


@app.route("/api/app/complete", methods=["POST"])
def api_app_complete():
    d = request.json or {}
    uid = int(d.get("uid", 0) or 0)
    mode = d.get("mode", "")
    slot_id = d.get("slot", "slot_1")
    exp = int(d.get("exp", 0) or 0)
    sig = str(d.get("sig", "") or "")
    session_id = str(d.get("session_id", "") or "")
    if not verify_hub_params(uid, mode, slot_id, exp, sig):
        return jsonify({"error": "Invalid or expired signature"}), 403
    user = get_user(uid)
    cfg = get_settings()
    now = time.time()
    sess = ad_sessions_col.find_one({"_id": session_id, "uid": uid, "used": False})
    if not sess:
        return jsonify({"error": "Invalid or expired ad session"}), 400
    mining_bypass = (mode == "mine_gate" and not bool(cfg.get("mining_ads_enabled", True)))
    if not mining_bypass and (now - float(sess.get("started_at", 0))) < (int(cfg["min_ad_dwell_sec"]) + int(cfg["ad_gap_timer_sec"])):
        return jsonify({"error": "Ad was closed too early. Watch the full ad first."}), 400
    if not ad_sessions_col.find_one_and_update({"_id": session_id, "uid": uid, "used": False}, {"$set": {"used": True, "completed_at": now}}):
        return jsonify({"error": "Ad session already used"}), 400

    if mode == "mine_gate":
        req_ads = int(cfg.get("required_mining_ads", 2) or 2)
        win = int(cfg.get("mining_ad_window_sec", 3600) or 3600)
        users_col.update_one({"_id": uid}, {"$set": {"mining_ads_done": req_ads, "mining_ads_unlocked_until": now + win}})
        log_activity(uid, "mine_gate", "Mining ad gate unlocked")
        return jsonify({"ok": True, "message": "Mining unlocked!"}), 200

    if mode == "ad":
        slots = cfg["ad_slots"]
        slot = next((s for s in slots if s["id"] == slot_id), None)
        if not slot or not slot.get("enabled", True):
            return jsonify({"error": "This ad slot is currently disabled"}), 400
        used, rem, reset_at, limit_hr = get_slot_quota(user, slot["id"], cfg, now)
        if rem <= 0:
            return jsonify({"error": f"Hourly limit reached ({limit_hr}/{limit_hr})"}), 400
        new_used, new_rem = used + 1, max(0, limit_hr - (used + 1))
        reward = int(slot["reward"])
        users_col.update_one({"_id": uid}, {"$inc": {"balance": reward, "total_earned": reward, "ads_watched_total": 1}, "$set": {f"ad_slot_counts.{slot['id']}": new_used, f"ad_slot_resets.{slot['id']}": reset_at}})
        log_activity(uid, "ad", f"Watched {slot['title']}", coins=reward)
        try_verify_referral(uid, cfg)
        return jsonify({"ok": True, "reward": reward, "remaining": new_rem, "limit": limit_hr, "message": f"+{reward} coins credited! ({new_rem}/{limit_hr} left)"}), 200

    if mode == "daily":
        if (now - float(user.get("last_daily_time", 0) or 0)) < 86400:
            return jsonify({"error": "Already claimed today"}), 400
        day_num = get_next_streak_day(user, now)
        bonus = int(cfg["streak_rewards"].get(str(day_num), 20))
        users_col.update_one({"_id": uid}, {"$inc": {"balance": bonus, "total_earned": bonus}, "$set": {"last_daily_time": now, "streak": day_num}})
        log_activity(uid, "daily", f"Daily streak Day {day_num}/7", coins=bonus)
        return jsonify({"ok": True, "reward": bonus, "message": f"Day {day_num}/7: +{bonus} coins credited!"}), 200

    return jsonify({"error": "Invalid mode"}), 400


# ================= ADMIN API =================
def auth_ok():
    secret = request.headers.get("X-Admin-Secret") or request.args.get("secret") or (request.json or {}).get("secret")
    if not secret:
        return False
    return hmac.compare_digest(str(secret), str(ADMIN_SECRET))


@app.route("/", methods=["GET"])
def index():
    return "Bot v14 Running!", 200


@app.route(f"/{BOT_TOKEN}", methods=["POST"])
def webhook():
    update = telebot.types.Update.de_json(request.get_data().decode("UTF-8"))
    bot.process_new_updates([update])
    return "", 200


@app.route("/api/admin/overview", methods=["GET"])
def admin_overview():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    now = time.time()
    total_users = users_col.count_documents({})
    live_users = users_col.count_documents({"last_seen_at": {"$gte": now - 300}})
    active_24h = users_col.count_documents({"last_seen_at": {"$gte": now - 86400}})
    pending_count = exchanges_col.count_documents({"status": {"$in": ["pending", "payout_pending"]}})
    users = list(users_col.find({}, {"ad_slot_counts": 0, "ad_slot_resets": 0}).sort("last_seen_at", -1).limit(100))
    for u in users:
        u["is_live"] = (now - float(u.get("last_seen_at", 0) or 0)) <= 300
    logs = list(logs_col.find().sort("ts", -1).limit(150))
    for l in logs:
        l["_id"] = str(l["_id"])
    return jsonify({"stats": {"total_users": total_users, "live_users": live_users, "active_24h": active_24h, "pending_count": pending_count}, "users": users, "logs": logs}), 200


@app.route("/api/admin/exchanges", methods=["GET"])
def admin_exchanges():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    rows = list(exchanges_col.find({"status": {"$in": ["pending", "payout_pending"]}}).sort("_id", -1))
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
                bot.send_message(doc["user_id"], f"✅ **Exchange Approved!** ₹{doc['inr']:.2f} unlocked.", parse_mode="Markdown")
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


@app.route("/api/admin/settings", methods=["GET", "POST"])
def admin_settings():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    if request.method == "GET":
        return jsonify(get_settings()), 200
    d = request.json or {}
    updates = {}
    int_keys = ("refer_reward", "ref_verify_minings", "ref_verify_ads", "mining_reward", "mining_hours", "required_mining_ads", "mining_ad_window_sec", "ad_gap_timer_sec", "min_ad_dwell_sec", "ads_per_slot_per_hour", "coin_to_inr_rate", "min_exchange_coins", "min_withdraw_inr", "ad_cooldown_seconds")
    for k in int_keys:
        if k in d and str(d[k]).lstrip("-").isdigit():
            updates[k] = max(1 if k in ("mining_hours", "coin_to_inr_rate", "ads_per_slot_per_hour") else 0, int(d[k]))
    for b in ("maintenance", "ref_verify_require_both", "mining_ads_enabled"):
        if b in d:
            updates[b] = bool(d[b])
    if "monetag_zone_id" in d and str(d["monetag_zone_id"]).strip():
        updates["monetag_zone_id"] = str(d["monetag_zone_id"]).strip()
    if "daily_ad_url" in d and is_valid_http_url(str(d["daily_ad_url"])):
        updates["daily_ad_url"] = str(d["daily_ad_url"]).strip()
    if "required_channels" in d:
        raw_ch = d["required_channels"]
        if isinstance(raw_ch, str):
            raw_ch = [x.strip() for x in raw_ch.replace(",", "\n").splitlines() if x.strip()]
        if isinstance(raw_ch, list):
            updates["required_channels"] = [(s if s.startswith("@") else f"@{s}") for s in (str(x).strip() for x in raw_ch) if s][:2]
    if isinstance(d.get("ad_slots"), list) and d["ad_slots"]:
        updates["ad_slots"] = normalize_ad_slots(d["ad_slots"])
    if isinstance(d.get("streak_rewards"), dict):
        updates["streak_rewards"] = {str(day): max(0, int(d["streak_rewards"].get(str(day), DEFAULT_STREAK_REWARDS[str(day)]) or 0)) for day in range(1, 8)}
    if updates:
        settings_col.update_one({"_id": "global"}, {"$set": updates}, upsert=True)
    return jsonify({"ok": True, "settings": get_settings()}), 200


@app.route("/api/admin/tasks", methods=["GET", "POST"])
def admin_tasks():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    if request.method == "GET":
        rows = list(tasks_col.find().sort("_id", -1))
        for r in rows:
            r["_id"] = str(r["_id"])
        return jsonify(rows), 200
    d = request.json or {}
    title = str(d.get("title", "")).strip()
    url = str(d.get("url", "")).strip()
    reward = int(d.get("reward", 0) or 0)
    task_type = str(d.get("task_type", "")).strip().lower()
    if task_type not in ("channel", "website"):
        task_type = "channel" if extract_tg_username(url) else "website"
    min_stay_sec = max(5, int(d.get("min_stay_sec", TASK_DEFAULT_STAY_SEC) or TASK_DEFAULT_STAY_SEC))
    if not title or not is_valid_http_url(url) or reward <= 0:
        return jsonify({"error": "Valid title, http/https URL, and reward required"}), 400
    doc = {
        "title": title, "url": url, "reward": reward,
        "task_type": task_type, "min_stay_sec": min_stay_sec,
        "active": bool(d.get("active", True)), "created_at": datetime.utcnow().isoformat(),
    }
    res = tasks_col.insert_one(doc)
    doc["_id"] = str(res.inserted_id)
    return jsonify({"ok": True, "task": doc}), 200


@app.route("/api/admin/tasks/<task_id>", methods=["PATCH", "DELETE"])
def admin_task_item(task_id):
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    if not ObjectId.is_valid(task_id):
        return jsonify({"error": "Invalid task id"}), 400
    oid = ObjectId(task_id)
    if request.method == "DELETE":
        tasks_col.delete_one({"_id": oid})
        return jsonify({"ok": True}), 200
    doc = tasks_col.find_one({"_id": oid})
    if not doc:
        return jsonify({"error": "Not found"}), 404
    new_active = not bool(doc.get("active", True))
    tasks_col.update_one({"_id": oid}, {"$set": {"active": new_active}})
    return jsonify({"ok": True, "active": new_active}), 200


@app.route("/api/admin/user_action", methods=["POST"])
def admin_user_action():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    d = request.json or {}
    uid, action = int(d.get("uid", 0) or 0), d.get("action", "")
    u = users_col.find_one({"_id": uid})
    if not uid or not u:
        return jsonify({"error": "User not found"}), 404
    if action == "adjust_coins":
        delta = int(d.get("coins", 0) or 0)
        users_col.update_one({"_id": uid}, {"$inc": {"balance": delta}})
        log_activity(uid, "admin_adjust", "Admin panel balance adjust", coins=delta)
        return jsonify({"ok": True}), 200
    if action == "set_coins":
        new_bal = max(0, int(d.get("coins", 0) or 0))
        users_col.update_one({"_id": uid}, {"$set": {"balance": new_bal}})
        log_activity(uid, "admin_adjust", f"Admin set balance to {new_bal}", coins=new_bal - int(u.get("balance", 0)))
        return jsonify({"ok": True, "balance": new_bal}), 200
    if action == "toggle_ban":
        new_ban = not bool(u.get("banned"))
        users_col.update_one({"_id": uid}, {"$set": {"banned": new_ban}})
        return jsonify({"ok": True, "banned": new_ban}), 200
    return jsonify({"error": "Invalid action"}), 400


@app.route("/api/admin/broadcast", methods=["POST"])
def admin_broadcast():
    if not auth_ok():
        return jsonify({"error": "Unauthorized"}), 401
    msg = str((request.json or {}).get("message", "")).strip()
    if not msg:
        return jsonify({"error": "Message required"}), 400
    sent = 0
    for u in users_col.find({"banned": {"$ne": True}}, {"_id": 1}).limit(500):
        try:
            bot.send_message(u["_id"], f"📢 **Announcement**\n\n{msg}", parse_mode="Markdown")
            sent += 1
        except Exception:
            pass
    return jsonify({"ok": True, "sent": sent}), 200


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
