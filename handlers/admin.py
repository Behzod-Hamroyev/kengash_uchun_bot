import logging
import secrets
from html import escape
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
import asyncio
from database import (
    get_db, get_user_role, remove_user, update_user_name,
    get_admin_dashboard_status, create_invite, MAX_NAME_LENGTH,
)
from utils import active_timers, finalize_session, get_detailed_results, get_menu_keyboard, RoleFilter

logger = logging.getLogger(__name__)
router = Router()

class SessionStates(StatesGroup):
    waiting_for_candidate = State()
    waiting_for_time = State()

class EditNameState(StatesGroup):
    waiting_for_surname = State()
    waiting_for_name = State()
    waiting_for_patronymic = State()

async def send_admin_menu(message: types.Message, text: str, parse_mode="HTML"):
    """Helper to fetch status and send the correct menu."""
    status = await get_admin_dashboard_status()
    kb = get_menu_keyboard(
        "admin",
        jury_count=status['jury_count'],
        has_chairman=status['has_chairman'],
        active_session=status['active_session']
    )
    await message.answer(text, reply_markup=kb, parse_mode=parse_mode)

# --- 1. EDIT NAME (3-step F.I.O.) ---
@router.message(F.text == "✏️ Ismni o'zgartirish", RoleFilter("admin"))
async def edit_name_start(message: types.Message, state: FSMContext):
    await message.answer(
        "<b>Ismni o'zgartirish</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Familiyangizni kiriting:</b>",
        parse_mode="HTML"
    )
    await state.set_state(EditNameState.waiting_for_surname)

