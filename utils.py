import asyncio
import datetime
import logging
import time
from html import escape

import aiosqlite
from aiogram import Bot, types
from aiogram.filters import BaseFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import ReplyKeyboardMarkup
from aiogram.utils.keyboard import ReplyKeyboardBuilder

from constants import Role
from database import get_db, get_user_role, get_admin_dashboard_status, update_user_name, MAX_NAME_LENGTH

logger = logging.getLogger(__name__)


# ── Timer management ───────────────────────────────────────────────────────────

_active_timers: dict[int, asyncio.Task] = {}


def register_timer(s_id: int, task: asyncio.Task) -> None:
    _active_timers[s_id] = task


def cancel_timer(s_id: int) -> None:
    task = _active_timers.pop(s_id, None)
    if task:
        task.cancel()


# ── Role filter ────────────────────────────────────────────────────────────────

class RoleFilter(BaseFilter):
    """Aiogram filter that gates handlers by role fetched from the DB."""

    def __init__(self, roles) -> None:
        self.roles = roles if isinstance(roles, (list, tuple, set, frozenset)) else [roles]

    async def __call__(self, event) -> bool:
        try:
            role = await get_user_role(event.from_user.id)
            return role in self.roles
        except Exception as e:
            logger.warning("RoleFilter DB error: %s", e)
            return False


# ── Keyboard helpers ───────────────────────────────────────────────────────────

def get_menu_keyboard(
    role: str,
    jury_count: int = 0,
    has_chairman: bool = False,
    active_session: bool = False,
) -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()

    if role == Role.DEV:
        builder.button(text="📋 Adminlar ro'yxati")
        builder.button(text="➕ Admin qo'shish")

    elif role == Role.ADMIN:
        if active_session:
            builder.button(text="📊 Natijalar")
            builder.button(text="📍 Holat")
            builder.button(text="🛑 Kengashni yakunlash")
        else:
            builder.button(text="📨 Hakam taklif havolasi")
            builder.button(text="👤 Profilim")
            if jury_count > 0:
                builder.button(text="👑 Rais tayinlash")
                builder.button(text="📋 Hakamlar ro'yxati")
            if has_chairman:
                builder.button(text="🗳 Yangi kengash")
            builder.button(text="📜 Tarix")

    elif role in Role.JURY_LIKE:
        builder.button(text="📍 Holat")
        builder.button(text="📋 Yordam")
        builder.button(text="👤 Profilim")

    builder.adjust(2)
    return builder.as_markup(resize_keyboard=True)


async def build_admin_keyboard() -> ReplyKeyboardMarkup:
    """Fetch live dashboard status and return the correct admin keyboard."""
    status = await get_admin_dashboard_status()
    return get_menu_keyboard(
        Role.ADMIN,
        jury_count=status["jury_count"],
        has_chairman=status["has_chairman"],
        active_session=status["active_session"],
    )


def get_cancel_keyboard() -> ReplyKeyboardMarkup:
    """Single-button keyboard shown during name-editing FSM steps."""
    builder = ReplyKeyboardBuilder()
    builder.button(text="❌ Bekor qilish")
    return builder.as_markup(resize_keyboard=True)


async def finish_edit_name(message: types.Message, state: FSMContext) -> None:
    """Called after the 3rd FSM step (patronymic) to save the name and restore the menu."""
    data = await state.get_data()

    # Safely extract name parts from FSM data to avoid KeyError if state is incomplete/corrupted.
    surname    = data.get("surname")
    first_name = data.get("first_name")
    patronymic = data.get("patronymic")

    if not (surname and first_name and patronymic):
        # Incomplete name data – clear state, restore menu, and ask user to try again.
        logger.warning("finish_edit_name called with incomplete FSM data: %r", data)
        await state.clear()

        role = await get_user_role(message.from_user.id)
        if role == Role.ADMIN:
            kb = await build_admin_keyboard()
        else:
            kb = get_menu_keyboard(role or Role.JURY)

        await message.answer(
            "Kechirasiz, ismni o'zgartirish jarayonidagi ma'lumotlar topilmadi. "
            "Iltimos, ismni o'zgartirishni qaytadan boshlang.",
            reply_markup=kb,
        )
        return

    full_name = f"{surname} {first_name} {patronymic}"
    await update_user_name(message.from_user.id, full_name)
    await state.clear()

    safe_name = escape(full_name)
    role = await get_user_role(message.from_user.id)
    if role == Role.ADMIN:
        kb = await build_admin_keyboard()
    else:
        kb = get_menu_keyboard(role or Role.JURY)

    await message.answer(
        f"<b>Ism muvaffaqiyatli o'zgartirildi ✅</b>\n\nYangi ism: <b>{safe_name}</b>",
        parse_mode="HTML",
        reply_markup=kb,
    )


