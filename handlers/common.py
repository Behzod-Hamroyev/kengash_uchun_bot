import os
import logging
from html import escape
from aiogram import Router, types
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from database import add_user, get_db, get_user_role, get_admin_dashboard_status, validate_invite, claim_invite, MAX_NAME_LENGTH
from utils import get_menu_keyboard

logger = logging.getLogger(__name__)

router = Router()

DEVELOPER_ID = int(os.getenv("DEVELOPER_ID", 0))

class RegStates(StatesGroup):
    waiting_for_admin_surname = State()     # Familiya
    waiting_for_admin_name = State()        # Ism
    waiting_for_admin_patronymic = State()  # Otasining ismi
    waiting_for_jury_surname = State()
    waiting_for_jury_name = State()
    waiting_for_jury_patronymic = State()


async def _get_user_keyboard(role):
    """Return the appropriate keyboard for an existing user's role."""
    if role == "dev":
        return get_menu_keyboard("dev")
    elif role == "admin":
        status = await get_admin_dashboard_status()
        return get_menu_keyboard(
            "admin",
            jury_count=status['jury_count'],
            has_chairman=status['has_chairman'],
            active_session=status['active_session']
        )
    else:
        return get_menu_keyboard(role)


@router.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    args = message.text.split()
    param = args[1] if len(args) > 1 else None

    # 1. Developer — always gets dev menu
    if user_id == DEVELOPER_ID:
        await add_user(user_id, "Dasturchi", "dev")
        await message.answer(
            "<b>Assalomu alaykum, Dasturchi!</b>\n\n"
            "Boshqaruv paneliga xush kelibsiz.",
            parse_mode="HTML",
            reply_markup=get_menu_keyboard("dev")
        )
        return

    # 2. No param — show existing menu or "need invite"
    if not param:
        role = await get_user_role(user_id)
        if role:
            kb = await _get_user_keyboard(role)
            await message.answer("Asosiy menyu:", reply_markup=kb)
        else:
            await message.answer(
                "Botdan foydalanish uchun sizga taklifnoma havolasi kerak.",
                parse_mode="HTML"
            )
        return

    # 3. Token param — invite flow
    # Block already-registered users from re-registering
    existing_role = await get_user_role(user_id)
    if existing_role:
        kb = await _get_user_keyboard(existing_role)
        await message.answer(
            "Siz allaqachon ro'yxatdan o'tgansiz.",
            reply_markup=kb
        )
        return

    # Validate the token
    role = await validate_invite(param)
    if not role:
        await message.answer("Bu havola yaroqsiz yoki allaqachon ishlatilgan.")
        return

    # Store token in FSM and start 3-step registration
    await state.update_data(invite_token=param)
    if role == "admin":
        await message.answer(
            "<b>Xush kelibsiz!</b>\n\n"
            "Admin (Kotib) sifatida ro'yxatdan o'tish uchun "
            "quyidagi ma'lumotlarni kiriting.\n\n"
            "<b>Familiyangizni kiriting:</b>",
            parse_mode="HTML"
        )
        await state.set_state(RegStates.waiting_for_admin_surname)
    else:
        await message.answer(
            "<b>Assalomu alaykum!</b>\n\n"
            "Hakamlar hay'ati a'zosi sifatida ro'yxatdan o'tish uchun "
            "quyidagi ma'lumotlarni kiriting.\n\n"
            "<b>Familiyangizni kiriting:</b>",
            parse_mode="HTML"
        )
        await state.set_state(RegStates.waiting_for_jury_surname)


@router.message(Command("cancel"))
async def cancel_handler(message: types.Message, state: FSMContext):
    current = await state.get_state()
    if current is None:
        return
    await state.clear()
    await message.answer("Bekor qilindi.")


# ── ADMIN REGISTRATION: 3 steps ──