@router.message(EditNameState.waiting_for_surname)
async def edit_name_surname(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, familiyangizni matn shaklida kiriting:")
        return
    surname = message.text.strip()
    if len(surname) < 2 or len(surname) > MAX_NAME_LENGTH:
        await message.answer(f"Familiya 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(surname=surname)
    await message.answer("<b>Ismingizni kiriting:</b>", parse_mode="HTML")
    await state.set_state(EditNameState.waiting_for_name)

@router.message(EditNameState.waiting_for_name)
async def edit_name_first(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, ismingizni matn shaklida kiriting:")
        return
    first_name = message.text.strip()
    if len(first_name) < 2 or len(first_name) > MAX_NAME_LENGTH:
        await message.answer(f"Ism 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(first_name=first_name)
    await message.answer("<b>Otangizning ismini kiriting:</b>", parse_mode="HTML")
    await state.set_state(EditNameState.waiting_for_patronymic)

@router.message(EditNameState.waiting_for_patronymic)
async def edit_name_patronymic(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, otangizning ismini matn shaklida kiriting:")
        return
    patronymic = message.text.strip()
    if len(patronymic) < 2 or len(patronymic) > MAX_NAME_LENGTH:
        await message.answer(f"Otasining ismi 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    data = await state.get_data()
    full_name = f"{data['surname']} {data['first_name']} {patronymic}"
    await update_user_name(message.from_user.id, full_name)
    await state.clear()
    safe_name = escape(full_name)
    await send_admin_menu(message, f"<b>Ism muvaffaqiyatli o'zgartirildi</b>\n\nYangi ism: <b>{safe_name}</b>")

# --- 2. JURY INVITE ---
@router.message(F.text == "📨 Hakam taklif havolasi", RoleFilter("admin"))
async def jury_link(message: types.Message):
    token = secrets.token_urlsafe(24)
    await create_invite(token, "jury", message.from_user.id)

    bot_info = await message.bot.get_me()
    link = f"https://t.me/{bot_info.username}?start={token}"
    await send_admin_menu(
        message,
        f"<b>Hakam taklif havolasi</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Havola: {link}\n\n"
        f"Bu havola bir martalik."
    )

# --- 3. APPOINT CHAIRMAN ---
@router.message(F.text == "👑 Rais tayinlash", RoleFilter("admin"))
async def set_chair(message: types.Message):
    db = await get_db()
    cursor = await db.execute("SELECT user_id, full_name FROM users WHERE role IN ('jury', 'chairman')")
    users = await cursor.fetchall()

    builder = InlineKeyboardBuilder()
    for uid, name in users:
        builder.button(text=name, callback_data=f"makechair_{uid}")
    builder.adjust(1)

    await message.answer(
        "<b>Rais tayinlash</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Quyidagi ro'yxatdan raisni tanlang:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )

@router.callback_query(F.data.startswith("makechair_"))
async def process_chair(callback: types.CallbackQuery):
    if await get_user_role(callback.from_user.id) != "admin":
        await callback.answer("Ruxsat yo'q!", show_alert=True)
        return
    uid = int(callback.data.split("_")[1])
    db = await get_db()
    # Verify user still exists before appointing
    cursor = await db.execute("SELECT full_name FROM users WHERE user_id = ? AND role IN ('jury', 'chairman')", (uid,))
    row = await cursor.fetchone()
    if not row:
        await callback.answer("Bu foydalanuvchi topilmadi!", show_alert=True)
        try:
            await callback.message.delete()
        except Exception as e:
            logger.debug(f"Xabarni o'chirib bo'lmadi: {e}")
        return
    chair_name = row[0]
    await db.execute("UPDATE users SET role = 'jury' WHERE role = 'chairman'")
    await db.execute("UPDATE users SET role = 'chairman' WHERE user_id = ?", (uid,))
    await db.commit()

    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug(f"Xabarni o'chirib bo'lmadi: {e}")
    safe_name = escape(chair_name)
    await send_admin_menu(callback.message, f"<b>Yangi rais tayinlandi</b>\n\nRais: <b>{safe_name}</b>")

# --- 4. MANAGE JURY ---
@router.message(F.text == "📋 Hakamlar ro'yxati", RoleFilter("admin"))
async def list_jury(message: types.Message):
    db = await get_db()
    cursor = await db.execute("SELECT user_id, full_name, role FROM users WHERE role IN ('jury', 'chairman')")
    users = await cursor.fetchall()

    if not users:
        await send_admin_menu(message, "Hakamlar ro'yxati bo'sh.")
        return

    builder = InlineKeyboardBuilder()
    lines = []
    for i, (uid, name, role) in enumerate(users, 1):
        badge = " (Rais)" if role == "chairman" else ""
        lines.append(f"  {i}. {name}{badge}")
        builder.button(text=f"❌ {name}", callback_data=f"deljury_{uid}")
    builder.adjust(1)

    text = (
        f"<b>Hakamlar ro'yxati</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        + "\n".join(lines) + "\n\n"
        f"O'chirish uchun quyidagi tugmani bosing:"
    )
    await message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")

@router.callback_query(F.data.startswith("deljury_"))
async def delete_jury(callback: types.CallbackQuery):
    if await get_user_role(callback.from_user.id) != "admin":
        await callback.answer("Ruxsat yo'q!", show_alert=True)
        return
    uid = int(callback.data.split("_")[1])

    # Check if the user being deleted is the chairman
    db = await get_db()
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (uid,))
    row = await cursor.fetchone()
    was_chairman = row and row[0] == 'chairman'

    await remove_user(uid)
    await callback.answer("Hakam o'chirildi")
    try:
        await callback.message.edit_text("<b>Hakam tizimdan o'chirildi.</b>", parse_mode="HTML")
    except Exception as e:
        logger.debug(f"Xabarni tahrir qilib bo'lmadi: {e}")

    if was_chairman:
        await send_admin_menu(callback.message, "<b>Rais o'chirildi!</b>\n\nYangi rais tayinlash kerak.")
    else:
        await send_admin_menu(callback.message, "Hakamlar ro'yxati yangilandi.")

# --- 5. START SESSION (Switches to Results Only) ---
@router.message(F.text == "🗳 Yangi sessiya", RoleFilter("admin"))
async def new_vote(message: types.Message, state: FSMContext):
    status = await get_admin_dashboard_status()
    if status['active_session']:
        await send_admin_menu(message, "Hozirda faol sessiya mavjud! Avval uni yakunlang.")
        return
    if not status['has_chairman']:
        await send_admin_menu(message, "Xatolik: Rais tayinlanmagan!")
        return

    await message.answer(
        "<b>Yangi sessiya</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Talabgor (PhD nomzodi) F.I.SH. kiriting:",
        parse_mode="HTML"
    )
    await state.set_state(SessionStates.waiting_for_candidate)

@router.message(SessionStates.waiting_for_candidate)
async def get_cand(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, talabgor ismini matn shaklida kiriting:")
        return
    cand_name = message.text.strip()
    if len(cand_name) < 2 or len(cand_name) > MAX_NAME_LENGTH:
        await message.answer(f"Ism 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(cand=cand_name)
    builder = InlineKeyboardBuilder()
    for m in range(1, 6):
        builder.button(text=f"{m} daqiqa", callback_data=f"settime_{m}")
    await message.answer(
        "<b>Vaqtni tanlang</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Ovoz berish davomiyligini tanlang:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )
    await state.set_state(SessionStates.waiting_for_time)

@router.callback_query(F.data.startswith("settime_"))
async def run_vote(callback: types.CallbackQuery, state: FSMContext):
    minutes = int(callback.data.split("_")[1])
    data = await state.get_data()
    c_name = data.get('cand')
    if not c_name:
        await callback.answer("Sessiya ma'lumotlari topilmadi. Qaytadan boshlang.", show_alert=True)
        await state.clear()
        return

    db = await get_db()
    cursor = await db.execute("INSERT INTO sessions (candidate_name, is_active) VALUES (?, 1)", (c_name,))
    s_id = cursor.lastrowid
    await db.commit()

    cursor = await db.execute("SELECT user_id FROM users WHERE role IN ('jury', 'chairman')")
    voters = [r[0] for r in await cursor.fetchall()]

    if not voters:
        await callback.message.edit_text("Xatolik: Hakamlar yo'q!")
        await state.clear()
        return

    # Broadcast ballot
    safe_name = escape(c_name)
    builder = InlineKeyboardBuilder()
    builder.button(text="Roziman", callback_data=f"vote_yes_{s_id}")
    builder.button(text="Rozi emasman", callback_data=f"vote_no_{s_id}")

    ballot_text = (
        f"<b>BYULLETEN</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n"
        f"Vaqt: <b>{minutes} daqiqa</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Ovoz berish yashirin.\n\n"
        f"Quyidagi tugmalardan birini bosing:"
    )

    for v_id in voters:
        try:
            await callback.bot.send_message(
                v_id,
                ballot_text,
                reply_markup=builder.as_markup(),
                parse_mode="HTML"
            )
        except Exception as e:
            logger.warning(f"Byulleten {v_id} ga yuborib bo'lmadi: {e}")

    await state.clear()

    # Switch admin keyboard to Results-only mode
    status = await get_admin_dashboard_status()

    kb = get_menu_keyboard(
        "admin",
        jury_count=status['jury_count'],
        has_chairman=True,
        active_session=True
    )

    await callback.message.answer(
        f"<b>Ovoz berish boshlandi</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n"
        f"Vaqt: <b>{minutes} daqiqa</b>\n\n"
        f"Boshqaruv paneli vaqtincha cheklandi.",
        parse_mode="HTML",
        reply_markup=kb
    )

    task = asyncio.create_task(timer_task(callback.bot, s_id, minutes * 60))
    active_timers[s_id] = task
    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug(f"Xabarni o'chirib bo'lmadi: {e}")

async def timer_task(bot, s_id, seconds):
    try:
        await asyncio.sleep(seconds)
        db = await get_db()
        cursor = await db.execute("SELECT is_active FROM sessions WHERE id = ?", (s_id,))
        row = await cursor.fetchone()
        active = row[0] if row else 0
        if active:
            await finalize_session(bot, s_id)
    except asyncio.CancelledError:
        pass  # Timer cancelled because all votes came in early
    except Exception as e:
        logger.error(f"Timer xatolik (sessiya {s_id}): {e}")

# --- 6. VIEW RESULTS ---
@router.message(F.text == "📊 Natijalar", RoleFilter("admin"))
@router.message(Command("natijalar"), RoleFilter("admin"))
async def show_results_admin(message: types.Message):

    db = await get_db()
    cursor = await db.execute("SELECT id, candidate_name, is_active FROM sessions ORDER BY id DESC LIMIT 1")
    session = await cursor.fetchone()

    if not session:
        await send_admin_menu(message, "Sessiya topilmadi.")
        return

    s_id, c_name, is_active = session

    if not is_active:
        await send_admin_menu(message, "Ovoz berish yakunlangan.")
        return

    rows, yes, no, total, voted = await get_detailed_results(s_id)
    safe_name = escape(c_name)
    total_votes = yes + no
    yes_pct = round(yes / total_votes * 100) if total_votes else 0
    no_pct = round(no / total_votes * 100) if total_votes else 0
    not_voted = total - voted

    detail_lines = []
    for i, (name, c) in enumerate(rows, 1):
        if c == 'yes':
            status = "Roziman"
        elif c == 'no':
            status = "Qarshi"
        else:
            status = "Ovoz bermadi"
        detail_lines.append(f"  {i}. {escape(name)} — {status}")

    text = (
        f"<b>Joriy natijalar</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"Qarshi: <b>{no}</b> ({no_pct}%)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>Batafsil:</b>\n" + "\n".join(detail_lines)
    )
    await message.answer(text, parse_mode="HTML")
