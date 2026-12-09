"""
db_connexion.py

Provides a PostgreSQL connection using the DB_URI environment variable.
Validation is performed lazily inside ``get_connexion()`` so modes that do
not require the database (``--preview``, ``--dry-run``) work without DB_URI.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv
import psycopg2
import psycopg2.extensions

from utils.utils import log

# Load .env if present (no-op in production where env vars are injected directly)
load_dotenv()


def get_connexion() -> psycopg2.extensions.connection:
    db_uri = os.getenv("DB_URI")
    if not db_uri:
        raise ValueError("DB_URI not set. Please check your .env or environment variables.")
    log("Opening database connection...", "DB")
    return psycopg2.connect(db_uri)
