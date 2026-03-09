import os
import logging
from html import escape

from aiogram import Router, types, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

from constants import Role, CANCEL_HINT
from database import (
    add_user, get_db, get_user_role, get_admin_dashboard_status,
    validate_invite, claim_invite, MAX_NAME_LENGTH,
)
from utils import get_menu_keyboard, build_admin_keyboard

logger = logging.getLogger(__name__)

router = Router()

DEVELOPER_ID = int(os.getenv("DEVELOPER_ID", 0))


class RegStates(StatesGroup):
    """Shared 3-step registration FSM for both admin and jury roles."""
    waiting_for_surname    = State()
    waiting_for_name       = State()
    waiting_for_patronymic = State()


async def _get_user_keyboard(role: str) -> types.ReplyKeyboardMarkup:
    if role == Role.DEV:
        return get_menu_keyboard(Role.DEV)
    if role == Role.ADMIN:
        return await build_admin_keyboard()
    return get_menu_keyboard(role)


# ── /start ─────────────────────────────────────────────────────────────────────

@router.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    args  = message.text.split()
    param = args[1] if len(args) > 1 else None

    # Developer always gets the dev menu.
    if user_id == DEVELOPER_ID:
        await add_user(user_id, "Dasturchi", Role.DEV)
        await message.answer(
            "<b>Assalomu alaykum, Dasturchi!</b>\n\nBoshqaruv paneliga xush kelibsiz.",
            parse_mode="HTML",
            reply_markup=get_menu_keyboard(Role.DEV),
        )
        return

    # No deep-link param — show existing menu or prompt for invite.
    if not param:
        role = await get_user_role(user_id)
        if role:
            await message.answer("Asosiy menyu:", reply_markup=await _get_user_keyboard(role))
        else:
            await message.answer(
                "Botdan foydalanish uchun sizga taklifnoma havolasi kerak.\n\n"
                "/help — ko'proq ma'lumot"
            )
        return

    # Deep-link invite flow.
    existing_role = await get_user_role(user_id)
    if existing_role:
        await message.answer(
            "Siz allaqachon ro'yxatdan o'tgansiz.",
            reply_markup=await _get_user_keyboard(existing_role),
        )
        return

    role = await validate_invite(param)
    if not role:
        await message.answer(
            "Bu havola yaroqsiz, muddati o'tgan yoki allaqachon ishlatilgan."
        )
        return

    await state.update_data(invite_token=param, invite_role=role)
    role_label = Role.LABELS.get(role, role)
    await message.answer(
        f"<b>Xush kelibsiz!</b>\n\n"
        f"<b>{role_label}</b> sifatida ro'yxatdan o'tish uchun "
        f"quyidagi ma'lumotlarni kiriting.\n\n"
        f"<b>Familiyangizni kiriting:</b>" + CANCEL_HINT,
        parse_mode="HTML",
    )
    await state.set_state(RegStates.waiting_for_surname)


# ── /cancel ────────────────────────────────────────────────────────────────────

@router.message(Command("cancel"))
async def cancel_handler(message: types.Message, state: FSMContext) -> None:
    if await state.get_state() is None:
        return
    await state.clear()
    await message.answer("Bekor qilindi. ✅")


@router.message(F.text == "❌ Bekor qilish")
async def cancel_via_button(message: types.Message, state: FSMContext) -> None:
    """Reply-keyboard 'Bekor qilish' button — clears any active FSM and restores the user's menu."""
    if await state.get_state() is None:
        return
    await state.clear()
    role = await get_user_role(message.from_user.id)
    if not role:
        await message.answer("Bekor qilindi. ✅")
        return
    kb = await _get_user_keyboard(role)
    await message.answer("Bekor qilindi. ✅", reply_markup=kb)


# ── /help ──────────────────────────────────────────────────────────────────────

@router.message(Command("help"))
async def help_handler(message: types.Message) -> None:
    uid  = message.from_user.id
    role = await get_user_role(uid)

    if uid == DEVELOPER_ID or role == Role.DEV:
        text = (
            "<b>🛠 Dasturchi buyruqlari</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "📋 <b>Adminlar ro'yxati</b> — adminlarni ko'rish va o'chirish\n"
            "➕ <b>Admin qo'shish</b> — yangi admin uchun havola yaratish\n\n"
            "<b>Buyruqlar:</b>\n"
            "/start — Asosiy menyuga qaytish\n"
            "/tarix — So'nggi sessiyalar tarixi\n"
            "/help — Ushbu yordam\n"
        )
    elif role == Role.ADMIN:
        text = (
            "<b>📋 Kotib (Admin) buyruqlari</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "📨 <b>Hakam taklif havolasi</b> — yangi hakam uchun bir martalik havola\n"
            "✏️ <b>Ismni o'zgartirish</b> — o'z F.I.SH.ni yangilash\n"
            "👑 <b>Rais tayinlash</b> — hakamlar orasidan rais belgilash\n"
            "📋 <b>Hakamlar ro'yxati</b> — ro'yxatni ko'rish va o'chirish\n"
            "🗳 <b>Yangi sessiya</b> — ovoz berish sessiyasini boshlash\n"
            "📊 <b>Natijalar</b> — faol sessiya natijalarini ko'rish\n\n"
            "<b>Buyruqlar:</b>\n"
            "/start — Asosiy menyuga qaytish\n"
            "/tarix — So'nggi sessiyalar tarixi\n"
            "/help — Ushbu yordam\n"
            "/cancel — Amalni bekor qilish\n"
        )
    elif role in Role.JURY_LIKE:
        text = (
            "<b>⚖️ Hakam buyruqlari</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "📊 <b>Natijalar</b> — joriy yoki oxirgi sessiya natijasi\n"
            "👤 <b>Profilim</b> — o'z profilingizni ko'rish\n\n"
            "<b>Buyruqlar:</b>\n"
            "/start — Asosiy menyuga qaytish\n"
            "/vaqt — Ovoz berish uchun qolgan vaqt\n"
            "/help — Ushbu yordam\n"
        )
    else:
        text = (
            "Botdan foydalanish uchun taklifnoma havolasi kerak.\n\n"
            "Agar havolangiz bo'lsa, uni bosing yoki /start ni havolangiz bilan yuboring."
        )

    await message.answer(text, parse_mode="HTML")


