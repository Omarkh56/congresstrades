"""Project paths and settings read from .env.

Every other module imports its folder locations from here, so paths are defined
once and always resolve relative to the project root, no matter where a script
is launched from.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
DATA_RAW: Path = PROJECT_ROOT / "data" / "raw"
DATA_PROCESSED: Path = PROJECT_ROOT / "data" / "processed"
LOG_DIR: Path = DATA_PROCESSED / "logs"
HOUSE_RAW: Path = DATA_RAW / "house"

load_dotenv(PROJECT_ROOT / ".env")


def get_contact_email() -> str:
    """Return the contact email for the User-Agent header, from CONTACT_EMAIL in .env.

    Raises RuntimeError if it is missing, so we never send anonymous requests.
    """
    email = os.getenv("CONTACT_EMAIL", "").strip()
    if "@" not in email:
        raise RuntimeError(
            "CONTACT_EMAIL is not set in .env. Copy .env.example to .env and add "
            "the email address that should appear in download requests."
        )
    return email


def relative_to_root(path: Path) -> str:
    """Show a path relative to the project root (shorter, and hides your home folder in logs)."""
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)
