"""Prove della versione 31: Facebook e Instagram collegati davvero. L'agente prepara, un amministratore approva, il post esce.

Meta è finto (un piccolo server locale che imita la Graph API quanto basta): si controlla che cosa gli arriva, con quale accesso,
e soprattutto che cosa NON gli arriva prima dell'approvazione. Gli accessi delle pagine non devono mai uscire dal server."""
import hashlib
import hmac
import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from base import PW, Base, serve
from server import auth, config, db, ops, social

APP, SECRET = "123456789012345", "segreto-dell-applicazione"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 200 + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89" + b"\x00" * 100
META = {}


def reset():
    META.clear()
    META.update({"calls": [], "pages": [{"id": "111", "name": "Officina Rossi", "access_token": "ACCESSO-PAGINA-111", "tasks": ["CREATE_CONTENT", "MANAGE"],
                                         "instagram_business_account": {"id": "9001", "username": "officinarossi"}}],
                 "dead": set(), "container": "FINISHED", "fetched": [], "revoked": [], "deny": None, "codes": {"codice-buono"}})


class FakeMeta(BaseHTTPRequestHandler):
    """Imita la Graph API: scambio del codice, elenco delle pagine, post, foto, Instagram in due passaggi, revoca."""

    def log_message(self, *a):
        pass

    def _out(self, status, obj):
        out = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _bad(self, code, message, status=400):
        self._out(status, {"error": {"message": message, "type": "OAuthException", "code": code}})

    def _handle(self, method):
        parts = urllib.parse.urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
        fields = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        fields.update({k: v[0] for k, v in urllib.parse.parse_qs(raw).items()})
        token = (self.headers.get("Authorization") or "")[7:]
        version, _, path = parts.path.lstrip("/").partition("/")
        META["calls"].append({"method": method, "version": version, "path": path, "fields": dict(fields), "token": token, "query": parts.query})
        if path == "oauth/access_token":
            if fields.get("client_id") != APP or fields.get("client_secret") != SECRET:
                return self._bad(101, "Error validating application.")
            if fields.get("grant_type") == "fb_exchange_token":
                return self._out(200, {"access_token": "ACCESSO-LUNGO-UTENTE", "token_type": "bearer", "expires_in": 5184000}) if fields.get("fb_exchange_token") == "ACCESSO-BREVE" \
                    else self._bad(190, "Invalid token.")
            if fields.get("code") not in META["codes"] or not fields.get("redirect_uri", "").endswith("/api/social/meta/callback"):
                return self._bad(100, "This authorization code has been used.")
            return self._out(200, {"access_token": "ACCESSO-BREVE", "token_type": "bearer", "expires_in": 3600})
        if path == APP and token == "%s|%s" % (APP, SECRET):
            return self._out(200, {"name": "Alvea Prova", "id": APP})
        if not token or token in META["dead"]:
            return self._bad(190, "Error validating access token: The session has been invalidated because the user changed their password.", 401)
        if fields.get("appsecret_proof") != hmac.new(SECRET.encode(), token.encode(), hashlib.sha256).hexdigest():
            return self._bad(100, "Invalid appsecret_proof provided in the API argument")
        if META["deny"]:
            return self._bad(META["deny"], "(#200) Requires pages_manage_posts permission", 403)
        if path == "me/accounts" and token == "ACCESSO-LUNGO-UTENTE":
            return self._out(200, {"data": META["pages"], "paging": {"cursors": {"after": "x"}}})
        if path == "me" and token == "ACCESSO-LUNGO-UTENTE":
            return self._out(200, {"name": "Mario Rossi", "id": "777"})
        if path == "me/permissions" and method == "DELETE":
            META["revoked"].append(token)
            return self._out(200, {"success": True})
        page = next((p for p in META["pages"] if p["access_token"] == token), None)
        if token == "ACCESSO-LUNGO-UTENTE" and (path.startswith("9001/") or path == "contenitore-1"):  # Instagram con l'accesso della persona
            page = META["pages"][0]
        elif page and META.get("ig_user_only") and (path.startswith("9001/") or path == "contenitore-1"):
            return self._bad(10, "(#10) Application does not have permission for this action", 403)
        if not page:
            return self._bad(190, "Invalid OAuth access token.", 401)
        ig = (page.get("instagram_business_account") or {}).get("id")
        if method == "POST" and path == page["id"] + "/feed":
            return self._out(200, {"id": page["id"] + "_5001"})
        if method == "POST" and path == page["id"] + "/photos":
            self._fetch(fields.get("url"))
            return self._out(200, {"id": "6001", "post_id": page["id"] + "_6001"})
        if method == "POST" and ig and path == ig + "/media":
            self._fetch(fields.get("image_url"))
            return self._out(200, {"id": "contenitore-1"})
        if method == "GET" and path == "contenitore-1":
            return self._out(200, {"status_code": META["container"], "id": "contenitore-1"})
        if method == "POST" and ig and path == ig + "/media_publish":
            return self._out(200, {"id": "7001"}) if fields.get("creation_id") == "contenitore-1" else self._bad(100, "Invalid parameter")
        self._bad(100, "Unsupported request: %s %s" % (method, path), 404)

    def _fetch(self, url):
        """Come Meta: scarica l'immagine da sé, senza nessun accesso, dall'indirizzo che gli abbiamo dato."""
        import urllib.request
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                META["fetched"].append((url, r.status, r.read()))
        except Exception as e:
            META["fetched"].append((url, getattr(e, "code", 0), b""))

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")


