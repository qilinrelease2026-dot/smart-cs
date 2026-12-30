"""Use one temporary database per process, matching main's module-level app."""
import os
import tempfile
from pathlib import Path

_data = tempfile.TemporaryDirectory()
os.environ.update(
    CS_DATA_DIR=_data.name,
    DATABASE_URL="sqlite:///" + str(Path(_data.name) / "test.db"),
    CS_ADMIN_PASSWORD="Test-Only-Hard-Password-2026",
    CS_ENABLE_IP_GEO="0",
    PUBLIC_BASE_URL="https://support.example.test",
    ZHIPUAI_API_KEY="",
)
