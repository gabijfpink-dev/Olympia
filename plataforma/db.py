"""Banco de dados local (SQLite) da plataforma.

Tudo fica num arquivo só, plataforma_dados/plataforma.db, no computador de
quem roda — inclusive os tokens das redes, por isso a pasta está no
.gitignore e não deve ser compartilhada.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

PLATFORMS = ("facebook", "instagram", "linkedin")
PLATFORM_LABELS = {"facebook": "Facebook", "instagram": "Instagram", "linkedin": "LinkedIn"}

# Situação de cada rede de um post (tabela post_targets).
PENDING = "pending"                    # aguardando a hora
NATIVE_SCHEDULED = "native_scheduled"  # já entregue ao Facebook com data marcada
PUBLISHING = "publishing"              # publicando agora
PUBLISHED = "published"
FAILED = "failed"                      # falhou; tenta de novo até o limite
MISSED = "missed"                      # legado (versões antigas); hoje post atrasado sai ao ligar o PC
REVIEW = "review"                      # interrompido no meio: conferir na rede antes de repostar

TARGET_LABELS = {
    PENDING: "Agendado",
    NATIVE_SCHEDULED: "Agendado no Facebook",
    PUBLISHING: "Publicando…",
    PUBLISHED: "Publicado",
    FAILED: "Falhou",
    MISSED: "Perdido",
    REVIEW: "Verificar",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#6d5dfc',
    fb_page_id TEXT NOT NULL DEFAULT '',
    fb_page_token TEXT NOT NULL DEFAULT '',
    ig_user_id TEXT NOT NULL DEFAULT '',
    li_author_urn TEXT NOT NULL DEFAULT '',
    li_token TEXT NOT NULL DEFAULT '',
    li_token_expires TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    status TEXT NOT NULL DEFAULT 'draft',          -- draft | scheduled
    publish_at TEXT NOT NULL,                       -- UTC, ISO 8601
    text TEXT NOT NULL DEFAULT '',
    text_facebook TEXT NOT NULL DEFAULT '',
    text_instagram TEXT NOT NULL DEFAULT '',
    text_linkedin TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    link_title TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    alt_text TEXT NOT NULL DEFAULT '',
    external_id TEXT,                               -- "id" da planilha importada
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (client_id, external_id)
);
CREATE INDEX IF NOT EXISTS posts_publish_at ON posts(publish_at);

CREATE TABLE IF NOT EXISTS post_media (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,                         -- relativo à pasta de mídia
    original_name TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS post_targets (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    remote_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    native_tried INTEGER NOT NULL DEFAULT 0,        -- já tentou agendar no próprio Facebook
    updated_at TEXT NOT NULL,
    published_at TEXT NOT NULL DEFAULT '',
    UNIQUE (post_id, platform)
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


# Colunas acrescentadas depois da primeira versão (bancos antigos ganham na hora).
MIGRATIONS = {
    "clients": {
        "drive_folder": "TEXT NOT NULL DEFAULT ''",
        "default_time": "TEXT NOT NULL DEFAULT '11:00'",
        "drive_auto": "INTEGER NOT NULL DEFAULT 0",       # conferir a pasta sozinho a cada 30 min
        "drive_schedule": "INTEGER NOT NULL DEFAULT 0",   # 1 = já agendar; 0 = entrar como rascunho
        "drive_last_sync": "TEXT NOT NULL DEFAULT ''",
        "drive_last_result": "TEXT NOT NULL DEFAULT ''",
    },
    "posts": {
        "imported_text": "TEXT",                          # legenda como veio do pauteiro
    },
}


class Database:
    def __init__(self, path: str):
        self.path = path
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            for table, cols in MIGRATIONS.items():
                have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                for name, ddl in cols.items():
                    if name not in have:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        # Uma conexão por uso: o publicador roda numa thread separada do site.
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
