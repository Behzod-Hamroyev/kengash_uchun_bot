import os
import asyncio
import logging
import logging.handlers
import socket
from dotenv import load_dotenv

# 1. MUST LOAD ENV FIRST BEFORE ANY OTHER INTERNAL IMPORTS
load_dotenv()

from aiogram import Bot, Dispatcher
from database import init_db, close_stale_sessions, cleanup_expired_invites, close_db
from fsm_storage import SQLiteStorage

# Now import handlers since ENV is already loaded
from handlers import common, dev, admin, jury
from handlers.common import fallback_router

def _configure_logging() -> None:
    """
    Logging is configured from env (loaded via .env):
      - LOG_LEVEL: DEBUG|INFO|WARNING|ERROR (default: INFO)
      - LOG_FILE: if set, also write to this file with rotation (default: unset)
      - LOG_MAX_BYTES: max log file size before rotating (default: 10485760 = 10MB)
      - LOG_BACKUP_COUNT: number of rotated files to keep (default: 5)
    """
    level_name = (os.getenv("LOG_LEVEL") or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    # Keep format stable and grep-friendly.
    fmt = os.getenv("LOG_FORMAT") or "%(asctime)s %(levelname)s %(name)s:%(lineno)d | %(message)s"
    datefmt = os.getenv("LOG_DATEFMT") or "%Y-%m-%d %H:%M:%S"

    root = logging.getLogger()
    root.setLevel(level)

    # Replace existing handlers (avoid duplicate logs on reloads).
    for h in list(root.handlers):
        root.removeHandler(h)

    stream = logging.StreamHandler()
    stream.setFormatter(logging.Formatter(fmt=fmt, datefmt=datefmt))
    root.addHandler(stream)

    log_file = os.getenv("LOG_FILE")
    if log_file:
        max_bytes = int(os.getenv("LOG_MAX_BYTES") or "10485760")
        backup_count = int(os.getenv("LOG_BACKUP_COUNT") or "5")
        fh = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        fh.setFormatter(logging.Formatter(fmt=fmt, datefmt=datefmt))
        root.addHandler(fh)

    logging.captureWarnings(True)


_configure_logging()
logger = logging.getLogger(__name__)

TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise ValueError("BOT_TOKEN not found in .env file!")

bot = Bot(token=TOKEN)
dp  = Dispatcher(storage=SQLiteStorage("fsm_state.db"))

async def start_bot():
    try:
        # Initialize SQLite tables
        await init_db()
        # Close any sessions left active from a previous crash/restart
        await close_stale_sessions()
        # Remove invite tokens whose expiry has passed
        await cleanup_expired_invites()
    
        # Register handlers
        # Common is first to handle /start and deep-linking
        dp.include_router(common.router)
        dp.include_router(dev.router)
        dp.include_router(admin.router)
        dp.include_router(jury.router)
        # Fallback must be last — catches anything not handled above
        dp.include_router(fallback_router)
    
        tg_host = os.getenv("TELEGRAM_API_HOST") or "api.telegram.org"
        connect_timeout_s = float(os.getenv("TELEGRAM_CONNECT_TIMEOUT_S") or "10")

        # Fail fast on obvious networking issues (DNS is the common one).
        logger.info("Checking Telegram connectivity: host=%s timeout_s=%s", tg_host, connect_timeout_s)
        try:
            socket.getaddrinfo(tg_host, 443)
        except Exception:
            logger.exception(
                "Cannot resolve Telegram host %r. Fix DNS/network, then restart the bot.",
                tg_host,
            )
            raise

        try:
            me = await asyncio.wait_for(bot.get_me(), timeout=connect_timeout_s)
        except TimeoutError:
            logger.error(
                "Timed out connecting to Telegram (bot.get_me) after %ss. Check internet/firewall/proxy settings.",
                connect_timeout_s,
            )
            raise

        logger.info("Bot is starting: id=%s username=@%s", me.id, me.username)
    
        # Clear any pending updates from Telegram
        await bot.delete_webhook(drop_pending_updates=True)
    
        # Start polling
        try:
            await dp.start_polling(bot)
        finally:
            await close_db()
    except Exception:
        logger.exception("Fatal error while running bot")
        raise

if __name__ == "__main__":
    try:
        asyncio.run(start_bot())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped safely.")
