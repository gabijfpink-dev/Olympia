"""Google Drive: lê a pasta de cada cliente (pauteiro + artes) e cria os posts.

Conexão por OAuth de "app para computador": a pessoa baixa o arquivo de
credenciais do Google Cloud, envia na tela Configurações e autoriza uma vez
no navegador. O acesso é só de leitura (drive.readonly). O token fica em
plataforma_dados/google_token.json.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from typing import Any, Callable

from plataforma import db as dbm
from plataforma.pauteiro import PautaReport, import_pauta, parse_sources, slides_from_file

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
API = "https://www.googleapis.com/drive/v3"
FOLDER = "application/vnd.google-apps.folder"
SLIDES = "application/vnd.google-apps.presentation"
DOCS = "application/vnd.google-apps.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
PAUTA_TYPES = (SLIDES, DOCS, PPTX, "application/pdf", "text/plain")
IMAGE_TYPES = ("image/png", "image/jpeg")
SYNC_INTERVAL = 30 * 60


class DriveError(RuntimeError):
    pass


def folder_id_from_link(link: str) -> str | None:
    link = (link or "").strip()
    m = re.search(r"/folders/([\w-]{10,})", link) or re.search(r"[?&]id=([\w-]{10,})", link)
    if m:
        return m.group(1)
    return link if re.fullmatch(r"[\w-]{10,}", link) else None


def pick_pauteiro(files: list[dict]) -> dict | None:
    """O pauteiro da pasta: prefere o que tem 'pauteiro'/'legenda' no nome; senão o mais recente."""
    candidates = [f for f in files if f.get("mimeType") in PAUTA_TYPES]
    if not candidates:
        return None
    named = [f for f in candidates if re.search(r"pauta|pauteiro|legenda", f.get("name", ""), re.I)]
    pool = named or candidates
    return max(pool, key=lambda f: f.get("modifiedTime", ""))


class GoogleDrive:
    def __init__(self, data_dir: str):
        self.client_path = os.path.join(data_dir, "google_cliente_oauth.json")
        self.token_path = os.path.join(data_dir, "google_token.json")
        self._lock = threading.Lock()

    # -- configuração ------------------------------------------------------

    def has_client_config(self) -> bool:
        return os.path.exists(self.client_path)

    def is_connected(self) -> bool:
        return os.path.exists(self.token_path)

    def save_client_config(self, raw: bytes) -> None:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise DriveError("Esse arquivo não é o JSON de credenciais do Google.") from None
        if "installed" not in data:
            raise DriveError(
                "Esse JSON não é de um 'App para computador'. No Google Cloud, crie a credencial "
                "'ID do cliente OAuth' com tipo 'App para computador' e baixe o JSON dela."
            )
        with open(self.client_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def connect(self) -> str:
        """Abre o navegador para autorizar (bloqueia até a pessoa concluir)."""
        from google_auth_oauthlib.flow import InstalledAppFlow

        if not self.has_client_config():
            raise DriveError("Envie primeiro o arquivo de credenciais do Google.")
        flow = InstalledAppFlow.from_client_secrets_file(self.client_path, SCOPES)
        creds = flow.run_local_server(
            port=0, open_browser=True, timeout_seconds=300,
            authorization_prompt_message="",
            success_message="Pronto! O Google Drive foi conectado ao Olympia Social. Pode fechar esta aba.",
        )
        if creds is None:
            raise DriveError("A autorização não foi concluída a tempo. Tente de novo.")
        with open(self.token_path, "w", encoding="utf-8") as fh:
            fh.write(creds.to_json())
        return self.account_email()

    def disconnect(self) -> None:
        if os.path.exists(self.token_path):
            os.remove(self.token_path)

    # -- chamadas ----------------------------------------------------------

    def _session(self):
        from google.auth.transport.requests import AuthorizedSession, Request
        from google.oauth2.credentials import Credentials

        if not self.is_connected():
            raise DriveError("O Google Drive não está conectado (veja Configurações).")
        with self._lock:
            creds = Credentials.from_authorized_user_file(self.token_path, SCOPES)
            if not creds.valid:
                try:
                    creds.refresh(Request())
                except Exception as exc:  # noqa: BLE001
                    raise DriveError(f"A conexão com o Google expirou ou foi revogada ({exc}). "
                                     "Conecte de novo em Configurações.") from exc
                with open(self.token_path, "w", encoding="utf-8") as fh:
                    fh.write(creds.to_json())
        return AuthorizedSession(creds)

    def _get(self, url: str, **params) -> Any:
        r = self._session().get(url, params=params, timeout=120)
        if r.status_code == 404:
            raise DriveError("Pasta ou arquivo não encontrado — confira o link e se a conta conectada tem acesso.")
        if r.status_code == 403:
            raise DriveError(f"O Google recusou o acesso: {r.text[:200]}")
        if not r.ok:
            raise DriveError(f"Erro do Google Drive ({r.status_code}): {r.text[:200]}")
        return r

    def account_email(self) -> str:
        data = self._get(f"{API}/about", fields="user(emailAddress)").json()
        return data.get("user", {}).get("emailAddress", "")

    def list_folder(self, folder_id: str, depth: int = 1) -> list[dict]:
        files: list[dict] = []
        token = None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed=false",
                "fields": "nextPageToken, files(id, name, mimeType, modifiedTime)",
                "pageSize": 1000, "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
            }
            if token:
                params["pageToken"] = token
            data = self._get(f"{API}/files", **params).json()
            files.extend(data.get("files", []))
            token = data.get("nextPageToken")
            if not token:
                break
        if depth > 0:  # artes numa subpasta (ex.: "Peças") também valem
            for sub in [f for f in files if f["mimeType"] == FOLDER]:
                files.extend(self.list_folder(sub["id"], depth - 1))
        return [f for f in files if f["mimeType"] != FOLDER]

    def download(self, file_id: str, dest: str) -> str:
        r = self._get(f"{API}/files/{file_id}", alt="media", supportsAllDrives="true")
        with open(dest, "wb") as fh:
            fh.write(r.content)
        return dest

    def export(self, file_id: str, mime: str, dest: str) -> str:
        r = self._get(f"{API}/files/{file_id}/export", mimeType=mime)
        with open(dest, "wb") as fh:
            fh.write(r.content)
        return dest


def sync_client(database: dbm.Database, client, drive: GoogleDrive, *, media_dir: str, tz: str,
                user_id: int | None, allowed_platforms: list[str],
                unschedule: Callable) -> PautaReport:
    folder_id = folder_id_from_link(client["drive_folder"])
    if not folder_id:
        raise DriveError("Link da pasta do Drive inválido. Copie o link da pasta (drive.google.com/drive/folders/…).")
    files = drive.list_folder(folder_id)
    pauta = pick_pauteiro(files)
    if pauta is None:
        raise DriveError("Não achei o pauteiro na pasta (Google Slides, Google Docs, PDF ou TXT).")

    with tempfile.TemporaryDirectory() as tmp:
        pdf_slides = text_slides = None
        if pauta["mimeType"] in (SLIDES, DOCS):
            # PDF guarda marcadores e numeração; o texto guarda os parágrafos.
            text_slides = slides_from_file(drive.export(pauta["id"], "text/plain", os.path.join(tmp, "p.txt")))
            try:
                pdf_slides = slides_from_file(drive.export(pauta["id"], "application/pdf", os.path.join(tmp, "p.pdf")))
            except DriveError as exc:  # exportação de PDF tem limite de 10 MB no Google
                logger.warning("Sem PDF do pauteiro (%s); usando só o texto.", exc)
        elif pauta["mimeType"] == PPTX:
            pdf_slides = slides_from_file(drive.download(pauta["id"], os.path.join(tmp, "p.pptx")))
        elif pauta["mimeType"] == "application/pdf":
            pdf_slides = slides_from_file(drive.download(pauta["id"], os.path.join(tmp, "p.pdf")))
        else:
            text_slides = slides_from_file(drive.download(pauta["id"], os.path.join(tmp, "p.txt")))
        posts = parse_sources(pdf_slides, text_slides)

        images = {f["name"]: f for f in files if f["mimeType"] in IMAGE_TYPES}

        def fetch(name: str) -> str:
            safe = re.sub(r"[^\w.\- ()]", "_", name)
            return drive.download(images[name]["id"], os.path.join(tmp, safe))

        report = import_pauta(
            database, client, posts, list(images), fetch, media_dir=media_dir, tz=tz,
            user_id=user_id, schedule=bool(client["drive_schedule"]),
            allowed_platforms=allowed_platforms, unschedule=unschedule,
        )
    report.notes.insert(0, f"Pauteiro lido: “{pauta['name']}”.")
    return report


def save_result(database: dbm.Database, client_id: int, report: PautaReport | None, error: str = "") -> None:
    payload = {"error": error}
    if report is not None:
        payload.update(created=report.created, updated=report.updated, skipped=report.skipped,
                       problems=report.problems, notes=report.notes, summary=report.summary())
    with database.connect() as conn:
        conn.execute("UPDATE clients SET drive_last_sync=?, drive_last_result=? WHERE id=?",
                     (dbm.iso(dbm.utcnow()), json.dumps(payload, ensure_ascii=False), client_id))


class DriveSync:
    """Confere a pasta dos clientes com sincronização automática a cada 30 min."""

    def __init__(self, database: dbm.Database, drive: GoogleDrive, run_for_client: Callable[[Any], None]):
        self.db = database
        self.drive = drive
        self.run_for_client = run_for_client
        self._stop = threading.Event()

    def run_once(self) -> None:
        if not self.drive.is_connected():
            return
        with self.db.connect() as conn:
            clients = conn.execute(
                "SELECT * FROM clients WHERE active=1 AND drive_auto=1 AND drive_folder != ''"
            ).fetchall()
        for client in clients:
            self.run_for_client(client)

    def start(self, interval: int = SYNC_INTERVAL) -> None:
        def loop():
            self._stop.wait(20)  # deixa o site subir primeiro
            while not self._stop.is_set():
                try:
                    self.run_once()
                except Exception:  # noqa: BLE001
                    logger.exception("Erro na sincronização com o Drive")
                self._stop.wait(interval)

        threading.Thread(target=loop, name="drive-sync", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
