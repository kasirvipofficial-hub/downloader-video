from __future__ import annotations

import os
from pathlib import Path


class Settings:
    def __init__(self) -> None:
        base_dir = Path(__file__).resolve().parent.parent
        self.data_dir = Path(os.getenv("DATA_DIR", base_dir / "data"))
        self.db_path = Path(os.getenv("DB_PATH", self.data_dir / "app.db"))
        self.storage_dir = self.data_dir / "storage"
        self.tmp_dir = self.data_dir / "tmp"
        self.public_base_url = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
        self.max_workers = int(os.getenv("MAX_WORKERS", "2"))
        self.file_ttl_hours = int(os.getenv("FILE_TTL_HOURS", "12"))
        self.cleanup_interval_seconds = int(os.getenv("CLEANUP_INTERVAL_SECONDS", "600"))

        # --- Best-practice additions ---
        # Optional API key.  Leave empty / unset to disable auth.
        self.api_key: str = os.getenv("API_KEY", "")
        # CORS origins (comma-separated).  "*" to allow all.
        self.cors_origins: list[str] = [
            o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()
        ]
        # Max upload size in bytes (default 500 MB)
        self.max_upload_bytes: int = int(os.getenv("MAX_UPLOAD_BYTES", str(500 * 1024 * 1024)))
        # Rate-limit: requests per minute per IP  (0 = disabled)
        self.rate_limit_rpm: int = int(os.getenv("RATE_LIMIT_RPM", "60"))

        # Whisper (faster-whisper) settings
        self.whisper_model: str = os.getenv("WHISPER_MODEL", "tiny")
        self.whisper_device: str = os.getenv("WHISPER_DEVICE", "cpu")
        self.whisper_compute_type: str = os.getenv("WHISPER_COMPUTE_TYPE", "int8")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    def public_url(self, public_path: str) -> str:
        return f"{self.public_base_url}{public_path}"


settings = Settings()
