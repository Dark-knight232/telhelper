import asyncio
import logging
import signal

from database import close_db, init_db
from telegram_listener import start_listener, stop_listener

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _handle_signal(sig):
    logger.info("Received signal %s. Shutting down gracefully...", sig)
    loop = asyncio.get_running_loop()
    loop.stop()


async def main():
    await init_db()
    logger.info("Database initialized.")

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda s=sig: _handle_signal(s))
        except NotImplementedError:
            pass

    try:
        await start_listener()
    except asyncio.CancelledError:
        pass
    finally:
        await stop_listener()
        await close_db()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