# ── Results helpers ────────────────────────────────────────────────────────────

async def schedule_message_deletion(bot, chat_id: int, message_id: int, delay: int = 300) -> None:
    """Delete a message after `delay` seconds (default 5 min). Runs as a background task."""
    async def _delete():
        await asyncio.sleep(delay)
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception as e:
            logger.debug(
                "Failed to delete message %s in chat %s after %s seconds: %r",
                message_id,
                chat_id,
                delay,
                e,
            )
    asyncio.create_task(_delete())

async def get_detailed_results(s_id: int) -> tuple:
    """Return (rows, yes, no, total, voted).
    rows: list of (full_name, choice|None) for every voter (jury+chairman+admin)."""
    db = await get_db()
    cursor = await db.execute(
        """
        SELECT u.full_name, v.choice FROM users u
        LEFT JOIN votes v ON u.user_id = v.user_id AND v.session_id = ?
        WHERE u.role IN ('jury', 'chairman', 'admin')
        AND u.user_id NOT IN (
            SELECT user_id FROM session_exclusions WHERE session_id = ?
        )
        """,
        (s_id, s_id),
    )
    rows = await cursor.fetchall()

    cursor = await db.execute(
        "SELECT choice, COUNT(*) FROM votes WHERE session_id = ? GROUP BY choice",
        (s_id,),
    )
    counts = dict(await cursor.fetchall())

    yes   = counts.get("yes", 0)
    no    = counts.get("no", 0)
    total = len(rows)
    voted = yes + no
    return rows, yes, no, total, voted


# ── Session finalization ───────────────────────────────────────────────────────

async def finalize_session(bot: Bot, s_id: int) -> None:
    """Atomically close a session, then broadcast final reports to all staff."""
    rows, yes, no, total, voted = await get_detailed_results(s_id)

    db = await get_db()
    cursor = await db.execute(
        "SELECT candidate_name, started_at, chairman_id FROM sessions WHERE id = ?", (s_id,)
    )
    row = await cursor.fetchone()
    if not row:
        return
    c_name, started_at, chairman_id = row

    # Only the first caller (timer vs last-vote race) proceeds.
    ended_at = int(time.time())
    cursor = await db.execute(
        "UPDATE sessions SET is_active = 0, ended_at = ? WHERE id = ? AND is_active = 1",
        (ended_at, s_id),
    )
    await db.commit()
    if cursor.rowcount == 0:
        return

    logger.info(
        "Session finalized: session_id=%s candidate=%r yes=%s no=%s total=%s voted=%s",
        s_id, c_name, yes, no, total, voted,
    )

    # Use sessions.chairman_id to deterministically look up the chairman's name
    # from the session snapshot (avoids ambiguity when multiple chairman rows exist).
    chairman_name = "—"
    if chairman_id:
        cursor = await db.execute(
            "SELECT full_name FROM session_members WHERE session_id = ? AND user_id = ?",
            (s_id, chairman_id),
        )
        chair_row = await cursor.fetchone()
        chairman_name = chair_row[0] if chair_row else "—"

    date_str = datetime.datetime.fromtimestamp(started_at).strftime("%d.%m.%Y") if started_at else "—"

    admin_report, chair_report = _build_final_reports(
        c_name, rows, yes, no, total, voted, date_str, chairman_name
    )
    admin_kb = await build_admin_keyboard()

    # Notify all admins globally.
    cursor = await db.execute("SELECT user_id FROM users WHERE role = 'admin'")
    admins = await cursor.fetchall()
    for (uid,) in admins:
        await _send_report(bot, uid, Role.ADMIN, admin_report, chair_report, admin_kb)

    # Notify only the session-specific chairman using sessions.chairman_id directly.
    if chairman_id:
        await _send_report(bot, chairman_id, Role.CHAIRMAN, admin_report, chair_report, admin_kb)

    # Notify each jury member (from session_members snapshot) with their personal vote outcome.
    # Three s_id bindings: one for the LEFT JOIN on votes, one for sm.session_id, one for the exclusion subquery.
    cursor = await db.execute(
        """SELECT sm.user_id, v.choice
           FROM session_members sm
           LEFT JOIN votes v
               ON sm.user_id = v.user_id AND v.session_id = ?
           WHERE sm.session_id = ?
             AND sm.role = 'jury'
             AND sm.user_id NOT IN (
                 SELECT user_id FROM session_exclusions WHERE session_id = ?
             )""",
        (s_id, s_id, s_id),
    )
    for uid, choice in await cursor.fetchall():
        await _send_jury_notification(bot, uid, c_name, choice)


