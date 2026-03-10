import asyncio
import datetime
import logging
import secrets
import time
from html import escape

from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder

from constants import Role, CANCEL_HINT
from database import (
    get_db, remove_user, get_admin_dashboard_status,
    create_invite, get_session_history, get_session_time_remaining,
    add_session_exclusions, add_session_members, get_all_past_sessions,
    get_session_archive_detail, MAX_NAME_LENGTH, INVITE_EXPIRY_HOURS,
)
from utils import (
    register_timer, cancel_timer,
    finalize_session, get_detailed_results,
    get_menu_keyboard, build_admin_keyboard, RoleFilter, get_cancel_keyboard,
    finish_edit_name, build_archive_report, schedule_message_deletion,
)

logger = logging.getLogger(__name__)
router = Router()


class SessionStates(StatesGroup):
    waiting_for_surname      = State()
    waiting_for_name         = State()
    waiting_for_patronymic   = State()
    waiting_for_time         = State()
    waiting_for_confirmation = State()


class EditNameState(StatesGroup):
    waiting_for_surname    = State()
    waiting_for_name       = State()
    waiting_for_patronymic = State()


async def send_admin_menu(message: types.Message, text: str, parse_mode: str = "HTML") -> types.Message:
    kb = await build_admin_keyboard()
    return await message.answer(text, reply_markup=kb, parse_mode=parse_mode)


# ── 1. PROFILE + EDIT NAME ────────────────────────────────────────────────────