@router.message(RegStates.waiting_for_admin_surname)
async def register_admin_surname(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, familiyangizni matn shaklida kiriting:")
        return
    surname = message.text.strip()
    if len(surname) < 2 or len(surname) > MAX_NAME_LENGTH:
        await message.answer(f"Familiya 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(surname=surname)
    await message.answer("<b>Ismingizni kiriting:</b>", parse_mode="HTML")
    await state.set_state(RegStates.waiting_for_admin_name)


@router.message(RegStates.waiting_for_admin_name)
async def register_admin_name(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, ismingizni matn shaklida kiriting:")
        return
    first_name = message.text.strip()
    if len(first_name) < 2 or len(first_name) > MAX_NAME_LENGTH:
        await message.answer(f"Ism 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(first_name=first_name)
    await message.answer("<b>Otangizning ismini kiriting:</b>", parse_mode="HTML")
    await state.set_state(RegStates.waiting_for_admin_patronymic)


@router.message(RegStates.waiting_for_admin_patronymic)
async def register_admin_patronymic(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, otangizning ismini matn shaklida kiriting:")
        return
    patronymic = message.text.strip()
    if len(patronymic) < 2 or len(patronymic) > MAX_NAME_LENGTH:
        await message.answer(f"Otasining ismi 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return

    data = await state.get_data()
    token = data.get("invite_token")
    if not token:
        await state.clear()
        await message.answer("Xatolik: taklifnoma topilmadi. Qaytadan urinib ko'ring.")
        return

    # Atomically claim the invite
    role = await claim_invite(token, message.from_user.id)
    if not role:
        await state.clear()
        await message.answer("Bu havola yaroqsiz yoki allaqachon ishlatilgan.")
        return

    full_name = f"{data['surname']} {data['first_name']} {patronymic}"
    await add_user(message.from_user.id, full_name, "admin")
    await state.clear()

    kb = await _get_user_keyboard("admin")
    await message.answer(
        f"<b>Ro'yxatdan o'tish muvaffaqiyatli!</b>\n\n"
        f"Ism: <b>{full_name}</b>\n"
        f"Rol: Admin (Kotib)\n\n"
        f"Quyidagi tugmalardan foydalanishingiz mumkin:",
        parse_mode="HTML",
        reply_markup=kb
    )


# ── JURY REGISTRATION: 3 steps ──

@router.message(RegStates.waiting_for_jury_surname)
async def register_jury_surname(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, familiyangizni matn shaklida kiriting:")
        return
    surname = message.text.strip()
    if len(surname) < 2 or len(surname) > MAX_NAME_LENGTH:
        await message.answer(f"Familiya 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(surname=surname)
    await message.answer("<b>Ismingizni kiriting:</b>", parse_mode="HTML")
    await state.set_state(RegStates.waiting_for_jury_name)


@router.message(RegStates.waiting_for_jury_name)
async def register_jury_name(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, ismingizni matn shaklida kiriting:")
        return
    first_name = message.text.strip()
    if len(first_name) < 2 or len(first_name) > MAX_NAME_LENGTH:
        await message.answer(f"Ism 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return
    await state.update_data(first_name=first_name)
    await message.answer("<b>Otangizning ismini kiriting:</b>", parse_mode="HTML")
    await state.set_state(RegStates.waiting_for_jury_patronymic)


@router.message(RegStates.waiting_for_jury_patronymic)
async def register_jury_patronymic(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, otangizning ismini matn shaklida kiriting:")
        return
    patronymic = message.text.strip()
    if len(patronymic) < 2 or len(patronymic) > MAX_NAME_LENGTH:
        await message.answer(f"Otasining ismi 2 dan {MAX_NAME_LENGTH} gacha belgi bo'lishi kerak. Qayta kiriting:")
        return

    data = await state.get_data()
    token = data.get("invite_token")
    if not token:
        await state.clear()
        await message.answer("Xatolik: taklifnoma topilmadi. Qaytadan urinib ko'ring.")
        return

    # Atomically claim the invite
    role = await claim_invite(token, message.from_user.id)
    if not role:
        await state.clear()
        await message.answer("Bu havola yaroqsiz yoki allaqachon ishlatilgan.")
        return

    full_name = f"{data['surname']} {data['first_name']} {patronymic}"
    await add_user(message.from_user.id, full_name, "jury")
    await state.clear()

    await message.answer(
        f"<b>Ro'yxatdan o'tish muvaffaqiyatli!</b>\n\n"
        f"Ism: <b>{full_name}</b>\n"
        f"Rol: Hakamlar hay'ati a'zosi\n\n"
        f"Quyidagi tugmalardan foydalanishingiz mumkin:",
        parse_mode="HTML",
        reply_markup=get_menu_keyboard("jury")
    )

    # Notify admins so their keyboard refreshes with updated jury count
    safe_name = escape(full_name)
    status = await get_admin_dashboard_status()
    admin_kb = get_menu_keyboard(
        "admin",
        jury_count=status['jury_count'],
        has_chairman=status['has_chairman'],
        active_session=status['active_session']
    )
    db = await get_db()
    cursor = await db.execute("SELECT user_id FROM users WHERE role = 'admin'")
    admins = await cursor.fetchall()
    for (admin_id,) in admins:
        try:
            await message.bot.send_message(
                admin_id,
                f"Yangi hakam ro'yxatdan o'tdi: <b>{safe_name}</b>",
                parse_mode="HTML",
                reply_markup=admin_kb
            )
        except Exception as e:
            logger.debug(f"Admin {admin_id} ga xabar yuborib bo'lmadi: {e}")
