import os
import re
import asyncio
import logging
import sqlite3
from datetime import datetime, timezone, timedelta

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import GetContactsRequest
from telethon.tl.functions.auth import ResendCodeRequest
from telethon.errors import (
    PhoneNumberBannedError,
    PhoneNumberInvalidError,
    PhoneCodeInvalidError,
    PhoneCodeExpiredError,
    SessionPasswordNeededError,
    PasswordHashInvalidError,
    FloodWaitError,
    ChatWriteForbiddenError,
    ChannelPrivateError,
    UserBannedInChannelError,
)

# ==============================================================================
# KONFIGURASI UTAMA (ISI SESUAI DATA BOT & TELEGRAM KAMU)
# ==============================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9093882721:AAHs9B_ZAiFK_wFFuLPoPEORxeTVbAIyb1E")
API_ID = int(os.getenv("API_ID", "38343561"))  # Ambil dari my.telegram.org
API_HASH = os.getenv("API_HASH", "136e8752af756bc7617bfee71e1a04c5")

# ID Admin Telegram (bisa lebih dari satu, pisahkan dengan koma)
ADMIN_IDS = [9281466968]

# Username atau ID Channel Wajib Join (Bot wajib jadi admin di channel tersebut)
# Kosongkan ("") jika ingin menonaktifkan syarat join channel sementara
REQUIRED_CHANNEL = os.getenv("REQUIRED_CHANNEL", "@jobblasttele0")
REQUIRED_CHANNEL_URL = os.getenv("REQUIRED_CHANNEL_URL", "https://t.me/jobblasttele0")
REQUIRED_GROUP = os.getenv("REQUIRED_GROUP", "https://t.me/+8LAwqDPwqdJlNjQ1")
REQUIRED_GROUP_URL = os.getenv("REQUIRED_GROUP_URL", "https://t.me/+8LAwqDPwqdJlNjQ1")
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/rizzznewmm")

# Nama Database SQLite
DB_FILE = "blast_bot.db"

# Default Pengaturan Awal (bisa diubah langsung lewat perintah admin di Telegram)
DEFAULT_SETTINGS = {
    "point_per_group": "100",
    "daily_limit": "3",
    "max_daily_chats": "30",
    "min_group_members": "100",
    "global_quota_total": "500",
    "global_quota_used": "0",
    "global_quota_date": "",
    "min_wd": "15000",
    "blast_delay": "3",
    "blast_active": "1",
    "wd_active": "1",
    "point_earning_open": "1",
    "blast_text": (
        "🔥 PROMO SPESIAL HARI INI! 🔥\n\n"
        "Gabung sekarang dan dapatkan penawaran menarik setiap hari!\n"
        "Info lengkap cek channel resmi kami."
    ),
}

# Zona waktu WIB (UTC+7)
WIB = timezone(timedelta(hours=7))