@router.message(F.text == "👤 Profilim", RoleFilter(Role.ADMIN))
async def show_profile_admin(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute(
        "SELECT full_name, role FROM users WHERE user_id = ?", (message.from_user.id,)
    )
    row = await cursor.fetchone()
    if not row:
        await message.answer("Siz tizimda ro'yxatdan o'tmagansiz.")
        return

    name, role = row
    role_label = Role.LABELS.get(role, role)
    safe_name  = escape(name)

    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Ismni o'zgartirish", callback_data="edit_name_inline")
    await message.answer(
        f"<b>👤 Profil</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Ism: <b>{safe_name}</b>\n"
        f"Rol: <b>{role_label}</b>",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "edit_name_inline", RoleFilter(Role.ADMIN))
async def edit_name_inline_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await callback.message.answer(
        "<b>Ismni o'zgartirish</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Familiyangizni kiriting:</b>" + CANCEL_HINT,
        parse_mode="HTML",
        reply_markup=get_cancel_keyboard(),
    )
    await state.set_state(EditNameState.waiting_for_surname)


# ── 2. JURY INVITE ─────────────────────────────────────────────────────────────

@router.message(F.text == "📨 Hakam taklif havolasi", RoleFilter(Role.ADMIN))
async def jury_link(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    token    = secrets.token_urlsafe(24)
    await create_invite(token, Role.JURY, message.from_user.id)
    bot_info = await message.bot.get_me()
    link     = f"https://t.me/{bot_info.username}?start={token}"
    sent = await send_admin_menu(
        message,
        f"<b>Hakam taklif havolasi</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Havola: {link}\n\n"
        f"⏳ Muddati: <b>{INVITE_EXPIRY_HOURS} soat</b>\n"
        f"🔒 Bu havola bir martalik.\n"
        f"🗑 Xabar 5 daqiqadan keyin o'chadi.",
    )
    if sent:
        await schedule_message_deletion(message.bot, sent.chat.id, sent.message_id, delay=300)


# ── 3. APPOINT CHAIRMAN ────────────────────────────────────────────────────────

@router.message(F.text == "👑 Rais tayinlash", RoleFilter(Role.ADMIN))
async def set_chair(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute(
        "SELECT user_id, full_name FROM users WHERE role IN ('jury', 'chairman')"
    )
    users = await cursor.fetchall()
    if not users:
        await send_admin_menu(message, "Hakamlar ro'yxati bo'sh. Avval hakam qo'shing.")
        return

    builder = InlineKeyboardBuilder()
    for uid, name in users:
        builder.button(text=name, callback_data=f"makechair_{uid}")
    builder.adjust(1)

    await message.answer(
        "<b>Rais tayinlash</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Quyidagi ro'yxatdan raisni tanlang:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("makechair_"), RoleFilter(Role.ADMIN))
async def process_chair(callback: types.CallbackQuery) -> None:
    uid = int(callback.data.split("_")[1])
    db  = await get_db()
    cursor = await db.execute(
        "SELECT full_name FROM users WHERE user_id = ? AND role IN ('jury', 'chairman')",
        (uid,),
    )
    row = await cursor.fetchone()
    if not row:
        await callback.answer("Bu foydalanuvchi topilmadi!", show_alert=True)
        try:
            await callback.message.delete()
        except Exception as e:
            logger.debug("Could not delete message: %s", e)
        return

    chair_name = row[0]
    await db.execute("UPDATE users SET role = 'jury' WHERE role = 'chairman'")
    await db.execute("UPDATE users SET role = 'chairman' WHERE user_id = ?", (uid,))
    await db.commit()

    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug("Could not delete message: %s", e)

    safe_name = escape(chair_name)
    await send_admin_menu(
        callback.message,
        f"<b>Yangi rais tayinlandi ✅</b>\n\nRais: <b>{safe_name}</b>",
    )


# ── 4. JURY LIST + DELETE (with confirm) ──────────────────────────────────────

@router.message(F.text == "📋 Hakamlar ro'yxati", RoleFilter(Role.ADMIN))
async def list_jury(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute(
        "SELECT user_id, full_name, role FROM users WHERE role IN ('jury', 'chairman')"
    )
    users = await cursor.fetchall()
    if not users:
        await send_admin_menu(message, "Hakamlar ro'yxati bo'sh.")
        return

    builder = InlineKeyboardBuilder()
    lines   = []
    for i, (uid, name, role) in enumerate(users, 1):
        badge = " 👑" if role == Role.CHAIRMAN else ""
        lines.append(f"  {i}. {escape(name)}{badge}")
        builder.button(text=f"❌ {name}", callback_data=f"deljury_{uid}")
    builder.adjust(1)

    await message.answer(
        "<b>Hakamlar ro'yxati</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        + "\n".join(lines) + "\n\n"
        "O'chirish uchun quyidagi tugmani bosing:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )


@router.callback_query(F.data.regexp(r"^deljury_\d+$"), RoleFilter(Role.ADMIN))
async def delete_jury_confirm(callback: types.CallbackQuery) -> None:
    uid = int(callback.data.split("_")[1])
    db  = await get_db()
    cursor = await db.execute(
        "SELECT full_name FROM users WHERE user_id = ? AND role IN ('jury', 'chairman')",
        (uid,),
    )
    row = await cursor.fetchone()
    if not row:
        await callback.answer("Foydalanuvchi topilmadi!", show_alert=True)
        return

    safe_name = escape(row[0])
    builder   = InlineKeyboardBuilder()
    builder.button(text="✅ Ha, o'chirish", callback_data=f"deljury_ok_{uid}")
    builder.button(text="❌ Bekor qilish",  callback_data="deljury_cancel")
    builder.adjust(2)

    try:
        await callback.message.edit_text(
            f"<b>Hakamni o'chirish</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>{safe_name}</b> ni ro'yxatdan o'chirmoqchimisiz?",
            reply_markup=builder.as_markup(),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.debug("Could not edit message for confirm dialog: %s", e)
    await callback.answer()


@router.callback_query(F.data.startswith("deljury_ok_"), RoleFilter(Role.ADMIN))
async def delete_jury_execute(callback: types.CallbackQuery) -> None:
    uid = int(callback.data.split("_")[2])
    db  = await get_db()
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (uid,))
    row = await cursor.fetchone()
    was_chairman = row and row[0] == Role.CHAIRMAN

    await remove_user(uid)
    await callback.answer("Hakam o'chirildi ✅")

    try:
        await callback.message.edit_text(
            "<b>Hakam tizimdan o'chirildi. ✅</b>", parse_mode="HTML"
        )
    except Exception as e:
        logger.debug("Could not edit message after jury delete: %s", e)

    if was_chairman:
        await send_admin_menu(
            callback.message,
            "<b>Rais o'chirildi! ⚠️</b>\n\nYangi rais tayinlash kerak.",
        )
    else:
        await send_admin_menu(callback.message, "Hakamlar ro'yxati yangilandi. ✅")


@router.callback_query(F.data == "deljury_cancel", RoleFilter(Role.ADMIN))
async def delete_jury_cancel(callback: types.CallbackQuery) -> None:
    await callback.answer("Bekor qilindi.")
    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug("Could not delete confirm message: %s", e)


# ── 5. START SESSION ───────────────────────────────────────────────────────────

@router.message(F.text == "🗳 Yangi kengash", RoleFilter(Role.ADMIN))
async def new_vote(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    status = await get_admin_dashboard_status()
    if status["active_session"]:
        await send_admin_menu(message, "Hozirda faol kengash mavjud! Avval uni yakunlang.")
        return
    if not status["has_chairman"]:
        await send_admin_menu(message, "Xatolik: Rais tayinlanmagan!")
        return

    await message.answer(
        "<b>Yangi kengash</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Talabgorning familiyasini kiriting:</b>",
        parse_mode="HTML",
        reply_markup=get_cancel_keyboard(),
    )
    await state.set_state(SessionStates.waiting_for_surname)


@router.callback_query(F.data.startswith("settime_"), RoleFilter(Role.ADMIN))
async def run_vote(callback: types.CallbackQuery, state: FSMContext) -> None:
    minutes = int(callback.data.split("_")[1])
    data    = await state.get_data()
    c_name  = data.get("cand")
    if not c_name:
        await callback.answer("Kengash ma'lumotlari topilmadi. Qaytadan boshlang.", show_alert=True)
        await state.clear()
        return

    await state.update_data(minutes=minutes, excluded_ids=[])
    await state.set_state(SessionStates.waiting_for_confirmation)

    kb = await _build_absentee_keyboard([])
    try:
        await callback.message.edit_text(
            f"<b>Ishtirok etmaydigan a'zolar</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Talabgor: <b>{escape(c_name)}</b>\n"
            f"Vaqt: <b>{minutes} daqiqa</b>\n\n"
            f"Kengashda <b>ishtirok etmaydigan</b> a'zolarni belgilang:\n"
            f"✅ ishtirok etadi  •  ❌ ishtirok etmaydi",
            reply_markup=kb,
            parse_mode="HTML",
        )
    except Exception as e:
        logger.debug("Could not edit to absentee picker: %s", e)
    await callback.answer()


async def _build_absentee_keyboard(excluded_ids: list[int]) -> types.InlineKeyboardMarkup:
    db = await get_db()
    cursor = await db.execute(
        "SELECT user_id, full_name, role FROM users WHERE role IN ('jury', 'chairman')"
    )
    members = await cursor.fetchall()
    excluded_set = set(excluded_ids)
    builder = InlineKeyboardBuilder()
    for uid, name, role in members:
        badge = " 👑" if role == Role.CHAIRMAN else ""
        prefix = "❌" if uid in excluded_set else "✅"
        builder.button(text=f"{prefix} {name}{badge}", callback_data=f"absent_toggle_{uid}")
    builder.button(text="🚀 Kengashni boshlash", callback_data="session_start")
    builder.adjust(1)
    return builder.as_markup()


@router.callback_query(F.data.startswith("absent_toggle_"), RoleFilter(Role.ADMIN))
async def toggle_absentee(callback: types.CallbackQuery, state: FSMContext) -> None:
    uid  = int(callback.data.split("_")[2])
    data = await state.get_data()
    excluded = set(data.get("excluded_ids", []))
    if uid in excluded:
        excluded.discard(uid)
    else:
        excluded.add(uid)
    await state.update_data(excluded_ids=list(excluded))
    kb = await _build_absentee_keyboard(list(excluded))
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception as e:
        logger.debug("Could not update absentee keyboard: %s", e)
    await callback.answer()


@router.callback_query(F.data == "session_start", RoleFilter(Role.ADMIN))
async def session_start_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    data         = await state.get_data()
    c_name       = data.get("cand")
    minutes      = data.get("minutes")
    excluded_ids = list(data.get("excluded_ids", []))

    if not c_name or not minutes:
        await callback.answer("Xatolik: ma'lumotlar topilmadi. Qaytadan boshlang.", show_alert=True)
        await state.clear()
        return

    # If chairman is excluded, ask admin to pick a new one first.
    db = await get_db()
    cursor = await db.execute("SELECT user_id FROM users WHERE role = 'chairman'")
    chair_row = await cursor.fetchone()

    if chair_row and chair_row[0] in excluded_ids:
        if excluded_ids:
            placeholders = ','.join('?' * len(excluded_ids))
            cursor = await db.execute(
                f"SELECT user_id, full_name FROM users "
                f"WHERE role IN ('jury', 'chairman') AND user_id NOT IN ({placeholders})",
                excluded_ids,
            )
        available = await cursor.fetchall()
        if not available:
            await callback.answer(
                "Barcha a'zolar ishtirok etmaydi! Kamida bitta a'zo kerak.",
                show_alert=True,
            )
            return

        builder = InlineKeyboardBuilder()
        for uid, name in available:
            builder.button(text=name, callback_data=f"session_chair_{uid}")
        builder.adjust(1)
        try:
            await callback.message.edit_text(
                "<b>⚠️ Rais ishtirok etmaydi!</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "Kengash uchun yangi rais tanlang:",
                reply_markup=builder.as_markup(),
                parse_mode="HTML",
            )
        except Exception as e:
            logger.debug("Could not edit for chair selection: %s", e)
        await callback.answer()
        return

    await state.clear()
    await callback.answer()
    await _start_session(callback.bot, callback.message, c_name, minutes, excluded_ids)


@router.callback_query(F.data.startswith("session_chair_"), RoleFilter(Role.ADMIN))
async def session_set_chair(callback: types.CallbackQuery, state: FSMContext) -> None:
    new_chair_id = int(callback.data.split("_")[2])
    data         = await state.get_data()
    c_name       = data.get("cand")
    minutes      = data.get("minutes")
    excluded_ids = list(data.get("excluded_ids", []))

    if not c_name or not minutes:
        await callback.answer("Xatolik: ma'lumotlar topilmadi.", show_alert=True)
        await state.clear()
        return

    # Do NOT modify the global users table — this is a session-scoped override only.
    # _start_session will record the correct chairman in sessions.chairman_id
    # and in the session_members snapshot without touching permanent roles.

    await state.clear()
    await callback.answer()
    await _start_session(
        callback.bot, callback.message, c_name, minutes, excluded_ids,
        override_chairman_id=new_chair_id,
    )


async def _create_session(c_name: str, minutes: int, chairman_id: int | None = None) -> int:
    db = await get_db()
    cursor = await db.execute(
        "INSERT INTO sessions (candidate_name, is_active, started_at, duration_seconds, chairman_id) "
        "VALUES (?, 1, ?, ?, ?)",
        (c_name, int(time.time()), minutes * 60, chairman_id),
    )
    await db.commit()
    return cursor.lastrowid


async def _get_voter_ids(excluded_ids: list[int] | None = None) -> list[int]:
    db = await get_db()
    if excluded_ids:
        placeholders = ','.join('?' * len(excluded_ids))
        cursor = await db.execute(
            f"SELECT user_id FROM users WHERE role IN ('jury', 'chairman', 'admin') "
            f"AND user_id NOT IN ({placeholders})",
            excluded_ids,
        )
    else:
        cursor = await db.execute(
            "SELECT user_id FROM users WHERE role IN ('jury', 'chairman', 'admin')"
        )
    return [r[0] for r in await cursor.fetchall()]


async def _get_voter_details(excluded_ids: list[int] | None = None) -> list[tuple[int, str, str]]:
    """Returns [(user_id, full_name, role)] for all non-excluded voters (jury+chairman+admin)."""
    db = await get_db()
    if excluded_ids:
        placeholders = ','.join('?' * len(excluded_ids))
        cursor = await db.execute(
            f"SELECT user_id, full_name, role FROM users WHERE role IN ('jury', 'chairman', 'admin') "
            f"AND user_id NOT IN ({placeholders})",
            excluded_ids,
        )
    else:
        cursor = await db.execute(
            "SELECT user_id, full_name, role FROM users WHERE role IN ('jury', 'chairman', 'admin')"
        )
    return await cursor.fetchall()


async def _start_session(
    bot,
    message: types.Message,
    c_name: str,
    minutes: int,
    excluded_ids: list[int],
    override_chairman_id: int | None = None,
) -> None:
    db = await get_db()

    # Determine session chairman: use override if provided (session-scoped),
    # otherwise read the current DB chairman (permanent role).
    if override_chairman_id is not None:
        chairman_id = override_chairman_id
    else:
        cursor = await db.execute("SELECT user_id FROM users WHERE role = 'chairman'")
        chair_row = await cursor.fetchone()
        chairman_id = chair_row[0] if chair_row else None

    s_id = await _create_session(c_name, minutes, chairman_id)
    if excluded_ids:
        await add_session_exclusions(s_id, excluded_ids)

    # Snapshot participating members. When override_chairman_id is set,
    # mark that user as 'chairman' in the snapshot without touching the DB.
    members = await _get_voter_details(excluded_ids)
    if override_chairman_id is not None:
        members = [
            (uid, name, "chairman" if uid == override_chairman_id else role)
            for uid, name, role in members
        ]
    await add_session_members(s_id, members)

    voters = [uid for uid, _, _ in members]
    if not voters:
        await message.edit_text("Xatolik: Kengashda ishtirok etadigan hakamlar yo'q!")
        return

    await _broadcast_ballot(bot, voters, c_name, s_id, minutes)
    await _notify_admin_session_started(message, c_name, minutes)

    task = asyncio.create_task(_timer_task(bot, s_id, minutes * 60))
    register_timer(s_id, task)

    try:
        await message.delete()
    except Exception as e:
        logger.debug("Could not delete session start message: %s", e)


async def _broadcast_ballot(bot, voter_ids: list[int], c_name: str, s_id: int, minutes: int) -> None:
    safe_name = escape(c_name)
    builder   = InlineKeyboardBuilder()
    builder.button(text="✅ Roziman",      callback_data=f"vote_yes_{s_id}")
    builder.button(text="❌ Rozi emasman", callback_data=f"vote_no_{s_id}")

    ballot_text = (
        f"<b>🗳 BYULLETEN</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n"
        f"Vaqt: <b>{minutes} daqiqa</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔒 Ovoz berish yashirin.\n\n"
        f"Quyidagi tugmalardan birini bosing:"
    )
    for v_id in voter_ids:
        try:
            await bot.send_message(
                v_id, ballot_text,
                reply_markup=builder.as_markup(),
                parse_mode="HTML",
            )
        except Exception as e:
            logger.warning("Could not send ballot to voter %s: %s", v_id, e)


async def _notify_admin_session_started(message: types.Message, c_name: str, minutes: int) -> None:
    safe_name = escape(c_name)
    kb = get_menu_keyboard(Role.ADMIN, has_chairman=True, active_session=True)
    await message.answer(
        f"<b>Ovoz berish boshlandi ✅</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n"
        f"Vaqt: <b>{minutes} daqiqa</b>\n\n"
        f"Boshqaruv paneli vaqtincha cheklandi.",
        parse_mode="HTML",
        reply_markup=kb,
    )


async def _timer_task(bot, s_id: int, seconds: int) -> None:
    try:
        await asyncio.sleep(seconds)
        db = await get_db()
        cursor = await db.execute("SELECT is_active FROM sessions WHERE id = ?", (s_id,))
        row = await cursor.fetchone()
        if row and row[0]:
            await finalize_session(bot, s_id)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error("Timer error for session %s: %s", s_id, e)


# ── 6. VIEW RESULTS (admin — aggregate only during active session) ─────────────

@router.message(F.text == "📊 Natijalar", RoleFilter(Role.ADMIN))
@router.message(Command("natijalar"), RoleFilter(Role.ADMIN))
async def show_results_admin(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, candidate_name, is_active FROM sessions ORDER BY id DESC LIMIT 1"
    )
    session = await cursor.fetchone()
    if not session:
        await send_admin_menu(message, "Kengash topilmadi.")
        return

    s_id, c_name, is_active = session
    if not is_active:
        await send_admin_menu(message, "Faol kengash yo'q. Yangi kengashni boshlang.")
        return

    rows, yes, no, total, voted = await get_detailed_results(s_id)
    safe_name   = escape(c_name)
    total_votes = yes + no
    yes_pct     = round(yes / total_votes * 100) if total_votes else 0
    no_pct      = round(no  / total_votes * 100) if total_votes else 0
    not_voted   = total - voted

    # During active voting show aggregate only — individual breakdown
    # is sent to admin automatically when the session is finalized.
    await message.answer(
        f"<b>⏳ Joriy natijalar</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"✅ Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"❌ Qarshi:  <b>{no}</b> ({no_pct}%)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Ovoz berish yakunlangach, batafsil hisobot yuboriladi.</i>",
        parse_mode="HTML",
    )


# ── 7. STATUS / TIME REMAINING (admin) ────────────────────────────────────────

@router.message(Command("holat"), RoleFilter(Role.ADMIN))
@router.message(F.text == "📍 Holat", RoleFilter(Role.ADMIN))
async def check_time_admin(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute("SELECT id FROM sessions WHERE is_active = 1")
    row    = await cursor.fetchone()
    if not row:
        await send_admin_menu(message, "Hozirda faol kengash yo'q.")
        return

    remaining = await get_session_time_remaining(row[0])
    if remaining is None:
        await send_admin_menu(message, "Vaqt ma'lumoti mavjud emas.")
        return

    minutes, secs = divmod(remaining, 60)
    await message.answer(
        f"⏳ <b>Kengash uchun qolgan vaqt:</b> {minutes} daqiqa {secs} soniya",
        parse_mode="HTML",
    )


# ── 8. END SESSION EARLY ───────────────────────────────────────────────────────

@router.message(F.text == "🛑 Kengashni yakunlash", RoleFilter(Role.ADMIN))
async def end_session_prompt(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, candidate_name FROM sessions WHERE is_active = 1"
    )
    row = await cursor.fetchone()
    if not row:
        await send_admin_menu(message, "Faol kengash topilmadi.")
        return

    s_id, c_name = row
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Ha, yakunlash", callback_data=f"endsession_ok_{s_id}")
    builder.button(text="❌ Bekor qilish",  callback_data="endsession_cancel")
    builder.adjust(2)

    await message.answer(
        f"<b>Kengashni yakunlash</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{escape(c_name)}</b>\n\n"
        f"Kengashni muddatidan oldin yakunlamoqchimisiz?",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )


@router.callback_query(F.data.regexp(r"^endsession_ok_\d+$"), RoleFilter(Role.ADMIN))
async def end_session_execute(callback: types.CallbackQuery) -> None:
    s_id = int(callback.data.split("_")[2])
    cancel_timer(s_id)
    await callback.answer("Kengash yakunlanmoqda...")
    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug("Could not delete confirm message: %s", e)
    await finalize_session(callback.bot, s_id)


@router.callback_query(F.data == "endsession_cancel", RoleFilter(Role.ADMIN))
async def end_session_cancel(callback: types.CallbackQuery) -> None:
    await callback.answer("Bekor qilindi.")
    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug("Could not delete confirm message: %s", e)


# ── 9. SESSION HISTORY / ARCHIVE ──────────────────────────────────────────────

@router.message(Command("tarix"), RoleFilter([Role.ADMIN, Role.DEV]))
@router.message(F.text == "📜 Tarix", RoleFilter(Role.ADMIN))
async def session_history(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    sessions = await get_all_past_sessions()
    if not sessions:
        await message.answer("Hali yakunlangan kengashlar yo'q.")
        return

    builder = InlineKeyboardBuilder()
    for s in sessions:
        date_label = (
            datetime.datetime.fromtimestamp(s["started_at"]).strftime("%d.%m.%Y")
            if s["started_at"] else "—"
        )
        label = f"{escape(s['candidate_name'])} ({date_label})"
        builder.button(text=label, callback_data=f"arch_view:{s['id']}")
    builder.adjust(1)

    await message.answer(
        "<b>📜 Kengashlar arxivi</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Batafsil ma'lumot uchun kengashni tanlang:",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data.startswith("arch_view:"), RoleFilter([Role.ADMIN, Role.DEV]))
async def archive_view(callback: types.CallbackQuery) -> None:
    s_id = int(callback.data.split(":")[1])
    data = await get_session_archive_detail(s_id)
    if not data:
        await callback.answer("Kengash topilmadi.", show_alert=True)
        return

    report = build_archive_report(data)
    await callback.answer()
    await callback.message.answer(report, parse_mode="HTML")


# ── 8. FSM STATE HANDLERS — registered last so menu buttons always take priority ─

@router.message(EditNameState.waiting_for_surname)
async def edit_name_surname(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, familiyangizni matn shaklida kiriting:", reply_markup=get_cancel_keyboard())
        return
    surname = message.text.strip()
    if not (2 <= len(surname) <= MAX_NAME_LENGTH):
        await message.answer(f"Familiya 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:", reply_markup=get_cancel_keyboard())
        return
    await state.update_data(surname=surname)
    await message.answer("<b>Ismingizni kiriting:</b>" + CANCEL_HINT, parse_mode="HTML", reply_markup=get_cancel_keyboard())
    await state.set_state(EditNameState.waiting_for_name)


@router.message(EditNameState.waiting_for_name)
async def edit_name_first(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, ismingizni matn shaklida kiriting:", reply_markup=get_cancel_keyboard())
        return
    first_name = message.text.strip()
    if not (2 <= len(first_name) <= MAX_NAME_LENGTH):
        await message.answer(f"Ism 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:", reply_markup=get_cancel_keyboard())
        return
    await state.update_data(first_name=first_name)
    await message.answer("<b>Otangizning ismini kiriting:</b>" + CANCEL_HINT, parse_mode="HTML", reply_markup=get_cancel_keyboard())
    await state.set_state(EditNameState.waiting_for_patronymic)


@router.message(EditNameState.waiting_for_patronymic)
async def edit_name_done(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, otangizning ismini matn shaklida kiriting:", reply_markup=get_cancel_keyboard())
        return
    patronymic = message.text.strip()
    if not (2 <= len(patronymic) <= MAX_NAME_LENGTH):
        await message.answer(f"Otasining ismi 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:", reply_markup=get_cancel_keyboard())
        return
    await state.update_data(patronymic=patronymic)
    await finish_edit_name(message, state)


@router.message(SessionStates.waiting_for_surname)
async def cand_surname(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, familiyani matn shaklida kiriting:", reply_markup=get_cancel_keyboard())
        return
    surname = message.text.strip()
    if not (2 <= len(surname) <= MAX_NAME_LENGTH):
        await message.answer(f"Familiya 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:", reply_markup=get_cancel_keyboard())
        return
    await state.update_data(cand_surname=surname)
    await message.answer("<b>Talabgorning ismini kiriting:</b>", parse_mode="HTML", reply_markup=get_cancel_keyboard())
    await state.set_state(SessionStates.waiting_for_name)


@router.message(SessionStates.waiting_for_name)
async def cand_name(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, ismni matn shaklida kiriting:", reply_markup=get_cancel_keyboard())
        return
    first_name = message.text.strip()
    if not (2 <= len(first_name) <= MAX_NAME_LENGTH):
        await message.answer(f"Ism 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:", reply_markup=get_cancel_keyboard())
        return
    await state.update_data(cand_name=first_name)
    await message.answer("<b>Talabgorning otasining ismini kiriting:</b>", parse_mode="HTML", reply_markup=get_cancel_keyboard())
    await state.set_state(SessionStates.waiting_for_patronymic)


@router.message(SessionStates.waiting_for_patronymic)
async def cand_patronymic(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer("Iltimos, otasining ismini matn shaklida kiriting:", reply_markup=get_cancel_keyboard())
        return
    patronymic = message.text.strip()
    if not (2 <= len(patronymic) <= MAX_NAME_LENGTH):
        await message.answer(f"Otasining ismi 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:", reply_markup=get_cancel_keyboard())
        return

    data = await state.get_data()
    full_name = f"{data['cand_surname']} {data['cand_name']} {patronymic}"
    await state.update_data(cand=full_name)

    builder = InlineKeyboardBuilder()
    for m in [5, 10, 15, 20, 30]:
        builder.button(text=f"{m} daqiqa", callback_data=f"settime_{m}")
    builder.adjust(5)

    await message.answer(
        "<b>Vaqtni tanlang</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{escape(full_name)}</b>\n\n"
        "Ovoz berish davomiyligini tanlang:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )
    await state.set_state(SessionStates.waiting_for_time)

