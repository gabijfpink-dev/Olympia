"""Regras dos posts: salvar, agendar, editar, excluir, tentar de novo."""

from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from plataforma import db as dbm
from plataforma.worker import to_engine_post

ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png"}
TEXT_FIELDS = ("text", "text_facebook", "text_instagram", "text_linkedin",
               "link", "link_title", "video_url", "alt_text")


class PostError(ValueError):
    """Problema que impede salvar/agendar; a mensagem vai pra tela."""


@dataclass
class PostInput:
    client_id: int
    publish_at: datetime            # com fuso
    platforms: list[str]
    schedule: bool                  # True = agendar, False = rascunho
    fields: dict[str, str] = field(default_factory=dict)


def local_parts(value: str, tz: str) -> tuple[str, str]:
    dt = dbm.parse_iso(value).astimezone(ZoneInfo(tz))
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M")


def parse_local(date_str: str, time_str: str, tz: str) -> datetime:
    try:
        naive = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise PostError("Data ou horário inválido.") from None
    return naive.replace(tzinfo=ZoneInfo(tz))


def get_post(conn, post_id: int):
    return conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()


def get_media(conn, post_id: int):
    return conn.execute(
        "SELECT * FROM post_media WHERE post_id=? ORDER BY position, id", (post_id,)
    ).fetchall()


def get_targets(conn, post_id: int) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM post_targets WHERE post_id=?", (post_id,)).fetchall()
    return {r["platform"]: r for r in rows}


def is_locked(targets: dict[str, Any]) -> bool:
    """Post que já saiu (ou está saindo) em alguma rede não pode mais ser editado."""
    return any(t["status"] in (dbm.PUBLISHED, dbm.PUBLISHING) for t in targets.values())


def summary_status(post: Any, targets: Iterable[Any]) -> tuple[str, str]:
    """(código, rótulo) do post como um todo, pra cor no calendário."""
    if post["status"] == "draft":
        return "draft", "Rascunho"
    states = [t["status"] for t in targets]
    if not states:
        return "draft", "Sem redes"
    if any(s in (dbm.FAILED, dbm.MISSED, dbm.REVIEW) for s in states):
        return "error", "Precisa de atenção"
    if all(s == dbm.PUBLISHED for s in states):
        return "published", "Publicado"
    if any(s == dbm.PUBLISHED for s in states):
        return "partial", "Publicando"
    return "scheduled", "Agendado"


def store_upload(media_dir: str, post_id: int, file_storage) -> tuple[str, str]:
    original = os.path.basename(file_storage.filename or "imagem")
    ext = os.path.splitext(original)[1].lower()
    if ext not in ALLOWED_IMAGE_EXT:
        raise PostError(f"'{original}': use imagens JPG ou PNG.")
    rel = os.path.join(str(post_id), f"{uuid.uuid4().hex}{ext}")
    os.makedirs(os.path.join(media_dir, str(post_id)), exist_ok=True)
    file_storage.save(os.path.join(media_dir, rel))
    return rel, original


def copy_file_in(media_dir: str, post_id: int, source_path: str) -> tuple[str, str]:
    original = os.path.basename(source_path)
    ext = os.path.splitext(original)[1].lower()
    rel = os.path.join(str(post_id), f"{uuid.uuid4().hex}{ext}")
    os.makedirs(os.path.join(media_dir, str(post_id)), exist_ok=True)
    shutil.copyfile(source_path, os.path.join(media_dir, rel))
    return rel, original


def add_media(conn, post_id: int, items: list[tuple[str, str]]) -> None:
    start = conn.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM post_media WHERE post_id=?", (post_id,)
    ).fetchone()[0]
    for i, (rel, original) in enumerate(items):
        conn.execute(
            "INSERT INTO post_media (post_id, filename, original_name, position) VALUES (?,?,?,?)",
            (post_id, rel, original, start + i),
        )


def validation_errors(conn, post_id: int, media_dir: str, tz: str) -> list[str]:
    post = get_post(conn, post_id)
    platforms = list(get_targets(conn, post_id))
    if not platforms:
        return ["Escolha pelo menos uma rede."]
    engine = to_engine_post(post, get_media(conn, post_id), platforms, media_dir, tz)
    return [e.replace("instagram:", "Instagram:").replace("linkedin:", "LinkedIn:")
            .replace("facebook:", "Facebook:") for e in engine.errors]


