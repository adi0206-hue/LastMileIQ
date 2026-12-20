"""Convenience launcher for the local LastMileIQ FastAPI backend on http://localhost:8000."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import uvicorn

# This launcher defaults to the zero-credential local stack; set APP_MODE=aws (or in backend/.env) to use AWS.
os.environ.setdefault("APP_MODE", "local")

SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True, app_dir=str(SRC_DIR))


if __name__ == "__main__":
    main()
