"""Site da plataforma: calendário, posts, clientes, importação e equipe."""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import secrets
import tempfile
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from social_scheduler.settings import timezone_name

from plataforma import db as dbm
from plataforma import posts as svc
from plataforma.gdrive import DriveError, DriveSync, GoogleDrive, folder_id_from_link, save_result, sync_client
from plataforma.importer import import_agenda
from plataforma.pauteiro import collect_files, import_pauta
from plataforma.worker import (
    Publisher,
    configured_platforms,
    default_make_publisher,
    default_unschedule,
)

logger = logging.getLogger(__name__)

CLIENT_COLORS = ["#6d5dfc", "#e4572e", "#17a398", "#f2a541", "#3a86ff", "#d6336c", "#2b9348", "#8338ec"]
MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro"]
WEEKDAYS = ["Dom", "Seg", "Ter", "Qua", "Qui", "Sex", "Sáb"]
LIMITS = {"instagram": 2200, "linkedin": 3000, "facebook": 63206}


def create_app(data_dir: str, *, start_worker: bool = True,
               make_publisher: Callable[[Any, str], Any] | None = None,
               unschedule: Callable[[Any, str], None] | None = None,
               meta_lookup: Callable[[str, str], dict] | None = None,
               drive: GoogleDrive | None = None) -> Flask:
    os.makedirs(data_dir, exist_ok=True)
    media_dir = os.path.join(data_dir, "midia")
    os.makedirs(media_dir, exist_ok=True)

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024
    app.secret_key = _secret_key(data_dir)
    tz = timezone_name()
    database = dbm.Database(os.path.join(data_dir, "plataforma.db"))
    publisher = Publisher(database, media_dir, tz, make_publisher or default_make_publisher)
    unschedule = unschedule or default_unschedule
    meta_lookup = meta_lookup or _meta_lookup
    drive = drive or GoogleDrive(data_dir)

    def sync_drive(client, user_id: int | None = None):
        """Lê a pasta do Drive do cliente e cria os posts. Devolve (relatório, erro)."""
        try:
            report = sync_client(
                database, client, drive, media_dir=media_dir, tz=tz, user_id=user_id,
                allowed_platforms=configured_platforms(client), unschedule=unschedule,
            )
        except (DriveError, svc.PostError) as exc:
            save_result(database, client["id"], None, str(exc))
            return None, str(exc)
        except Exception as exc:  # noqa: BLE001 — erro de rede etc.
            logger.exception("Falha ao sincronizar o Drive de %s", client["name"])
            save_result(database, client["id"], None, f"Erro inesperado: {exc}")
            return None, str(exc)
        save_result(database, client["id"], report)
        return report, ""

    drive_sync = DriveSync(database, drive, lambda client: sync_drive(client))
    app.extensions["plataforma"] = {"db": database, "publisher": publisher, "media_dir": media_dir,
                                    "drive": drive, "drive_sync": drive_sync}
    if start_worker:
        publisher.start()
        drive_sync.start()

    # ------------------------------------------------------------------ util

    def local(value: str | datetime, fmt: str = "%d/%m/%Y %H:%M") -> str:
        dt = dbm.parse_iso(value) if isinstance(value, str) else value
        return dt.astimezone(ZoneInfo(tz)).strftime(fmt)

    app.jinja_env.filters["local"] = local
    app.jinja_env.globals.update(
        PLATFORM_LABELS=dbm.PLATFORM_LABELS, TARGET_LABELS=dbm.TARGET_LABELS,
        PLATFORMS=dbm.PLATFORMS, LIMITS=LIMITS,
    )

    def conn():
        if "conn_cm" not in g:
            g.conn_cm = database.connect()
            g.conn = g.conn_cm.__enter__()
        return g.conn

    @app.teardown_appcontext
    def _close(exc):
        cm = g.pop("conn_cm", None)
        if cm is not None:
            cm.__exit__(type(exc) if exc else None, exc, None)

    def csrf_token() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def _guard():
        if request.method == "POST" and request.form.get("csrf") != session.get("csrf"):
            abort(400, "Formulário expirado. Recarregue a página e tente de novo.")
        open_endpoints = {"login", "setup", "static"}
        if request.endpoint in open_endpoints:
            return None
        has_users = conn().execute("SELECT 1 FROM users LIMIT 1").fetchone()
        if not has_users:
            return redirect(url_for("setup"))
        user_id = session.get("user_id")
        g.user = conn().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
        if g.user is None:
            return redirect(url_for("login", next=request.path))
        return None

    @app.context_processor
    def _ctx():
        if not getattr(g, "user", None):
            return {}
        attention = conn().execute(
            "SELECT COUNT(DISTINCT post_id) FROM post_targets WHERE status IN (?,?,?)",
            (dbm.FAILED, dbm.MISSED, dbm.REVIEW),
        ).fetchone()[0]
        return {"attention_count": attention, "current_user": g.user}

    def clients(active_only: bool = True):
        sql = "SELECT * FROM clients" + (" WHERE active=1" if active_only else "") + " ORDER BY name COLLATE NOCASE"
        return conn().execute(sql).fetchall()

    def client_or_404(client_id: int):
        row = conn().execute("SELECT * FROM clients WHERE id=?", (client_id,)).fetchone()
        if row is None:
            abort(404)
        return row

    def post_cards(rows) -> list[dict]:
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" for _ in ids)
        targets: dict[int, list] = {}
        for t in conn().execute(f"SELECT * FROM post_targets WHERE post_id IN ({marks})", ids):
            targets.setdefault(t["post_id"], []).append(t)
        thumbs = {}
        for m in conn().execute(
            f"SELECT post_id, filename FROM post_media WHERE post_id IN ({marks}) ORDER BY position, id", ids
        ):
            thumbs.setdefault(m["post_id"], m["filename"])
        cards = []
        for r in rows:
            ts = sorted(targets.get(r["id"], []), key=lambda t: dbm.PLATFORMS.index(t["platform"]))
            code, label = svc.summary_status(r, ts)
            cards.append({
                "post": r, "targets": ts, "status": code, "status_label": label,
                "thumb": thumbs.get(r["id"]),
                "snippet": (r["text"] or r["text_instagram"] or r["text_facebook"] or r["text_linkedin"])[:140],
            })
        return cards

    # ------------------------------------------------------------- acesso

    @app.route("/primeiro-acesso", methods=["GET", "POST"], endpoint="setup")
    def setup():
        if conn().execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return redirect(url_for("login"))
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            password = request.form.get("password", "")
            if not name or "@" not in email or len(password) < 8:
                flash("Preencha nome, e-mail e uma senha de pelo menos 8 caracteres.", "error")
            else:
                cur = conn().execute(
                    "INSERT INTO users (name, email, password_hash, created_at) VALUES (?,?,?,?)",
                    (name, email, generate_password_hash(password), dbm.iso(dbm.utcnow())),
                )
                session["user_id"] = cur.lastrowid
                flash("Bem-vinda! Agora cadastre o primeiro cliente.", "ok")
                return redirect(url_for("client_new"))
        return render_template("setup.html")

    @app.route("/entrar", methods=["GET", "POST"], endpoint="login")
    def login():
        if not conn().execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return redirect(url_for("setup"))
        if request.method == "POST":
            user = conn().execute(
                "SELECT * FROM users WHERE email=?", (request.form.get("email", "").strip(),)
            ).fetchone()
            if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
                session.clear()
                session["user_id"] = user["id"]
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("calendar_view"))
            flash("E-mail ou senha incorretos.", "error")
        return render_template("login.html")

    @app.route("/sair", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ---------------------------------------------------------- calendário

    @app.route("/")
    def home():
        return redirect(url_for("calendar_view"))

    @app.route("/calendario")
    def calendar_view():
        today = datetime.now(ZoneInfo(tz)).date()
        try:
            year, month = (int(x) for x in request.args.get("mes", "").split("-"))
            first = date(year, month, 1)
        except ValueError:
            first = today.replace(day=1)
        client_id = request.args.get("cliente", type=int)
        weeks = calendar.Calendar(firstweekday=6).monthdatescalendar(first.year, first.month)
        start_local = datetime.combine(weeks[0][0], datetime.min.time(), ZoneInfo(tz))
        end_local = datetime.combine(weeks[-1][-1] + timedelta(days=1), datetime.min.time(), ZoneInfo(tz))
        sql = """SELECT p.*, c.name AS client_name, c.color AS client_color FROM posts p
                 JOIN clients c ON c.id = p.client_id WHERE p.publish_at >= ? AND p.publish_at < ?"""
        args: list[Any] = [dbm.iso(start_local), dbm.iso(end_local)]
        if client_id:
            sql += " AND p.client_id = ?"
            args.append(client_id)
        cards = post_cards(conn().execute(sql + " ORDER BY p.publish_at", args).fetchall())
        by_day: dict[date, list] = {}
        for c in cards:
            day = dbm.parse_iso(c["post"]["publish_at"]).astimezone(ZoneInfo(tz)).date()
            by_day.setdefault(day, []).append(c)
        prev_month = (first - timedelta(days=1)).replace(day=1)
        next_month = (first + timedelta(days=32)).replace(day=1)
        month_cards = [c for c in cards if dbm.parse_iso(c["post"]["publish_at"]).astimezone(ZoneInfo(tz)).month == first.month]
        stats = {
            "total": len(month_cards),
            "scheduled": sum(c["status"] in ("scheduled", "partial") for c in month_cards),
            "published": sum(c["status"] == "published" for c in month_cards),
            "draft": sum(c["status"] == "draft" for c in month_cards),
            "error": sum(c["status"] == "error" for c in month_cards),
        }
        return render_template(
            "calendar.html", weeks=weeks, by_day=by_day, first=first, today=today,
            month_name=f"{MONTHS[first.month - 1].capitalize()} de {first.year}",
            prev=prev_month.strftime("%Y-%m"), next=next_month.strftime("%Y-%m"),
            weekdays=WEEKDAYS, clients=clients(), client_id=client_id, stats=stats,
        )

    # ------------------------------------------------------------- posts

    @app.route("/posts")
    def post_list():
        tab = request.args.get("aba", "proximos")
        client_id = request.args.get("cliente", type=int)
        now = dbm.iso(dbm.utcnow())
        base = """SELECT p.*, c.name AS client_name, c.color AS client_color FROM posts p
                  JOIN clients c ON c.id = p.client_id WHERE 1=1"""
        args: list[Any] = []
        if client_id:
            base += " AND p.client_id=?"
            args.append(client_id)
        if tab == "atencao":
            base += """ AND p.id IN (SELECT post_id FROM post_targets WHERE status IN (?,?,?))"""
            args += [dbm.FAILED, dbm.MISSED, dbm.REVIEW]
            order = "p.publish_at"
        elif tab == "rascunhos":
            base += " AND p.status='draft'"
            order = "p.publish_at"
        elif tab == "publicados":
            base += """ AND p.id IN (SELECT post_id FROM post_targets WHERE status=?)"""
            args.append(dbm.PUBLISHED)
            order = "p.publish_at DESC"
        else:
            tab = "proximos"
            base += " AND p.status='scheduled' AND p.publish_at >= ?"
            args.append(now)
            order = "p.publish_at"
        rows = conn().execute(f"{base} ORDER BY {order} LIMIT 300", args).fetchall()
        return render_template("posts.html", cards=post_cards(rows), tab=tab,
                               clients=clients(), client_id=client_id)

    def _form_input(post_id: int | None) -> svc.PostInput:
        client_id = request.form.get("client_id", type=int) or 0
        action = request.form.get("action", "draft")
        if action == "now":
            publish_at = dbm.utcnow().astimezone(ZoneInfo(tz))
        else:
            publish_at = svc.parse_local(request.form.get("date", ""), request.form.get("time", ""), tz)
        platforms = [p for p in dbm.PLATFORMS if request.form.get(f"net_{p}")]
        return svc.PostInput(
            client_id=client_id, publish_at=publish_at, platforms=platforms,
            schedule=action in ("schedule", "now"),
            fields={k: request.form.get(k, "") for k in svc.TEXT_FIELDS},
        )

    def _editor(post=None, errors=None, form=None):
        post_id = post["id"] if post else None
        targets = svc.get_targets(conn(), post_id) if post_id else {}
        media = svc.get_media(conn(), post_id) if post_id else []
        client_list = clients()
        client_networks = {c["id"]: configured_platforms(c) for c in client_list}
        if post:
            d, t = svc.local_parts(post["publish_at"], tz)
        else:
            d = request.args.get("data") or (datetime.now(ZoneInfo(tz)) + timedelta(days=1)).strftime("%Y-%m-%d")
            t = "10:00"
        return render_template(
            "post_form.html", post=post, targets=targets, media=media, errors=errors or [],
            clients=client_list, client_networks=client_networks,
            date_value=d, time_value=t, locked=svc.is_locked(targets),
            preselect_client=request.args.get("cliente", type=int), form=form,
        )

    @app.route("/posts/novo", methods=["GET", "POST"])
    def post_new():
        if not clients():
            flash("Cadastre um cliente antes de criar posts.", "error")
            return redirect(url_for("client_new"))
        if request.method == "POST":
            return _save(None)
        return _editor()

    @app.route("/posts/<int:post_id>", methods=["GET", "POST"])
    def post_edit(post_id: int):
        post = svc.get_post(conn(), post_id)
        if post is None:
            abort(404)
        if request.method == "POST":
            return _save(post_id)
        return _editor(post)

    def _save(post_id: int | None):
        try:
            data = _form_input(post_id)
            new_id, errors = svc.save_post(
                database, data, post_id=post_id, user_id=g.user["id"],
                new_files=request.files.getlist("images"), media_dir=media_dir, tz=tz,
                unschedule=unschedule,
            )
        except svc.PostError as exc:
            flash(str(exc), "error")
            if post_id:
                return redirect(url_for("post_edit", post_id=post_id))
            return _editor(form=request.form)
        if errors and data.schedule:
            flash("O post foi salvo como rascunho, mas ainda não pode ser agendado:", "error")
            for e in errors:
                flash(e, "error")
        elif data.schedule:
            when = "agora" if request.form.get("action") == "now" else local(data.publish_at)
            flash(f"Agendado para {when}.", "ok")
            if request.form.get("action") == "now":
                publisher.run_once()
                return redirect(url_for("post_edit", post_id=new_id))
        else:
            flash("Rascunho salvo.", "ok")
        return redirect(url_for("post_edit", post_id=new_id))

    @app.route("/posts/<int:post_id>/excluir", methods=["POST"])
    def post_delete(post_id: int):
        try:
            svc.delete_post(database, post_id, media_dir, unschedule)
            flash("Post excluído da plataforma. (O que já foi publicado continua nas redes.)", "ok")
        except svc.PostError as exc:
            flash(str(exc), "error")
            return redirect(url_for("post_edit", post_id=post_id))
        return redirect(request.form.get("next") or url_for("calendar_view"))

    @app.route("/posts/<int:post_id>/rascunho", methods=["POST"])
    def post_unschedule(post_id: int):
        try:
            svc.unschedule_to_draft(database, post_id, unschedule)
            flash("Agendamento cancelado. O post voltou para rascunho.", "ok")
        except svc.PostError as exc:
            flash(str(exc), "error")
        return redirect(url_for("post_edit", post_id=post_id))

    @app.route("/posts/<int:post_id>/tentar-de-novo", methods=["POST"])
    def post_retry(post_id: int):
        svc.retry(database, post_id)
        publisher.run_once()
        flash("Tentando publicar de novo — confira o status abaixo.", "ok")
        return redirect(url_for("post_edit", post_id=post_id))

    @app.route("/posts/<int:post_id>/duplicar", methods=["POST"])
    def post_duplicate(post_id: int):
        new_id = svc.duplicate(database, post_id, media_dir, g.user["id"])
        flash("Cópia criada como rascunho. Ajuste a data e agende.", "ok")
        return redirect(url_for("post_edit", post_id=new_id))

    @app.route("/posts/<int:post_id>/midia/<int:media_id>/remover", methods=["POST"])
    def media_remove(post_id: int, media_id: int):
        try:
            svc.remove_media(database, post_id, media_id, media_dir, unschedule)
            flash("Imagem removida. O post voltou para rascunho — confira e agende de novo.", "ok")
        except svc.PostError as exc:
            flash(str(exc), "error")
        return redirect(url_for("post_edit", post_id=post_id))

    @app.route("/midia/<path:filename>")
    def media(filename: str):
        return send_from_directory(media_dir, filename)

    # ----------------------------------------------------------- clientes

    @app.route("/clientes")
    def client_list():
        rows = clients(active_only=False)
        counts = {r["client_id"]: r["n"] for r in conn().execute(
            "SELECT client_id, COUNT(*) AS n FROM posts WHERE status='scheduled' AND publish_at >= ? GROUP BY client_id",
            (dbm.iso(dbm.utcnow()),),
        )}
        return render_template("clients.html", clients=rows, counts=counts,
                               networks={c["id"]: configured_platforms(c) for c in rows})

    CLIENT_FIELDS = ("name", "color", "fb_page_id", "fb_page_token", "ig_user_id",
                     "li_author_urn", "li_token", "li_token_expires", "drive_folder", "default_time")

    def _save_client(client_id: int | None):
        values = {k: request.form.get(k, "").strip() for k in CLIENT_FIELDS}
        values["active"] = 1 if request.form.get("active", "1") == "1" else 0
        values["drive_auto"] = 1 if request.form.get("drive_auto") else 0
        values["drive_schedule"] = 1 if request.form.get("drive_schedule") == "1" else 0
        values["default_time"] = values["default_time"] or "11:00"
        if not values["name"]:
            flash("Dê um nome ao cliente.", "error")
            return None
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", values["default_time"]):
            flash("Horário padrão inválido (use algo como 11:00).", "error")
            return None
        if values["drive_folder"] and not folder_id_from_link(values["drive_folder"]):
            flash("Link da pasta do Drive inválido. Copie o link da pasta (drive.google.com/drive/folders/…).", "error")
            return None
        if client_id:
            old = client_or_404(client_id)
            # Campo de token em branco = manter o que já estava salvo.
            for secret in ("fb_page_token", "li_token"):
                if not values[secret]:
                    values[secret] = old[secret]
            conn().execute(
                f"UPDATE clients SET {', '.join(f'{k}=?' for k in values)} WHERE id=?",
                (*values.values(), client_id),
            )
            return client_id
        cur = conn().execute(
            f"INSERT INTO clients ({', '.join(values)}, created_at) VALUES ({', '.join('?' for _ in values)}, ?)",
            (*values.values(), dbm.iso(dbm.utcnow())),
        )
        return cur.lastrowid

    @app.route("/clientes/novo", methods=["GET", "POST"])
    def client_new():
        if request.method == "POST":
            cid = _save_client(None)
            if cid:
                flash("Cliente cadastrado. Agora conecte as redes abaixo.", "ok")
                return redirect(url_for("client_edit", client_id=cid))
        n = conn().execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        return render_template("client_form.html", client=None,
                               default_color=CLIENT_COLORS[n % len(CLIENT_COLORS)], networks=[])

    @app.route("/clientes/<int:client_id>", methods=["GET", "POST"])
    def client_edit(client_id: int):
        client = client_or_404(client_id)
        if request.method == "POST":
            if _save_client(client_id):
                flash("Cliente salvo.", "ok")
            return redirect(url_for("client_edit", client_id=client_id))
        last = json.loads(client["drive_last_result"]) if client["drive_last_result"] else None
        return render_template("client_form.html", client=client, default_color=client["color"],
                               networks=configured_platforms(client), drive_connected=drive.is_connected(),
                               drive_last=last)

    @app.route("/clientes/<int:client_id>/drive", methods=["POST"])
    def client_drive_sync(client_id: int):
        client = client_or_404(client_id)
        if not drive.is_connected():
            flash("Conecte o Google Drive primeiro, em Configurações.", "error")
            return redirect(url_for("settings"))
        report, error = sync_drive(client, g.user["id"])
        if error:
            flash(f"Drive: {error}", "error")
        else:
            flash(f"Drive: {report.summary()}. Veja os detalhes abaixo.", "ok" if not report.problems else "error")
        return redirect(url_for("client_edit", client_id=client_id) + "#drive")

    @app.route("/clientes/<int:client_id>/buscar-meta", methods=["POST"])
    def client_meta_lookup(client_id: int):
        client = client_or_404(client_id)
        page_id = request.form.get("lookup_page_id", "").strip() or client["fb_page_id"]
        user_token = request.form.get("user_token", "").strip()
        if not page_id or not user_token:
            flash("Informe o ID da Página e o token de usuário gerado no Explorador da Graph API.", "error")
            return redirect(url_for("client_edit", client_id=client_id) + "#meta")
        try:
            info = meta_lookup(page_id, user_token)
        except Exception as exc:  # noqa: BLE001
            flash(f"A Meta recusou: {exc}", "error")
            return redirect(url_for("client_edit", client_id=client_id) + "#meta")
        page_token = info.get("access_token")
        if not page_token:
            flash("A Meta não devolveu o token da Página. Ao gerar o token de usuário, marque esta Página "
                  "e as permissões pages_manage_posts e instagram_content_publish.", "error")
            return redirect(url_for("client_edit", client_id=client_id) + "#meta")
        ig = info.get("instagram_business_account") or {}
        conn().execute(
            "UPDATE clients SET fb_page_id=?, fb_page_token=?, ig_user_id=? WHERE id=?",
            (page_id, page_token, ig.get("id", ""), client_id),
        )
        msg = f"Conectado à Página “{info.get('name', page_id)}”"
        msg += f" e ao Instagram @{ig['username']}." if ig.get("username") else ". (Nenhum Instagram vinculado a esta Página.)"
        flash(msg, "ok")
        return redirect(url_for("client_edit", client_id=client_id) + "#meta")

    @app.route("/clientes/<int:client_id>/testar", methods=["POST"])
    def client_test(client_id: int):
        client = client_or_404(client_id)
        for line in _test_connections(client):
            flash(line[1], line[0])
        return redirect(url_for("client_edit", client_id=client_id))

    # ----------------------------------------------------------- importar

    @app.route("/importar", methods=["GET", "POST"])
    def import_view():
        report = None
        if request.method == "POST":
            client = client_or_404(request.form.get("client_id", type=int) or 0)
            agenda = request.files.get("agenda")
            if not agenda or not agenda.filename:
                flash("Escolha a planilha.", "error")
            else:
                report = import_agenda(
                    database, client["id"], agenda, request.files.getlist("images"), media_dir, tz,
                    g.user["id"], request.form.get("schedule") == "1", configured_platforms(client),
                )
        return render_template("import.html", clients=clients(), report=report, pauta=None)

    @app.route("/importar/pauteiro", methods=["POST"])
    def import_pauta_view():
        client = client_or_404(request.form.get("client_id", type=int) or 0)
        uploads = [f for f in request.files.getlist("files") if f and f.filename]
        if not uploads:
            flash("Escolha o ZIP da pasta (ou o pauteiro e as artes).", "error")
            return redirect(url_for("import_view"))
        with tempfile.TemporaryDirectory() as tmp:
            saved = []
            for i, f in enumerate(uploads):
                name = os.path.basename(f.filename)
                path = os.path.join(tmp, f"up{i}{os.path.splitext(name)[1].lower()}")
                f.save(path)
                saved.append((name, path))
            try:
                found = collect_files(saved, tmp)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("import_view"))
            if not found.has_pauta:
                flash("Não achei o pauteiro (PowerPoint, PDF ou TXT) no que foi enviado. "
                      "No ZIP do Drive ele vem como .pptx — confira se o Slides está na pasta.", "error")
                return redirect(url_for("import_view"))
            report = import_pauta(
                database, client, found.posts(), list(found.images), found.images.__getitem__,
                media_dir=media_dir, tz=tz, user_id=g.user["id"],
                schedule=request.form.get("schedule") == "1",
                allowed_platforms=configured_platforms(client), unschedule=unschedule,
            )
            junk = [n for n in found.ignored if not n.lower().endswith((".ini", ".ds_store"))]
            if junk:
                report.notes.append("Arquivos ignorados: " + ", ".join(sorted(set(junk))))
        return render_template("import.html", clients=clients(), report=None, pauta=report)

    # ------------------------------------------------------- configurações

    @app.route("/configuracoes", methods=["GET", "POST"])
    def settings():
        email = ""
        if request.method == "POST":
            action = request.form.get("action")
            try:
                if action == "upload":
                    f = request.files.get("credentials")
                    if not f or not f.filename:
                        raise DriveError("Escolha o arquivo JSON baixado do Google Cloud.")
                    drive.save_client_config(f.read())
                    flash("Credenciais salvas. Agora clique em “Conectar conta Google”.", "ok")
                elif action == "connect":
                    email = drive.connect()
                    flash(f"Google Drive conectado{' como ' + email if email else ''}.", "ok")
                elif action == "disconnect":
                    drive.disconnect()
                    flash("Google Drive desconectado.", "ok")
            except DriveError as exc:
                flash(str(exc), "error")
            return redirect(url_for("settings"))
        if drive.is_connected():
            try:
                email = drive.account_email()
            except DriveError as exc:
                flash(str(exc), "error")
        drive_clients = conn().execute(
            "SELECT * FROM clients WHERE drive_folder != '' ORDER BY name COLLATE NOCASE").fetchall()
        return render_template("settings.html", has_config=drive.has_client_config(),
                               connected=drive.is_connected(), email=email, drive_clients=drive_clients)

    # ------------------------------------------------------------- equipe

    @app.route("/equipe", methods=["GET", "POST"])
    def team():
        if request.method == "POST":
            form = request.form.get("form")
            if form == "add":
                name = request.form.get("name", "").strip()
                email = request.form.get("email", "").strip()
                password = request.form.get("password", "")
                if not name or "@" not in email or len(password) < 8:
                    flash("Preencha nome, e-mail e senha (mínimo 8 caracteres).", "error")
                elif conn().execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                    flash("Já existe alguém com esse e-mail.", "error")
                else:
                    conn().execute(
                        "INSERT INTO users (name, email, password_hash, created_at) VALUES (?,?,?,?)",
                        (name, email, generate_password_hash(password), dbm.iso(dbm.utcnow())),
                    )
                    flash(f"{name} agora tem acesso. Passe o e-mail e a senha para a pessoa.", "ok")
            elif form == "password":
                if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
                    flash("Senha atual incorreta.", "error")
                elif len(request.form.get("new", "")) < 8:
                    flash("A nova senha precisa de pelo menos 8 caracteres.", "error")
                else:
                    conn().execute("UPDATE users SET password_hash=? WHERE id=?",
                                   (generate_password_hash(request.form["new"]), g.user["id"]))
                    flash("Senha alterada.", "ok")
            elif form == "remove":
                uid = request.form.get("user_id", type=int)
                if uid == g.user["id"]:
                    flash("Você não pode remover a si mesma.", "error")
                else:
                    conn().execute("UPDATE posts SET created_by=NULL WHERE created_by=?", (uid,))
                    conn().execute("DELETE FROM users WHERE id=?", (uid,))
                    flash("Acesso removido.", "ok")
            return redirect(url_for("team"))
        users = conn().execute("SELECT * FROM users ORDER BY name COLLATE NOCASE").fetchall()
        return render_template("team.html", users=users)

    return app


