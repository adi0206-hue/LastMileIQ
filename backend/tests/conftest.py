"""Test isolation: never let a developer's backend/.env change what Settings.from_env() returns."""
import os

os.environ["LASTMILEIQ_ENV_FILE"] = ""
