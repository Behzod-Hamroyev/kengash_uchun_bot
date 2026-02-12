import asyncio
import logging
from html import escape
from aiogram.filters import BaseFilter
from aiogram.utils.keyboard import ReplyKeyboardBuilder
from aiogram.types import ReplyKeyboardMarkup
from database import get_db, get_user_role

logger = logging.getLogger(__name__)

# Global dictionary to manage active timer tasks
active_timers = {}


class RoleFilter(BaseFilter):
    """Aiogram filter that checks user role from DB before handler runs.
    Prevents handlers from silently swallowing events for wrong roles."""
    def __init__(self, roles):
        self.roles = roles if isinstance(roles, (list, tuple, set)) else [roles]

    async def __call__(self, event) -> bool:
        try:
            role = await get_user_role(event.from_user.id)
            return role in self.roles
        except Exception as e:
            logger.warning(f"RoleFilter DB xatolik: {e}")
            return False

def get_menu_keyboard(role: str, jury_count=0, has_chairman=False, active_session=False) -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()

    if role == "dev":
        builder.button(text="📋 Adminlar ro'yxati")
        builder.button(text="➕ Admin qo'shish")

    elif role == "admin":
        if active_session:
            # DURING VOTING: Only show Results
            builder.button(text="📊 Natijalar")
        else:
            # OUTSIDE VOTING: Management buttons only (No Results button)
            builder.button(text="📨 Hakam taklif havolasi")
            builder.button(text="✏️ Ismni o'zgartirish")

            if jury_count > 0:
                builder.button(text="👑 Rais tayinlash")
                builder.button(text="📋 Hakamlar ro'yxati")

            if has_chairman:
                builder.button(text="🗳 Yangi sessiya")

    elif role == "chairman":
        builder.button(text="📊 Natijalar")
        builder.button(text="👤 Profilim")

    elif role == "jury":
        builder.button(text="📊 Natijalar")
        builder.button(text="👤 Profilim")

    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)

async def get_detailed_results(s_id):
    db = await get_db()
    cursor = await db.execute("""
        SELECT u.full_name, v.choice FROM users u
        LEFT JOIN votes v ON u.user_id = v.user_id AND v.session_id = ?
        WHERE u.role IN ('jury', 'chairman')""", (s_id,))
    rows = await cursor.fetchall()

    cursor = await db.execute("SELECT choice, COUNT(*) FROM votes WHERE session_id = ? GROUP BY choice", (s_id,))
    counts = dict(await cursor.fetchall())

    yes = counts.get('yes', 0)
    no = counts.get('no', 0)
    total = len(rows)
    voted = yes + no
    return rows, yes, no, total, voted

async def finalize_session(bot, s_id):
    """
    Closes session, sends reports, and RESTORES Admin menu to management mode.
    """
    rows, yes, no, total, voted = await get_detailed_results(s_id)

    db = await get_db()
    cursor = await db.execute("SELECT candidate_name FROM sessions WHERE id = ?", (s_id,))
    row = await cursor.fetchone()
    if not row: return
    c_name = row[0]

    # Atomically deactivate session — only proceed if WE are the one to close it
    cursor = await db.execute("UPDATE sessions SET is_active = 0 WHERE id = ? AND is_active = 1", (s_id,))
    await db.commit()
    if cursor.rowcount == 0:
        return  # Already finalized by another call (timer vs last-vote race)

    logger.info("Session finalized: session_id=%s candidate=%r yes=%s no=%s total=%s voted=%s", s_id, c_name, yes, no, total, voted)

    # Fetch Admin/Chairman IDs
    cursor = await db.execute("SELECT user_id, role FROM users WHERE role IN ('admin', 'chairman')")
    staff = await cursor.fetchall()

    # Prepare data to restore admin menu
    cursor = await db.execute("SELECT COUNT(*) FROM users WHERE role IN ('jury', 'chairman')")
    jury_count = (await cursor.fetchone())[0]

    cursor = await db.execute("SELECT 1 FROM users WHERE role = 'chairman'")
    has_chairman = True if await cursor.fetchone() else False

    # Generate Reports (escape user-provided names to prevent HTML injection)
    safe_c_name = escape(c_name)
    total_votes = yes + no
    yes_pct = round(yes / total_votes * 100) if total_votes else 0
    no_pct = round(no / total_votes * 100) if total_votes else 0

    detail_lines = []
    for i, (name, c) in enumerate(rows, 1):
        if c == 'yes':
            status = "Roziman"
        elif c == 'no':
            status = "Qarshi"
        else:
            status = "Ovoz bermadi"
        detail_lines.append(f"  {i}. {escape(name)} — {status}")

    not_voted = total - voted
    admin_report = (
        f"<b>Sessiya yakunlandi</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_c_name}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"Qarshi: <b>{no}</b> ({no_pct}%)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Batafsil:</b>\n" + "\n".join(detail_lines)
    )

    chair_report = (
        f"<b>Sessiya yakunlandi</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_c_name}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"Qarshi: <b>{no}</b> ({no_pct}%)"
    )

    # Send messages and update keyboards
    admin_kb = get_menu_keyboard("admin", jury_count=jury_count, has_chairman=has_chairman, active_session=False)
    for uid, role in staff:
        try:
            if role == 'admin':
                await bot.send_message(uid, admin_report, parse_mode="HTML", reply_markup=admin_kb)
            else:
                await bot.send_message(uid, chair_report, parse_mode="HTML")
        except Exception as e:
            logger.warning(f"Sessiya natijasini {uid} ga yuborib bo'lmadi: {e}")
            # If report failed for admin, still try to restore their keyboard
            if role == 'admin':
                try:
                    await bot.send_message(
                        uid,
                        "Sessiya yakunlandi, lekin hisobot yuborishda xatolik yuz berdi.",
                        reply_markup=admin_kb
                    )
                except Exception as e2:
                    logger.debug(f"Admin {uid} ga klaviatura tiklab bo'lmadi: {e2}")