def _build_final_reports(
    c_name: str,
    rows: list,
    yes: int,
    no: int,
    total: int,
    voted: int,
    date_str: str = "—",
    chairman_name: str = "—",
) -> tuple[str, str]:
    safe_name   = escape(c_name)
    total_votes = yes + no
    yes_pct     = round(yes / total_votes * 100) if total_votes else 0
    no_pct      = round(no  / total_votes * 100) if total_votes else 0
    not_voted   = total - voted

    yes_names      = [escape(name) for name, choice in rows if choice == "yes"]
    no_names       = [escape(name) for name, choice in rows if choice == "no"]
    not_voted_names = [escape(name) for name, choice in rows if choice is None]

    def _name_list(names: list[str]) -> str:
        return "\n".join(f"  {i}. {n}" for i, n in enumerate(names, 1)) if names else "  —"

    header = (
        f"<b>📋 Kengash yakunlandi ✅</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n"
        f"Sana: {escape(date_str)}\n"
        f"Rais: {escape(chairman_name)}\n"
        f"Jami hakamlar: <b>{total}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"✅ Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"❌ Qarshi:  <b>{no}</b> ({no_pct}%)\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )
    detail = (
        f"\n\n<b>✅ Roziman:</b>\n{_name_list(yes_names)}"
        f"\n\n<b>❌ Qarshi:</b>\n{_name_list(no_names)}"
        f"\n\n<b>⏳ Ovoz bermaganlar:</b>\n{_name_list(not_voted_names)}"
    )
    # Admin gets full per-member breakdown; chairman sees aggregate only.
    return header + detail, header


def build_archive_report(data: dict) -> str:
    """Build the full admin-style report string from archive detail dict."""
    date_str = (
        datetime.datetime.fromtimestamp(data["started_at"]).strftime("%d.%m.%Y")
        if data.get("started_at") else "—"
    )
    yes_pct = round(data["yes"] / (data["yes"] + data["no"]) * 100) if (data["yes"] + data["no"]) else 0
    no_pct  = round(data["no"]  / (data["yes"] + data["no"]) * 100) if (data["yes"] + data["no"]) else 0
    not_voted = data["total"] - data["voted"]

    def _name_list(names: list[str]) -> str:
        return "\n".join(f"  {i}. {escape(n)}" for i, n in enumerate(names, 1)) if names else "  —"

    return (
        f"<b>📋 Kengash yakunlandi ✅</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{escape(data['candidate_name'])}</b>\n"
        f"Sana: {escape(date_str)}\n"
        f"Rais: {escape(data['chairman_name'])}\n"
        f"Jami hakamlar: <b>{data['total']}</b>\n\n"
        f"Ovoz berganlar: <b>{data['voted']}</b> / {data['total']}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"✅ Roziman: <b>{data['yes']}</b> ({yes_pct}%)\n"
        f"❌ Qarshi:  <b>{data['no']}</b> ({no_pct}%)\n"
        f"━━━━━━━━━━━━━━━━━━━━"
        f"\n\n<b>✅ Roziman:</b>\n{_name_list(data['yes_names'])}"
        f"\n\n<b>❌ Qarshi:</b>\n{_name_list(data['no_names'])}"
        f"\n\n<b>⏳ Ovoz bermaganlar:</b>\n{_name_list(data['not_voted_names'])}"
    )


async def _send_report(
    bot: Bot,
    uid: int,
    role: str,
    admin_report: str,
    chair_report: str,
    admin_kb: ReplyKeyboardMarkup,
) -> None:
    try:
        if role == Role.ADMIN:
            await bot.send_message(uid, admin_report, parse_mode="HTML", reply_markup=admin_kb)
        else:
            await bot.send_message(uid, chair_report, parse_mode="HTML")
    except Exception as e:
        logger.warning("Failed to send session report to user %s: %s", uid, e)
        if role == Role.ADMIN:
            try:
                await bot.send_message(
                    uid,
                    "Kengash yakunlandi, lekin hisobot yuborishda xatolik yuz berdi.",
                    reply_markup=admin_kb,
                )
            except Exception as e2:
                logger.debug("Could not restore keyboard for admin %s: %s", uid, e2)


async def _send_jury_notification(bot: Bot, uid: int, c_name: str, choice: str | None) -> None:
    """Send a personal session-end notification to a regular jury member."""
    safe_name = escape(c_name)
    if choice == "yes":
        vote_line = "Sizning ovozingiz qabul qilindi: <b>Roziman ✅</b>"
    elif choice == "no":
        vote_line = "Sizning ovozingiz qabul qilindi: <b>Rozi emasman ❌</b>"
    else:
        vote_line = "Siz ushbu kengashda ovoz bermagansiz."
    try:
        await bot.send_message(
            uid,
            f"<b>Kengash yakunlandi ✅</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Talabgor: <b>{safe_name}</b>\n\n"
            f"{vote_line}",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning("Failed to send kengash notification to jury %s: %s", uid, e)

