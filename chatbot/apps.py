from django.apps import AppConfig
import logging
import shutil
import os

logger = logging.getLogger(__name__)


class ChatbotConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'chatbot'

    def ready(self):
        # Prevent duplicate logs when Django autoreloader spawns child processes
        # Only run checks in the main process (RUN_MAIN variable is set in the reloader child)
        # Only run checks in the autoreloader child process to avoid duplicate logs
        if os.environ.get('RUN_MAIN') != 'true':
            return

        # Startup checks: ffmpeg on PATH and torchaudio availability
        try:
            ffmpeg_path = shutil.which('ffmpeg')
            if ffmpeg_path:
                logger.info(f"ffmpeg detected at: {ffmpeg_path}")
            else:
                logger.warning("ffmpeg not found on PATH. Whisper may require ffmpeg for some input formats. "
                               "If you see WinError 2, install ffmpeg or rely on the torchaudio fallback.")
        except Exception:
            logger.exception("Failed to check ffmpeg presence")

        # Check torchaudio availability
        try:
            import torchaudio  # noqa: F401
            logger.info("torchaudio is available for audio fallback/resampling")
        except Exception:
            logger.warning("torchaudio not available. Torchaudio fallback will not work. Install torchaudio to enable audio resampling fallback.")

        # Register model signals (Mongo cache upsert/delete)
        try:
            from . import signals  # noqa: F401
            logger.info("Chatbot signals loaded (Mongo cache sync enabled).")
        except Exception:
            logger.exception("Failed to load chatbot signals")