def unschedule_native(conn, post_id: int, client, unschedule: Callable[[Any, str], None],
                      platforms: Iterable[str] | None = None) -> None:
    """Cancela no Facebook os agendamentos nativos deste post (antes de editar/excluir)."""
    for t in get_targets(conn, post_id).values():
        if t["status"] != dbm.NATIVE_SCHEDULED or (platforms is not None and t["platform"] not in platforms):
            continue
        try:
            unschedule(client, t["remote_id"])
        except Exception as exc:  # noqa: BLE001
            raise PostError(
                "Não consegui cancelar o agendamento deste post no Facebook "
                f"({exc}). Para não sair duplicado, exclua o post no Planejador do "
                "Meta Business Suite e tente de novo."
            ) from exc
        conn.execute(
            "UPDATE post_targets SET status=?, remote_id='', native_tried=0, error='', updated_at=? WHERE id=?",
            (dbm.PENDING, dbm.iso(dbm.utcnow()), t["id"]),
        )


def save_post(database: dbm.Database, data: PostInput, *, post_id: int | None, user_id: int | None,
              new_files: list, media_dir: str, tz: str,
              unschedule: Callable[[Any, str], None]) -> tuple[int, list[str]]:
    """Cria ou atualiza. Devolve (id, erros de validação). Com erros, o post fica
    salvo como rascunho e os erros aparecem na tela."""
    now = dbm.iso(dbm.utcnow())
    with database.connect() as conn:
        client = conn.execute("SELECT * FROM clients WHERE id=?", (data.client_id,)).fetchone()
        if client is None:
            raise PostError("Escolha o cliente.")
        values = {k: (data.fields.get(k) or "").strip() for k in TEXT_FIELDS}

        if post_id is None:
            cur = conn.execute(
                f"""INSERT INTO posts (client_id, status, publish_at, {", ".join(TEXT_FIELDS)},
                    created_by, created_at, updated_at)
                    VALUES (?, 'draft', ?, {", ".join("?" for _ in TEXT_FIELDS)}, ?, ?, ?)""",
                (data.client_id, dbm.iso(data.publish_at), *values.values(), user_id, now, now),
            )
            post_id = cur.lastrowid
        else:
            old = get_post(conn, post_id)
            if old is None:
                raise PostError("Post não encontrado.")
            if is_locked(get_targets(conn, post_id)):
                raise PostError("Este post já foi publicado e não pode mais ser editado. Use 'Duplicar'.")
            old_client = conn.execute("SELECT * FROM clients WHERE id=?", (old["client_id"],)).fetchone()
            # Qualquer mudança desfaz o agendamento no Facebook; o publicador
            # agenda de novo com a versão nova.
            unschedule_native(conn, post_id, old_client, unschedule)
            conn.execute(
                f"""UPDATE posts SET client_id=?, status='draft', publish_at=?,
                    {", ".join(f"{k}=?" for k in TEXT_FIELDS)}, updated_at=? WHERE id=?""",
                (data.client_id, dbm.iso(data.publish_at), *values.values(), now, post_id),
            )

        # Redes: cria as novas, tira as desmarcadas, reabre as que tinham dado erro.
        targets = get_targets(conn, post_id)
        for platform in data.platforms:
            if platform not in targets:
                conn.execute(
                    "INSERT INTO post_targets (post_id, platform, updated_at) VALUES (?,?,?)",
                    (post_id, platform, now),
                )
            else:
                conn.execute(
                    "UPDATE post_targets SET status=?, attempts=0, native_tried=0, error='', updated_at=? "
                    "WHERE id=? AND status IN (?,?,?)",
                    (dbm.PENDING, now, targets[platform]["id"], dbm.FAILED, dbm.MISSED, dbm.REVIEW),
                )
        for platform, t in targets.items():
            if platform not in data.platforms:
                conn.execute("DELETE FROM post_targets WHERE id=?", (t["id"],))
        # Data/conteúdo mudou: vale tentar de novo deixar agendado no próprio Facebook.
        conn.execute("UPDATE post_targets SET native_tried=0 WHERE post_id=? AND status=?",
                     (post_id, dbm.PENDING))

    # Arquivos novos fora da transação (podem ser grandes).
    items = [store_upload(media_dir, post_id, f) for f in new_files if f and f.filename]
    with database.connect() as conn:
        if items:
            add_media(conn, post_id, items)
        errors = validation_errors(conn, post_id, media_dir, tz)
        if data.schedule and data.publish_at < dbm.utcnow() - timedelta(minutes=5):
            errors.append("Esse horário já passou. Ajuste a data ou use 'Publicar agora'.")
        if data.schedule and not errors:
            conn.execute("UPDATE posts SET status='scheduled' WHERE id=?", (post_id,))
    return post_id, errors