class Social(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.meta = ThreadingHTTPServer(("127.0.0.1", 0), FakeMeta)
        cls.meta_url = serve(cls.meta)
        cls.env = {"META_GRAPH_BASE": cls.meta_url, "META_DIALOG_BASE": cls.meta_url, "META_POLL_SECONDS": "0", "SFB_ALLOW_HTTP_MEDIA": "1",
                   "META_APP_ID": APP, "META_APP_SECRET": SECRET}
        os.environ.update(cls.env)
        con = db.connect()
        if not con.execute("SELECT 1 FROM users WHERE email='admin@social.it'").fetchone():
            tid = ops.create_tenant(con, "Officina Social", "completo", "admin@social.it", "Admin social", PW)
            ops.create_user(con, tid, "operatore@social.it", "Operatore social", "member", PW)
            ops.create_tenant(con, "Altra Azienda", "completo", "admin@altra.it", "Admin altra", PW)
        con.close()

    @classmethod
    def tearDownClass(cls):
        for k in cls.env:
            os.environ.pop(k, None)
        cls.meta.shutdown()
        cls.meta.server_close()
        super().tearDownClass()

    def setUp(self):
        reset()
        os.environ.update(self.env)
        self.addCleanup(auth.reset_fails)
        self.admin, self.member, self.other = self.login("admin@social.it"), self.login("operatore@social.it"), self.login("admin@altra.it")
        for token in (self.admin, self.other):
            self.call("DELETE", "/api/social/meta", token=token)
        reset()

    def connect(self, token=None, code="codice-buono"):
        """Il giro completo del consenso, come lo fa un browser. Ritorna l'esito scritto nell'indirizzo di ritorno."""
        status, headers, out = self.raw("POST", "/api/social/meta/start", {}, token or self.admin)
        self.assertEqual(status, 200, out)
        cookie = headers["Set-Cookie"].split(";")[0]
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(out["url"]).query)["state"][0]
        status, headers, _ = self.raw("GET", "/api/social/meta/callback?state=%s&code=%s" % (state, code), cookie=cookie)
        self.assertEqual(status, 302)
        return headers["Location"]

    def photo(self, data=JPEG, name="auto.jpg", token=None):
        status, out = self.upload(token or self.admin, name, data)
        self.assertEqual(status, 200, out)
        return (out.get("asset") or out)["id"]

    def posts(self, suffix):
        return [c for c in META["calls"] if c["method"] == "POST" and c["path"].endswith(suffix)]

    # ---------- collegamento ----------

    def test_senza_applicazione_meta_il_messaggio_dice_dove_scriverla(self):
        os.environ.pop("META_APP_ID")
        status, out = self.call("POST", "/api/social/meta/start", {}, self.admin)
        self.assertEqual(status, 400)
        self.assertIn("gruppo «Social»", out["error"])
        self.assertNotIn(".env", out["error"])
        state = self.call("GET", "/api/social", token=self.admin)[1]
        self.assertEqual((state["configured"], state["connected"]), (False, False))
        self.assertEqual(self.call("GET", "/api/me", token=self.admin)[1]["agent_status"]["facebook"], "Solo bozze")

    def test_il_consenso_parte_con_i_permessi_giusti_e_torna_solo_nello_stesso_browser(self):
        status, headers, out = self.raw("POST", "/api/social/meta/start", {}, self.admin)
        url = urllib.parse.urlsplit(out["url"])
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        self.assertTrue(out["url"].startswith(self.meta_url + "/v26.0/dialog/oauth?"), out["url"])
        self.assertEqual(q["client_id"], APP)
        self.assertEqual(q["redirect_uri"], self.base + "/api/social/meta/callback")
        self.assertEqual(set(q["scope"].split(",")), {"pages_show_list", "pages_read_engagement", "pages_manage_posts", "instagram_basic", "instagram_content_publish"})
        self.assertNotIn(SECRET, out["url"])
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("Path=/api/social", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";")[0]
        # un altro browser (nessun cookie, o un cookie diverso) non può concludere il collegamento, e lo state si consuma
        self.assertEqual(self.raw("GET", "/api/social/meta/callback?state=%s&code=codice-buono" % q["state"])[1]["Location"], "/#social-browser")
        self.assertEqual(self.raw("GET", "/api/social/meta/callback?state=%s&code=codice-buono" % q["state"], cookie=cookie)[1]["Location"], "/#social-stato")
        self.assertFalse(self.call("GET", "/api/social", token=self.admin)[1]["connected"])
        self.assertEqual(self.raw("GET", "/api/social/meta/callback?state=inventato&code=codice-buono", cookie=cookie)[1]["Location"], "/#social-stato")
        self.assertEqual(self.connect(code="codice-sbagliato"), "/#social-scambio")
        status, headers, out = self.raw("POST", "/api/social/meta/start", {}, self.admin)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(out["url"]).query)["state"][0]
        self.assertEqual(self.raw("GET", "/api/social/meta/callback?state=%s&error=access_denied" % state, cookie=headers["Set-Cookie"].split(";")[0])[1]["Location"], "/#social-negato")

    def test_uno_state_di_google_non_vale_per_facebook_e_viceversa(self):
        status, headers, out = self.raw("POST", "/api/google/start", {"services": ["calendario"]}, self.admin)
        self.assertEqual(status, 200, out)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(out["url"]).query)["state"][0]
        cookie = headers["Set-Cookie"].split(";")[0].replace("sfb_google", "sfb_social")
        self.assertEqual(self.raw("GET", "/api/social/meta/callback?state=%s&code=codice-buono" % state, cookie=cookie)[1]["Location"], "/#social-stato")
        status, headers, out = self.raw("POST", "/api/social/meta/start", {}, self.admin)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(out["url"]).query)["state"][0]
        cookie = headers["Set-Cookie"].split(";")[0].replace("sfb_social", "sfb_google")
        self.assertNotEqual(self.raw("GET", "/api/google/callback?state=%s&code=codice-buono" % state, cookie=cookie)[1]["Location"], "/#google-ok")
        self.assertFalse(self.call("GET", "/api/google", token=self.admin)[1]["connected"])

    def test_collegato_gli_accessi_non_escono_mai_dal_server(self):
        self.assertEqual(self.connect(), "/#social-ok")
        state = self.call("GET", "/api/social", token=self.admin)[1]
        self.assertEqual((state["connected"], state["page_id"], state["page_name"], state["instagram"], state["user_name"]), (True, "111", "Officina Rossi", "officinarossi", "Mario Rossi"))
        status = self.call("GET", "/api/me", token=self.admin)[1]["agent_status"]
        self.assertEqual((status["facebook"], status["instagram"]), ("Collegato", "Collegato"))
        seen = json.dumps([self.call("GET", p, token=self.admin)[1] for p in ("/api/social", "/api/me", "/api/connectors", "/api/audit", "/api/summary", "/api/news")])
        for secret in ("ACCESSO-PAGINA-111", "ACCESSO-LUNGO-UTENTE", "ACCESSO-BREVE", SECRET):
            self.assertNotIn(secret, seen, "un accesso è uscito in una risposta")
        for call in META["calls"]:
            if call["path"] != "oauth/access_token":
                self.assertNotIn("ACCESSO", call["query"], "l'accesso va nell'intestazione, non nell'indirizzo")
                self.assertNotIn("access_token", call["fields"])
        con = db.connect()
        try:
            stored = con.execute("SELECT * FROM connectors WHERE name='meta'").fetchone()
            self.assertIsNotNone(stored)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM oauth_states WHERE scopes='meta'").fetchone()[0], 0, "lo state usato non resta")
        finally:
            con.close()
        # l'altra azienda non vede niente e non può usare la pagina
        self.assertFalse(self.call("GET", "/api/social", token=self.other)[1]["connected"])
        self.assertEqual(self.call("POST", "/api/social/meta/page", {"page_id": "111"}, self.other)[0], 400)
        # chi non è amministratore non collega, non sceglie e non scollega
        for method, path, body in (("GET", "/api/social", None), ("POST", "/api/social/meta/start", {}), ("POST", "/api/social/meta/page", {"page_id": "111"}), ("DELETE", "/api/social/meta", None)):
            self.assertEqual(self.call(method, path, body, self.member)[0], 403, path)
            self.assertEqual(self.call(method, path, body)[0], 401, path)
        self.assertTrue(self.call("GET", "/api/social", token=self.admin)[1]["connected"])

    def test_con_piu_pagine_la_sceglie_l_amministratore(self):
        META["pages"].append({"id": "222", "name": "Carrozzeria Bianchi", "access_token": "ACCESSO-PAGINA-222", "tasks": ["CREATE_CONTENT"]})
        META["pages"].append({"id": "333", "name": "Pagina solo in lettura", "access_token": "ACCESSO-PAGINA-333", "tasks": ["ANALYZE"]})
        self.assertEqual(self.connect(), "/#social-ok")
        state = self.call("GET", "/api/social", token=self.admin)[1]
        self.assertEqual([p["id"] for p in state["pages"]], ["111", "222"], "una pagina su cui non si può pubblicare non viene proposta")
        self.assertEqual(state["page_id"], "")
        self.assertEqual(self.call("GET", "/api/me", token=self.admin)[1]["agent_status"]["facebook"], "Solo bozze")
        status, out = self.chat(self.admin, "pubblica su facebook: siamo aperti", agent_id="facebook")
        self.assertEqual(out["events"][0]["status"], "errore", out)
        self.assertEqual(self.call("POST", "/api/social/meta/page", {"page_id": "333"}, self.admin)[0], 400)
        self.assertEqual(self.call("POST", "/api/social/meta/page", {"page_id": "222"}, self.admin)[1]["page_name"], "Carrozzeria Bianchi")
        status = self.call("GET", "/api/me", token=self.admin)[1]["agent_status"]
        self.assertEqual((status["facebook"], status["instagram"]), ("Collegato", "Solo bozze"), "questa pagina non ha un profilo Instagram")
        out = self.chat(self.admin, "pubblica su instagram l'immagine %d: nuova vetrina" % self.photo(), agent_id="instagram")[1]
        self.assertEqual(out["events"][0]["status"], "errore")
        self.assertEqual(self.posts("/media"), [])

    def test_senza_pagine_o_senza_cifratura_non_si_collega(self):
        META["pages"] = []
        self.assertEqual(self.connect(), "/#social-pagine")
        self.assertFalse(self.call("GET", "/api/social", token=self.admin)[1]["connected"])
        os.environ["SFB_ALLOW_PLAINTEXT_TOKENS"] = "0"
        self.addCleanup(lambda: os.environ.update({"SFB_ALLOW_PLAINTEXT_TOKENS": "1"}))
        from server import connectors
        if not connectors.encryption_active():
            status, out = self.call("POST", "/api/social/meta/start", {}, self.admin)
            self.assertEqual(status, 400)
            self.assertIn("cifrati", out["error"])

    # ---------- pubblicazione ----------

    def test_un_post_su_facebook_esce_solo_dopo_l_approvazione(self):
        self.connect()
        before = len(META["calls"])
        status, out = self.chat(self.member, "pubblica su facebook: Sabato porte aperte, vi aspettiamo #officina", agent_id="facebook")
        self.assertEqual(status, 200, out)
        event = out["events"][0]
        self.assertEqual((event["tool"], event["status"]), ("facebook_pubblica_post", "in attesa di approvazione"))
        self.assertEqual(len(META["calls"]), before, "prima dell'approvazione a Facebook non deve arrivare niente")
        mine = [a for a in self.call("GET", "/api/approvals", token=self.admin)[1]["approvals"] if a["id"] == event["approval_id"]][0]
        self.assertEqual(mine["summary"], "Pubblicare sulla pagina Facebook «Officina Rossi»: Sabato porte aperte, vi aspettiamo #officina")
        self.assertEqual(self.call("POST", "/api/approvals/%d/approve" % event["approval_id"], {}, self.member)[0], 403)
        self.assertEqual(self.call("POST", "/api/approvals/%d/approve" % event["approval_id"], {}, self.other)[0], 404)
        self.assertEqual(len(META["calls"]), before)
        status, done = self.call("POST", "/api/approvals/%d/approve" % event["approval_id"], {}, self.admin)
        self.assertEqual((status, done["status"]), (200, "executed"), done)
        self.assertEqual(done["result"], "Post pubblicato sulla pagina Facebook «Officina Rossi».")
        sent = self.posts("/feed")
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["path"], sent[0]["token"], sent[0]["version"]), ("111/feed", "ACCESSO-PAGINA-111", "v26.0"))
        self.assertEqual(sent[0]["fields"]["message"], "Sabato porte aperte, vi aspettiamo #officina")
        self.assertEqual(sent[0]["fields"]["appsecret_proof"], hmac.new(SECRET.encode(), b"ACCESSO-PAGINA-111", hashlib.sha256).hexdigest())
        # approvare due volte non pubblica due volte; rifiutare non pubblica
        self.assertNotEqual(self.call("POST", "/api/approvals/%d/approve" % event["approval_id"], {}, self.admin)[0], 200)
        refused = self.chat(self.admin, "pubblica su facebook: da non pubblicare", agent_id="facebook")[1]["events"][0]["approval_id"]
        self.assertEqual(self.call("POST", "/api/approvals/%d/reject" % refused, {}, self.admin)[1]["status"], "rejected")
        self.assertEqual(len(self.posts("/feed")), 1)
        # in inglese il riassunto cambia lingua ma il testo del post resta identico
        import urllib.request
        req = urllib.request.Request(self.base + "/api/approvals", headers={"Authorization": "Bearer " + self.admin, "X-Lang": "en"})
        with urllib.request.urlopen(req, timeout=30) as r:
            english = [a for a in json.loads(r.read())["approvals"] if a["id"] == event["approval_id"]][0]
        self.assertEqual(english["summary"], "Publish on the Facebook page «Officina Rossi»: Sabato porte aperte, vi aspettiamo #officina")
        self.assertEqual(english["result"], "Post published on the Facebook page «Officina Rossi».")

    def test_chi_approva_legge_tutto_il_testo_che_partira(self):
        """Un testo lungo non può nascondere qualcosa dopo la parte mostrata: o si vede tutto, o la richiesta non nasce."""
        self.connect()
        long_text = "Prima riga innocua. " + "a" * 2900 + " ULTIMA RIGA CHE DEVE VEDERSI"
        event = self.chat(self.admin, "pubblica su facebook: " + long_text, agent_id="facebook")[1]["events"][0]
        mine = [a for a in self.call("GET", "/api/approvals", token=self.admin)[1]["approvals"] if a["id"] == event["approval_id"]][0]
        self.assertTrue(mine["summary"].endswith("ULTIMA RIGA CHE DEVE VEDERSI"), mine["summary"][-80:])
        self.call("PUT", "/api/connectors/telegram", {"bot_token": "111:AAA", "default_chat_id": "42"}, self.admin)
        event = self.chat(self.admin, "manda su telegram: " + long_text)[1]["events"][0]
        mine = [a for a in self.call("GET", "/api/approvals", token=self.admin)[1]["approvals"] if a["id"] == event["approval_id"]][0]
        self.assertTrue(mine["summary"].endswith("ULTIMA RIGA CHE DEVE VEDERSI"), "valeva anche per Telegram, email e WhatsApp: prima si vedevano solo i primi 300 caratteri")
        from server import agents, tools
        con = db.connect()
        try:
            tenant = dict(con.execute("SELECT * FROM tenants WHERE name='Officina Social'").fetchone())
            user = dict(con.execute("SELECT * FROM users WHERE email='admin@social.it'").fetchone())
            waiting = con.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
            events = []
            said = agents._run_tool(tools.Ctx(con, tenant, user), {"email"}, {"name": "email_invia", "input": {"a": "cliente@esempio.it", "oggetto": "Offerta", "testo": "b" * 9000}}, events)
            self.assertIn("troppo lungo per un'azione da approvare", said)
            self.assertEqual((events[0]["status"], con.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]), ("errore", waiting))
        finally:
            con.close()

    def test_instagram_che_vuole_l_accesso_della_persona(self):
        """La documentazione di Meta chiede l'accesso della persona; di solito basta quello della pagina. Se Instagram rifiuta il primo, si usa il secondo."""
        self.connect()
        META["ig_user_only"] = True
        pending = self.chat(self.admin, "pubblica su instagram l'immagine %d: con l'accesso della persona" % self.photo(), agent_id="instagram")[1]["events"][0]["approval_id"]
        done = self.call("POST", "/api/approvals/%d/approve" % pending, {}, self.admin)[1]
        self.assertEqual(done["status"], "executed", done)
        self.assertEqual(self.posts("9001/media_publish")[-1]["token"], "ACCESSO-LUNGO-UTENTE")
        self.assertEqual(self.call("GET", "/api/social", token=self.admin)[1]["broken"], "", "il rifiuto del primo accesso non rompe il collegamento")

    def test_si_pubblica_solo_sulla_pagina_che_era_stata_approvata(self):
        META["pages"].append({"id": "222", "name": "Carrozzeria Bianchi", "access_token": "ACCESSO-PAGINA-222", "tasks": ["CREATE_CONTENT"]})
        self.connect()
        self.call("POST", "/api/social/meta/page", {"page_id": "111"}, self.admin)
        pending = self.chat(self.admin, "pubblica su facebook: offerta della settimana", agent_id="facebook")[1]["events"][0]["approval_id"]
        self.call("POST", "/api/social/meta/page", {"page_id": "222"}, self.admin)  # qualcuno cambia pagina tra la richiesta e l'approvazione
        status, done = self.call("POST", "/api/approvals/%d/approve" % pending, {}, self.admin)
        self.assertEqual(done["status"], "failed", done)
        self.assertIn("cambiata dopo la richiesta", done["result"])
        self.assertEqual(self.posts("/feed"), [], "niente sulla pagina sbagliata")
        # il modello non può decidere la pagina mettendola tra gli argomenti: la fissa il server
        con = db.connect()
        try:
            args = json.loads(con.execute("SELECT args FROM approvals WHERE id=?", (pending,)).fetchone()["args"])
        finally:
            con.close()
        self.assertEqual((args["_pagina"], args["_nome"]), ("111", "Officina Rossi"))

    def test_una_foto_su_instagram_meta_la_scarica_da_un_indirizzo_a_tempo(self):
        self.connect()
        photo = self.photo()
        out = self.chat(self.admin, "pubblica su instagram l'immagine %d: La nuova vetrina #officina #firenze" % photo, agent_id="instagram")[1]
        event = out["events"][0]
        self.assertEqual((event["tool"], event["status"]), ("instagram_pubblica_post", "in attesa di approvazione"), out)
        self.assertEqual(META["fetched"], [], "prima dell'approvazione nessuno riceve l'indirizzo dell'immagine")
        mine = [a for a in self.call("GET", "/api/approvals", token=self.admin)[1]["approvals"] if a["id"] == event["approval_id"]][0]
        self.assertEqual(mine["summary"], "Pubblicare sul profilo Instagram @officinarossi con l'immagine n. %d (auto.jpg): La nuova vetrina #officina #firenze" % photo)
        done = self.call("POST", "/api/approvals/%d/approve" % event["approval_id"], {}, self.admin)[1]
        self.assertEqual((done["status"], done["result"]), ("executed", "Post pubblicato sul profilo Instagram @officinarossi."), done)
        box, publish = self.posts("9001/media")[0], self.posts("9001/media_publish")[0]
        self.assertEqual((box["token"], box["fields"]["caption"]), ("ACCESSO-PAGINA-111", "La nuova vetrina #officina #firenze"))
        self.assertEqual(publish["fields"]["creation_id"], "contenitore-1")
        url, status, body = META["fetched"][0]
        self.assertTrue(url.startswith(self.base + "/api/files/%d/content?e=" % photo), url)
        self.assertEqual((status, body), (200, JPEG), "Meta deve poter scaricare proprio quel file, senza nessun accesso")
        self.assertNotIn("Bearer", url)
        # l'indirizzo vale solo per quel file: cambiando il numero la firma non torna
        other = self.photo(JPEG[:-2] + b"\x01\x02\xff\xd9", "altra.jpg")
        self.assertNotEqual(other, photo)
        self.assertEqual(self.fetch(url.replace(self.base, "").replace("/files/%d/" % photo, "/files/%d/" % other))[0], 403)
        # anche Facebook con una foto
        pending = self.chat(self.admin, "pubblica su facebook con immagine %d: Guardate qui" % photo, agent_id="facebook")[1]["events"][0]["approval_id"]
        done = self.call("POST", "/api/approvals/%d/approve" % pending, {}, self.admin)[1]
        self.assertEqual(done["status"], "executed", done)
        self.assertEqual(self.posts("111/photos")[0]["fields"]["caption"], "Guardate qui")
        self.assertEqual(len(META["fetched"]), 2)

    def test_quello_che_instagram_non_accetta_si_ferma_prima_dell_approvazione(self):
        self.connect()
        jpeg, png, foreign = self.photo(), self.photo(PNG, "logo.png"), self.photo(JPEG[:-2] + b"\x07\xff\xd9", "altrui.jpg", token=self.other)
        waiting = len(self.call("GET", "/api/approvals", token=self.admin)[1]["approvals"])
        for message, why in (("pubblica su instagram: solo testo senza foto", "serve un'immagine"),
                             ("pubblica su instagram l'immagine %d: un png" % png, "solo immagini JPEG"),
                             ("pubblica su instagram l'immagine %d: la foto di un'altra azienda" % foreign, "non è un'immagine dell'Archivio Media di questa azienda"),
                             ("pubblica su instagram l'immagine 999999: non esiste", "non è un'immagine"),
                             ("pubblica su instagram l'immagine %d: %s" % (jpeg, "x" * 2300), "troppo lungo"),
                             ("pubblica su instagram l'immagine %d: %s" % (jpeg, " ".join("#tag%d" % i for i in range(31))), "30 hashtag")):
            out = self.chat(self.admin, message, agent_id="instagram")[1]
            self.assertEqual(out["events"][0]["status"], "errore", message[:60])
            self.assertIn(why, out["reply"], message[:60])
        self.assertEqual(len(self.call("GET", "/api/approvals", token=self.admin)[1]["approvals"]), waiting, "nessuna richiesta da approvare per cose che non possono partire")
        self.assertEqual(len(META["fetched"]) + len(self.posts("/media")), 0)
        from server import tools
        con = db.connect()
        try:
            tenant = dict(con.execute("SELECT * FROM tenants WHERE name='Officina Social'").fetchone())
            ctx = tools.Ctx(con, tenant, {"id": 1})
            with self.assertRaises(tools.ToolError) as e:
                tools.BY_NAME["facebook_pubblica_post"]["bind"](ctx, {"testo": "y" * 64000})
            self.assertIn("troppo lungo per Facebook", str(e.exception))
            bound = tools.BY_NAME["facebook_pubblica_post"]["bind"](ctx, {"testo": "va bene", "_pagina": "999", "_nome": "Pagina di un altro"})
            self.assertEqual((bound["_pagina"], bound["_nome"]), ("111", "Officina Rossi"), "quello che il modello scrive al posto della pagina viene sovrascritto")
        finally:
            con.close()

    def test_se_instagram_non_riesce_con_l_immagine_non_si_pubblica(self):
        self.connect()
        for state, why in (("ERROR", "non è riuscito a usare l'immagine"), ("IN_PROGRESS", "sta ancora preparando")):
            META["container"] = state
            pending = self.chat(self.admin, "pubblica su instagram l'immagine %d: prova" % self.photo(), agent_id="instagram")[1]["events"][0]["approval_id"]
            done = self.call("POST", "/api/approvals/%d/approve" % pending, {}, self.admin)[1]
            self.assertEqual(done["status"], "failed", done)
            self.assertIn(why, done["result"])
        self.assertEqual(self.posts("/media_publish"), [])
        self.assertFalse(self.call("GET", "/api/social", token=self.admin)[1]["broken"], "un'immagine rifiutata non è un collegamento rotto")

    def test_accesso_revocato_il_collegamento_risulta_da_rifare(self):
        self.connect()
        pending = self.chat(self.admin, "pubblica su facebook: dopo la revoca", agent_id="facebook")[1]["events"][0]["approval_id"]
        META["dead"].add("ACCESSO-PAGINA-111")  # la persona ha cambiato password o ha tolto l'applicazione da Facebook
        done = self.call("POST", "/api/approvals/%d/approve" % pending, {}, self.admin)[1]
        self.assertEqual(done["status"], "failed")
        self.assertIn("non è più valido", done["result"])
        state = self.call("GET", "/api/social", token=self.admin)[1]
        self.assertIn("ricollegarlo", state["broken"])
        self.assertEqual(self.call("GET", "/api/me", token=self.admin)[1]["agent_status"]["facebook"], "Solo bozze")
        out = self.chat(self.admin, "pubblica su facebook: ancora", agent_id="facebook")[1]
        self.assertEqual(out["events"][0]["status"], "errore", "con il collegamento rotto non si creano richieste che fallirebbero")
        META["dead"].clear()
        self.assertEqual(self.connect(), "/#social-ok")
        self.assertEqual(self.call("GET", "/api/social", token=self.admin)[1]["broken"], "")

    def test_permesso_non_ancora_approvato_da_meta_si_capisce_dal_messaggio(self):
        self.connect()
        pending = self.chat(self.admin, "pubblica su facebook: senza permesso", agent_id="facebook")[1]["events"][0]["approval_id"]
        META["deny"] = 200
        done = self.call("POST", "/api/approvals/%d/approve" % pending, {}, self.admin)[1]
        self.assertEqual(done["status"], "failed")
        self.assertIn("non ha dato il permesso di pubblicare", done["result"])
        self.assertIn("pages_manage_posts", done["result"])
        self.assertEqual(self.call("GET", "/api/social", token=self.admin)[1]["broken"], "", "un permesso mancante non è un accesso scaduto")

    def test_scollegare_toglie_i_permessi_anche_presso_facebook(self):
        self.connect()
        self.assertEqual(self.call("DELETE", "/api/social/meta", token=self.admin)[0], 200)
        self.assertEqual(META["revoked"], ["ACCESSO-LUNGO-UTENTE"])
        self.assertFalse(self.call("GET", "/api/social", token=self.admin)[1]["connected"])
        con = db.connect()
        try:
            self.assertIsNone(con.execute("SELECT 1 FROM connectors WHERE name='meta'").fetchone())
        finally:
            con.close()
        out = self.chat(self.admin, "pubblica su facebook: dopo lo scollegamento", agent_id="facebook")[1]
        self.assertEqual(out["events"][0]["status"], "errore")
        self.assertIn("non è collegato", out["reply"])

    def test_chi_non_ha_l_agente_nel_pacchetto_non_pubblica(self):
        start = self.login("admin@start.it")
        con = db.connect()
        try:
            tenant = dict(con.execute("SELECT * FROM tenants WHERE id=(SELECT tenant_id FROM users WHERE email='admin@start.it')").fetchone())
        finally:
            con.close()
        from server import catalog
        if "facebook" not in catalog.entitled_agents(tenant["package_id"]):
            status, out = self.chat(start, "pubblica su facebook: fuori pacchetto", agent_id="facebook")
            self.assertEqual(status, 403, out)

    # ---------- pannello del gestore ----------

    def test_dal_pannello_del_gestore(self):
        boss = self.login("gestore@test.it")
        before = dict(config.OVERRIDES)
        self.addCleanup(lambda: (config.OVERRIDES.clear(), config.OVERRIDES.update(before)))
        for values, ok in (({"META_APP_ID": "non-un-numero"}, False), ({"META_GRAPH_VERSION": "26"}, False), ({"META_GRAPH_VERSION": "v27.0", "META_APP_ID": APP}, True)):
            status, out = self.call("POST", "/api/admin/settings", {"values": values}, boss)
            self.assertEqual(status == 200, ok, (values, out))
        self.assertEqual(social.version(), "v27.0")
        shown = self.call("GET", "/api/admin/settings", token=boss)[1]
        self.assertEqual(shown["meta_redirect_uri"], self.base + "/api/social/meta/callback")
        fields = {f["key"]: f for f in shown["fields"]}
        self.assertEqual((fields["META_APP_ID"]["group"], fields["META_APP_SECRET"]["secret"], fields["META_APP_SECRET"]["value"]), ("Social", True, ""))
        self.assertTrue(self.raw("POST", "/api/social/meta/start", {}, self.admin)[2]["url"].startswith(self.meta_url + "/v27.0/dialog/oauth?"))
        ok, name = social.check()
        self.assertEqual((ok, name), (True, "Alvea Prova"))
        os.environ["META_APP_SECRET"] = "sbagliato"
        self.assertFalse(social.check()[0])


if __name__ == "__main__":
    import unittest
    unittest.main()
