import os
import logging
import secrets
from html import escape

from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder

from constants import Role
from database import get_db, remove_user, create_invite, INVITE_EXPIRY_HOURS
from utils import RoleFilter, schedule_message_deletion

logger = logging.getLogger(__name__)

router = Router()

DEVELOPER_ID = int(os.getenv("DEVELOPER_ID", 0))


# ── 1. GENERATE INVITE LINK ────────────────────────────────────────────────────

@router.message(F.text == "➕ Admin qo'shish", RoleFilter(Role.DEV))
@router.message(Command("admin_invite"), RoleFilter(Role.DEV))
async def admin_invite_link(message: types.Message) -> None:
    token    = secrets.token_urlsafe(24)
    await create_invite(token, Role.ADMIN, message.from_user.id)
    bot_info = await message.bot.get_me()
    link     = f"https://t.me/{bot_info.username}?start={token}"

    sent = await message.answer(
        f"<b>Admin qo'shish</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Havola: {link}\n\n"
        f"⏳ Muddati: <b>{INVITE_EXPIRY_HOURS} soat</b>\n"
        f"🔒 Bu havola bir martalik.\n"
        f"Faqat bitta odam ro'yxatdan o'ta oladi.\n"
        f"🗑 Xabar 5 daqiqadan keyin o'chadi.",
        parse_mode="HTML",
    )
    await schedule_message_deletion(message.bot, sent.chat.id, sent.message_id, delay=300)


# ── 2. LIST ADMINS ─────────────────────────────────────────────────────────────

@router.message(F.text == "📋 Adminlar ro'yxati", RoleFilter(Role.DEV))
@router.message(Command("adminlar_royxati"), RoleFilter(Role.DEV))
async def list_admins(message: types.Message) -> None:
    db = await get_db()
    cursor = await db.execute("SELECT user_id, full_name FROM users WHERE role = 'admin'")
    admins = await cursor.fetchall()

    if not admins:
        await message.answer("Hozircha adminlar ro'yxati bo'sh.", parse_mode="HTML")
        return

    builder = InlineKeyboardBuilder()
    lines   = []
    for i, (uid, name) in enumerate(admins, 1):
        lines.append(f"  {i}. {escape(name)}")
        builder.button(text=f"❌ {name}", callback_data=f"deladmin_{uid}")
    builder.adjust(1)

    await message.answer(
        "<b>Adminlar ro'yxati</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        + "\n".join(lines) + "\n\n"
        "O'chirish uchun quyidagi tugmani bosing:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML",
    )


# ── 3. DELETE ADMIN (with confirm) ─────────────────────────────────────────────

@router.callback_query(F.data.regexp(r"^deladmin_\d+$"), RoleFilter(Role.DEV))
async def delete_admin_confirm(callback: types.CallbackQuery) -> None:
    if callback.from_user.id != DEVELOPER_ID:
        await callback.answer("Ruxsat yo'q!", show_alert=True)
        return

    admin_id = int(callback.data.split("_")[1])
    db = await get_db()
    cursor = await db.execute("SELECT full_name FROM users WHERE user_id = ?", (admin_id,))
    row = await cursor.fetchone()
    if not row:
        await callback.answer("Admin topilmadi!", show_alert=True)
        return

    safe_name = escape(row[0])
    builder   = InlineKeyboardBuilder()
    builder.button(text="✅ Ha, o'chirish", callback_data=f"deladmin_ok_{admin_id}")
    builder.button(text="❌ Bekor qilish",  callback_data="deladmin_cancel")
    builder.adjust(2)

    try:
        await callback.message.edit_text(
            f"<b>Adminni o'chirish</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<b>{safe_name}</b> ni tizimdan o'chirmoqchimisiz?",
            reply_markup=builder.as_markup(),
            parse_mode="HTML",
        )
    except Exception as e:
        logger.debug("Could not edit message for confirm dialog: %s", e)
    await callback.answer()


@router.callback_query(F.data.startswith("deladmin_ok_"), RoleFilter(Role.DEV))
async def delete_admin_execute(callback: types.CallbackQuery) -> None:
    if callback.from_user.id != DEVELOPER_ID:
        await callback.answer("Ruxsat yo'q!", show_alert=True)
        return

    admin_id = int(callback.data.split("_")[2])
    await remove_user(admin_id)
    await callback.answer("Admin muvaffaqiyatli o'chirildi ✅")

    try:
        await callback.message.edit_text(
            "<b>Admin tizimdan o'chirildi. ✅</b>\n\n"
            "Yangilash uchun «📋 Adminlar ro'yxati» ni bosing.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.debug("Could not edit message after admin delete: %s", e)


@router.callback_query(F.data == "deladmin_cancel", RoleFilter(Role.DEV))
async def delete_admin_cancel(callback: types.CallbackQuery) -> None:
    await callback.answer("Bekor qilindi.")
    try:
        await callback.message.delete()
    except Exception as e:
        logger.debug("Could not delete confirm message: %s", e)
