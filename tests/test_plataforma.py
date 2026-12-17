import io
import os
import re
import unittest
from datetime import timedelta
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from meta_ads_ops.graph import GraphError, RateLimitError
from plataforma import db as dbm
from plataforma.app import create_app
from social_scheduler.settings import MissingCredentialError

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
TZ = ZoneInfo("America/Sao_Paulo")


class FakePublisher:
    def __init__(self, platform, log, fail=None):
        self.platform, self.log, self.publish_fail = platform, log, fail

    def publish(self, post, scheduled_for=None):
        self.log.append((self.platform, post.id, scheduled_for, list(post.images)))
        if self.publish_fail:
            raise self.publish_fail
        return f"{self.platform}-remote-{len(self.log)}"


class PlatformTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.log = []
        self.unscheduled = []
        self.publish_fail = {}
        self.unschedule_error = None

        def make_publisher(client, platform):
            if platform == "linkedin" and not client["li_token"]:
                raise MissingCredentialError("sem LinkedIn")
            return FakePublisher(platform, self.log, self.publish_fail.get(platform))

        def unschedule(client, remote_id):
            if self.unschedule_error:
                raise self.unschedule_error
            self.unscheduled.append(remote_id)

        self.app = create_app(self.tmp.name, start_worker=False, make_publisher=make_publisher,
                              unschedule=unschedule,
                              meta_lookup=lambda page, token: {
                                  "name": "Brumar Alimentos", "access_token": "PAGE_TOKEN",
                                  "instagram_business_account": {"id": "1784", "username": "brumar"}})
        self.db = self.app.extensions["plataforma"]["db"]
        self.publisher = self.app.extensions["plataforma"]["publisher"]
        self.c = self.app.test_client()
        r = self.c.get("/primeiro-acesso")
        self.csrf = self._csrf(r.text)
        self.c.post("/primeiro-acesso", data={"csrf": self.csrf, "name": "Gabi", "email": "g@x.com",
                                              "password": "12345678"})
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO clients (name, fb_page_id, fb_page_token, ig_user_id, created_at)
                   VALUES ('Brumar', '1', 'T', '2', ?)""", (dbm.iso(dbm.utcnow()),))

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def _when(self, delta):
        return (dbm.utcnow() + delta).astimezone(TZ)

    def create_post(self, delta=timedelta(days=2), nets=("facebook", "instagram"), action="schedule",
                    images=1, text="Olá"):
        when = self._when(delta)
        data = {"csrf": self.csrf, "client_id": "1", "date": when.strftime("%Y-%m-%d"),
                "time": when.strftime("%H:%M"), "text": text, "action": action}
        for n in nets:
            data[f"net_{n}"] = "1"
        data["images"] = [(io.BytesIO(PNG), f"img{i}.png") for i in range(images)]
        r = self.c.post("/posts/novo", data=data, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302, r.text[:500])
        return int(r.headers["Location"].rstrip("/").split("/")[-1])

    def targets(self, post_id):
        with self.db.connect() as conn:
            return {t["platform"]: dict(t) for t in
                    conn.execute("SELECT * FROM post_targets WHERE post_id=?", (post_id,))}

    def post(self, post_id):
        with self.db.connect() as conn:
            return dict(conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone())


class AccessTests(PlatformTestCase):
    def test_pages_require_login(self):
        anon = self.app.test_client()
        r = anon.get("/calendario")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/entrar", r.headers["Location"])

    def test_post_without_csrf_is_rejected(self):
        r = self.c.post("/clientes/novo", data={"name": "X"})
        self.assertEqual(r.status_code, 400)

    def test_login_and_wrong_password(self):
        anon = self.app.test_client()
        tok = self._csrf(anon.get("/entrar").text)
        r = anon.post("/entrar", data={"csrf": tok, "email": "g@x.com", "password": "errada"})
        self.assertIn("incorretos", r.text)
        r = anon.post("/entrar", data={"csrf": tok, "email": "g@x.com", "password": "12345678"})
        self.assertEqual(r.status_code, 302)

    def test_all_pages_render(self):
        pid = self.create_post()
        for path in ["/calendario", "/posts", "/posts?aba=atencao", "/posts?aba=rascunhos",
                     "/posts?aba=publicados", "/posts/novo", f"/posts/{pid}", "/clientes",
                     "/clientes/1", "/importar", "/equipe"]:
            self.assertEqual(self.c.get(path).status_code, 200, path)


class PostFlowTests(PlatformTestCase):
    def test_schedule_creates_targets_and_media(self):
        pid = self.create_post(images=2)
        self.assertEqual(self.post(pid)["status"], "scheduled")
        self.assertEqual(set(self.targets(pid)), {"facebook", "instagram"})
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM post_media WHERE post_id=?", (pid,)).fetchone()[0], 2)

    def test_instagram_without_image_stays_draft_with_message(self):
        pid = self.create_post(images=0, nets=("instagram",))
        self.assertEqual(self.post(pid)["status"], "draft")
        r = self.c.get(f"/posts/{pid}")
        self.assertIn("Instagram: precisa de", r.text)

    def test_past_time_is_not_scheduled(self):
        pid = self.create_post(delta=-timedelta(hours=2))
        self.assertEqual(self.post(pid)["status"], "draft")

    def test_cannot_pick_network_without_credentials(self):
        pid = self.create_post(nets=("linkedin",), images=0)
        # sem credencial do LinkedIn: o publicador avisa mas não gasta tentativa
        with self.db.connect() as conn:
            conn.execute("UPDATE posts SET publish_at=? WHERE id=?", (dbm.iso(dbm.utcnow()), pid))
        self.publisher.run_once()
        t = self.targets(pid)["linkedin"]
        self.assertEqual(t["status"], dbm.PENDING)
        self.assertEqual(t["attempts"], 0)
        self.assertIn("sem LinkedIn", t["error"])


class WorkerTests(PlatformTestCase):
    def test_facebook_goes_native_and_instagram_waits(self):
        pid = self.create_post(delta=timedelta(days=2))
        self.publisher.run_once()
        t = self.targets(pid)
        self.assertEqual(t["facebook"]["status"], dbm.NATIVE_SCHEDULED)
        self.assertEqual(t["instagram"]["status"], dbm.PENDING)
        self.assertIsNotNone(self.log[0][2])  # scheduled_for

        # na hora: só o Instagram sai pelo PC
        self.publisher.run_once(now=dbm.utcnow() + timedelta(days=2, minutes=1))
        t = self.targets(pid)
        self.assertEqual(t["instagram"]["status"], dbm.PUBLISHED)
        self.assertEqual([x[0] for x in self.log], ["facebook", "instagram"])

    def test_native_failure_falls_back_to_publish_on_time(self):
        self.publish_fail["facebook"] = GraphError({"message": "data longe demais"})
        pid = self.create_post(delta=timedelta(days=2), nets=("facebook",))
        self.publisher.run_once()
        t = self.targets(pid)["facebook"]
        self.assertEqual(t["status"], dbm.PENDING)
        self.assertEqual(t["native_tried"], 1)
        self.publish_fail.clear()
        self.publisher.run_once(now=dbm.utcnow() + timedelta(days=2, minutes=1))
        self.assertEqual(self.targets(pid)["facebook"]["status"], dbm.PUBLISHED)

    def test_failure_retries_then_gives_up(self):
        self.publish_fail["instagram"] = GraphError({"message": "imagem ruim"})
        pid = self.create_post(delta=timedelta(minutes=10), nets=("instagram",))
        later = dbm.utcnow() + timedelta(minutes=11)
        for _ in range(5):
            self.publisher.run_once(now=later)
        t = self.targets(pid)["instagram"]
        self.assertEqual(t["status"], dbm.FAILED)
        self.assertEqual(t["attempts"], 3)
        self.assertEqual(len(self.log), 3)
        self.assertIn("imagem ruim", self.c.get("/posts?aba=atencao").text)

    def test_retry_button_resets_and_publishes(self):
        self.publish_fail["instagram"] = GraphError({"message": "x"})
        pid = self.create_post(delta=timedelta(minutes=10), nets=("instagram",))
        later = dbm.utcnow() + timedelta(minutes=11)
        self.publisher.run_once(now=later)
        self.publish_fail.clear()
        with self.db.connect() as conn:  # simula que já chegou a hora
            conn.execute("UPDATE posts SET publish_at=? WHERE id=?", (dbm.iso(dbm.utcnow()), pid))
        self.c.post(f"/posts/{pid}/tentar-de-novo", data={"csrf": self.csrf})
        self.assertEqual(self.targets(pid)["instagram"]["status"], dbm.PUBLISHED)

    def test_late_post_goes_out_when_pc_turns_on(self):
        # PC ficou desligado 3 dias: ao ligar, o post atrasado sai mesmo assim.
        pid = self.create_post(delta=timedelta(minutes=10), nets=("instagram",))
        self.publisher.run_once(now=dbm.utcnow() + timedelta(days=3))
        self.assertEqual(self.targets(pid)["instagram"]["status"], dbm.PUBLISHED)
        self.assertEqual(len(self.log), 1)

    def test_rate_limit_stops_round(self):
        self.publish_fail["instagram"] = RateLimitError("calma")
        a = self.create_post(delta=timedelta(minutes=10), nets=("instagram",))
        b = self.create_post(delta=timedelta(minutes=10), nets=("instagram",))
        self.publisher.run_once(now=dbm.utcnow() + timedelta(minutes=11))
        self.assertEqual(len(self.log), 1)
        self.assertEqual(self.targets(a)["instagram"]["attempts"], 0)
        self.assertEqual(self.targets(b)["instagram"]["status"], dbm.PENDING)

    def test_interrupted_publish_becomes_review(self):
        pid = self.create_post()
        with self.db.connect() as conn:
            conn.execute("UPDATE post_targets SET status=? WHERE post_id=?", (dbm.PUBLISHING, pid))
        self.publisher.recover_interrupted()
        self.assertEqual(self.targets(pid)["facebook"]["status"], dbm.REVIEW)

    def test_images_are_passed_as_local_files(self):
        pid = self.create_post(delta=timedelta(minutes=10), nets=("instagram",), images=2)
        self.publisher.run_once(now=dbm.utcnow() + timedelta(minutes=11))
        images = self.log[0][3]
        self.assertEqual(len(images), 2)
        self.assertTrue(all(os.path.isfile(p) for p in images))
        self.assertEqual(self.targets(pid)["instagram"]["status"], dbm.PUBLISHED)


class EditTests(PlatformTestCase):
    def _edit(self, pid, **extra):
        p = self.post(pid)
        when = dbm.parse_iso(p["publish_at"]).astimezone(TZ)
        data = {"csrf": self.csrf, "client_id": "1", "date": when.strftime("%Y-%m-%d"),
                "time": when.strftime("%H:%M"), "text": "Texto novo", "action": "schedule",
                "net_facebook": "1", "net_instagram": "1"}
        data.update(extra)
        return self.c.post(f"/posts/{pid}", data=data, content_type="multipart/form-data")

    def test_editing_native_post_cancels_on_facebook_first(self):
        pid = self.create_post()
        self.publisher.run_once()
        remote = self.targets(pid)["facebook"]["remote_id"]
        self._edit(pid)
        self.assertEqual(self.unscheduled, [remote])
        self.assertEqual(self.targets(pid)["facebook"]["status"], dbm.PENDING)
        self.assertEqual(self.post(pid)["text"], "Texto novo")
        self.publisher.run_once()  # reagenda com o texto novo
        self.assertEqual(self.targets(pid)["facebook"]["status"], dbm.NATIVE_SCHEDULED)

    def test_edit_blocked_if_facebook_cancel_fails(self):
        pid = self.create_post()
        self.publisher.run_once()
        self.unschedule_error = GraphError({"message": "sem permissão"})
        self._edit(pid)
        self.assertEqual(self.post(pid)["text"], "Olá")
        self.assertEqual(self.targets(pid)["facebook"]["status"], dbm.NATIVE_SCHEDULED)

    def test_published_post_is_locked(self):
        pid = self.create_post(delta=timedelta(minutes=10), nets=("instagram",))
        self.publisher.run_once(now=dbm.utcnow() + timedelta(minutes=11))
        self._edit(pid)
        self.assertEqual(self.post(pid)["text"], "Olá")
        self.assertIn("não pode mais ser editado", self.c.get(f"/posts/{pid}").text)

    def test_delete_cancels_native_schedule(self):
        pid = self.create_post()
        self.publisher.run_once()
        self.c.post(f"/posts/{pid}/excluir", data={"csrf": self.csrf})
        self.assertEqual(len(self.unscheduled), 1)
        with self.db.connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM posts WHERE id=?", (pid,)).fetchone())

    def test_unschedule_to_draft_and_duplicate(self):
        pid = self.create_post()
        self.publisher.run_once()
        self.c.post(f"/posts/{pid}/rascunho", data={"csrf": self.csrf})
        self.assertEqual(self.post(pid)["status"], "draft")
        self.assertEqual(len(self.unscheduled), 1)
        r = self.c.post(f"/posts/{pid}/duplicar", data={"csrf": self.csrf})
        new_id = int(r.headers["Location"].rstrip("/").split("/")[-1])
        self.assertEqual(self.post(new_id)["status"], "draft")
        self.assertEqual(set(self.targets(new_id)), {"facebook", "instagram"})


class ClientAndImportTests(PlatformTestCase):
    def test_meta_lookup_fills_client(self):
        self.c.post("/clientes/1/buscar-meta", data={"csrf": self.csrf, "lookup_page_id": "99", "user_token": "U"})
        with self.db.connect() as conn:
            c = conn.execute("SELECT * FROM clients WHERE id=1").fetchone()
        self.assertEqual((c["fb_page_id"], c["fb_page_token"], c["ig_user_id"]), ("99", "PAGE_TOKEN", "1784"))

    def test_blank_token_keeps_saved_one(self):
        self.c.post("/clientes/1", data={"csrf": self.csrf, "name": "Brumar 2", "color": "#000000", "active": "1",
                                         "fb_page_id": "1", "fb_page_token": "", "ig_user_id": "2"})
        with self.db.connect() as conn:
            c = conn.execute("SELECT * FROM clients WHERE id=1").fetchone()
        self.assertEqual((c["name"], c["fb_page_token"]), ("Brumar 2", "T"))

    def _import(self, csv_text, images=("bolo.png",), schedule="1"):
        data = {"csrf": self.csrf, "client_id": "1", "schedule": schedule,
                "agenda": (io.BytesIO(csv_text.encode("utf-8")), "agenda.csv"),
                "images": [(io.BytesIO(PNG), name) for name in images]}
        return self.c.post("/importar", data=data, content_type="multipart/form-data")

    def test_import_creates_posts_and_skips_duplicates(self):
        when = self._when(timedelta(days=3)).strftime("%d/%m/%Y %H:%M")
        past = self._when(-timedelta(days=3)).strftime("%d/%m/%Y %H:%M")
        csv_text = ("id;publish_at;platforms;text;images\n"
                    f"a;{when};facebook, instagram;Bolo;bolo.png\n"
                    f"b;{when};linkedin;Sem credencial;\n"
                    f"c;{past};facebook;Antigo;\n"
                    f"d;{when};instagram;Sem imagem;\n")
        r = self._import(csv_text)
        self.assertIn("1</b> post(s) criado", r.text)
        self.assertIn("não tem credenciais de linkedin", r.text)
        self.assertIn("já passou", r.text)
        self.assertIn("precisa de", r.text)
        with self.db.connect() as conn:
            post = conn.execute("SELECT * FROM posts WHERE external_id='a'").fetchone()
            self.assertEqual(post["status"], "scheduled")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM post_media WHERE post_id=?", (post["id"],)).fetchone()[0], 1)
        r = self._import(csv_text)
        self.assertIn("já tinham sido importados", r.text)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 1)

    def test_import_as_draft(self):
        when = self._when(timedelta(days=3)).strftime("%d/%m/%Y %H:%M")
        self._import(f"id;publish_at;platforms;text\nx;{when};facebook;Oi\n", images=(), schedule="0")
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT status FROM posts").fetchone()[0], "draft")


class TeamTests(PlatformTestCase):
    def test_add_user_and_change_password(self):
        self.c.post("/equipe", data={"csrf": self.csrf, "form": "add", "name": "Ana", "email": "ana@x.com",
                                     "password": "abcdefgh"})
        self.c.post("/equipe", data={"csrf": self.csrf, "form": "password", "current": "12345678",
                                     "new": "novasenha1"})
        for email, password in (("ana@x.com", "abcdefgh"), ("g@x.com", "novasenha1")):
            anon = self.app.test_client()
            tok = self._csrf(anon.get("/entrar").text)
            r = anon.post("/entrar", data={"csrf": tok, "email": email, "password": password})
            self.assertEqual(r.status_code, 302, email)


if __name__ == "__main__":
    unittest.main()
