import io
import re
import unittest
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from plataforma import db as dbm
from plataforma.gdrive import DriveSync, folder_id_from_link, pick_pauteiro
from plataforma.pauteiro import (
    _unwrap_pdf_lines,
    infer_date,
    match_images,
    merge_spacing,
    parse_slide,
    parse_slides,
    slides_from_text,
)
from tests.test_plataforma import PNG, PlatformTestCase

TZ = ZoneInfo("America/Sao_Paulo")


def slide(day, caption, rede="Instagram", extra=""):
    # Mesmo formato do texto exportado do Google Slides (\x0b = quebra dentro da caixa).
    return (f"Legenda\nData de publicação:\x0b{day}\nFormato:\x0b         Feed Estático\n{extra}"
            f"Aprovação:          Postagem: \x0b            \nVIDEOS REAIS\nRede:\x0b    {rede}\n{caption}")


def deck(*slides):
    return "Pauteiro\nCapa\n\n\nCalendário\nTema: x\n\n\n" + "\n\n\n".join(slides) + "\n\n\nAgência®\nDireitos reservados.\n"


class ParseTests(unittest.TestCase):
    def test_reads_date_network_and_caption_after_rede(self):
        p = parse_slides(slides_from_text(deck(slide("02/12", "Linha 1\n\nLinha 2 #tag"))))[0]
        self.assertEqual((p.day, p.month, p.year), (2, 12, None))
        self.assertEqual(p.platforms, ["instagram"])
        self.assertEqual(p.caption, "Linha 1\n\nLinha 2 #tag")
        self.assertEqual(p.formato, "Feed Estático")
        self.assertFalse(p.problems)

    def test_cover_and_footer_slides_are_ignored(self):
        posts = parse_slides(slides_from_text(deck(slide("01/12", "a"), slide("03/12", "b"))))
        self.assertEqual([p.key() for p in posts], ["01.12", "03.12"])
        self.assertEqual(posts[-1].caption, "b")

    def test_time_year_and_multiple_networks(self):
        p = parse_slide(slide("05/01/2027", "Oi", rede="Instagram e Facebook", extra="Horário: 18h30\n"))
        self.assertEqual((p.year, p.hour, p.minute), (2027, 18, 30))
        self.assertEqual(p.platforms, ["instagram", "facebook"])

    def test_unsupported_format_and_duplicate_day(self):
        reels = parse_slide(slide("02/12", "x").replace("Feed Estático", "Reels"))
        self.assertTrue(any("Reels" in e for e in reels.problems))
        dup = parse_slides([slide("02/12", "a"), slide("02/12", "b")])
        self.assertTrue(all("2 legendas" in p.problems[0] for p in dup))

    def test_pdf_unwrap_keeps_real_breaks(self):
        raw = ("Texto que quebrou na borda \ndo slide e continua.\nNova linha real.\n"
               "Deixe um 💡\n nos comentários! \n#Tag1 #Tag2 \n#Tag3\n● item um \ncontinua\n● item dois")
        self.assertEqual(_unwrap_pdf_lines(raw),
                         "Texto que quebrou na borda do slide e continua.\nNova linha real.\n"
                         "Deixe um 💡 nos comentários!\n#Tag1 #Tag2 #Tag3\n● item um continua\n● item dois")

    def test_merge_spacing_from_text_export(self):
        pdf = "Ingredientes:\n● 600g de camarão\nMétodo:\n1. Bata tudo.\nSalve!\n#tag"
        txt = "Ingredientes:\n600g de camarão\n\nMétodo:\nBata tudo.\n\nSalve!\n\n#tag"
        self.assertEqual(merge_spacing(pdf, txt),
                         "Ingredientes:\n● 600g de camarão\n\nMétodo:\n1. Bata tudo.\n\nSalve!\n\n#tag")

    def test_match_images(self):
        groups, unknown = match_images(["31.12-1.png", "31.12.png", "01.12.PNG", "05-01 (2).jpg",
                                        "05-01.jpg", "logo.png"])
        self.assertEqual(groups["31.12"], ["31.12.png", "31.12-1.png"])
        self.assertEqual(groups["01.12"], ["01.12.PNG"])
        self.assertEqual(groups["05.01"], ["05-01.jpg", "05-01 (2).jpg"])
        self.assertEqual(unknown, ["logo.png"])

    def test_infer_year(self):
        dec = parse_slide(slide("01/12", "x"))
        jan = parse_slide(slide("05/01", "x"))
        self.assertEqual(infer_date(dec, date(2026, 11, 20)), date(2026, 12, 1))
        self.assertEqual(infer_date(jan, date(2026, 12, 20)), date(2027, 1, 5))
        self.assertEqual(infer_date(dec, date(2027, 1, 10)), date(2026, 12, 1))

    def test_folder_link_and_pick(self):
        self.assertEqual(folder_id_from_link("https://drive.google.com/drive/folders/1MaQVoKhR4vN1IZXcY?usp=sharing"),
                         "1MaQVoKhR4vN1IZXcY")
        self.assertIsNone(folder_id_from_link("https://exemplo.com"))
        files = [{"name": "Briefing", "mimeType": "application/vnd.google-apps.document", "modifiedTime": "2026-12-02"},
                 {"name": "Pauteiro Dez", "mimeType": "application/vnd.google-apps.presentation", "modifiedTime": "2026-11-01"},
                 {"name": "01.12.png", "mimeType": "image/png", "modifiedTime": "2026-12-03"}]
        self.assertEqual(pick_pauteiro(files)["name"], "Pauteiro Dez")