# ---------------------------------------------------------------------------


def _secret_key(data_dir: str) -> str:
    path = os.path.join(data_dir, "chave_secreta.txt")
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(secrets.token_hex(32))
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def _meta_lookup(page_id: str, user_token: str) -> dict:
    from meta_ads_ops.graph import GraphClient
    from social_scheduler.settings import graph_version

    return GraphClient(user_token, os.getenv("META_GRAPH_VERSION") or graph_version()).get(
        page_id, {"fields": "name,access_token,instagram_business_account{id,username}"}
    )


def _test_connections(client) -> list[tuple[str, str]]:
    from meta_ads_ops.graph import GraphClient
    from social_scheduler.settings import graph_version

    out: list[tuple[str, str]] = []
    version = os.getenv("META_GRAPH_VERSION") or graph_version()
    if client["fb_page_id"] and client["fb_page_token"]:
        g_client = GraphClient(client["fb_page_token"], version, timeout=30)
        try:
            page = g_client.get(client["fb_page_id"], {"fields": "name"})
            out.append(("ok", f"Facebook ok: Página “{page.get('name')}”."))
        except Exception as exc:  # noqa: BLE001
            out.append(("error", f"Facebook: {exc}"))
        if client["ig_user_id"]:
            try:
                ig = g_client.get(client["ig_user_id"], {"fields": "username"})
                out.append(("ok", f"Instagram ok: @{ig.get('username')}."))
            except Exception as exc:  # noqa: BLE001
                out.append(("error", f"Instagram: {exc}"))
    else:
        out.append(("error", "Facebook/Instagram não configurados."))
    if client["li_token"] and client["li_author_urn"]:
        import requests

        try:
            r = requests.get("https://api.linkedin.com/v2/userinfo",
                             headers={"Authorization": f"Bearer {client['li_token']}"}, timeout=30)
            if r.status_code == 401:
                out.append(("error", "LinkedIn: token inválido ou vencido — gere um novo."))
            else:
                out.append(("ok", "LinkedIn: token aceito."))
        except Exception as exc:  # noqa: BLE001
            out.append(("error", f"LinkedIn: {exc}"))
    return out

