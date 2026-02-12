import logging
from html import escape
from aiogram import Router, types, F
from aiogram.filters import Command
from database import get_db, save_vote
from utils import active_timers, finalize_session, get_detailed_results, RoleFilter

logger = logging.getLogger(__name__)

router = Router()

# --- 1. VOTING HANDLER (CALLBACKS) ---
@router.callback_query(F.data.startswith("vote_"))
async def handle_jury_vote(callback: types.CallbackQuery):
    # Data format: vote_yes_12 or vote_no_12
    parts = callback.data.split("_")
    choice = parts[1] # 'yes' or 'no'
    s_id = int(parts[2])
    uid = callback.from_user.id

    db = await get_db()
    # 1. Verify voter is actually a jury/chairman member
    cursor = await db.execute("SELECT role FROM users WHERE user_id = ?", (uid,))
    voter = await cursor.fetchone()
    if not voter or voter[0] not in ('jury', 'chairman'):
        await callback.answer("Sizda ovoz berish huquqi yo'q!", show_alert=True)
        return

    # 2. Check if session is still active (timer hasn't run out)
    cursor = await db.execute("SELECT is_active FROM sessions WHERE id = ?", (s_id,))
    row = await cursor.fetchone()
    if not row or not row[0]:
        await callback.answer("Ovoz berish vaqti tugagan!", show_alert=True)
        try:
            await callback.message.delete()
        except Exception as e:
            logger.debug(f"Eskirgan byulletenni o'chirib bo'lmadi: {e}")
        return

    # 3. Check for double voting
    cursor = await db.execute("SELECT 1 FROM votes WHERE user_id = ? AND session_id = ?", (uid, s_id))
    if await cursor.fetchone():
        await callback.answer("Siz allaqachon ovoz bergansiz!", show_alert=True)
        return

    # 4. Save Vote (with UNIQUE constraint safety net)
    try:
        await save_vote(s_id, uid, choice)
    except Exception:
        await callback.answer("Siz allaqachon ovoz bergansiz!", show_alert=True)
        return
    await callback.answer("Ovozingiz qabul qilindi.")

    vote_label = "Roziman" if choice == "yes" else "Qarshi"
    try:
        await callback.message.edit_text(
            f"<b>Ovozingiz qabul qilindi</b>\n\n"
            f"Sizning ovozingiz: <b>{vote_label}</b>",
            parse_mode="HTML"
        )
    except Exception as e:
        logger.debug(f"Byulleten xabarini tahrir qilib bo'lmadi: {e}")

    # 5. Check for Auto-Close (If everyone has voted)
    cursor = await db.execute("SELECT COUNT(*) FROM users WHERE role IN ('jury', 'chairman')")
    total_voters = (await cursor.fetchone())[0]

    cursor = await db.execute("SELECT COUNT(*) FROM votes WHERE session_id = ?", (s_id,))
    votes_cast = (await cursor.fetchone())[0]

    if votes_cast >= total_voters:
        if s_id in active_timers:
            active_timers[s_id].cancel()
            del active_timers[s_id]

        await finalize_session(callback.bot, s_id)

# --- 2. VIEW RESULTS (CHAIRMAN/JURY) ---
@router.message(F.text == "📊 Natijalar", RoleFilter(["chairman", "jury", "dev"]))
@router.message(Command("natijalar"), RoleFilter(["chairman", "jury", "dev"]))
async def show_results_jury(message: types.Message):
    """Shows anonymous stats to Chairman/Jury.
    Admins are handled in admin.py (registered first)."""
    db = await get_db()
    cursor = await db.execute("SELECT id, candidate_name FROM sessions ORDER BY id DESC LIMIT 1")
    session = await cursor.fetchone()

    if not session:
        await message.answer("Hozircha sessiyalar yo'q.")
        return

    s_id, c_name = session
    _, yes, no, total, voted = await get_detailed_results(s_id)
    safe_name = escape(c_name)
    total_votes = yes + no
    yes_pct = round(yes / total_votes * 100) if total_votes else 0
    no_pct = round(no / total_votes * 100) if total_votes else 0
    not_voted = total - voted

    await message.answer(
        f"<b>Natijalar</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Talabgor: <b>{safe_name}</b>\n\n"
        f"Ovoz berganlar: <b>{voted}</b> / {total}\n"
        f"Ovoz bermaganlar: <b>{not_voted}</b>\n\n"
        f"Roziman: <b>{yes}</b> ({yes_pct}%)\n"
        f"Qarshi: <b>{no}</b> ({no_pct}%)",
        parse_mode="HTML"
    )

# --- 3. PROFILE ---
@router.message(F.text == "👤 Profilim", RoleFilter(["chairman", "jury"]))
async def show_profile(message: types.Message):
    db = await get_db()
    cursor = await db.execute("SELECT full_name, role FROM users WHERE user_id = ?", (message.from_user.id,))
    row = await cursor.fetchone()

    if not row:
        await message.answer("Siz tizimda ro'yxatdan o'tmagansiz.")
        return
    name, role = row
    role_map = {"jury": "Hakam", "chairman": "Rais", "admin": "Kotib", "dev": "Dasturchi"}
    role_label = role_map.get(role, role)
    safe_name = escape(name)

    await message.answer(
        f"<b>Profil</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Ism: <b>{safe_name}</b>\n"
        f"Rol: <b>{role_label}</b>",
        parse_mode="HTML"
    )