# ── Registration FSM (shared for admin + jury) ─────────────────────────────────

@router.message(RegStates.waiting_for_surname)
async def reg_surname(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer(
            "Iltimos, familiyangizni matn shaklida kiriting:" + CANCEL_HINT,
            parse_mode="HTML",
        )
        return
    surname = message.text.strip()
    if not (2 <= len(surname) <= MAX_NAME_LENGTH):
        await message.answer(
            f"Familiya 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:" + CANCEL_HINT,
            parse_mode="HTML",
        )
        return
    await state.update_data(surname=surname)
    await message.answer("<b>Ismingizni kiriting:</b>" + CANCEL_HINT, parse_mode="HTML")
    await state.set_state(RegStates.waiting_for_name)


@router.message(RegStates.waiting_for_name)
async def reg_name(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer(
            "Iltimos, ismingizni matn shaklida kiriting:" + CANCEL_HINT,
            parse_mode="HTML",
        )
        return
    first_name = message.text.strip()
    if not (2 <= len(first_name) <= MAX_NAME_LENGTH):
        await message.answer(
            f"Ism 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:" + CANCEL_HINT,
            parse_mode="HTML",
        )
        return
    await state.update_data(first_name=first_name)
    await message.answer("<b>Otangizning ismini kiriting:</b>" + CANCEL_HINT, parse_mode="HTML")
    await state.set_state(RegStates.waiting_for_patronymic)


@router.message(RegStates.waiting_for_patronymic)
async def reg_patronymic(message: types.Message, state: FSMContext) -> None:
    if not message.text:
        await message.answer(
            "Iltimos, otangizning ismini matn shaklida kiriting:" + CANCEL_HINT,
            parse_mode="HTML",
        )
        return
    patronymic = message.text.strip()
    if not (2 <= len(patronymic) <= MAX_NAME_LENGTH):
        await message.answer(
            f"Otasining ismi 2–{MAX_NAME_LENGTH} belgi bo'lishi kerak. Qayta kiriting:" + CANCEL_HINT,
            parse_mode="HTML",
        )
        return

    data  = await state.get_data()
    token = data.get("invite_token")
    if not token:
        await state.clear()
        await message.answer("Xatolik: taklifnoma topilmadi. Qaytadan urinib ko'ring.")
        return

    role = await claim_invite(token, message.from_user.id)
    if not role:
        await state.clear()
        await message.answer(
            "Bu havola yaroqsiz, muddati o'tgan yoki allaqachon ishlatilgan."
        )
        return

    full_name  = f"{data['surname']} {data['first_name']} {patronymic}"
    await add_user(message.from_user.id, full_name, role)
    await state.clear()

    safe_name  = escape(full_name)
    role_label = Role.LABELS.get(role, role)
    kb = await _get_user_keyboard(role)

    await message.answer(
        f"<b>Ro'yxatdan o'tish muvaffaqiyatli! ✅</b>\n\n"
        f"Ism: <b>{safe_name}</b>\n"
        f"Rol: {role_label}\n\n"
        f"Quyidagi tugmalardan foydalanishingiz mumkin:",
        parse_mode="HTML",
        reply_markup=kb,
    )

    # Notify admins whenever a new jury member registers.
    if role == Role.JURY:
        await _notify_admins_new_jury(message, full_name)


fallback_router = Router()


@fallback_router.message()
async def unknown_message(message: types.Message) -> None:
    """Catch-all: fires only when no other handler matched."""
    await message.answer(
        "❓ <b>Noma'lum buyruq</b>\n\n"
        "Iltimos, quyidagi tugmalardan foydalaning yoki /help ni yuboring.",
        parse_mode="HTML",
    )


async def _notify_admins_new_jury(message: types.Message, full_name: str) -> None:
    safe_name = escape(full_name)
    admin_kb  = await build_admin_keyboard()
    db = await get_db()
    cursor = await db.execute("SELECT user_id FROM users WHERE role = 'admin'")
    admins = await cursor.fetchall()
    for (admin_id,) in admins:
        try:
            await message.bot.send_message(
                admin_id,
                f"Yangi hakam ro'yxatdan o'tdi: <b>{safe_name}</b>",
                parse_mode="HTML",
                reply_markup=admin_kb,
            )
        except Exception as e:
            logger.debug("Could not notify admin %s about new jury member: %s", admin_id, e)
