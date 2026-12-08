"""Importa uma planilha do mês (mesmo formato do modo planilha) pra plataforma."""

from __future__ import annotations

import os
import tempfile
from datetime import timedelta
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field

from social_scheduler.schedule import is_url, load_schedule

from plataforma import db as dbm
from plataforma.posts import ALLOWED_IMAGE_EXT, TEXT_FIELDS, add_media, copy_file_in


@dataclass
class ImportReport:
    created: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)    # já importados antes
    errors: list[str] = field(default_factory=list)


def import_agenda(database: dbm.Database, client_id: int, agenda_file, image_files: list,
                  media_dir: str, tz: str, user_id: int | None, schedule_now: bool,
                  allowed_platforms: list[str]) -> ImportReport:
    report = ImportReport()
    name = os.path.basename(agenda_file.filename or "")
    ext = os.path.splitext(name)[1].lower()
    if ext not in (".xlsx", ".csv", ".json"):
        report.errors.append("A planilha precisa ser .xlsx, .csv ou .json.")
        return report

    with tempfile.TemporaryDirectory() as tmp:
        agenda_path = os.path.join(tmp, f"agenda{ext}")
        agenda_file.save(agenda_path)
        for f in image_files:
            if f and f.filename:
                base = os.path.basename(f.filename)
                if os.path.splitext(base)[1].lower() in ALLOWED_IMAGE_EXT:
                    f.save(os.path.join(tmp, base))
        try:
            posts = load_schedule(agenda_path, tz)
        except Exception as exc:  # noqa: BLE001 — planilha ilegível
            report.errors.append(f"Não consegui ler a planilha: {exc}")
            return report

        now = dbm.iso(dbm.utcnow())
        for p in posts:
            label = f"{p.id} ({p.publish_at.astimezone(ZoneInfo(tz)).strftime('%d/%m %H:%M')})"
            if not p.enabled:
                continue
            problems = [e.replace(tmp + os.sep, "") for e in p.errors]
            if p.publish_at < dbm.utcnow() - timedelta(minutes=5):
                problems.append("data/hora já passou")
            outside = [x for x in p.platforms if x not in allowed_platforms]
            if outside:
                problems.append(f"o cliente não tem credenciais de {', '.join(outside)}")
            if any(is_url(img) for img in p.images):
                problems.append("use imagens enviadas junto (nome do arquivo), não links")
            if problems:
                report.errors.append(f"{p.id}: {'; '.join(problems)}")
                continue

            with database.connect() as conn:
                exists = conn.execute(
                    "SELECT 1 FROM posts WHERE client_id=? AND external_id=?", (client_id, p.id)
                ).fetchone()
                if exists:
                    report.skipped.append(label)
                    continue
                values = {
                    "text": p.text,
                    "text_facebook": p.texts.get("facebook", ""),
                    "text_instagram": p.texts.get("instagram", ""),
                    "text_linkedin": p.texts.get("linkedin", ""),
                    "link": p.link,
                    "link_title": p.link_title,
                    "video_url": p.video,
                    "alt_text": p.alt_text,
                }
                cur = conn.execute(
                    f"""INSERT INTO posts (client_id, status, publish_at, {", ".join(TEXT_FIELDS)},
                        external_id, created_by, created_at, updated_at)
                        VALUES (?, ?, ?, {", ".join("?" for _ in TEXT_FIELDS)}, ?, ?, ?, ?)""",
                    (client_id, "scheduled" if schedule_now else "draft", dbm.iso(p.publish_at),
                     *(values[k] for k in TEXT_FIELDS), p.id, user_id, now, now),
                )
                post_id = cur.lastrowid
                for platform in p.platforms:
                    conn.execute(
                        "INSERT INTO post_targets (post_id, platform, updated_at) VALUES (?,?,?)",
                        (post_id, platform, now),
                    )
                add_media(conn, post_id, [copy_file_in(media_dir, post_id, img) for img in p.images])
            report.created.append(label)
    return report
