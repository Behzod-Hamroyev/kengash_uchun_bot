import os
import logging
import secrets
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from database import get_db, remove_user, create_invite
from utils import RoleFilter

logger = logging.getLogger(__name__)

router = Router()

DEVELOPER_ID = int(os.getenv("DEVELOPER_ID", 0))

# --- 1. GENERATE INVITE LINK ---
@router.message(F.text == "➕ Admin qo'shish", RoleFilter("dev"))
@router.message(Command("admin_invite"), RoleFilter("dev"))
async def admin_invite_link(message: types.Message):
    token = secrets.token_urlsafe(24)
    await create_invite(token, "admin", message.from_user.id)

    bot_info = await message.bot.get_me()
    link = f"https://t.me/{bot_info.username}?start={token}"

    await message.answer(
        f"<b>Admin qo'shish</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Havola: {link}\n\n"
        f"Bu havola bir martalik.\n"
        f"Faqat bitta odam ro'yxatdan o'ta oladi.",
        parse_mode="HTML"
    )

# --- 2. LIST ADMINS (WITH DELETE OPTION) ---
@router.message(F.text == "📋 Adminlar ro'yxati", RoleFilter("dev"))
@router.message(Command("adminlar_royxati"), RoleFilter("dev"))
async def list_admins(message: types.Message):
    db = await get_db()
    cursor = await db.execute("SELECT user_id, full_name FROM users WHERE role = 'admin'")
    admins = await cursor.fetchall()

    if not admins:
        await message.answer("Hozircha adminlar ro'yxati bo'sh.", parse_mode="HTML")
        return

    builder = InlineKeyboardBuilder()
    lines = []
    for i, (uid, name) in enumerate(admins, 1):
        lines.append(f"  {i}. {name}")
        builder.button(text=f"❌ {name}", callback_data=f"deladmin_{uid}")

    builder.adjust(1)
    text = (
        f"<b>Adminlar ro'yxati</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        + "\n".join(lines) + "\n\n"
        f"O'chirish uchun quyidagi tugmani bosing:"
    )
    await message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")

# --- 3. REMOVE ADMIN HANDLER ---
@router.callback_query(F.data.startswith("deladmin_"))
async def delete_admin_callback(callback: types.CallbackQuery):
    if callback.from_user.id != DEVELOPER_ID:
        await callback.answer("Ruxsat yo'q!", show_alert=True)
        return

    admin_id = int(callback.data.split("_")[1])

    await remove_user(admin_id)

    await callback.answer("Admin muvaffaqiyatli o'chirildi")

    try:
        await callback.message.edit_text(
            "<b>Admin tizimdan o'chirildi.</b>\n\n"
            "Yangilash uchun «📋 Adminlar ro'yxati» ni bosing.",
            parse_mode="HTML"
        )
    except Exception as e:
        logger.debug(f"Xabarni tahrir qilib bo'lmadi: {e}")