def delete_post(database: dbm.Database, post_id: int, media_dir: str,
                unschedule: Callable[[Any, str], None]) -> None:
    with database.connect() as conn:
        post = get_post(conn, post_id)
        if post is None:
            return
        client = conn.execute("SELECT * FROM clients WHERE id=?", (post["client_id"],)).fetchone()
        unschedule_native(conn, post_id, client, unschedule)
        conn.execute("DELETE FROM posts WHERE id=?", (post_id,))
    shutil.rmtree(os.path.join(media_dir, str(post_id)), ignore_errors=True)


def unschedule_to_draft(database: dbm.Database, post_id: int,
                        unschedule: Callable[[Any, str], None]) -> None:
    with database.connect() as conn:
        post = get_post(conn, post_id)
        if post is None or is_locked(get_targets(conn, post_id)):
            raise PostError("Este post já foi publicado.")
        client = conn.execute("SELECT * FROM clients WHERE id=?", (post["client_id"],)).fetchone()
        unschedule_native(conn, post_id, client, unschedule)
        conn.execute("UPDATE posts SET status='draft', updated_at=? WHERE id=?",
                     (dbm.iso(dbm.utcnow()), post_id))


def retry(database: dbm.Database, post_id: int) -> None:
    with database.connect() as conn:
        conn.execute(
            "UPDATE post_targets SET status=?, attempts=0, error='', updated_at=? "
            "WHERE post_id=? AND status IN (?,?,?)",
            (dbm.PENDING, dbm.iso(dbm.utcnow()), post_id, dbm.FAILED, dbm.MISSED, dbm.REVIEW),
        )


def duplicate(database: dbm.Database, post_id: int, media_dir: str, user_id: int | None) -> int:
    now = dbm.iso(dbm.utcnow())
    with database.connect() as conn:
        if get_post(conn, post_id) is None:
            raise PostError("Post não encontrado.")
        cur = conn.execute(
            f"""INSERT INTO posts (client_id, status, publish_at, {", ".join(TEXT_FIELDS)},
                created_by, created_at, updated_at)
                SELECT client_id, 'draft', publish_at, {", ".join(TEXT_FIELDS)}, ?, ?, ?
                FROM posts WHERE id=?""",
            (user_id, now, now, post_id),
        )
        new_id = cur.lastrowid
        for t in get_targets(conn, post_id):
            conn.execute("INSERT INTO post_targets (post_id, platform, updated_at) VALUES (?,?,?)",
                         (new_id, t, now))
        items = [copy_file_in(media_dir, new_id, os.path.join(media_dir, m["filename"]))
                 for m in get_media(conn, post_id)]
        add_media(conn, new_id, items)
    return new_id


def remove_media(database: dbm.Database, post_id: int, media_id: int, media_dir: str,
                 unschedule: Callable[[Any, str], None]) -> None:
    with database.connect() as conn:
        if is_locked(get_targets(conn, post_id)):
            raise PostError("Este post já foi publicado.")
        row = conn.execute("SELECT * FROM post_media WHERE id=? AND post_id=?", (media_id, post_id)).fetchone()
        if row is None:
            return
        post = get_post(conn, post_id)
        client = conn.execute("SELECT * FROM clients WHERE id=?", (post["client_id"],)).fetchone()
        unschedule_native(conn, post_id, client, unschedule)
        conn.execute("DELETE FROM post_media WHERE id=?", (media_id,))
        # Imagem a menos: volta pra rascunho até alguém reagendar conferindo.
        conn.execute("UPDATE posts SET status='draft' WHERE id=?", (post_id,))
    try:
        os.remove(os.path.join(media_dir, row["filename"]))
    except OSError:
        pass