# State ConversationHandler
WAIT_PHONE, WAIT_OTP, WAIT_2FA = range(3)
WAIT_WD_DANA, WAIT_WD_NAME = range(3, 5)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ==============================================================================
# DATABASE SQLITE HELPER
# ==============================================================================
def get_db():
    conn = sqlite3.connect(DB_FILE, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
    except Exception:
        pass
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT,
            points INTEGER DEFAULT 0,
            last_blast_date TEXT DEFAULT '',
            blast_count_today INTEGER DEFAULT 0,
            chats_sent_today INTEGER DEFAULT 0,
            total_chats_sent INTEGER DEFAULT 0,
            joined_verified INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS linked_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            phone TEXT UNIQUE,
            session_string TEXT,
            tg_name TEXT,
            tg_username TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS synced_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            account_id INTEGER,
            chat_id INTEGER,
            title TEXT,
            username TEXT,
            member_count INTEGER DEFAULT 0,
            UNIQUE(user_id, account_id, chat_id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS synced_contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            account_id INTEGER,
            contact_id INTEGER,
            name TEXT,
            username TEXT,
            UNIQUE(user_id, account_id, contact_id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            amount INTEGER,
            method TEXT DEFAULT 'DANA',
            wallet_number TEXT DEFAULT '',
            dana_number TEXT,
            dana_name TEXT,
            status TEXT DEFAULT 'PENDING',
            created_at TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    for k, v in DEFAULT_SETTINGS.items():
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (k, v),
        )

    user_cols = [r["name"] for r in cur.execute("PRAGMA table_info(users)").fetchall()]
    if "chats_sent_today" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN chats_sent_today INTEGER DEFAULT 0")
    if "total_chats_sent" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN total_chats_sent INTEGER DEFAULT 0")
    if "joined_verified" not in user_cols:
        cur.execute("ALTER TABLE users ADD COLUMN joined_verified INTEGER DEFAULT 0")

    grp_cols = [r["name"] for r in cur.execute("PRAGMA table_info(synced_groups)").fetchall()]
    if "member_count" not in grp_cols:
        cur.execute("ALTER TABLE synced_groups ADD COLUMN member_count INTEGER DEFAULT 0")

    wd_cols = [r["name"] for r in cur.execute("PRAGMA table_info(withdrawals)").fetchall()]
    if "method" not in wd_cols:
        cur.execute("ALTER TABLE withdrawals ADD COLUMN method TEXT DEFAULT 'DANA'")
    if "wallet_number" not in wd_cols:
        cur.execute("ALTER TABLE withdrawals ADD COLUMN wallet_number TEXT DEFAULT ''")

    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    conn.commit()
    conn.close()


def get_setting(key: str) -> str:
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


def set_setting(key: str, value: str):
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (key, str(value)),
    )
    conn.commit()
    conn.close()


def today_str() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d")


def get_max_daily_chats() -> int:
    raw = get_setting("max_daily_chats")
    try:
        return max(0, int(raw))
    except Exception:
        return 30


def get_min_group_members() -> int:
    raw = get_setting("min_group_members")
    try:
        return max(0, int(raw))
    except Exception:
        return 100


def _extract_group_member_count(entity) -> int:
    if entity is None:
        return 0
    val = getattr(entity, "participants_count", None)
    if val is not None:
        try:
            return max(0, int(val))
        except Exception:
            pass
    # Fallback jika dialog punya count
    return 0


def get_user_chats_today(user) -> int:
    if not user:
        return 0
    if user["last_blast_date"] != today_str():
        return 0
    return int(user["chats_sent_today"] or 0) if "chats_sent_today" in user.keys() else 0


def record_user_daily_chats(user_id: int, count: int) -> int:
    """
    Mencatat sejumlah chat yang benar-benar berhasil terkirim ke dalam jatah harian user
    (dibatasi maksimal max_daily_chats per hari). Mengembalikan jumlah jatah harian yang baru dihitung.
    """
    if count <= 0:
        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        return get_user_chats_today(row)

    today = today_str()
    max_chats = get_max_daily_chats()
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT last_blast_date, COALESCE(chats_sent_today, 0) AS chats_today FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            conn.commit()
            return 0

        last_date = row["last_blast_date"] or ""
        current_chats = int(row["chats_today"] or 0) if last_date == today else 0
        remaining_cap = max(0, max_chats - current_chats)
        added = min(int(count), remaining_cap)
        new_total_today = current_chats + added

        conn.execute(
            """
            UPDATE users
            SET last_blast_date = ?,
                chats_sent_today = ?
            WHERE user_id = ?
            """,
            (today, new_total_today, user_id),
        )
        conn.commit()
        return new_total_today
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.error(f"Error record_user_daily_chats untuk user {user_id}: {e}")
        return 0
    finally:
        conn.close()


def get_global_quota_status():
    """
    Mengembalikan (total_kuota, terpakai_hari_ini, sisa_kuota).
    Otomatis reset terpakai ke 0 saat ganti tanggal (WIB).
    """
    today = today_str()
    q_date = get_setting("global_quota_date")
    total_quota = int(get_setting("global_quota_total") or "500")
    if q_date != today:
        set_setting("global_quota_date", today)
        set_setting("global_quota_used", "0")
        used_quota = 0
    else:
        used_quota = int(get_setting("global_quota_used") or "0")
    remaining = max(0, total_quota - used_quota)
    return total_quota, used_quota, remaining


def consume_global_quota(amount: int = 1) -> bool:
    """
    Mengambil jatah kuota blast global secara atomik.
    Mengembalikan True jika kuota masih tersedia dan berhasil dikurangi, False jika sudah habis.
    """
    today = today_str()
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row_total = conn.execute("SELECT value FROM settings WHERE key = 'global_quota_total'").fetchone()
        row_used = conn.execute("SELECT value FROM settings WHERE key = 'global_quota_used'").fetchone()
        row_date = conn.execute("SELECT value FROM settings WHERE key = 'global_quota_date'").fetchone()

        total_q = int(row_total["value"]) if row_total else 500
        q_date = row_date["value"] if row_date else ""
        used_q = int(row_used["value"]) if (row_used and q_date == today) else 0

        if q_date != today:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('global_quota_date', ?)", (today,))
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('global_quota_used', '0')")

        if used_q + amount > total_q:
            conn.commit()
            return False

        new_used = used_q + amount
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('global_quota_used', ?)", (str(new_used),))
        conn.commit()
        return True
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.error(f"Error consume_global_quota: {e}")
        return False
    finally:
        conn.close()


def refund_global_quota(amount: int = 1):
    """Mengembalikan kuota blast global jika pengiriman chat gagal setelah kuota diambil."""
    today = today_str()
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row_used = conn.execute("SELECT value FROM settings WHERE key = 'global_quota_used'").fetchone()
        row_date = conn.execute("SELECT value FROM settings WHERE key = 'global_quota_date'").fetchone()
        if row_date and row_date["value"] == today and row_used:
            curr_used = int(row_used["value"] or "0")
            new_used = max(0, curr_used - amount)
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('global_quota_used', ?)", (str(new_used),))
        conn.commit()
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.error(f"Error refund_global_quota: {e}")
    finally:
        conn.close()


def get_or_create_user(user_id: int, username: str = "", full_name: str = ""):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    now_str = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    if not row:
        conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, points, last_blast_date, blast_count_today, chats_sent_today, total_chats_sent, created_at)
            VALUES (?, ?, ?, 0, '', 0, 0, 0, ?)
            """,
            (user_id, username or "", full_name or "", now_str),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    else:
        conn.execute(
            "UPDATE users SET username = ?, full_name = ? WHERE user_id = ?",
            (username or "", full_name or "", user_id),
        )
        conn.commit()
    conn.close()
    return row


def format_rp(amount: int) -> str:
    return f"{amount:,}".replace(",", ".")


def normalize_international_phone(raw_input: str) -> str:
    cleaned = re.sub(r"[\s\-\.\(\)]", "", raw_input.strip())
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif cleaned.startswith("08"):
        cleaned = "+62" + cleaned[1:]
    elif not cleaned.startswith("+"):
        cleaned = "+" + cleaned
    return cleaned


def describe_sent_code_type(sent_code) -> str:
    code_type = type(getattr(sent_code, "type", None)).__name__
    mapping = {
        "SentCodeTypeApp": "Aplikasi Telegram (pesan resmi dari Telegram di perangkat yang login)",
        "SentCodeTypeSms": "SMS ke nomor HP tersebut",
        "SentCodeTypeCall": "Panggilan telepon otomatis",
        "SentCodeTypeFlashCall": "Missed call / Flash call",
        "SentCodeTypeMissedCall": "Missed call",
        "SentCodeTypeFragmentSms": "Fragment / SMS",
        "SentCodeTypeEmailCode": "Email verifikasi akun Telegram",
        "SentCodeTypeFirebaseSms": "SMS Firebase",
    }
    return mapping.get(code_type, f"Telegram ({code_type})")


# ==============================================================================
# CEK FORCE JOIN CHANNEL & GRUP
# ==============================================================================
async def _check_single_chat_membership(bot, target: str, user_id: int) -> bool:
    t = (target or "").strip()
    if not t:
        return True
    if "t.me/+" in t or "joinchat/" in t:
        # Link privat (+invite) tanpa chat_id numerik tidak bisa dicek via get_chat_member secara langsung
        return True
    if "t.me/" in t:
        slug = t.split("t.me/", 1)[1].split("?")[0].strip("/")
        if slug and not slug.startswith("+"):
            t = "@" + slug.lstrip("@")
    valid_statuses = {"member", "administrator", "creator"}
    try:
        chat_id_or_uname = int(t) if t.lstrip("-").isdigit() else t
        member = await bot.get_chat_member(chat_id=chat_id_or_uname, user_id=user_id)
        return member.status in valid_statuses
    except Exception as e:
        logger.warning(f"Gagal cek keanggotaan {t} untuk user {user_id}: {e}")
        return False


def is_user_join_verified(user_id: int) -> bool:
    conn = get_db()
    row = conn.execute("SELECT COALESCE(joined_verified, 0) AS jv FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return bool(row and int(row["jv"] or 0) == 1)


def set_user_join_verified(user_id: int, verified: bool = True):
    conn = get_db()
    conn.execute("UPDATE users SET joined_verified = ? WHERE user_id = ?", (1 if verified else 0, user_id))
    conn.commit()
    conn.close()


async def check_membership(bot, user_id: int):
    ch_ok = await _check_single_chat_membership(bot, REQUIRED_CHANNEL, user_id)
    grp_ok = await _check_single_chat_membership(bot, REQUIRED_GROUP, user_id)
    return ch_ok, grp_ok


async def ensure_user_joined_or_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    if not user or is_admin(user.id):
        return True
    if not REQUIRED_CHANNEL.strip() and not REQUIRED_GROUP.strip():
        return True
    if is_user_join_verified(user.id):
        ch_ok, grp_ok = await check_membership(context.bot, user.id)
        if ch_ok and grp_ok:
            return True
        set_user_join_verified(user.id, False)

    ch_ok, grp_ok = await check_membership(context.bot, user.id)
    if ch_ok and grp_ok:
        set_user_join_verified(user.id, True)
        return True

    text, kb = build_force_join_view(ch_ok, grp_ok)
    if update.callback_query:
        await update.callback_query.answer("⚠️ Wajib join Channel & Grup dulu!", show_alert=True)
        try:
            await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            await context.bot.send_message(chat_id=user.id, text=text, parse_mode=ParseMode.HTML, reply_markup=kb)
    elif update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return False


def build_force_join_view(ch_ok: bool, grp_ok: bool = True, grp_clicked: bool = False):
    ch_status = "✅ Joined" if ch_ok else "⏳ Pending"
    grp_effective_ok = grp_ok and (bool(REQUIRED_GROUP.strip()) or grp_clicked)
    grp_status = "✅ Joined" if grp_effective_ok else "⏳ Pending"

    ch_clean = REQUIRED_CHANNEL.strip().lstrip("@")
    ch_link = REQUIRED_CHANNEL_URL.strip() or (
        f"https://t.me/{ch_clean}" if ch_clean and not ch_clean.lstrip("-").isdigit() else SUPPORT_URL
    )
    grp_link = REQUIRED_GROUP_URL.strip() or SUPPORT_URL

    text = (
        "🔒 <b>VERIFIKASI KEANGGOTAAN WAJIB</b>\n\n"
        "Sebelum menggunakan bot blast, silakan bergabung ke Channel &amp; Grup resmi kami terlebih dahulu:\n\n"
        f"• Channel: <b>{ch_status}</b>\n"
        f"• Grup: <b>{grp_status}</b>\n\n"
        "Setelah bergabung ke keduanya, klik tombol <b>Saya Sudah Join</b> di bawah."
    )

    keyboard = [
        [
            InlineKeyboardButton("📢 Join Channel", url=ch_link),
            InlineKeyboardButton("👥 Join Grup", url=grp_link),
        ],
        [
            InlineKeyboardButton("✅ Saya Sudah Join", callback_data="check_join"),
        ],
        [
            InlineKeyboardButton("💬 Support", url=SUPPORT_URL),
        ],
    ]
    return text, InlineKeyboardMarkup(keyboard)


# ==============================================================================
# DASHBOARD UTAMA
# ==============================================================================
def build_dashboard_view(user_id: int):
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    acc_count = conn.execute(
        "SELECT COUNT(*) AS c FROM linked_accounts WHERE user_id = ? AND is_active = 1",
        (user_id,),
    ).fetchone()["c"]
    grp_count = conn.execute(
        "SELECT COUNT(*) AS c FROM synced_groups WHERE user_id = ?",
        (user_id,),
    ).fetchone()["c"]
    conn.close()

    points = user["points"] if user else 0
    tarif = int(get_setting("point_per_group"))
    daily_limit = int(get_setting("daily_limit"))
    max_daily_chats = get_max_daily_chats()
    min_wd = int(get_setting("min_wd"))
    blast_active = get_setting("blast_active") == "1"
    wd_active = get_setting("wd_active") == "1"

    used_today = 0
    if user and user["last_blast_date"] == today_str():
        used_today = user["blast_count_today"]
    sisa_kuota_user = max(0, daily_limit - used_today)

    chats_today = get_user_chats_today(user)
    sisa_chat_harian = max(0, max_daily_chats - chats_today)

    total_global, _, sisa_global = get_global_quota_status()

    akun_txt = f"{acc_count} AKUN TERTAUT" if acc_count > 0 else "BELUM TERTAUT"
    grup_txt = f"{grp_count} GRUP TERBACA" if grp_count > 0 else "BELUM TERBACA"
    status_blast = "ON" if (blast_active and sisa_global > 0) else "OFF (KUOTA HABIS)" if blast_active else "OFF"
    status_wd = "ON" if wd_active else "OFF"

    text = (
        "🚀 <b>DASHBOARD BOT BLAST</b>\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>SALDO:</b> Rp{format_rp(points)}\n"
        f"📱 <b>AKUN:</b> {akun_txt}\n"
        f"👥 <b>GRUP:</b> {grup_txt}\n"
        f"💎 <b>TARIF:</b> Rp{format_rp(tarif)}/grup\n"
        f"👥 <b>MIN MEMBER GRUP:</b> {get_min_group_members()} member\n"
        f"📢 <b>MAKS {daily_limit}x/HARI</b>\n"
        f"💬 <b>MAX CHAT/HARI:</b> {chats_today}/{max_daily_chats} chat (Sisa: {sisa_chat_harian})\n"
        f"🔎 <b>SISA BATAS BLAST:</b> {sisa_kuota_user}/{daily_limit}\n"
        f"🔥 <b>KUOTA BLAST GLOBAL:</b> {sisa_global}/{total_global} chat\n"
        f"🏦 <b>MINIM WD:</b> Rp{format_rp(min_wd)}\n"
        f"⚙️ <b>STATUS BLAST:</b> {status_blast}\n"
        f"⚙️ <b>STATUS WD:</b> {status_wd}\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        "CATATAN: KLIK SYNC GRUP SETELAH MENAUTKAN AKUN AGAR GRUP TERBACA SISTEM."
    )

    keyboard = [
        [
            InlineKeyboardButton("🔗 TAUTKAN AKUN", callback_data="menu_link"),
            InlineKeyboardButton("🔄 SYNC GRUP", callback_data="menu_sync"),
        ],
        [
            InlineKeyboardButton(f"🚀 BLAST Rp{format_rp(tarif)}", callback_data="menu_blast"),
            InlineKeyboardButton("💸 WITHDRAW", callback_data="menu_wd"),
        ],
        [
            InlineKeyboardButton("👤 INFO PROFIL", callback_data="menu_info"),
            InlineKeyboardButton("🔄 REFRESH", callback_data="menu_refresh"),
        ],
    ]
    return text, InlineKeyboardMarkup(keyboard)


# ==============================================================================
# HANDLER START & VERIFIKASI JOIN
# ==============================================================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    get_or_create_user(user.id, user.username, user.full_name)

    if not await ensure_user_joined_or_prompt(update, context):
        return

    text, kb = build_dashboard_view(user.id)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def check_join_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    get_or_create_user(user.id, user.username, user.full_name)
    ch_ok, grp_ok = await check_membership(context.bot, user.id)
    if not (ch_ok and grp_ok):
        await query.answer("❌ Kamu belum bergabung ke Channel/Grup wajib!", show_alert=True)
        text, kb = build_force_join_view(ch_ok, grp_ok, grp_clicked=True)
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            pass
        return
    set_user_join_verified(user.id, True)
    await query.answer("✅ Verifikasi berhasil! Akses dibuka.")
    text, kb = build_dashboard_view(user.id)
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def refresh_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await ensure_user_joined_or_prompt(update, context):
        return
    await query.answer("Dashboard diperbarui")
    text, kb = build_dashboard_view(query.from_user.id)
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception:
        pass


# ==============================================================================
# ALUR TAUTKAN AKUN (LOGIN OTP TELETHON - MENDUKUNG SEMUA NEGARA)
# ==============================================================================
async def link_start_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await ensure_user_joined_or_prompt(update, context):
        return ConversationHandler.END
    await query.answer()

    kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")]])
    await query.edit_message_text(
        "🔗 <b>TAUTKAN AKUN TELEGRAM</b>\n\n"
        "Masukkan nomor HP akun Telegram yang ingin ditautkan (<b>mendukung nomor semua negara</b>) dengan awalan kode negara (<code>+</code>).\n"
        "Contoh:\n"
        "• Indonesia: <code>+6281234567890</code>\n"
        "• Malaysia: <code>+60123456789</code>\n"
        "• USA/Kanada: <code>+12025550123</code>\n"
        "• Rusia/Kazakhstan: <code>+79123456789</code>\n"
        "• Negara lain: <code>+[kode negara][nomor]</code>\n\n"
        "<i>Mendukung lebih dari 1 akun dalam 1 user bot.</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return WAIT_PHONE


async def receive_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_phone = normalize_international_phone(update.message.text)

    if not re.match(r"^\+[1-9]\d{5,14}$", raw_phone):
        await update.message.reply_text(
            "⚠️ Format nomor tidak valid. Gunakan format internasional dengan kode negara.\n"
            "Contoh: <code>+6281234567890</code>, <code>+60123456789</code>, atau <code>+12025550123</code>.",
            parse_mode=ParseMode.HTML,
        )
        return WAIT_PHONE

    status_msg = await update.message.reply_text(
        f"⏳ <i>Mengirim kode verifikasi ke <b>{raw_phone}</b>...</i>",
        parse_mode=ParseMode.HTML,
    )

    client = TelegramClient(
        StringSession(),
        API_ID,
        API_HASH,
        device_model="Desktop",
        system_version="Windows 10",
        app_version="4.16.8 x64",
        lang_code="en",
        system_lang_code="en-US",
    )
    try:
        await client.connect()
        sent = await client.send_code_request(raw_phone)
        context.user_data["tg_client"] = client
        context.user_data["tg_phone"] = raw_phone
        context.user_data["tg_phone_hash"] = sent.phone_code_hash

        delivery_info = describe_sent_code_type(sent)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📩 KIRIM ULANG OTP (SMS/TELEPON)", callback_data="resend_otp")],
            [InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")],
        ])
        await status_msg.edit_text(
            f"✅ Permintaan kode OTP dikirim ke <b>{raw_phone}</b>.\n"
            f"📡 <b>Metode Pengiriman:</b> {delivery_info}\n\n"
            "Silakan cek pesan resmi dari <b>Telegram</b> di aplikasi Telegram akun tersebut (atau SMS jika dikirim via SMS), lalu kirimkan kode OTP-nya di sini.\n"
            "<i>Tips: Kirim dengan spasi (contoh: <code>1 2 3 4 5</code>) agar kode tidak hangus otomatis. Jika OTP belum masuk setelah 1 menit, tekan tombol <b>KIRIM ULANG OTP</b> di bawah.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return WAIT_OTP

    except PhoneNumberBannedError:
        await client.disconnect()
        await status_msg.edit_text(
            "❌ <b>Gagal (PHONE_NUMBER_BANNED)</b>\n\n"
            "Nomor tersebut diblokir oleh pihak Telegram. Silakan gunakan nomor lain atau pastikan format kode negara sudah benar.",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END
    except PhoneNumberInvalidError:
        await client.disconnect()
        await status_msg.edit_text(
            "❌ <b>Nomor Tidak Valid (PHONE_NUMBER_INVALID)</b>\n\n"
            "Pastikan nomor terdaftar di Telegram dan diawali kode negara yang benar (contoh: <code>+6281234567890</code>, <code>+12025550123</code>, <code>+60123456789</code>).",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END
    except FloodWaitError as e:
        await client.disconnect()
        await status_msg.edit_text(
            f"⏳ <b>Terlalu Banyak Percobaan</b>\n\n"
            f"Silakan tunggu sekitar <b>{e.seconds} detik</b> sebelum meminta kode OTP lagi pada nomor ini.",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END
    except Exception as e:
        await client.disconnect()
        await status_msg.edit_text(
            f"❌ Terjadi kesalahan saat mengirim OTP:\n<code>{e}</code>",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END


async def resend_otp_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    client: TelegramClient = context.user_data.get("tg_client")
    phone: str = context.user_data.get("tg_phone")
    phone_hash: str = context.user_data.get("tg_phone_hash")

    if not client or not phone or not phone_hash:
        await query.edit_message_text("❌ Sesi login kadaluarsa. Silakan klik TAUTKAN AKUN untuk mengulang.")
        return ConversationHandler.END

    try:
        if not client.is_connected():
            await client.connect()
        resent = await client(ResendCodeRequest(phone_number=phone, phone_code_hash=phone_hash))
        context.user_data["tg_phone_hash"] = resent.phone_code_hash
        delivery_info = describe_sent_code_type(resent)

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📩 KIRIM ULANG OTP (SMS/TELEPON)", callback_data="resend_otp")],
            [InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")],
        ])
        await query.edit_message_text(
            f"🔄 <b>Kode OTP Dikirim Ulang ke {phone}</b>\n"
            f"📡 <b>Metode Pengiriman Baru:</b> {delivery_info}\n\n"
            "Silakan cek SMS / aplikasi Telegram akun tersebut dan kirimkan kode OTP-nya di sini (contoh: <code>1 2 3 4 5</code>).",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return WAIT_OTP
    except FloodWaitError as e:
        await query.answer(f"⏳ Tunggu {e.seconds} detik sebelum kirim ulang OTP.", show_alert=True)
        return WAIT_OTP
    except Exception as e:
        await query.answer(f"Gagal kirim ulang OTP: {e}", show_alert=True)
        return WAIT_OTP


async def receive_otp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = re.sub(r"\D", "", update.message.text.strip())
    if not code:
        await update.message.reply_text("⚠️ Masukkan angka kode OTP yang valid.")
        return WAIT_OTP

    client: TelegramClient = context.user_data.get("tg_client")
    phone: str = context.user_data.get("tg_phone")
    phone_hash: str = context.user_data.get("tg_phone_hash")

    if not client:
        await update.message.reply_text("❌ Sesi login kadaluarsa. Silakan ulangi dari menu TAUTKAN AKUN.")
        return ConversationHandler.END

    try:
        if not client.is_connected():
            await client.connect()
        await client.sign_in(phone=phone, code=code, phone_code_hash=phone_hash)
        return await finalize_account_link(update, context, client, phone)

    except SessionPasswordNeededError:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")]])
        await update.message.reply_text(
            "🔐 <b>Verifikasi 2 Langkah (2FA) Aktif</b>\n\n"
            "Silakan masukkan password 2FA akun Telegram kamu:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return WAIT_2FA
    except PhoneCodeInvalidError:
        await update.message.reply_text("❌ Kode OTP salah. Silakan cek kembali dan kirim ulang kodenya:")
        return WAIT_OTP
    except PhoneCodeExpiredError:
        await client.disconnect()
        context.user_data.clear()
        await update.message.reply_text("❌ Kode OTP sudah kadaluarsa. Silakan klik TAUTKAN AKUN untuk mengulang.")
        return ConversationHandler.END
    except Exception as e:
        await client.disconnect()
        context.user_data.clear()
        await update.message.reply_text(f"❌ Gagal login: <code>{e}</code>", parse_mode=ParseMode.HTML)
        return ConversationHandler.END


async def receive_2fa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    password = update.message.text.strip()
    client: TelegramClient = context.user_data.get("tg_client")
    phone: str = context.user_data.get("tg_phone")

    if not client:
        await update.message.reply_text("❌ Sesi login kadaluarsa. Silakan ulangi dari menu TAUTKAN AKUN.")
        return ConversationHandler.END

    try:
        if not client.is_connected():
            await client.connect()
        await client.sign_in(password=password)
        return await finalize_account_link(update, context, client, phone)
    except PasswordHashInvalidError:
        await update.message.reply_text("❌ Password 2FA salah. Silakan masukkan password yang benar:")
        return WAIT_2FA
    except Exception as e:
        await client.disconnect()
        context.user_data.clear()
        await update.message.reply_text(f"❌ Gagal verifikasi 2FA: <code>{e}</code>", parse_mode=ParseMode.HTML)
        return ConversationHandler.END


async def finalize_account_link(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    client: TelegramClient,
    phone: str,
):
    me = await client.get_me()
    session_str = client.session.save()
    await client.disconnect()

    user_id = update.effective_user.id
    tg_name = f"{me.first_name or ''} {me.last_name or ''}".strip()
    tg_username = me.username or ""
    now_str = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db()
    conn.execute(
        """
        INSERT INTO linked_accounts (user_id, phone, session_string, tg_name, tg_username, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(phone) DO UPDATE SET
            user_id = excluded.user_id,
            session_string = excluded.session_string,
            tg_name = excluded.tg_name,
            tg_username = excluded.tg_username,
            is_active = 1
        """,
        (user_id, phone, session_str, tg_name, tg_username, now_str),
    )
    conn.commit()
    conn.close()

    context.user_data.clear()

    text, kb = build_dashboard_view(user_id)
    await update.message.reply_text(
        f"✅ <b>Akun Berhasil Ditautkan!</b>\n"
        f"• Nama: <b>{tg_name}</b>\n"
        f"• Nomor: <code>{phone}</code>\n\n"
        "Langkah berikutnya: klik <b>🔄 SYNC GRUP</b> untuk mendata grup tujuan blast.",
        parse_mode=ParseMode.HTML,
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return ConversationHandler.END


async def cancel_flow_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer("Dibatalkan")
    client = context.user_data.get("tg_client")
    if client:
        try:
            await client.disconnect()
        except Exception:
            pass
    context.user_data.clear()

    text, kb = build_dashboard_view(query.from_user.id)
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return ConversationHandler.END


# ==============================================================================
# SYNC GRUP & CHAT PRIBADI DARI AKUN TERTAUT
# ==============================================================================
async def sync_groups_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await ensure_user_joined_or_prompt(update, context):
        return
    await query.answer()
    user_id = query.from_user.id

    conn = get_db()
    accounts = conn.execute(
        "SELECT * FROM linked_accounts WHERE user_id = ? AND is_active = 1",
        (user_id,),
    ).fetchall()
    conn.close()

    if not accounts:
        await query.answer("❌ Belum ada akun tertaut! Silakan klik TAUTKAN AKUN dulu.", show_alert=True)
        return

    await query.edit_message_text(
        "🔄 <i>Sedang menyinkronkan daftar grup dari akun tertaut...</i>",
        parse_mode=ParseMode.HTML,
    )

    conn = get_db()
    conn.execute("DELETE FROM synced_groups WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM synced_contacts WHERE user_id = ?", (user_id,))
    total_groups = 0
    total_private = 0
    active_accs = 0

    for acc in accounts:
        client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                conn.execute("UPDATE linked_accounts SET is_active = 0 WHERE id = ?", (acc["id"],))
                await client.disconnect()
                continue

            active_accs += 1
            seen_ids = set()

            async for dialog in client.iter_dialogs():
                if dialog.is_group:
                    entity = dialog.entity
                    uname = getattr(entity, "username", "") or ""
                    m_count = _extract_group_member_count(entity)
                    if m_count == 0 and getattr(dialog, "unread_count", None) is not None:
                        pass
                    # Coba ambil participants_count via GetFullChannel / GetFullChat jika participants_count None
                    if getattr(entity, "participants_count", None) is None:
                        try:
                            from telethon.tl.functions.channels import GetFullChannelRequest
                            from telethon.tl.functions.messages import GetFullChatRequest
                            if getattr(entity, "megagroup", False) or getattr(entity, "broadcast", False) or hasattr(entity, "access_hash"):
                                full = await client(GetFullChannelRequest(entity))
                                m_count = int(getattr(getattr(full, "full_chat", None), "participants_count", 0) or 0)
                            elif hasattr(entity, "id"):
                                full_c = await client(GetFullChatRequest(entity.id))
                                p_obj = getattr(getattr(full_c, "full_chat", None), "participants", None)
                                if p_obj and getattr(p_obj, "participants", None) is not None:
                                    m_count = len(p_obj.participants)
                        except Exception:
                            pass
                    conn.execute(
                        """
                        INSERT INTO synced_groups (user_id, account_id, chat_id, title, username, member_count)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(user_id, account_id, chat_id) DO UPDATE SET
                            title = excluded.title,
                            username = excluded.username,
                            member_count = excluded.member_count
                        """,
                        (user_id, acc["id"], dialog.id, dialog.title or "Grup Tanpa Nama", uname, m_count),
                    )
                    total_groups += 1
                elif dialog.is_user:
                    c_user = dialog.entity
                    if getattr(c_user, "bot", False) or getattr(c_user, "deleted", False):
                        continue
                    c_id = getattr(c_user, "id", None)
                    if c_id is None or c_id in seen_ids:
                        continue
                    seen_ids.add(c_id)
                    c_name = f"{getattr(c_user, 'first_name', '') or ''} {getattr(c_user, 'last_name', '') or ''}".strip() or "Chat Pribadi"
                    c_uname = getattr(c_user, "username", "") or ""
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO synced_contacts (user_id, account_id, contact_id, name, username)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (user_id, acc["id"], c_id, c_name, c_uname),
                    )
                    total_private += 1

            await client.disconnect()
        except Exception as e:
            logger.error(f"Error sync akun {acc['phone']}: {e}")
            try:
                await client.disconnect()
            except Exception:
                pass

    conn.commit()
    conn.close()

    text, kb = build_dashboard_view(user_id)
    min_mem = get_min_group_members()
    conn_chk = get_db()
    eligible_grps = conn_chk.execute(
        "SELECT COUNT(*) AS c FROM synced_groups WHERE user_id = ? AND COALESCE(member_count, 0) >= ?",
        (user_id, min_mem),
    ).fetchone()["c"]
    conn_chk.close()
    await query.edit_message_text(
        f"✅ <b>Sinkronisasi Selesai!</b>\n"
        f"• Akun Aktif: <b>{active_accs}</b>\n"
        f"• Total Grup Terdeteksi: <b>{total_groups} grup</b>\n"
        f"• Grup ≥ {min_mem} Member: <b>{eligible_grps} grup</b>\n\n"
        + text,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


# ==============================================================================
# EKSEKUSI BLAST KE SEMUA GRUP (BATAS 30 GRUP DIHITUNG DI AKHIR)
# ==============================================================================
async def _safe_edit_message(query, text: str, reply_markup=None):
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except Exception as e:
        logger.debug(f"edit_message_text fallback: {e}")
        try:
            await query.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
        except Exception:
            pass


async def _execute_blast_task(
    bot,
    chat_id: int,
    user_id: int,
    username: str,
    full_name: str,
    context: ContextTypes.DEFAULT_TYPE,
):
    try:
        user = get_or_create_user(user_id, username, full_name)
        is_same_day = user["last_blast_date"] == today_str()
        used_today = user["blast_count_today"] if is_same_day else 0
        max_daily_chats = get_max_daily_chats()

        conn = get_db()
        accounts = conn.execute(
            "SELECT * FROM linked_accounts WHERE user_id = ? AND is_active = 1",
            (user_id,),
        ).fetchall()
        groups = conn.execute(
            "SELECT * FROM synced_groups WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        conn.close()

        blast_msg = get_setting("blast_text").replace("\\n", "\n")
        delay_sec = max(0.3, min(float(get_setting("blast_delay") or "1.5"), 15.0))
        point_open = get_setting("point_earning_open") == "1"
        tarif = int(get_setting("point_per_group"))
        min_group_members = get_min_group_members()

        groups_by_acc = {}
        for g in groups:
            groups_by_acc.setdefault(g["account_id"], []).append(g)

        raw_group_success = 0
        eligible_group_success = 0
        under_member_sent = 0
        group_failed = 0
        target_groups_count = len(groups)
        global_quota_exhausted = False
        error_notes = []

        blast_started_at = asyncio.get_running_loop().time()
        MIN_REPORT_WAIT_SEC = 180.0
        effective_delay = min(delay_sec, 1.0)

        # Kirim ke semua grup yang tersinkron terlebih dahulu (tidak memotong kuota di tengah jalan)
        for acc in accounts:
            if global_quota_exhausted:
                break
            acc_groups = groups_by_acc.get(acc["id"], [])
            if not acc_groups:
                continue

            def _run_client_blast_sync(session_str, acc_groups_list, msg_text, delay_s):
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                res = {
                    "ok": 0,
                    "fail": 0,
                    "quota_stopped": False,
                    "unauthorized": False,
                    "notes": [],
                }
                cl = TelegramClient(
                    StringSession(session_str),
                    API_ID,
                    API_HASH,
                    connection_retries=1,
                    retry_delay=1,
                    timeout=8,
                )

                async def _work():
                    await asyncio.wait_for(cl.connect(), timeout=8)
                    if not await asyncio.wait_for(cl.is_user_authorized(), timeout=6):
                        res["unauthorized"] = True
                        res["fail"] += len(acc_groups_list)
                        await cl.disconnect()
                        return

                    for grp in acc_groups_list:
                        if not consume_global_quota(1):
                            res["quota_stopped"] = True
                            break
                        try:
                            await asyncio.wait_for(cl.send_message(grp["chat_id"], msg_text), timeout=8)
                            res["ok"] += 1
                            g_mem = int(grp.get("member_count") or 0)
                            if g_mem >= min_group_members:
                                res["eligible_ok"] = res.get("eligible_ok", 0) + 1
                            else:
                                res["under_min_ok"] = res.get("under_min_ok", 0) + 1
                            await asyncio.sleep(delay_s)
                        except FloodWaitError as fw:
                            if fw.seconds <= 5:
                                await asyncio.sleep(fw.seconds + 0.5)
                                try:
                                    await asyncio.wait_for(cl.send_message(grp["chat_id"], msg_text), timeout=8)
                                    res["ok"] += 1
                                    g_mem = int(grp.get("member_count") or 0)
                                    if g_mem >= min_group_members:
                                        res["eligible_ok"] = res.get("eligible_ok", 0) + 1
                                    else:
                                        res["under_min_ok"] = res.get("under_min_ok", 0) + 1
                                except Exception as e2:
                                    refund_global_quota(1)
                                    res["fail"] += 1
                                    res["notes"].append(f"Grup {grp['title']}: {type(e2).__name__}")
                            else:
                                refund_global_quota(1)
                                res["fail"] += 1
                                res["notes"].append(f"FloodWait {fw.seconds}d")
                                break
                        except (ChatWriteForbiddenError, ChannelPrivateError, UserBannedInChannelError) as pe:
                            refund_global_quota(1)
                            res["fail"] += 1
                            res["notes"].append(f"Grup {grp['title']}: {type(pe).__name__}")
                        except Exception as ge:
                            refund_global_quota(1)
                            res["fail"] += 1
                            res["notes"].append(f"Grup {grp['title']}: {type(ge).__name__}")

                    try:
                        await asyncio.wait_for(cl.disconnect(), timeout=3)
                    except Exception:
                        pass

                try:
                    loop.run_until_complete(_work())
                except Exception as exc:
                    res["fail"] += max(0, len(acc_groups_list) - res["ok"])
                    res["notes"].append(f"Worker: {type(exc).__name__}")
                    try:
                        loop.run_until_complete(asyncio.wait_for(cl.disconnect(), timeout=2))
                    except Exception:
                        pass
                finally:
                    try:
                        pending = asyncio.all_tasks(loop)
                        for p in pending:
                            p.cancel()
                        if pending:
                            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    except Exception:
                        pass
                    loop.close()
                return res

            grp_dicts = [dict(g) for g in acc_groups]
            try:
                acc_res = await asyncio.wait_for(
                    asyncio.to_thread(
                        _run_client_blast_sync,
                        acc["session_string"],
                        grp_dicts,
                        blast_msg,
                        effective_delay,
                    ),
                    timeout=180,
                )
                if acc_res["unauthorized"]:
                    conn = get_db()
                    conn.execute("UPDATE linked_accounts SET is_active = 0 WHERE id = ?", (acc["id"],))
                    conn.commit()
                    conn.close()
                    error_notes.append(f"Akun {acc['phone']} tidak terotorisasi")
                raw_group_success += acc_res["ok"]
                eligible_group_success += acc_res.get("eligible_ok", acc_res["ok"])
                under_member_sent += acc_res.get("under_min_ok", 0)
                group_failed += acc_res["fail"]
                error_notes.extend(acc_res["notes"])
                if acc_res["quota_stopped"]:
                    global_quota_exhausted = True
                    error_notes.append("Kuota blast global sudah habis")
            except Exception as e:
                logger.error(f"Blast error akun {acc['phone']}: {e}")
                group_failed += len(acc_groups)
                error_notes.append(f"Koneksi {acc['phone']}: {type(e).__name__}")

        # Hitung jumlah grup berhasil dan saldo yang masuk di akhir berdasarkan batas max_daily_chats (default 30)
        conn = get_db()
        latest_user = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        chats_today_before = get_user_chats_today(latest_user)
        remaining_daily_cap = max(0, max_daily_chats - chats_today_before)
        counted_group_success = min(eligible_group_success, remaining_daily_cap)
        excess_group_sent = max(0, eligible_group_success - counted_group_success)

        new_used_today = used_today + 1
        earned_points = (counted_group_success * tarif) if point_open else 0
        chats_today_after = record_user_daily_chats(user_id, counted_group_success)

        conn = get_db()
        conn.execute(
            """
            UPDATE users
            SET points = points + ?,
                last_blast_date = ?,
                blast_count_today = ?,
                total_chats_sent = COALESCE(total_chats_sent, 0) + ?
            WHERE user_id = ?
            """,
            (earned_points, today_str(), new_used_today, counted_group_success, user_id),
        )
        conn.commit()
        conn.close()

        elapsed_sec = asyncio.get_running_loop().time() - blast_started_at
        remaining_wait = MIN_REPORT_WAIT_SEC - elapsed_sec
        if remaining_wait > 0:
            await asyncio.sleep(remaining_wait)

        dash_text, dash_kb = build_dashboard_view(user_id)
        note_line = ""
        if error_notes:
            note_line = "\n<i>Catatan: " + ", ".join(error_notes[:3]) + "</i>"
        cap_note = ""
        if excess_group_sent > 0:
            cap_note = (
                f"\nℹ️ <i>Terkirim ke {raw_group_success} grup; dihitung masuk batas & saldo maksimal {counted_group_success} grup "
                f"(batas harian {max_daily_chats} grup).</i>"
            )
        stopped_banner = (
            "\n⚠️ <b>Kuota blast global habis di tengah jalan, proses berhenti otomatis.</b>"
            if global_quota_exhausted
            else ""
        )
        under_note = (
            f"\n👥 <i>Grup &lt; {min_group_members} member terkirim tapi tidak dihitung saldo: <b>{under_member_sent} grup</b>.</i>"
            if under_member_sent > 0
            else ""
        )
        report = (
            "✅ <b>LAPORAN BLAST SELESAI</b>\n"
            f"• Target Grup: <b>{target_groups_count} grup</b> (Min. {min_group_members} member)\n"
            f"• Grup Berhasil Dihitung: <b>{counted_group_success} grup</b> (Terkirim: {raw_group_success} grup)\n"
            f"• Grup Gagal/Terkunci: <b>{group_failed} grup</b>\n"
            f"• Saldo Masuk: <b>+Rp{format_rp(earned_points)}</b>\n"
            f"• Pemakaian Harian: <b>{chats_today_after}/{max_daily_chats} grup</b>"
            f"{under_note}{cap_note}{stopped_banner}{note_line}\n\n"
            + dash_text
        )
        try:
            await bot.send_message(chat_id=chat_id, text=report, parse_mode=ParseMode.HTML, reply_markup=dash_kb)
        except Exception as se:
            logger.error(f"Gagal mengirim laporan blast ke {chat_id}: {se}")
    except Exception as outer_e:
        logger.error(f"Fatal error di _execute_blast_task: {outer_e}", exc_info=True)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ Proses blast terhenti karena kendala: <code>{type(outer_e).__name__}: {outer_e}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    finally:
        context.user_data["blast_running"] = False


async def run_blast_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await ensure_user_joined_or_prompt(update, context):
        return
    user_id = query.from_user.id

    if context.user_data.get("blast_running"):
        await query.answer("⏳ Proses blast sedang berjalan, mohon tunggu...", show_alert=True)
        return

    if get_setting("blast_active") != "1":
        await query.answer("⚠️ Fitur Blast sedang dinonaktifkan sementara oleh admin.", show_alert=True)
        return

    total_global, _, sisa_global = get_global_quota_status()
    if sisa_global <= 0:
        await query.answer(
            f"⏳ Kuota blast harian sudah habis (0/{total_global})! Semua user berhenti otomatis hingga kuota diisi ulang admin atau reset besok.",
            show_alert=True,
        )
        return

    user = get_or_create_user(user_id, query.from_user.username, query.from_user.full_name)
    daily_limit = int(get_setting("daily_limit"))
    is_same_day = user["last_blast_date"] == today_str()
    used_today = user["blast_count_today"] if is_same_day else 0

    if used_today >= daily_limit:
        await query.answer(
            f"⏳ Kuota blast harian kamu sudah habis (maksimal {daily_limit}x/hari). Silakan coba lagi besok!",
            show_alert=True,
        )
        return

    max_daily_chats = get_max_daily_chats()
    chats_today = get_user_chats_today(user)
    if chats_today >= max_daily_chats:
        await query.answer(
            f"⏳ Batas max chat per hari kamu sudah habis ({chats_today}/{max_daily_chats} grup). Silakan coba lagi besok!",
            show_alert=True,
        )
        return

    conn = get_db()
    accounts = conn.execute(
        "SELECT * FROM linked_accounts WHERE user_id = ? AND is_active = 1",
        (user_id,),
    ).fetchall()
    groups = conn.execute(
        "SELECT * FROM synced_groups WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    conn.close()

    if not accounts:
        await query.answer("❌ Belum ada akun tertaut! Silakan TAUTKAN AKUN dulu.", show_alert=True)
        return

    if not groups:
        await query.answer("❌ Daftar grup masih kosong! Klik SYNC GRUP terlebih dahulu.", show_alert=True)
        return

    context.user_data["blast_running"] = True
    try:
        await query.answer()
    except Exception:
        pass

    sisa_chat_user = max(0, max_daily_chats - chats_today)
    await _safe_edit_message(
        query,
        f"🚀 <b>PROSES BLAST DIMULAI...</b>\n\n"
        f"Target Grup: <b>{len(groups)} grup</b> · Sisa Jatah Dihitung: <b>{sisa_chat_user}/{max_daily_chats} grup</b> · Kuota Global: <b>{sisa_global}/{total_global} chat</b>\n"
        "<i>Pesan dikirim ke grup target; di akhir dihitung maksimal sesuai batas harian.</i>",
    )

    chat_id = query.message.chat_id if query.message else user_id
    asyncio.create_task(
        _execute_blast_task(
            bot=context.bot,
            chat_id=chat_id,
            user_id=user_id,
            username=query.from_user.username or "",
            full_name=query.from_user.full_name or "",
            context=context,
        )
    )


# ==============================================================================
# PENARIKAN SALDO (ALUR E-WALLET)
# ==============================================================================
WD_PROVIDERS = ("DANA", "GOPAY", "OVO", "SHOPEEPAY")


async def wd_start_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await ensure_user_joined_or_prompt(update, context):
        return ConversationHandler.END
    user_id = query.from_user.id

    if get_setting("wd_active") != "1":
        await query.answer("⚠️ Penarikan (WD) sedang ditutup sementara oleh admin.", show_alert=True)
        return ConversationHandler.END

    user = get_or_create_user(user_id, query.from_user.username, query.from_user.full_name)
    min_wd = int(get_setting("min_wd"))

    if user["points"] < min_wd:
        await query.answer(
            f"❌ Saldo belum cukup! Minimal WD adalah Rp{format_rp(min_wd)} (Saldo kamu: Rp{format_rp(user['points'])}).",
            show_alert=True,
        )
        return ConversationHandler.END

    await query.answer()
    context.user_data["wd_amount"] = user["points"]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📱 E-WALLET", callback_data="wd_ewallet")],
        [InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")],
    ])
    await query.edit_message_text(
        f"💸 <b>WITHDRAW Rp{format_rp(user['points'])}</b>\n"
        "SILAHKAN PILIH METODE PENARIKAN.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return WAIT_WD_DANA


async def wd_ewallet_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    amount = context.user_data.get("wd_amount", 0)
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💙 DANA", callback_data="wd_prov_DANA"),
            InlineKeyboardButton("💚 GOPAY", callback_data="wd_prov_GOPAY"),
        ],
        [
            InlineKeyboardButton("💜 OVO", callback_data="wd_prov_OVO"),
            InlineKeyboardButton("🧡 SHOPEE PAY", callback_data="wd_prov_SHOPEEPAY"),
        ],
        [InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")],
    ])
    await query.edit_message_text(
        "💳 <b>PILIH E-WALLET DI BAWAHNYA</b>\n"
        f"💰 <b>JUMLAH:</b> Rp{format_rp(amount)}\n"
        "SILAHKAN PILIH METODE PENARIKAN.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return WAIT_WD_DANA


async def wd_provider_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    provider = query.data.replace("wd_prov_", "", 1).upper()
    if provider not in WD_PROVIDERS:
        provider = "DANA"
    amount = context.user_data.get("wd_amount", 0)
    context.user_data["wd_provider"] = provider
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")]])
    await query.edit_message_text(
        "📱 <b>INPUT TUJUAN E-WALLET ANDA</b>\n\n"
        f"💳 <b>PROVIDER:</b> {provider}\n"
        f"💰 <b>JUMLAH:</b> Rp{format_rp(amount)}\n\n"
        "SILAHKAN MASUKAN NOMOR E-WALLET ANDA\n\n"
        "CONTOH: <code>08123456789</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return WAIT_WD_DANA


async def wd_receive_dana(update: Update, context: ContextTypes.DEFAULT_TYPE):
    wallet_num = re.sub(r"\D", "", update.message.text.strip())
    if len(wallet_num) < 8 or len(wallet_num) > 15:
        await update.message.reply_text("❌ Nomor e-wallet tidak valid. Masukkan 8-15 digit angka, contoh: <code>08123456789</code>", parse_mode=ParseMode.HTML)
        return WAIT_WD_DANA

    provider = context.user_data.get("wd_provider")
    if not provider:
        await update.message.reply_text("⚠️ Silakan pilih provider e-wallet terlebih dahulu lewat tombol yang tersedia.")
        return WAIT_WD_DANA

    amount = context.user_data.get("wd_amount", 0)
    context.user_data["wd_dana"] = wallet_num
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ KONFIRMASI", callback_data="wd_confirm_send")],
        [InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")],
    ])
    await update.message.reply_text(
        "🔎 <b>KONFIRMASI WITHDRAW</b>\n\n"
        f"💰 <b>JUMLAH:</b> Rp{format_rp(amount)}\n"
        "💳 <b>TUJUAN:</b> E-WALLET\n"
        f"🏦 <b>PROVIDER:</b> {provider}\n"
        f"📱 <b>NOMOR:</b> <code>{wallet_num}</code>\n\n"
        "APAKAH DATA WITHDRAW BENAR?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return WAIT_WD_NAME


async def wd_receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ KONFIRMASI", callback_data="wd_confirm_send")],
        [InlineKeyboardButton("❌ BATAL", callback_data="cancel_flow")],
    ])
    await update.message.reply_text(
        "Silakan tekan tombol <b>✅ KONFIRMASI</b> untuk memproses withdraw atau <b>❌ BATAL</b> untuk membatalkan.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )
    return WAIT_WD_NAME


async def wd_confirm_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    provider = context.user_data.get("wd_provider", "DANA")
    wallet_num = context.user_data.get("wd_dana", "")
    amount = context.user_data.get("wd_amount", 0)

    if not wallet_num or amount <= 0:
        context.user_data.clear()
        await query.edit_message_text("❌ Sesi penarikan sudah berakhir. Silakan ulangi dari menu WITHDRAW.")
        return ConversationHandler.END

    conn = get_db()
    user = conn.execute("SELECT points FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if not user or user["points"] < amount:
        conn.close()
        context.user_data.clear()
        await query.edit_message_text("❌ Saldo tidak mencukupi untuk WD.")
        return ConversationHandler.END

    now_str = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE users SET points = points - ? WHERE user_id = ?", (amount, user_id))
    cur = conn.execute(
        """
        INSERT INTO withdrawals (user_id, amount, method, wallet_number, dana_number, dana_name, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)
        """,
        (user_id, amount, provider, wallet_num, wallet_num, provider, now_str),
    )
    wd_id = cur.lastrowid
    conn.commit()
    conn.close()

    context.user_data.clear()

    admin_kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ SETUJUI WITHDRAW", callback_data=f"wd_ok_{wd_id}"),
            InlineKeyboardButton("❌ TOLAK WITHDRAW", callback_data=f"wd_no_{wd_id}"),
        ]
    ])
    uname = f"@{query.from_user.username}" if query.from_user.username else str(user_id)
    for adm in ADMIN_IDS:
        try:
            await context.bot.send_message(
                chat_id=adm,
                text=(
                    f"💸 <b>PERMINTAAN WD (#{wd_id})</b>\n"
                    f"User: {uname} (<code>{user_id}</code>)\n"
                    f"Nominal: <b>Rp{format_rp(amount)}</b>\n"
                    f"Metode: <b>{provider}</b>\n"
                    f"Nomor: <code>{wallet_num}</code>\n"
                    f"Waktu: {now_str}"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=admin_kb,
            )
        except Exception as e:
            logger.warning(f"Gagal kirim notif WD ke admin {adm}: {e}")

    await query.edit_message_text(
        "✅ WITHDRAW BERHASIL DI PROSES SILAHKAN TUNGGU 1-3 MENIT TERIMAKASIH."
    )
    dash_text, dash_kb = build_dashboard_view(user_id)
    await context.bot.send_message(chat_id=user_id, text=dash_text, parse_mode=ParseMode.HTML, reply_markup=dash_kb)
    return ConversationHandler.END


async def admin_wd_action_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id not in ADMIN_IDS:
        await query.answer("❌ Khusus admin!", show_alert=True)
        return

    data = query.data
    parts = data.split("_")
    action = parts[1]
    wd_id = int(parts[2])

    conn = get_db()
    wd = conn.execute("SELECT * FROM withdrawals WHERE id = ?", (wd_id,)).fetchone()
    if not wd or wd["status"] != "PENDING":
        conn.close()
        await query.answer("Permintaan WD ini sudah diproses sebelumnya.", show_alert=True)
        return

    provider_wd = (wd["method"] if "method" in wd.keys() and wd["method"] else "DANA").upper()
    nomor_wd = wd["wallet_number"] if "wallet_number" in wd.keys() and wd["wallet_number"] else (wd["dana_number"] or "-")

    if action == "ok":
        conn.execute("UPDATE withdrawals SET status = 'APPROVED' WHERE id = ?", (wd_id,))
        conn.commit()
        conn.close()
        await query.edit_message_text(
            query.message.text + "\n\n✅ <b>STATUS: APPROVED (DIBAYAR)</b>",
            parse_mode=ParseMode.HTML,
        )
        try:
            await context.bot.send_message(
                chat_id=wd["user_id"],
                text=(
                    "💸 WD SUKSES\n\n"
                    "💳 Tujuan   : E-Wallet\n"
                    f"🏦 Provider : {provider_wd}\n"
                    f"📱 Nomor    : {nomor_wd}\n"
                    f"💵 Nominal  : Rp{format_rp(wd['amount'])}\n\n"
                    "✅WITHDRAW BERHASIL SILAHKAN CEK REKENING ANDA."
                ),
            )
        except Exception:
            pass
    else:
        conn.execute("UPDATE withdrawals SET status = 'REJECTED' WHERE id = ?", (wd_id,))
        conn.execute("UPDATE users SET points = points + ? WHERE user_id = ?", (wd["amount"], wd["user_id"]))
        conn.commit()
        conn.close()
        await query.edit_message_text(
            query.message.text + "\n\n❌ <b>STATUS: DITOLAK & SALDO DIKEMBALIKAN</b>",
            parse_mode=ParseMode.HTML,
        )
        try:
            await context.bot.send_message(
                chat_id=wd["user_id"],
                text="❌WITHDRAW DI TOLAK KARENA METODE PENARIKAN TIDAK SESUAI",
            )
        except Exception:
            pass


# ==============================================================================
# INFO PROFIL & LOGOUT AKUN
# ==============================================================================
async def _remove_accounts_from_blast(user_id: int, targets):
    conn = get_db()
    removed_info = []
    for acc in targets:
        conn.execute(
            "UPDATE linked_accounts SET is_active = 0, session_string = '' WHERE id = ? AND user_id = ?",
            (acc["id"], user_id),
        )
        conn.execute(
            "DELETE FROM synced_groups WHERE account_id = ? AND user_id = ?",
            (acc["id"], user_id),
        )
        conn.execute(
            "DELETE FROM synced_contacts WHERE account_id = ? AND user_id = ?",
            (acc["id"], user_id),
        )
        removed_info.append(f"• <code>{acc['phone']}</code> ({acc['tg_name']})")
    conn.commit()
    conn.close()
    return removed_info


async def logout_account_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_user_joined_or_prompt(update, context):
        return
    user_id = update.effective_user.id
    args = context.args or []

    conn = get_db()
    accounts = conn.execute(
        "SELECT * FROM linked_accounts WHERE user_id = ? AND is_active = 1 ORDER BY id ASC",
        (user_id,),
    ).fetchall()
    conn.close()

    if not accounts:
        await update.message.reply_text("❌ Kamu belum memiliki akun aktif yang tertaut untuk dikeluarkan dari blast.")
        return

    if not args:
        lines = []
        for idx, acc in enumerate(accounts, 1):
            uname = f"@{acc['tg_username']}" if acc["tg_username"] else "-"
            lines.append(f"{idx}. <code>{acc['phone']}</code> ({acc['tg_name']} · {uname})")
        await update.message.reply_text(
            "🔓 <b>KELUARKAN AKUN DARI BLAST</b>\n\n"
            "Pilih nomor urut akun yang ingin dikeluarkan dari blast:\n"
            + "\n".join(lines)
            + "\n\nContoh:\n"
            "• <code>/logout 1</code> (keluarkan akun nomor 1)\n"
            "• <code>/logoutall</code> (keluarkan semua akun)",
            parse_mode=ParseMode.HTML,
        )
        return

    target_arg = args[0].strip()
    if not target_arg.isdigit():
        await update.message.reply_text(
            "⚠️ Gunakan nomor urut akun, contoh: <code>/logout 1</code> atau <code>/logoutall</code> untuk mengeluarkan semua akun.",
            parse_mode=ParseMode.HTML,
        )
        return

    idx_num = int(target_arg)
    if idx_num < 1 or idx_num > len(accounts):
        await update.message.reply_text(
            "⚠️ Nomor akun tidak ditemukan. Ketik <code>/logout</code> tanpa angka untuk melihat nomor urut akun aktif.",
            parse_mode=ParseMode.HTML,
        )
        return

    removed_info = await _remove_accounts_from_blast(user_id, [accounts[idx_num - 1]])
    await update.message.reply_text(
        "✅ <b>Akun Berhasil Dikeluarkan dari Blast!</b>\n"
        + "\n".join(removed_info)
        + "\n\nAkun tidak akan dipakai lagi saat proses blast maupun sinkronisasi.",
        parse_mode=ParseMode.HTML,
    )


async def logout_all_accounts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await ensure_user_joined_or_prompt(update, context):
        return
    user_id = update.effective_user.id

    conn = get_db()
    accounts = conn.execute(
        "SELECT * FROM linked_accounts WHERE user_id = ? AND is_active = 1 ORDER BY id ASC",
        (user_id,),
    ).fetchall()
    conn.close()

    if not accounts:
        await update.message.reply_text("❌ Kamu belum memiliki akun aktif yang tertaut untuk dikeluarkan dari blast.")
        return

    removed_info = await _remove_accounts_from_blast(user_id, list(accounts))
    await update.message.reply_text(
        "✅ <b>Semua Akun Berhasil Dikeluarkan dari Blast!</b>\n"
        + "\n".join(removed_info)
        + "\n\nSemua akun tidak akan dipakai lagi saat proses blast maupun sinkronisasi.",
        parse_mode=ParseMode.HTML,
    )


async def info_account_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not await ensure_user_joined_or_prompt(update, context):
        return
    await query.answer()
    user_id = query.from_user.id

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    accounts = conn.execute(
        "SELECT * FROM linked_accounts WHERE user_id = ? ORDER BY id ASC",
        (user_id,),
    ).fetchall()
    wds = conn.execute(
        "SELECT * FROM withdrawals WHERE user_id = ? ORDER BY id DESC LIMIT 5",
        (user_id,),
    ).fetchall()
    conn.close()

    acc_lines = []
    for idx, a in enumerate(accounts, 1):
        st = "AKTIF" if a["is_active"] else "AKTIF/LOG OUT"
        acc_lines.append(f" {idx}. {a['phone']}\n⏳STATUS: {st}")
    acc_block = "\n".join(acc_lines) if acc_lines else "Belum ada akun tertaut."

    wd_lines = []
    for idx, w in enumerate(wds, 1):
        wd_lines.append(f"#{idx}. Rp{format_rp(w['amount'])}\n⏳ STATUS: {w['status']}")
    wd_block = "\n".join(wd_lines) if wd_lines else "#1. Rp0\n⏳ STATUS:"

    total_chat_user = (user["total_chats_sent"] if "total_chats_sent" in user.keys() else 0) if user else 0
    max_daily_chats = get_max_daily_chats()
    chats_today = get_user_chats_today(user)

    text = (
        "👤 INFO PROFIL KAMU\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        f"• ID Telegram: {user_id}\n"
        f"• Saldo Saat Ini: Rp{format_rp(user['points'] if user else 0)}\n"
        f"• Grup Dihitung Hari Ini: {chats_today}/{max_daily_chats} grup\n"
        f"• Total Grup Dihitung: {total_chat_user} grup\n\n"
        f"📱 Daftar Akun Tertaut:\n{acc_block}\n\n"
        f"🧾 5 RIWAYAT WD TERAKHIR:\n{wd_block}"
    )

    kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ KEMBALI KE DASHBOARD", callback_data="menu_refresh")]])
    await query.edit_message_text(text, reply_markup=kb)


# ==============================================================================
# PERINTAH KHUSUS ADMIN
# ==============================================================================
def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def admin_help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    conn = get_db()
    total_users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    total_accs = conn.execute("SELECT COUNT(*) AS c FROM linked_accounts WHERE is_active = 1").fetchone()["c"]
    total_grps = conn.execute("SELECT COUNT(*) AS c FROM synced_groups").fetchone()["c"]
    pending_wds = conn.execute("SELECT COUNT(*) AS c FROM withdrawals WHERE status = 'PENDING'").fetchone()["c"]
    conn.close()

    max_daily_chats = get_max_daily_chats()
    total_global, _, sisa_global = get_global_quota_status()
    current_text = get_setting("blast_text").replace("\\n", "\n")
    poin_mode = "OPEN (Terhitung)" if get_setting("point_earning_open") == "1" else "CLOSE (Tidak Terhitung)"

    msg = (
        "🛠️ <b>PANEL ADMIN BOT BLAST</b>\n"
        "━━━━━━━━━━━━━━━━━━━\n"
        f"• Total User: <b>{total_users}</b>\n"
        f"• Akun Tertaut Aktif: <b>{total_accs}</b>\n"
        f"• Total Grup Tersinkron: <b>{total_grps}</b>\n"
        f"• WD Pending: <b>{pending_wds}</b>\n"
        f"• Max Grup Dihitung/Hari: <b>{max_daily_chats} grup</b>\n"
        f"• Kuota Blast Global: <b>{sisa_global}/{total_global} chat</b>\n"
        f"• Hitung Poin Blast: <b>{poin_mode}</b>\n\n"
        "<b>Perintah Admin:</b>\n"
        "• <code>/bc pesan</code> (atau reply pesan dengan <code>/bc</code>) — Broadcast ke semua user bot\n"
        "• <code>/listuser</code> — Lihat detail semua user\n"
        "• <code>/blastotomatis</code> — Blast semua akun aktif ke semua grup (user Rp0, tanpa potong kuota)\n"
        "• <code>/setmaxchat 30</code> — Atur batas maksimal grup dihitung/hari per user\n"
        "• <code>/setminmember 100</code> — Atur minimal member grup agar dihitung saldo\n"
        "• <code>/kuotablast 500</code> — Atur & reset kuota blast global\n"
        "• <code>/open</code> — Aktifkan hitung poin saat blast\n"
        "• <code>/close</code> — Matikan hitung poin saat blast\n"
        "• <code>/settext teks_baru</code> — Ubah pesan blast\n"
        "• <code>/settarif 100</code> — Ubah poin per grup\n"
        "• <code>/setminwd 15000</code> — Ubah minimal WD\n"
        "• <code>/setlimit 3</code> — Ubah maksimal blast per hari\n"
        "• <code>/setdelay 3</code> — Ubah jeda antar grup (detik)\n"
        "• <code>/blastopen</code> & <code>/blastclose</code> — Buka/Tutup Blast\n"
        "• <code>/wdopen</code> & <code>/wdclose</code> — Buka/Tutup WD\n"
        "• <code>/addpoin user_id jumlah</code> — Tambah/kurangi poin user\n"
        "• <code>/backupdb</code> — Download file database SQLite\n\n"
        f"📝 <b>Teks Blast Saat Ini:</b>\n{current_text}"
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


async def _execute_admin_auto_blast(bot, admin_chat_id: int, application: Application):
    try:
        conn = get_db()
        accounts = conn.execute(
            "SELECT * FROM linked_accounts WHERE is_active = 1 ORDER BY id ASC"
        ).fetchall()
        conn.close()

        if not accounts:
            await bot.send_message(
                chat_id=admin_chat_id,
                text="❌ Tidak ada akun tertaut aktif untuk menjalankan /blastotomatis.",
            )
            return

        blast_msg = get_setting("blast_text").replace("\\n", "\n")
        delay_sec = max(0.3, min(float(get_setting("blast_delay") or "1.5"), 15.0))
        effective_delay = min(delay_sec, 1.0)

        total_accounts = len(accounts)
        active_valid_accounts = 0
        total_groups_targeted = 0
        total_groups_sent = 0
        total_groups_failed = 0
        error_notes = []

        for acc in accounts:
            def _blast_all_groups_for_account(session_str, msg_text, delay_s):
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                res = {
                    "ok": 0,
                    "fail": 0,
                    "targeted": 0,
                    "unauthorized": False,
                    "notes": [],
                    "groups_found": [],
                }
                cl = TelegramClient(
                    StringSession(session_str),
                    API_ID,
                    API_HASH,
                    connection_retries=1,
                    retry_delay=1,
                    timeout=8,
                )

                async def _work():
                    await asyncio.wait_for(cl.connect(), timeout=8)
                    if not await asyncio.wait_for(cl.is_user_authorized(), timeout=6):
                        res["unauthorized"] = True
                        await cl.disconnect()
                        return

                    # Ambil seluruh grup langsung dari dialog akun (khusus grup saja, tanpa DM/kontak)
                    group_dialogs = []
                    async for dialog in cl.iter_dialogs():
                        if dialog.is_group:
                            entity = dialog.entity
                            uname = getattr(entity, "username", "") or ""
                            group_dialogs.append((dialog.id, dialog.title or "Grup Tanpa Nama", uname))

                    res["groups_found"] = group_dialogs
                    res["targeted"] = len(group_dialogs)

                    for chat_id, title, _ in group_dialogs:
                        try:
                            await asyncio.wait_for(cl.send_message(chat_id, msg_text), timeout=8)
                            res["ok"] += 1
                            await asyncio.sleep(delay_s)
                        except FloodWaitError as fw:
                            if fw.seconds <= 5:
                                await asyncio.sleep(fw.seconds + 0.5)
                                try:
                                    await asyncio.wait_for(cl.send_message(chat_id, msg_text), timeout=8)
                                    res["ok"] += 1
                                except Exception as e2:
                                    res["fail"] += 1
                                    res["notes"].append(f"Grup {title}: {type(e2).__name__}")
                            else:
                                res["fail"] += 1
                                res["notes"].append(f"FloodWait {fw.seconds}d")
                                break
                        except (ChatWriteForbiddenError, ChannelPrivateError, UserBannedInChannelError) as pe:
                            res["fail"] += 1
                            res["notes"].append(f"Grup {title}: {type(pe).__name__}")
                        except Exception as ge:
                            res["fail"] += 1
                            res["notes"].append(f"Grup {title}: {type(ge).__name__}")

                    try:
                        await asyncio.wait_for(cl.disconnect(), timeout=3)
                    except Exception:
                        pass

                try:
                    loop.run_until_complete(_work())
                except Exception as exc:
                    res["notes"].append(f"Worker: {type(exc).__name__}")
                    try:
                        loop.run_until_complete(asyncio.wait_for(cl.disconnect(), timeout=2))
                    except Exception:
                        pass
                finally:
                    try:
                        pending = asyncio.all_tasks(loop)
                        for p in pending:
                            p.cancel()
                        if pending:
                            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    except Exception:
                        pass
                    loop.close()
                return res

            try:
                acc_res = await asyncio.wait_for(
                    asyncio.to_thread(
                        _blast_all_groups_for_account,
                        acc["session_string"],
                        blast_msg,
                        effective_delay,
                    ),
                    timeout=240,
                )
                if acc_res["unauthorized"]:
                    conn = get_db()
                    conn.execute("UPDATE linked_accounts SET is_active = 0 WHERE id = ?", (acc["id"],))
                    conn.commit()
                    conn.close()
                    error_notes.append(f"Akun {acc['phone']} expired")
                else:
                    active_valid_accounts += 1
                    # Perbarui daftar synced_groups milik akun tersebut sekalian
                    if acc_res["groups_found"]:
                        conn = get_db()
                        conn.execute("DELETE FROM synced_groups WHERE account_id = ?", (acc["id"],))
                        for gid, gtitle, guname in acc_res["groups_found"]:
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO synced_groups (user_id, account_id, chat_id, title, username)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (acc["user_id"], acc["id"], gid, gtitle, guname),
                            )
                        conn.commit()
                        conn.close()

                total_groups_targeted += acc_res["targeted"]
                total_groups_sent += acc_res["ok"]
                total_groups_failed += acc_res["fail"]
                error_notes.extend(acc_res["notes"])
            except Exception as e:
                logger.error(f"Error /blastotomatis akun {acc['phone']}: {e}")
                error_notes.append(f"Koneksi {acc['phone']}: {type(e).__name__}")

        note_line = ""
        if error_notes:
            note_line = "\n<i>Catatan: " + ", ".join(error_notes[:5]) + "</i>"

        report = (
            "🤖 <b>LAPORAN BLAST OTOMATIS ADMIN SELESAI</b>\n"
            "━━━━━━━━━━━━━━━━━━━\n"
            f"• Total Akun Diproses: <b>{active_valid_accounts}/{total_accounts} akun</b>\n"
            f"• Total Target Grup: <b>{total_groups_targeted} grup</b>\n"
            f"• Grup Terkirim: <b>{total_groups_sent} grup</b>\n"
            f"• Grup Gagal/Terkunci: <b>{total_groups_failed} grup</b>\n"
            "• Bayaran/Saldo User: <b>Rp0 (Mode Admin)</b>\n"
            "• Target Kirim: <b>Khusus Semua Grup</b>"
            f"{note_line}"
        )
        await bot.send_message(chat_id=admin_chat_id, text=report, parse_mode=ParseMode.HTML)
    except Exception as outer_e:
        logger.error(f"Fatal error di _execute_admin_auto_blast: {outer_e}", exc_info=True)
        try:
            await bot.send_message(
                chat_id=admin_chat_id,
                text=f"⚠️ Proses /blastotomatis terhenti karena kendala: <code>{type(outer_e).__name__}: {outer_e}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    finally:
        application.bot_data["admin_auto_blast_running"] = False


async def blastotomatis_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    if context.application.bot_data.get("admin_auto_blast_running"):
        await update.message.reply_text("⏳ Proses <code>/blastotomatis</code> sedang berjalan, harap tunggu hingga selesai.", parse_mode=ParseMode.HTML)
        return

    conn = get_db()
    acc_count = conn.execute("SELECT COUNT(*) AS c FROM linked_accounts WHERE is_active = 1").fetchone()["c"]
    conn.close()

    if acc_count == 0:
        await update.message.reply_text("❌ Belum ada akun tertaut aktif di database untuk menjalankan blast otomatis.")
        return

    context.application.bot_data["admin_auto_blast_running"] = True
    await update.message.reply_text(
        "🤖 <b>MEMULAI BLAST OTOMATIS ADMIN...</b>\n\n"
        f"• Akun Aktif Terdeteksi: <b>{acc_count} akun</b>\n"
        "• Target: <b>Khusus Semua Grup</b> (tanpa DM/kontak)\n"
        "• Saldo User: <b>Tidak bertambah (Rp0)</b>\n"
        "• Kuota Blast Global: <b>Tidak terpotong</b>\n\n"
        "<i>Laporan lengkap akan dikirim setelah semua akun selesai diproses.</i>",
        parse_mode=ParseMode.HTML,
    )

    asyncio.create_task(
        _execute_admin_auto_blast(
            bot=context.bot,
            admin_chat_id=update.effective_chat.id,
            application=context.application,
        )
    )


async def _execute_broadcast_to_users(
    bot,
    admin_chat_id: int,
    application: Application,
    source_chat_id: int = None,
    source_message_id: int = None,
    text_msg: str = None,
):
    try:
        conn = get_db()
        rows = conn.execute("SELECT user_id FROM users ORDER BY user_id ASC").fetchall()
        conn.close()

        user_ids = [r["user_id"] for r in rows]
        total_targets = len(user_ids)
        sent_ok = 0
        sent_fail = 0

        for uid in user_ids:
            try:
                if source_chat_id is not None and source_message_id is not None:
                    await bot.copy_message(
                        chat_id=uid,
                        from_chat_id=source_chat_id,
                        message_id=source_message_id,
                    )
                else:
                    await bot.send_message(
                        chat_id=uid,
                        text=text_msg,
                        parse_mode=ParseMode.HTML,
                    )
                sent_ok += 1
            except Exception as e:
                logger.debug(f"Broadcast gagal ke user {uid}: {e}")
                sent_fail += 1
            await asyncio.sleep(0.05)

        report = (
            "📣 <b>LAPORAN BROADCAST (/bc) SELESAI</b>\n"
            "━━━━━━━━━━━━━━━━━━━\n"
            f"• Total Target User: <b>{total_targets} user</b>\n"
            f"• Berhasil Terkirim: <b>{sent_ok} user</b>\n"
            f"• Gagal / Blokir Bot: <b>{sent_fail} user</b>"
        )
        await bot.send_message(chat_id=admin_chat_id, text=report, parse_mode=ParseMode.HTML)
    except Exception as outer_e:
        logger.error(f"Fatal error di _execute_broadcast_to_users: {outer_e}", exc_info=True)
        try:
            await bot.send_message(
                chat_id=admin_chat_id,
                text=f"⚠️ Proses /bc terhenti karena kendala: <code>{type(outer_e).__name__}: {outer_e}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    finally:
        application.bot_data["admin_bc_running"] = False


async def bc_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    if context.application.bot_data.get("admin_bc_running"):
        await update.message.reply_text(
            "⏳ Proses broadcast <code>/bc</code> sedang berjalan, harap tunggu hingga selesai.",
            parse_mode=ParseMode.HTML,
        )
        return

    reply_msg = update.message.reply_to_message
    raw_text = update.message.text.partition(" ")[2].strip() if update.message.text else ""

    if not reply_msg and not raw_text:
        await update.message.reply_text(
            "📣 <b>CARA MENGGUNAKAN BROADCAST (/bc)</b>\n\n"
            "1. Ketik langsung: <code>/bc Isi pengumuman untuk semua user</code>\n"
            "2. Atau balas (reply) pesan/foto/video/file apa saja dengan perintah <code>/bc</code>.",
            parse_mode=ParseMode.HTML,
        )
        return

    conn = get_db()
    total_users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    conn.close()

    if total_users == 0:
        await update.message.reply_text("❌ Belum ada user terdaftar di database.")
        return

    context.application.bot_data["admin_bc_running"] = True
    await update.message.reply_text(
        f"📣 <b>MEMULAI BROADCAST KE {total_users} USER...</b>\n"
        "<i>Laporan pengiriman akan dikirim setelah selesai.</i>",
        parse_mode=ParseMode.HTML,
    )

    if reply_msg:
        asyncio.create_task(
            _execute_broadcast_to_users(
                bot=context.bot,
                admin_chat_id=update.effective_chat.id,
                application=context.application,
                source_chat_id=reply_msg.chat_id,
                source_message_id=reply_msg.message_id,
            )
        )
    else:
        asyncio.create_task(
            _execute_broadcast_to_users(
                bot=context.bot,
                admin_chat_id=update.effective_chat.id,
                application=context.application,
                text_msg=raw_text,
            )
        )


async def listuser_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    conn = get_db()
    users = conn.execute(
        "SELECT user_id, username, points, COALESCE(total_chats_sent, 0) AS total_chats FROM users ORDER BY points DESC, user_id ASC"
    ).fetchall()
    accounts = conn.execute(
        "SELECT id, user_id, phone, is_active FROM linked_accounts ORDER BY id ASC"
    ).fetchall()
    conn.close()

    if not users:
        await update.message.reply_text("📝DETAIL INFORMASI ALL USER\n\nBelum ada user terdaftar.")
        return

    acc_by_user = {}
    for a in accounts:
        acc_by_user.setdefault(a["user_id"], []).append(a)

    blocks = []
    for u in users:
        uname_raw = (u["username"] or "").strip().lstrip("@")
        user_display = f"@{uname_raw}" if uname_raw else "-"
        uid = u["user_id"]
        saldo = format_rp(u["points"] or 0)
        total_chat = u["total_chats"] or 0
        u_accs = acc_by_user.get(uid, [])
        if u_accs:
            acc_lines = []
            for idx, a in enumerate(u_accs, 1):
                st_label = "AKTIF" if a["is_active"] else "AKTIF/LOG OUT"
                acc_lines.append(f"{idx}. {a['phone']}\n⏳STATUS: {st_label}")
            acc_block = "\n".join(acc_lines)
        else:
            acc_block = "-"

        blocks.append(
            f"👤USER: {user_display}\n"
            f"🆔USER: {uid}\n"
            f"💰SALDO: Rp{saldo}\n"
            f"📑TOTAL CHAT: {total_chat}\n"
            f"📱AKUN TERTAUT:\n{acc_block}"
        )

    header = "📝DETAIL INFORMASI ALL USER\n\n"
    current_msg = header
    for blk in blocks:
        addition = blk + "\n\n"
        if len(current_msg) + len(addition) > 3800:
            await update.message.reply_text(current_msg.strip())
            current_msg = addition
        else:
            current_msg += addition

    if current_msg.strip():
        await update.message.reply_text(current_msg.strip())


async def setmaxchat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        curr_max = get_max_daily_chats()
        await update.message.reply_text(
            f"💬 <b>PENGATURAN MAX GRUP DIHITUNG PER HARI</b>\n"
            f"• Batas Saat Ini: <b>{curr_max} grup/hari per user</b>\n\n"
            "Untuk mengubah batas maksimal grup yang dihitung per hari:\n"
            "<code>/setmaxchat 30</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    new_max = int(context.args[0])
    if new_max < 1:
        await update.message.reply_text("⚠️ Masukkan angka minimal 1 untuk batas grup per hari.")
        return

    set_setting("max_daily_chats", str(new_max))
    await update.message.reply_text(
        f"✅ Batas maksimal grup dihitung per hari berhasil diatur menjadi <b>{new_max} grup/hari</b> per user.",
        parse_mode=ParseMode.HTML,
    )


async def setminmember_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        curr_min = get_min_group_members()
        await update.message.reply_text(
            f"👥 <b>PENGATURAN MINIMAL MEMBER GRUP</b>\n"
            f"• Minimal Saat Ini: <b>{curr_min} member</b>\n\n"
            "Untuk mengubah minimal member grup agar dihitung ke saldo &amp; batas harian:\n"
            "<code>/setminmember 100</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    new_min = int(context.args[0])
    if new_min < 0:
        await update.message.reply_text("⚠️ Masukkan angka minimal 0 untuk batas member grup.")
        return

    set_setting("min_group_members", str(new_min))
    await update.message.reply_text(
        f"✅ Minimal member grup berhasil diatur menjadi <b>{new_min} member</b>.",
        parse_mode=ParseMode.HTML,
    )


async def kuotablast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        total_global, used_global, sisa_global = get_global_quota_status()
        await update.message.reply_text(
            f"🔥 <b>STATUS KUOTA BLAST GLOBAL</b>\n"
            f"• Total Kuota: <b>{total_global}</b>\n"
            f"• Terpakai: <b>{used_global}</b>\n"
            f"• Sisa Kuota: <b>{sisa_global}</b>\n\n"
            "Untuk mengatur & mereset kuota blast global:\n"
            "<code>/kuotablast 500</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    new_quota = int(context.args[0])
    set_setting("global_quota_total", str(new_quota))
    set_setting("global_quota_used", "0")
    set_setting("global_quota_date", today_str())
    await update.message.reply_text(
        f"✅ Kuota blast global berhasil diatur menjadi <b>{new_quota} chat</b> (sisa <b>{new_quota}/{new_quota}</b>).\n"
        "Semua user bisa langsung blast rebutan hingga kuota habis!",
        parse_mode=ParseMode.HTML,
    )


async def settext_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    raw = update.message.text.partition(" ")[2].strip()
    if not raw:
        await update.message.reply_text("Format: <code>/settext Isi pesan blast baru</code>", parse_mode=ParseMode.HTML)
        return
    set_setting("blast_text", raw)
    await update.message.reply_text("✅ Teks pesan blast berhasil diperbarui!")


async def settarif_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Format: <code>/settarif 100</code>", parse_mode=ParseMode.HTML)
        return
    set_setting("point_per_group", context.args[0])
    await update.message.reply_text(f"✅ Tarif diubah menjadi <b>Rp{format_rp(int(context.args[0]))}/grup</b>.", parse_mode=ParseMode.HTML)


async def setminwd_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Format: <code>/setminwd 15000</code>", parse_mode=ParseMode.HTML)
        return
    set_setting("min_wd", context.args[0])
    await update.message.reply_text(f"✅ Minimal WD diubah menjadi <b>Rp{format_rp(int(context.args[0]))}</b>.", parse_mode=ParseMode.HTML)


async def setlimit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Format: <code>/setlimit 3</code>", parse_mode=ParseMode.HTML)
        return
    set_setting("daily_limit", context.args[0])
    await update.message.reply_text(f"✅ Kuota harian diubah menjadi <b>{context.args[0]}x/hari</b>.", parse_mode=ParseMode.HTML)


async def setdelay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Format: <code>/setdelay 3</code>", parse_mode=ParseMode.HTML)
        return
    try:
        val = float(context.args[0])
        set_setting("blast_delay", str(val))
        await update.message.reply_text(f"✅ Delay blast diubah menjadi <b>{val} detik</b>.", parse_mode=ParseMode.HTML)
    except ValueError:
        await update.message.reply_text("Masukkan angka detik yang valid.")


async def blastopen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    set_setting("blast_active", "1")
    await update.message.reply_text("🟢 Blast dibuka! Status Blast sekarang: <b>ON</b>", parse_mode=ParseMode.HTML)


async def blastclose_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    set_setting("blast_active", "0")
    await update.message.reply_text("🔴 Blast ditutup! Status Blast sekarang: <b>OFF</b>", parse_mode=ParseMode.HTML)


async def wdopen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    set_setting("wd_active", "1")
    await update.message.reply_text("🟢 WD dibuka! Status WD sekarang: <b>ON</b>", parse_mode=ParseMode.HTML)


async def wdclose_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    set_setting("wd_active", "0")
    await update.message.reply_text("🔴 WD ditutup! Status WD sekarang: <b>OFF</b>", parse_mode=ParseMode.HTML)


async def addpoin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Format: <code>/addpoin user_id jumlah</code>", parse_mode=ParseMode.HTML)
        return
    try:
        uid = int(context.args[0])
        amt = int(context.args[1])
        get_or_create_user(uid)
        conn = get_db()
        conn.execute("UPDATE users SET points = points + ? WHERE user_id = ?", (amt, uid))
        conn.commit()
        conn.close()
        await update.message.reply_text(f"✅ Berhasil menambahkan <b>Rp{format_rp(amt)}</b> ke user <code>{uid}</code>.", parse_mode=ParseMode.HTML)
    except ValueError:
        await update.message.reply_text("User ID dan jumlah harus berupa angka.")


async def open_poin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    set_setting("point_earning_open", "1")
    await update.message.reply_text("🟢 Mode <b>OPEN</b> aktif: poin saat blast akan terhitung ke saldo.", parse_mode=ParseMode.HTML)


async def close_poin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    set_setting("point_earning_open", "0")
    await update.message.reply_text("🔴 Mode <b>CLOSE</b> aktif: poin saat blast tidak terhitung ke saldo.", parse_mode=ParseMode.HTML)


async def backupdb_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "rb") as f:
            await update.message.reply_document(document=f, filename=DB_FILE, caption="📦 Backup database SQLite")
    else:
        await update.message.reply_text("Database belum terbentuk.")


# ==============================================================================
# MAIN ENTRYPOINT
# ==============================================================================
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    link_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(link_start_cb, pattern="^menu_link$")],
        states={
            WAIT_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_phone)],
            WAIT_OTP: [
                CallbackQueryHandler(resend_otp_cb, pattern="^resend_otp$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_otp),
            ],
            WAIT_2FA: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_2fa)],
        },
        fallbacks=[CallbackQueryHandler(cancel_flow_cb, pattern="^cancel_flow$")],
        allow_reentry=True,
    )

    wd_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(wd_start_cb, pattern="^menu_wd$")],
        states={
            WAIT_WD_DANA: [
                CallbackQueryHandler(wd_ewallet_cb, pattern="^wd_ewallet$"),
                CallbackQueryHandler(wd_provider_cb, pattern="^wd_prov_(DANA|GOPAY|OVO|SHOPEEPAY)$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, wd_receive_dana),
            ],
            WAIT_WD_NAME: [
                CallbackQueryHandler(wd_confirm_cb, pattern="^wd_confirm_send$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, wd_receive_name),
            ],
        },
        fallbacks=[CallbackQueryHandler(cancel_flow_cb, pattern="^cancel_flow$")],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("logout", logout_account_cmd))
    app.add_handler(CommandHandler("logoutall", logout_all_accounts_cmd))
    app.add_handler(CommandHandler("admin", admin_help_cmd))
    app.add_handler(CommandHandler("bc", bc_cmd))
    app.add_handler(CommandHandler("listuser", listuser_cmd))
    app.add_handler(CommandHandler("blastotomatis", blastotomatis_cmd))
    app.add_handler(CommandHandler("setmaxchat", setmaxchat_cmd))
    app.add_handler(CommandHandler("setminmember", setminmember_cmd))
    app.add_handler(CommandHandler("kuotablast", kuotablast_cmd))
    app.add_handler(CommandHandler("open", open_poin_cmd))
    app.add_handler(CommandHandler("close", close_poin_cmd))
    app.add_handler(CommandHandler("settext", settext_cmd))
    app.add_handler(CommandHandler("settarif", settarif_cmd))
    app.add_handler(CommandHandler("setminwd", setminwd_cmd))
    app.add_handler(CommandHandler("setlimit", setlimit_cmd))
    app.add_handler(CommandHandler("setdelay", setdelay_cmd))
    app.add_handler(CommandHandler("blastopen", blastopen_cmd))
    app.add_handler(CommandHandler("blastclose", blastclose_cmd))
    app.add_handler(CommandHandler("wdopen", wdopen_cmd))
    app.add_handler(CommandHandler("wdclose", wdclose_cmd))
    app.add_handler(CommandHandler("addpoin", addpoin_cmd))
    app.add_handler(CommandHandler("backupdb", backupdb_cmd))

    app.add_handler(link_conv)
    app.add_handler(wd_conv)

    app.add_handler(CallbackQueryHandler(check_join_cb, pattern="^check_join$"))
    app.add_handler(CallbackQueryHandler(refresh_cb, pattern="^menu_refresh$"))
    app.add_handler(CallbackQueryHandler(sync_groups_cb, pattern="^menu_sync$"))
    app.add_handler(CallbackQueryHandler(run_blast_cb, pattern="^menu_blast$"))
    app.add_handler(CallbackQueryHandler(info_account_cb, pattern="^menu_info$"))
    app.add_handler(CallbackQueryHandler(admin_wd_action_cb, pattern="^wd_(ok|no)_\d+$"))

    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
        logger.error("Unhandled exception in bot:", exc_info=context.error)
        try:
            if isinstance(update, Update) and update.effective_user:
                context.user_data.pop("blast_running", None)
        except Exception:
            pass

    app.add_error_handler(error_handler)

    logger.info("Bot Blast berjalan...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