class FakeDrive:
    def __init__(self, text, images):
        self.text, self.images, self.downloads = text, images, []

    def is_connected(self):
        return True

    def has_client_config(self):
        return True

    def account_email(self):
        return "agencia@x.com"

    def list_folder(self, folder_id):
        files = [{"id": "P", "name": "Pauteiro", "mimeType": "application/vnd.google-apps.presentation",
                  "modifiedTime": "2026-12-01"}]
        return files + [{"id": n, "name": n, "mimeType": "image/png", "modifiedTime": "x"} for n in self.images]

    def export(self, file_id, mime, dest):
        if mime == "application/pdf":
            from plataforma.gdrive import DriveError
            raise DriveError("grande demais")  # cai no texto puro
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(self.text)
        return dest

    def download(self, file_id, dest):
        self.downloads.append(file_id)
        with open(dest, "wb") as fh:
            fh.write(PNG)
        return dest


class ImportPautaTests(PlatformTestCase):
    def setUp(self):
        super().setUp()
        today = dbm.utcnow().astimezone(TZ).date()
        self.d1, self.d2, self.d3 = (today + timedelta(days=n) for n in (3, 4, 5))
        with self.db.connect() as conn:
            conn.execute("UPDATE clients SET default_time='10:30', drive_folder='https://drive.google.com/drive/folders/ABCDEFGHIJKL'")

    def key(self, d):
        return d.strftime("%d.%m")

    def text(self, caption2="Legenda dois"):
        return deck(slide(self.d1.strftime("%d/%m"), "Legenda um #a"),
                    slide(self.d2.strftime("%d/%m"), caption2),
                    slide(self.d3.strftime("%d/%m"), "Sem arte"))

    def upload(self, text, images):
        data = {"csrf": self.csrf, "client_id": "1",
                "pauta": [(io.BytesIO(text.encode("utf-8")), "pauteiro.txt")],
                "images": [(io.BytesIO(PNG), n) for n in images]}
        return self.c.post("/importar/pauteiro", data=data, content_type="multipart/form-data")

    def posts(self):
        with self.db.connect() as conn:
            return {r["external_id"]: dict(r) for r in conn.execute("SELECT * FROM posts")}

    def test_manual_upload_creates_drafts_with_images_and_carousel(self):
        r = self.upload(self.text(), [f"{self.key(self.d1)}.png", f"{self.key(self.d2)}.png",
                                      f"{self.key(self.d2)}-1.png", "logo.png"])
        self.assertIn("2 post(s) novo(s)", r.text)
        self.assertIn("falta a arte", r.text)
        self.assertIn("logo.png", r.text)
        posts = self.posts()
        p1 = posts[f"pauta-{self.d1.isoformat()}"]
        self.assertEqual(p1["status"], "draft")
        self.assertEqual(p1["text"], "Legenda um #a")
        self.assertEqual(dbm.parse_iso(p1["publish_at"]).astimezone(TZ).strftime("%H:%M"), "10:30")
        with self.db.connect() as conn:
            n = conn.execute("SELECT COUNT(*) FROM post_media WHERE post_id=?",
                             (posts[f"pauta-{self.d2.isoformat()}"]["id"],)).fetchone()[0]
        self.assertEqual(n, 2)
        self.assertEqual(set(self.targets(p1["id"])), {"instagram"})

    def test_reimport_skips_and_updates_untouched_caption(self):
        imgs = [f"{self.key(self.d1)}.png", f"{self.key(self.d2)}.png"]
        self.upload(self.text(), imgs)
        r = self.upload(self.text(caption2="Legenda dois corrigida"), imgs)
        self.assertIn("1 legenda(s) atualizada(s)", r.text)
        self.assertEqual(self.posts()[f"pauta-{self.d2.isoformat()}"]["text"], "Legenda dois corrigida")
        self.assertEqual(len(self.posts()), 2)

    def test_caption_edited_in_platform_is_not_overwritten(self):
        imgs = [f"{self.key(self.d1)}.png", f"{self.key(self.d2)}.png"]
        self.upload(self.text(), imgs)
        pid = self.posts()[f"pauta-{self.d2.isoformat()}"]["id"]
        with self.db.connect() as conn:
            conn.execute("UPDATE posts SET text='Editado pela equipe' WHERE id=?", (pid,))
        self.upload(self.text(caption2="Outra versão"), imgs)
        self.assertEqual(self.posts()[f"pauta-{self.d2.isoformat()}"]["text"], "Editado pela equipe")

    def test_drive_sync_downloads_only_needed_images(self):
        fake = FakeDrive(self.text(), [f"{self.key(self.d1)}.png", f"{self.key(self.d2)}.png"])
        drive = self.app.extensions["plataforma"]["drive"]
        for name in ("is_connected", "has_client_config", "account_email", "list_folder", "export", "download"):
            setattr(drive, name, getattr(fake, name))
        r = self.c.post("/clientes/1/drive", data={"csrf": self.csrf}, follow_redirects=True)
        self.assertIn("2 post(s) novo(s)", r.text)
        self.assertEqual(len(fake.downloads), 2)
        r = self.c.post("/clientes/1/drive", data={"csrf": self.csrf}, follow_redirects=True)
        self.assertEqual(len(fake.downloads), 2)  # nada novo: não baixa de novo
        self.assertIn("1 com problema", r.text)  # só o post sem arte continua pendente

    def test_auto_sync_only_for_enabled_clients(self):
        calls = []
        fake = FakeDrive("", [])
        sync = DriveSync(self.db, fake, lambda c: calls.append(c["id"]))
        sync.run_once()
        self.assertEqual(calls, [])
        with self.db.connect() as conn:
            conn.execute("UPDATE clients SET drive_auto=1")
        sync.run_once()
        self.assertEqual(calls, [1])

    def test_settings_rejects_wrong_json(self):
        data = {"csrf": self.csrf, "action": "upload",
                "credentials": (io.BytesIO(b'{"web": {}}'), "c.json")}
        r = self.c.post("/configuracoes", data=data, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("App para computador", r.text)
        data["credentials"] = (io.BytesIO(b'{"installed": {"client_id": "x"}}'), "c.json")
        r = self.c.post("/configuracoes", data=data, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("Conectar conta Google", r.text)
        self.assertIsNotNone(re.search(r"Credenciais salvas", r.text))

    def test_client_drive_fields_saved(self):
        self.c.post("/clientes/1", data={"csrf": self.csrf, "name": "Brumar", "color": "#000000", "active": "1",
                                         "drive_folder": "https://drive.google.com/drive/folders/XYZXYZXYZXYZ",
                                         "default_time": "09:15", "drive_schedule": "1", "drive_auto": "1"})
        with self.db.connect() as conn:
            c = conn.execute("SELECT * FROM clients WHERE id=1").fetchone()
        self.assertEqual((c["default_time"], c["drive_schedule"], c["drive_auto"]), ("09:15", 1, 1))


if __name__ == "__main__":
    unittest.main()
