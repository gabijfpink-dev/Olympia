"""Publicador em segundo plano: a cada minuto, publica o que venceu.

Reaproveita os publicadores do social_scheduler (mesmo código do modo
planilha), só que lendo posts e credenciais do banco da plataforma.

- Facebook: assim que o post é agendado (com 15+ min de antecedência), ele é
  entregue ao próprio Facebook com data marcada — sai mesmo se o PC desligar.
- Instagram e LinkedIn não têm agendamento pela API: saem quando o
  publicador roda no horário, então o PC precisa estar ligado.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import timedelta
from typing import Any, Callable

from meta_ads_ops.graph import GraphClient, RateLimitError
from social_scheduler import schedule
from social_scheduler.settings import (
    FacebookSettings,
    InstagramSettings,
    LinkedInSettings,
    MissingCredentialError,
    graph_version,
)
from social_scheduler.settings import DEFAULT_LINKEDIN_VERSION

from plataforma import db as dbm

logger = logging.getLogger(__name__)

NATIVE_MIN_LEAD = timedelta(minutes=15)
MAX_LATE = timedelta(hours=6)
MAX_ATTEMPTS = 3


def configured_platforms(client: Any) -> list[str]:
    """Redes que o cliente tem credencial pra publicar."""
    out = []
    if client["fb_page_id"] and client["fb_page_token"]:
        out.append("facebook")
        if client["ig_user_id"]:
            out.append("instagram")
    if client["li_author_urn"] and client["li_token"]:
        out.append("linkedin")
    return out


def default_make_publisher(client: Any, platform: str):
    from social_scheduler.linkedin import LinkedInPublisher
    from social_scheduler.meta import FacebookPublisher, InstagramPublisher

    missing = MissingCredentialError(
        f"O cliente {client['name']} não tem credenciais de {dbm.PLATFORM_LABELS[platform]} "
        "(veja em Clientes)."
    )
    version = os.getenv("META_GRAPH_VERSION") or graph_version()
    if platform in ("facebook", "instagram") and not (client["fb_page_id"] and client["fb_page_token"]):
        raise missing
    if platform == "facebook":
        return FacebookPublisher(FacebookSettings(client["fb_page_id"], client["fb_page_token"], version))
    if platform == "instagram":
        if not client["ig_user_id"]:
            raise missing
        host = FacebookPublisher(FacebookSettings(client["fb_page_id"], client["fb_page_token"], version))
        return InstagramPublisher(
            InstagramSettings(client["ig_user_id"], client["fb_page_token"], version, "graph.facebook.com"),
            image_host=host.host_image,
        )
    if platform == "linkedin":
        if not (client["li_author_urn"] and client["li_token"]):
            raise missing
        return LinkedInPublisher(
            LinkedInSettings(
                client["li_token"],
                client["li_author_urn"],
                os.getenv("LINKEDIN_VERSION") or DEFAULT_LINKEDIN_VERSION,
            )
        )
    raise ValueError(platform)


def default_unschedule(client: Any, remote_id: str) -> None:
    """Cancela um post agendado no próprio Facebook."""
    version = os.getenv("META_GRAPH_VERSION") or graph_version()
    GraphClient(client["fb_page_token"], version).delete(remote_id)


def to_engine_post(post: Any, media: list[Any], platforms: list[str], media_dir: str, tz: str):
    """Converte o post do banco no Post do social_scheduler (validação inclusa)."""
    row = {
        "id": f"post-{post['id']}",
        "publish_at": dbm.parse_iso(post["publish_at"]),
        "platforms": ", ".join(platforms),
        "text": post["text"],
        "text_facebook": post["text_facebook"],
        "text_instagram": post["text_instagram"],
        "text_linkedin": post["text_linkedin"],
        "images": [os.path.join(media_dir, m["filename"]) for m in media],
        "video": post["video_url"],
        "link": post["link"],
        "link_title": post["link_title"],
        "alt_text": post["alt_text"],
    }
    return schedule.build_post(row, tz, 0)


class Publisher:
    def __init__(
        self,
        database: dbm.Database,
        media_dir: str,
        tz: str,
        make_publisher: Callable[[Any, str], Any] = default_make_publisher,
    ):
        self.db = database
        self.media_dir = media_dir
        self.tz = tz
        self.make_publisher = make_publisher
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # -- recuperação ------------------------------------------------------

    def recover_interrupted(self) -> None:
        """Publicação interrompida (PC desligou no meio): não reposta sozinho,
        porque o post pode ter saído. Fica marcado pra alguém conferir."""
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE post_targets SET status=?, error=?, updated_at=? WHERE status=?",
                (
                    dbm.REVIEW,
                    "A publicação foi interrompida (o programa fechou no meio). Confira na rede se o "
                    "post saiu; se não saiu, clique em 'Tentar de novo'.",
                    dbm.iso(dbm.utcnow()),
                    dbm.PUBLISHING,
                ),
            )

    # -- uma rodada -------------------------------------------------------

    def _set(self, conn, target_id: int, **fields: Any) -> None:
        fields["updated_at"] = dbm.iso(dbm.utcnow())
        cols = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE post_targets SET {cols} WHERE id=?", (*fields.values(), target_id))

    def run_once(self, now=None) -> dict[str, list[str]]:
        with self._lock:  # o botão "publicar agora" e a thread não rodam juntos
            return self._run_once(now or dbm.utcnow())

    def _run_once(self, now) -> dict[str, list[str]]:
        report: dict[str, list[str]] = {"published": [], "native": [], "failed": [], "missed": []}
        with self.db.connect() as conn:
            rows = conn.execute(
                """SELECT t.id, t.post_id, t.platform, t.status, t.attempts, t.native_tried,
                          p.publish_at, p.client_id
                   FROM post_targets t JOIN posts p ON p.id = t.post_id
                   WHERE p.status = 'scheduled' AND t.status IN (?, ?)
                   ORDER BY p.publish_at""",
                (dbm.PENDING, dbm.FAILED),
            ).fetchall()

        publishers: dict[tuple[int, str], Any] = {}
        for t in rows:
            key = f"post {t['post_id']} [{t['platform']}]"
            publish_at = dbm.parse_iso(t["publish_at"])
            if t["status"] == dbm.FAILED and t["attempts"] >= MAX_ATTEMPTS:
                continue
            due = publish_at <= now
            native = (
                t["platform"] == "facebook"
                and t["status"] == dbm.PENDING
                and not t["native_tried"]
                and publish_at - now >= NATIVE_MIN_LEAD
            )
            if not (due or native):
                continue

            with self.db.connect() as conn:
                if due and now - publish_at > MAX_LATE:
                    self._set(
                        conn, t["id"], status=dbm.MISSED,
                        error="Passou do horário sem publicar (PC desligado?). Ajuste a data ou clique em 'Tentar de novo'.",
                    )
                    report["missed"].append(key)
                    continue
                # "Reserva" a publicação: se outra rodada pegou primeiro, pula.
                claimed = conn.execute(
                    "UPDATE post_targets SET status=? WHERE id=? AND status=?",
                    (dbm.PUBLISHING, t["id"], t["status"]),
                ).rowcount
                post = conn.execute("SELECT * FROM posts WHERE id=?", (t["post_id"],)).fetchone()
                media = conn.execute(
                    "SELECT * FROM post_media WHERE post_id=? ORDER BY position, id", (t["post_id"],)
                ).fetchall()
                client = conn.execute("SELECT * FROM clients WHERE id=?", (t["client_id"],)).fetchone()
            if not claimed:
                continue

            engine_post = to_engine_post(post, media, [t["platform"]], self.media_dir, self.tz)
            if not engine_post.valid:
                with self.db.connect() as conn:
                    self._set(conn, t["id"], status=dbm.FAILED, attempts=MAX_ATTEMPTS,
                              error="; ".join(engine_post.errors))
                report["failed"].append(key)
                continue

            try:
                pkey = (client["id"], t["platform"])
                if pkey not in publishers:
                    publishers[pkey] = self.make_publisher(client, t["platform"])
                publisher = publishers[pkey]
            except MissingCredentialError as exc:
                with self.db.connect() as conn:  # configuração: não gasta tentativa
                    self._set(conn, t["id"], status=t["status"], error=str(exc))
                report["failed"].append(f"{key}: {exc}")
                continue

            try:
                if native:
                    remote_id = publisher.publish(engine_post, scheduled_for=publish_at)
                else:
                    remote_id = publisher.publish(engine_post)
            except RateLimitError as exc:
                with self.db.connect() as conn:
                    self._set(conn, t["id"], status=t["status"], error=f"Limite da Meta atingido: {exc}")
                logger.warning("Rate limit da Meta; o resto fica pra próxima rodada.")
                break
            except Exception as exc:  # noqa: BLE001 — um post ruim não trava os outros
                with self.db.connect() as conn:
                    if native:
                        # Não deu pra deixar agendado no Facebook (ex.: data longe demais):
                        # tudo bem, o PC publica na hora.
                        self._set(conn, t["id"], status=dbm.PENDING, native_tried=1,
                                  error=f"Não deu pra agendar no próprio Facebook ({exc}); será publicado pelo PC na hora.")
                    else:
                        self._set(conn, t["id"], status=dbm.FAILED, attempts=t["attempts"] + 1, error=str(exc))
                        report["failed"].append(f"{key}: {exc}")
                logger.error("Falhou %s: %s", key, exc)
                continue

            with self.db.connect() as conn:
                if native:
                    self._set(conn, t["id"], status=dbm.NATIVE_SCHEDULED, native_tried=1,
                              remote_id=remote_id, error="")
                    report["native"].append(key)
                else:
                    self._set(conn, t["id"], status=dbm.PUBLISHED, remote_id=remote_id, error="",
                              published_at=dbm.iso(dbm.utcnow()))
                    report["published"].append(key)
            logger.info("%s %s -> %s", "Agendado no Facebook" if native else "Publicado", key, remote_id)
        return report

    # -- thread -----------------------------------------------------------

    def start(self, interval: int = 60) -> threading.Thread:
        self.recover_interrupted()

        def loop():
            while not self._stop.is_set():
                try:
                    self.run_once()
                except Exception:  # noqa: BLE001 — o publicador nunca pode morrer
                    logger.exception("Erro inesperado no publicador")
                self._stop.wait(interval)

        thread = threading.Thread(target=loop, name="publicador", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()
