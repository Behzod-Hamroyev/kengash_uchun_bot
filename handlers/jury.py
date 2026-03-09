import logging
from html import escape

import aiosqlite
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

from constants import Role
from database import get_db, save_vote, get_session_time_remaining, update_user_name, MAX_NAME_LENGTH
from utils import cancel_timer, finalize_session, get_detailed_results, RoleFilter, get_cancel_keyboard, get_menu_keyboard

logger = logging.getLogger(__name__)

router = Router()


class EditNameState(StatesGroup):
    waiting_for_full_name = State()


# ── 1. VOTING HANDLER ─────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("vote_"))
async def handle_jury_vote(callback: types.CallbackQuery) -> None:
    parts  = callback.data.split("_")
    choice = parts[1]        # 'yes' or 'no'
    s_id   = int(parts[2])
    uid    = callback.from_user.id

    db = await get_db()

    # 1. Verify voter role.
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (uid,))
    voter  = await cursor.fetchone()
    if not voter or voter[0] not in Role.JURY_LIKE:
        await callback.answer("Sizda ovoz berish huquqi yo'q!", show_alert=True)
        return

    # 2. Ensure session is still active.
    cursor = await db.execute("SELECT is_active FROM sessions WHERE id = ?", (s_id,))
    row    = await cursor.fetchone()
    if not row or not row[0]:
        await callback.answer("Ovoz berish vaqti tugagan!", show_alert=True)
        try:
            await callback.message.delete()
        except Exception as e:
            logger.debug("Could not delete stale ballot: %s", e)
        return

    # 3. Guard against double-vote before hitting the DB.
    cursor = await db.execute(
        "SELECT 1 FROM votes WHERE user_id = ? AND session_id = ?", (uid, s_id)
    )
    if await cursor.fetchone():
        await callback.answer("Siz allaqachon ovoz bergansiz!", show_alert=True)
        return

    # 4. Save vote — UNIQUE constraint is the final race-condition safety net.
    try:
        await save_vote(s_id, uid, choice)
    except aiosqlite.IntegrityError:
        await callback.answer("Siz allaqachon ovoz bergansiz!", show_alert=True)
        return
    except Exception:
        logger.exception("Unexpected error saving vote: session=%s user=%s", s_id, uid)
        await callback.answer("Xatolik yuz berdi. Qayta urinib ko'ring.", show_alert=True)
        return

    await callback.answer("Ovozingiz qabul qilindi. ✅")

    vote_label = "Roziman ✅" if choice == "yes" else "Rozi emasman ❌"
    try:
        await callback.message.edit_text(
            f"<b>Ovozingiz qabul qilindi ✅</b>\n\n"
            f"Sizning ovozingiz: <b>{vote_label}</b>",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.debug("Could not edit ballot message after vote: %s", e)

    # 5. Auto-close if everyone has voted.
    cursor = await db.execute(
        "SELECT COUNT(*) FROM users WHERE role IN ('jury', 'chairman')"
    )
    total_voters = (await cursor.fetchone())[0]

    cursor = await db.execute(
        "SELECT COUNT(*) FROM votes WHERE session_id = ?", (s_id,)
    )
    votes_cast = (await cursor.fetchone())[0]

    if votes_cast >= total_voters:
        cancel_timer(s_id)
        await finalize_session(callback.bot, s_id)


# ── 2. EDIT NAME (entry) ──────────────────────────────────────────────────────

@router.message(F.text == "✏️ Ismni o'zgartirish", RoleFilter(Role.JURY_LIKE))
async def edit_name_start(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "<b>Ismni o'zgartirish</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Yangi to'liq ismingizni kiriting:</b>",
        parse_mode="HTML",
        reply_markup=get_cancel_keyboard(),
    )
    await state.set_state(EditNameState.waiting_for_full_name)


# ── 3. VIEW RESULTS ───────────────────────────────────────────────────────────

@router.message(F.text == "📊 Natijalar", RoleFilter([Role.CHAIRMAN, Role.JURY, Role.DEV]))
@router.message(Command("natijalar"), RoleFilter([Role.CHAIRMAN, Role.JURY, Role.DEV]))
async def show_results_jury(message: types.Message, state: FSMContext) -> None:
    """Aggregate-only results for jury/chairman/dev. Admin detail view is in admin.py."""
    await state.clear()
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, candidate_name, is_active FROM sessions ORDER BY id DESC LIMIT 1"
    )
    session = await cursor.fetchone()
    if not session:
        await message.answer("Hozircha sessiyalar yo'q.")
        return

    s_id, c_name, is_active = session
    _, yes, no, total, voted = await get_detailed_results(s_id)

    safe_name   = escape(c_name)
    total_votes = yes + no
    yes_pct     = round(yes / total_votes * 100) if total_votes else 0
    no_pct      = round(no  / total_votes * 100) if total_votes else 0
    not_voted   = total - voted
    status_line = "⏳ Ovoz berish jarayonda" if is_active else "✅ Ovoz berish yakunlandi"

    await message.answer(
        f"<b>📊 Natijalar</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Holat: {status_line}\n"
        f"Talabgor: <b>{safe_name}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"✅ Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"❌ Qarshi:  <b>{no}</b> ({no_pct}%)",
        parse_mode="HTML",
    )


# ── 4. TIME REMAINING ─────────────────────────────────────────────────────────

@router.message(Command("vaqt"), RoleFilter([Role.CHAIRMAN, Role.JURY]))
async def check_time(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    db = await get_db()
    cursor = await db.execute("SELECT id FROM sessions WHERE is_active = 1")
    row    = await cursor.fetchone()
    if not row:
        await message.answer("Hozirda faol sessiya yo'q.")
        return

    remaining = await get_session_time_remaining(row[0])
    if remaining is None:
        await message.answer("Vaqt ma'lumoti mavjud emas.")
        return

    minutes, secs = divmod(remaining, 60)
    await message.answer(
        f"⏳ <b>Ovoz berish uchun qolgan vaqt:</b> {minutes} daqiqa {secs} soniya",
        parse_mode="HTML",
    )


# ── 5. PROFILE ─────────────────────────────────────────────────────────────────

@router.message(F.text == "👤 Profilim", RoleFilter([Role.CHAIRMAN, Role.JURY]))
async def show_profile(message: types.Message, state: FSMContext) -> None:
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

    await message.answer(
        f"<b>👤 Profil</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Ism: <b>{safe_name}</b>\n"
        f"Rol: <b>{role_label}</b>",
        parse_mode="HTML",
    )


# ── 6. FSM STATE HANDLERS — registered last so menu buttons always take priority ─

@router.message(EditNameState.waiting_for_full_name)
async def edit_name_done(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer(
            "Iltimos, to'liq ismingizni matn shaklida kiriting:",
            reply_markup=get_cancel_keyboard(),
        )
        return
    full_name = message.text.strip()
    if not (2 <= len(full_name) <= MAX_NAME_LENGTH):
        await message.answer(
            f"Ism 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:",
            reply_markup=get_cancel_keyboard(),
        )
        return
    await update_user_name(message.from_user.id, full_name)
    await state.clear()
    safe_name = escape(full_name)
    db = await get_db()
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (message.from_user.id,))
    row = await cursor.fetchone()
    role = row[0] if row else Role.JURY
    kb = get_menu_keyboard(role)
    await message.answer(
        f"<b>Ism muvaffaqiyatli o'zgartirildi ✅</b>\n\nYangi ism: <b>{safe_name}</b>",
        parse_mode="HTML",
        reply_markup=kb,
    )

