"""Prove del gateway dei modelli (fase 1): registro nel database, alias, cambio di fornitore, fallire chiuso, consumi.

Ogni fornitore è un piccolo server HTTP finto su 127.0.0.1 (Fornitore, qui sotto): nessuna chiamata a fornitori veri.

Le «richieste di prima»: impronte() fa passare da llm.chat dodici richieste tipiche dei quattro modelli di sempre (Claude, Kimi, ChatGPT,
Locale; con e senza strumenti, chiavi della piattaforma e dell'azienda, demo, launcher) più cinque errori di configurazione, e ne calcola
l'impronta SHA-256 (percorso, intestazioni, corpo, risposta letta). RICHIESTE_DI_PRIMA sono le impronte ottenute con il codice di prima
del gateway (commit 25cad45). Per rifarle: copiare questo file in tests/ di quel commit e lanciare
    python3 -c "import sys, json; sys.path[:0] = ['tests']; import test_v25; print(json.dumps(test_v25.impronte(), indent=1))"
"""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from base import ROOT, Base
from server import config, db, llm

try:
    from cryptography.fernet import Fernet
    CRYPTO = True
except (KeyboardInterrupt, SystemExit):
    raise
except BaseException:  # alcune installazioni rotte di cryptography non alzano ImportError (pyo3 alza PanicException, che non è un'Exception)
    CRYPTO = False
NEEDS_CRYPTO = "serve il pacchetto cryptography, come su un server installato"

RICHIESTE_DI_PRIMA = {  # impronte di impronte() calcolate sul commit 25cad45, prima del gateway
    "claude semplice": "c0a1849a5ad3d440bd46247e42417cb2fac6c183a2bae2156773b327796116cd",
    "claude giro strumenti": "49a7beb6aed64a2b8dea45e50123761e0b898489ee7680a6ece26ac486c76249",
    "claude senza raw": "455628cd1278eaf4219bd2c76d2b90155516c7dc6ad60ae781ac03711962266d",
    "claude chiave azienda": "dc03aea46965e5f80319c766d90556a479d7a091bd6192be7f8be666132b95c0",
    "kimi ragionamento": "4aa0c7ea77053a4303fbfba45fc313458aa8e3b50c6b621cc78a2f7cb299b57d",
    "kimi senza raw": "2c24f8b64d09dffd5c2d7f7f7ea63b6955416098fa5ca71c02db8ece031c289c",
    "chatgpt chiave azienda": "8ad80521e109e0b7769f71e80ba7c2608fd381d6d088c512c5666d28fbc3a0e2",
    "locale ollama": "e8f4996376f6f425a0acf227cd125906544b5498459eb3d6df5a95edb4a9451a",
    "demo claude": "fc5ba397edbe3482fa2ae85daba40a7054aee22b7ba9720c41b6f2177d922826",
    "demo kimi": "2579277ddb1f830461cbe4c832e2f57f90f75b0e15a4f18fac1a07bcd1222922",
    "demo chatgpt senza nome": "70a5997e6c6502dc1fbd3cc7034533001ef3718c2357ef1619e0c7a9b1b39da3",
    "demo locale": "d9463fadcfc80b1957e8841288cb80c7ad9e4daf70732fde06de6cf20471345d",
    "claude senza chiave": "b7536ede10210fdd6aade4f723666f3f67d665850d7739d040baec194a182740",
    "claude senza chiave, solo chiavi proprie": "e69b470ff5c8c0972e87c58b15661636dfe199fe4aa6212d8fc6ed1203fe5124",
    "chatgpt senza nome": "7f19d08cc5b144353a4227b55b6c6fb04987987a4c0c9fd12cbd6e1de4cbccbf",
    "locale senza indirizzo": "e5ad7c0dd7993975581d829939ffa5cd2b3beafefe7f7ba6b388cf70e1766a51",
    "kimi senza chiave": "47283c3a45ecf32e4eec0442163dab21e6606ab02ac008b2ddbde9b7201d0f29",
    "locale dal computer dell'azienda": "9a179d296583d170080ff064e6a7e1803c242e33c2ee27c1361f043e9e2f6512",
}
SEGRETO = "sk-prova-segretissima-0123456789"


class Fornitore:
    """Un fornitore finto. Parla Messages di Anthropic e Chat Completions, annota ogni richiesta (percorso, intestazioni, corpo) e risponde
    come dice `plan`: 200, un codice d'errore, «cade» (chiude la connessione senza rispondere) o «lento» (risponde dopo 3 secondi).
    Nei messaggi d'errore ripete la chiave che ha ricevuto, come fanno certi servizi: serve a vedere che non resti da nessuna parte."""

    def __init__(self, name):
        self.name, self.plan, self.seen = name, [], []
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _out(self, status, obj):
                data = json.dumps(obj).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):  # chi chiedeva ha smesso di aspettare («lento»)
                    pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8"))
                headers = {k.lower(): v for k, v in self.headers.items()}
                me.seen.append({"path": self.path, "headers": headers, "body": body})
                step = me.plan.pop(0) if me.plan else 200
                if step == "cade":
                    self.close_connection = True
                    return
                if step == "lento":
                    time.sleep(3)
                    step = 200
                key = headers.get("x-api-key") or headers.get("authorization", "")[7:]
                if step != 200:
                    return self._out(step, {"error": {"message": "guasto %s da %s, chiave ricevuta %s" % (step, me.name, key)}})
                anthropic = self.path.endswith("/v1/messages")
                last = (body.get("messages") or [{}])[-1]
                content = last.get("content")
                after_tool = last.get("role") == "tool" or (isinstance(content, list) and content and content[0].get("type") == "tool_result")
                asks = isinstance(content, str) and "strumento" in content and body.get("tools") and not after_tool
                text = "risposta da %s" % me.name
                if anthropic:
                    blocks = [{"type": "tool_use", "id": "toolu_%s" % len(me.seen), "name": body["tools"][0]["name"], "input": {}}] if asks \
                        else [{"type": "text", "text": text}]
                    return self._out(200, {"role": "assistant", "content": blocks, "usage": {"input_tokens": 10, "output_tokens": 5}})
                msg = {"role": "assistant", "content": text}
                if asks:
                    msg = {"role": "assistant", "content": None, "reasoning_content": "ragiono da %s" % me.name, "tool_calls": [
                        {"id": "call_%s" % len(me.seen), "type": "function", "function": {"name": body["tools"][0]["function"]["name"], "arguments": "{}"}}]}
                self._out(200, {"choices": [{"index": 0, "message": msg}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()  # si chiude subito, senza il mezzo secondo
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# ---------- le richieste dei quattro modelli di sempre, uguali a prima ----------

_TOOL = [{"name": "crm_aggiungi_lead", "description": "Aggiunge un lead.", "schema": {"type": "object", "properties": {"nome": {"type": "string"}}, "required": ["nome"]}}]
_SYSTEM = "Sei un controllo. Rispondi breve."
_ANTH_RAW = [{"type": "text", "text": "Lo aggiungo."}, {"type": "tool_use", "id": "toolu_1", "name": "crm_aggiungi_lead", "input": {"nome": "Mario"}}]
_OAI_RAW = {"role": "assistant", "content": None, "reasoning_content": "penso", "tool_calls": [
    {"id": "call_1", "type": "function", "function": {"name": "crm_aggiungi_lead", "arguments": "{\"nome\": \"Mario\"}"}}]}
_HISTORY = [{"role": "user", "content": "ciao"}, {"role": "assistant", "content": "Ciao!"}, {"role": "user", "content": "di nuovo"}]
_NORAW = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "", "tool_calls": [{"id": "t9", "name": "crm_aggiungi_lead", "input": {"nome": "Z"}}]},
          {"role": "tool", "tool_call_id": "t9", "name": "crm_aggiungi_lead", "content": "fatto"}, {"role": "tool", "tool_call_id": "t10", "name": "crm_aggiungi_lead", "content": "fatto 2"}]


def _loop(raw):
    cid = "toolu_1" if isinstance(raw, list) else "call_1"
    return [{"role": "user", "content": "aggiungi lead Mario"},
            {"role": "assistant", "content": "Lo aggiungo.", "tool_calls": [{"id": cid, "name": "crm_aggiungi_lead", "input": {"nome": "Mario"}}], "raw": raw},
            {"role": "tool", "tool_call_id": cid, "name": "crm_aggiungi_lead", "content": "Lead aggiunto."}]


# nome, impostazioni (@ = indirizzo del fornitore finto), modello, messaggi, strumenti, chiavi dell'azienda, chiavi della piattaforma, demo
_SCENARIOS = [
    ("claude semplice", {"ANTHROPIC_API_KEY": "sk-ant-gestore", "ANTHROPIC_BASE_URL": "@"}, "claude", _HISTORY, [], None, True, False),
    ("claude giro strumenti", {"ANTHROPIC_API_KEY": "sk-ant-gestore", "ANTHROPIC_BASE_URL": "@", "SFB_MAX_TOKENS": "999"}, "claude", _loop(_ANTH_RAW), _TOOL, None, True, False),
    ("claude senza raw", {"ANTHROPIC_API_KEY": "sk-ant-gestore", "ANTHROPIC_BASE_URL": "@", "CLAUDE_MODEL": "claude-altro"}, "claude", _NORAW, _TOOL, None, True, False),
    ("claude chiave azienda", {"ANTHROPIC_API_KEY": "sk-ant-gestore", "ANTHROPIC_BASE_URL": "@"}, "claude", _HISTORY, [], {"anthropic_api_key": "sk-ant-cliente"}, False, False),
    ("kimi ragionamento", {"MOONSHOT_API_KEY": "sk-kimi", "KIMI_BASE_URL": "@/v1", "KIMI_REASONING_EFFORT": "low"}, "kimi", _loop(_OAI_RAW), _TOOL, None, True, False),
    ("kimi senza raw", {"MOONSHOT_API_KEY": "sk-kimi", "KIMI_BASE_URL": "@/v1"}, "kimi", _NORAW, _TOOL, None, True, False),
    ("chatgpt chiave azienda", {"OPENAI_API_KEY": "sk-oai-gestore", "OPENAI_BASE_URL": "@/v1", "OPENAI_MODEL": "gpt-prova", "KIMI_REASONING_EFFORT": "max"},
     "chatgpt", _HISTORY, _TOOL, {"openai_api_key": "sk-oai-cliente"}, True, False),
    ("locale ollama", {"OLLAMA_BASE_URL": "@/v1", "OLLAMA_MODEL": "llama-prova"}, "locale", _HISTORY, _TOOL, None, True, False),
    ("demo claude", {"ANTHROPIC_API_KEY": "", "SFB_DEMO": "1"}, "claude", _HISTORY, _TOOL, None, True, True),
    ("demo kimi", {"SFB_DEMO": "1"}, "kimi", _loop(_OAI_RAW), _TOOL, None, True, True),
    ("demo chatgpt senza nome", {"SFB_DEMO": "1", "OPENAI_MODEL": ""}, "chatgpt", _HISTORY, [], None, True, True),
    ("demo locale", {"SFB_DEMO": "1"}, "locale", _HISTORY, [], None, False, True),
]
_ERRORS = [("claude senza chiave", {}, "claude", None, True), ("claude senza chiave, solo chiavi proprie", {"ANTHROPIC_API_KEY": "sk-ant-gestore"}, "claude", None, False),
           ("chatgpt senza nome", {"OPENAI_API_KEY": "sk-oai"}, "chatgpt", None, True), ("locale senza indirizzo", {}, "locale", None, True),
           ("kimi senza chiave", {}, "kimi", None, True)]
_HEADERS = ("content-type", "x-api-key", "anthropic-version", "authorization")


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def impronte():
    """Impronte delle richieste che llm.chat manda per i quattro modelli di sempre. Usa solo quello che c'era già prima del gateway
    (llm.chat con gli argomenti di allora, config.OVERRIDES, llm.DEMO_BASE): gira uguale sul codice di prima e su quello nuovo."""
    capture = Fornitore("cattura")
    saved, demo_base, demo = dict(config.OVERRIDES), llm.DEMO_BASE, os.environ.get("SFB_DEMO")
    os.environ["SFB_DEMO"] = "0"
    out = {}
    try:
        for name, conf, model, messages, tools, keys, platform, in_demo in _SCENARIOS:
            config.OVERRIDES.clear()
            config.OVERRIDES.update({k: v.replace("@", capture.url) for k, v in conf.items()})
            llm.DEMO_BASE = capture.url if in_demo else None
            before = len(capture.seen)
            res = llm.chat(model, _SYSTEM, messages, tools, keys, platform)
            sent = capture.seen[before:]
            out[name] = _digest({"richieste": [{"path": s["path"], "headers": {h: s["headers"].get(h) for h in _HEADERS}, "body": s["body"]} for s in sent],
                                 "testo": res["text"], "token": list(res["usage"])})
        llm.DEMO_BASE = None
        for name, conf, model, keys, platform in _ERRORS:
            config.OVERRIDES.clear()
            config.OVERRIDES.update(conf)
            try:
                llm.chat(model, _SYSTEM, _HISTORY, [], keys, platform)
                out[name] = "nessun errore"
            except llm.LLMError as e:
                out[name] = _digest(str(e))
        config.OVERRIDES.clear()
        got = []

        def post(url, headers, body):
            got.append({"url": url, "headers": headers, "body": body})
            return {"choices": [{"message": {"role": "assistant", "content": "dal computer"}}], "usage": {}}
        res = llm.chat("locale", _SYSTEM, _loop(_OAI_RAW), _TOOL, None, False, post)
        out["locale dal computer dell'azienda"] = _digest({"chiamate": got, "testo": res["text"]})
    finally:
        config.OVERRIDES.clear()
        config.OVERRIDES.update(saved)
        llm.DEMO_BASE = demo_base
        os.environ["SFB_DEMO"] = demo or "1"
        capture.close()
    return out


class Gateway(Base):
    def setUp(self):
        from server import registry
        self.gestore = self.login("gestore@test.it")
        self.pauses, self.saved = llm.PAUSES, dict(config.OVERRIDES)
        llm.PAUSES = (0.01, 0.01)  # i tentativi dentro un fornitore restano tre, con pause brevi: la prova non deve aspettare
        con = db.connect()
        self.builtin_rows = [dict(r) for r in con.execute("SELECT * FROM model_routes WHERE builtin<>''")]
        self.first_call = con.execute("SELECT COALESCE(MAX(id),0) FROM model_calls").fetchone()[0]
        con.close()
        self.assertEqual(sorted(r["alias"] for r in self.builtin_rows), sorted(registry.BUILTINS), "le quattro righe di sempre ci sono già")
        self.env = {k: os.environ.get(k) for k in ("SFB_DEMO", "SFB_SECRET_KEY", "SFB_ALLOW_PLAINTEXT_TOKENS", "SFB_LLM_TIMEOUT")}
        self.addCleanup(self.restore)

    def restore(self):
        """Il registro torna com'era: le prove dopo questa (test_v3 e seguenti) devono trovare solo le quattro righe di sempre."""
        llm.PAUSES = self.pauses
        config.OVERRIDES.clear()
        config.OVERRIDES.update(self.saved)
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        con = db.connect()
        con.execute("DELETE FROM model_routes WHERE builtin=''")
        for r in self.builtin_rows:
            con.execute("UPDATE model_routes SET provider=?, kind=?, unit=?, price_micro=?, price_out_micro=?, status=?, position=? WHERE id=?",
                        (r["provider"], r["kind"], r["unit"], r["price_micro"], r["price_out_micro"], r["status"], r["position"], r["id"]))
        con.close()

    # ---------- strumenti della prova ----------

    def provider(self, name):
        f = Fornitore(name)
        self.addCleanup(f.close)
        return f

    def route(self, token=None, **fields):
        return self.call("POST", "/api/admin/settings", {"model_route": fields}, token or self.gestore)

    def add(self, **fields):
        status, out = self.route(**fields)
        self.assertEqual(status, 200, out)
        return out["id"]

    def registry_view(self, token=None):
        status, out = self.call("GET", "/api/admin/settings", token=token or self.gestore)
        self.assertEqual(status, 200, out)
        return out["models"]

    def calls(self, **where):
        con = db.connect()
        rows = [dict(r) for r in con.execute("SELECT * FROM model_calls WHERE id>? ORDER BY id", (self.first_call,))]
        con.close()
        return [r for r in rows if all(r[k] == v for k, v in where.items())]

    def caller(self, tenant_id):
        con = db.connect()
        self.addCleanup(con.close)
        user = con.execute("SELECT id FROM users WHERE tenant_id=?", (tenant_id,)).fetchone()[0]
        return llm.Caller(con, tenant_id, user)

    def ask(self, alias, content="ciao", messages=None, tools=(), who=None, **kw):
        return llm.chat(alias, "s", messages or [{"role": "user", "content": content}], list(tools), who=who, **kw)

    # ---------- i quattro di sempre ----------

    def test_i_quattro_alias_di_sempre_mandano_le_stesse_richieste_di_prima(self):
        now = impronte()
        self.assertEqual(sorted(now), sorted(RICHIESTE_DI_PRIMA))
        self.assertEqual({k: v for k, v in now.items() if v != RICHIESTE_DI_PRIMA[k]}, {}, "richieste diverse da quelle del codice di prima")
        rows = self.calls(purpose="clienti", tenant_id=0)
        self.assertEqual(len([r for r in rows if r["outcome"] == "ok"]), 13, "ogni chiamata riuscita ha la sua riga nel registro delle chiamate")
        self.assertEqual({r["provider"] for r in rows if r["outcome"] == "ok"}, {"Anthropic", "Moonshot", "OpenAI", "Ollama"})
        self.assertEqual(sorted(r["alias"] for r in rows if r["outcome"] == "errore"), ["chatgpt", "claude", "claude", "kimi", "locale"])

    # ---------- registro: solo il gestore, chiave mai restituita, valori controllati ----------

    def test_registro_solo_del_gestore_con_la_chiave_che_non_esce_mai(self):
        admin, _ = self.new_tenant("Gateway Intruso", "completo")
        self.assertEqual(self.call("GET", "/api/admin/settings", token=admin)[0], 403)
        self.assertEqual(self.route(token=admin, alias="rubato", provider="X", base_url="https://x.esempio.it/v1", model="m")[0], 403)
        self.assertEqual(self.call("POST", "/api/admin/settings", {"model_route": {"alias": "rubato"}})[0], 401)
        f = self.provider("Uno")
        status, out = self.route(alias="chat-standard", provider="Fornitore Uno", adapter="openai", kind="testo", base_url=f.url + "/v1/", model="modello-uno",
                                 key=SEGRETO, price="2,5", price_out="10", status="attivo")
        self.assertEqual(status, 200, out)
        rid = out["id"]
        self.assertNotIn(SEGRETO, json.dumps(out))
        self.assertEqual((out["route"]["key_set"], out["route"]["base_url"], out["route"]["price"], out["route"]["price_out"], out["route"]["unit"]),
                         (True, f.url + "/v1", "2.5", "10", "token"), "indirizzo senza / finale, prezzi in euro, unità predefinita del testo")
        view = self.registry_view()
        self.assertNotIn(SEGRETO, json.dumps(view), "il pannello vede solo che la chiave c'è")
        mine = [r for r in view["routes"] if r["id"] == rid][0]
        self.assertEqual((mine["alias"], mine["provider"], mine["key_set"], mine["configured"], mine["source"]), ("chat-standard", "Fornitore Uno", True, True, "registro"))
        self.assertIn("chat-standard", [a["alias"] for a in view["aliases"]])
        status, out = self.route(id=rid, provider="Fornitore Uno bis", price="3")
        self.assertEqual((status, out["changed"]), (200, ["price_micro", "provider"]), out)
        self.assertTrue(out["route"]["key_set"], "una chiave non riscritta resta quella salvata")
        self.assertEqual(self.ask("chat-standard")["text"], "risposta da Uno")
        self.assertEqual(f.seen[-1]["headers"]["authorization"], "Bearer " + SEGRETO, "il server la usa")
        status, out = self.route(id=rid, clear_key=True)
        self.assertEqual((status, out["changed"], out["route"]["key_set"]), (200, ["key"], False))
        self.assertEqual(self.route(id=rid, key=SEGRETO + "-2")[1]["changed"], ["key"])
        self.assertEqual(self.route(id=rid, delete=True)[0], 200)
        self.assertNotIn(rid, [r["id"] for r in self.registry_view()["routes"]])
        self.assertEqual(self.route(id=rid, delete=True)[0], 404)
        con = db.connect()
        logged = [(r["action"], r["detail"]) for r in con.execute("SELECT action, detail FROM audit WHERE tenant_id=0 AND action IN "
                                                                  "('modello_aggiunto','modello_cambiato','modello_tolto') ORDER BY id")][-5:]
        con.close()
        self.assertEqual([a for a, _ in logged], ["modello_aggiunto", "modello_cambiato", "modello_cambiato", "modello_cambiato", "modello_tolto"])
        self.assertIn('"chiave"', logged[2][1], "nel registro delle azioni c'è il nome del campo cambiato...")
        self.assertNotIn(SEGRETO, "".join(d for _, d in logged), "...mai la chiave")
        # i quattro di sempre: si cambiano stato, prezzo e posizione; indirizzo, modello e chiave restano delle Impostazioni; non si tolgono
        claude = [r for r in self.registry_view()["routes"] if r["builtin"] == "claude"][0]
        for bad in ({"base_url": "https://altro.esempio.it"}, {"model": "altro"}, {"key": "sk-x-123456789"}, {"clear_key": True}, {"adapter": "openai"}, {"alias": "kimi"}):
            status, out = self.route(id=claude["id"], **bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("gruppo «Modelli»", out["error"])
        self.assertEqual(self.route(id=claude["id"], delete=True)[0], 400)
        status, out = self.route(id=claude["id"], price="3", price_out="15", status="dismissione", kind="visione")
        self.assertEqual((status, out["route"]["price"], out["route"]["status"], out["route"]["source"]), (200, "3", "dismissione", "impostazioni"), out)

    def test_valori_non_validi_rifiutati(self):
        good = {"alias": "chat-prova", "provider": "Buono", "adapter": "openai", "kind": "testo", "base_url": "https://api.esempio.it/v1", "model": "modello-1"}
        con = db.connect()
        before = con.execute("SELECT COUNT(*) FROM model_routes").fetchone()[0]
        con.close()
        bad = [{"alias": "Chat Standard"}, {"alias": "x"}, {"alias": "locale"}, {"alias": "-inizio"}, {"provider": ""}, {"provider": "a\nb"}, {"provider": "p" * 61},
               {"adapter": "grpc"}, {"kind": "fax"}, {"kind": "video"}, {"base_url": ""}, {"base_url": "ftp://x.esempio.it"}, {"base_url": "http://api.esempio.it/v1"},
               {"base_url": "https://utente:pw@api.esempio.it/v1"}, {"base_url": "https://api.esempio.it/v1?chiave=1"}, {"base_url": "https://api.esempio.it:porta"},
               {"base_url": "http://8.8.8.8/v1"}, {"model": "nome con spazi"}, {"model": ""}, {"key": "con spazio"}, {"key": "k" * 501}, {"price": "-1"},
               {"price": "1,1234567"}, {"price": "10000,01"}, {"price": "tre"}, {"unit": "secondo"}, {"unit": "richiesta", "price_out": "2"}, {"status": "spento"},
               {"position": "0"}, {"position": "100"}, {"position": "primo"}, {"colore": "blu"}]
        for change in bad:
            status, out = self.route(**dict(good, **change))
            self.assertEqual(status, 400, (change, out))
            self.assertTrue(out["error"].strip(), change)
        for body, code in (({"model_route": "testo"}, 400), ({"model_route": {}}, 400), ({"model_route": {"id": "abc"}}, 404), ({"model_route": {"id": 999999}}, 404),
                           ({"model_route": {"id": True}}, 404), ({"model_route": {"delete": True}}, 400), ({"model_route": dict(good), "values": {"PRICE_START": "1"}}, 400)):
            self.assertEqual(self.call("POST", "/api/admin/settings", body, self.gestore)[0], code, body)
        con = db.connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM model_routes").fetchone()[0], before, "nessuna riga entra con un valore sbagliato")
        con.close()
        # l'http senza cifratura va bene solo dentro casa: stessa macchina, rete interna, nomi senza dominio (Docker)
        for base in ("http://127.0.0.1:11434/v1", "http://localhost:11434/v1", "http://192.168.1.20:11434/v1", "http://ollama:11434/v1", "http://[::1]:8080/v1",
                     "http://ollama.lan/v1", "https://api.esempio.it/v1"):
            status, out = self.route(**dict(good, base_url=base))
            self.assertEqual(status, 200, (base, out))
            self.route(id=out["id"], delete=True)
        rid = self.add(**good)
        status, out = self.route(**dict(good, kind="visione", provider="Vede"))
        self.assertEqual(status, 200, "testo e visione possono servire lo stesso alias")
        self.assertEqual(out["route"]["position"], 2, "senza posizione va in fondo")
        self.assertEqual(self.route(id=rid, alias="locale")[0], 400)
        self.assertEqual(self.route(**dict(good, provider="Nuovo"))[1]["route"]["status"], "prova", "un fornitore nuovo nasce in prova")

    def test_il_pannello_in_inglese_traduce_le_etichette_ma_non_i_nomi_scritti_dal_gestore(self):
        self.add(alias="chat-inglese", provider="Annulla", adapter="anthropic", kind="testo", base_url="https://api.esempio.it", model="Annulla")
        req = __import__("urllib.request").request.Request(self.base + "/api/admin/settings", headers={"Authorization": "Bearer " + self.gestore, "X-Lang": "en"})
        with __import__("urllib.request").request.urlopen(req, timeout=30) as r:
            view = json.loads(r.read().decode("utf-8"))["models"]
        mine = [r for r in view["routes"] if r["alias"] == "chat-inglese"][0]
        self.assertEqual((mine["provider"], mine["model"]), ("Annulla", "Annulla"), "un nome scritto dal gestore non si traduce, anche se è una parola del dizionario")
        self.assertIn("Price missing: the cost of calls cannot be estimated.", [n["warning"] for n in mine["notes"]])
        self.assertEqual({k["id"]: k["label"] for k in view["kinds"]}["visione"], "Text and images (vision)")
        self.assertEqual([s["label"] for s in view["statuses"]][1], "On trial: only the Model test uses it")
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('api("POST", "/admin/settings", { model_route: route })', js)
        self.assertNotIn("r.key ", js, "il browser non riceve chiavi: non c'è niente da mostrare")

    # ---------- un modello aggiunto dal pannello, senza toccare il codice ----------

    def test_un_fornitore_aggiunto_dal_pannello_risponde_senza_toccare_il_codice(self):
        x = self.provider("Proxy")
        rid = self.add(alias="claude", provider="Proxy compatibile", adapter="openai", base_url=x.url + "/v1", model="claude-dal-proxy", key=SEGRETO,
                       status="attivo", position="1")
        token, tid = self.new_tenant("Gateway Pannello", "completo")
        demo_before = len(llm.DEMO_SERVER.requests)
        status, out = self.chat(token, "ciao dal pannello", model="claude")
        self.assertEqual(status, 200, out)
        self.assertEqual(out["reply"], "risposta da Proxy")
        self.assertEqual(len(x.seen), 1)
        self.assertEqual((x.seen[0]["path"], x.seen[0]["headers"]["authorization"], x.seen[0]["body"]["model"]), ("/v1/chat/completions", "Bearer " + SEGRETO, "claude-dal-proxy"),
                         "in demo un fornitore del pannello arriva davvero al suo indirizzo, con la sua chiave e il suo modello")
        self.assertEqual(len(llm.DEMO_SERVER.requests), demo_before, "al modello finto della demo non è arrivato niente")
        row = self.calls(tenant_id=tid)[-1]
        self.assertEqual((row["alias"], row["provider"], row["route_id"], row["outcome"], row["unit"], row["units"], row["input_tokens"], row["output_tokens"]),
                         ("claude", "Proxy compatibile", rid, "ok", "token", 15, 10, 5))
        con = db.connect()
        usage = con.execute("SELECT model, input_tokens, output_tokens FROM usage WHERE tenant_id=?", (tid,)).fetchall()
        con.close()
        self.assertEqual([tuple(u) for u in usage], [("claude", 10, 5)], "nel conto del tetto entra come prima, sotto l'alias")
        # rimesso «in prova», le aziende tornano al fornitore di sempre (in demo: il modello finto)
        self.route(id=rid, status="prova")
        self.assertEqual(self.chat(token, "ciao di nuovo", model="claude")[0], 200)
        self.assertEqual((len(x.seen), len(llm.DEMO_SERVER.requests)), (1, demo_before + 1))
        # un alias tutto nuovo, con un altro tipo di API: lo chiama chi lo chiede, e la Prova dei modelli lo prova
        y = self.provider("Nuovo")
        self.add(alias="chat-standard", provider="Nuovo fornitore", adapter="anthropic", base_url=y.url, model="modello-nuovo", key="sk-nuovo-0123456789", status="attivo")
        self.assertEqual(self.ask("chat-standard")["text"], "risposta da Nuovo")
        self.assertEqual((y.seen[0]["path"], y.seen[0]["headers"]["x-api-key"], y.seen[0]["body"]["model"]), ("/v1/messages", "sk-nuovo-0123456789", "modello-nuovo"))
        import manage
        report = manage.model_check()
        mine = [(s, t) for s, t in report if "chat-standard" in t]
        self.assertEqual([s for s, _ in mine], ["OK", "OK"], mine)
        self.assertTrue(mine[0][1].startswith("«chat-standard», fornitore «Nuovo fornitore» (modello-nuovo): ha risposto «risposta da Nuovo»"), mine)
        self.assertIn("usa uno strumento", mine[1][1])
        proxy = [(s, t) for s, t in report if "Proxy compatibile" in t]
        self.assertEqual([s for s, _ in proxy], ["OK", "OK"], "la Prova dei modelli prova anche i fornitori «in prova»")
        self.assertIn("Claude, fornitore «Proxy compatibile» (in prova)", proxy[0][1])
        self.assertTrue(self.calls(purpose="prova", alias="chat-standard"), "anche le chiamate della prova restano scritte")

    # ---------- cambio di fornitore ----------

    def test_fallback_di_testo_con_il_fornitore_che_risponde_annotato(self):
        a, b = self.provider("A"), self.provider("B")
        self.add(alias="fallback-testo", provider="Primo", adapter="anthropic", base_url=a.url, model="ma", key="sk-primo-0123456789", status="attivo")
        rid_b = self.add(alias="fallback-testo", provider="Secondo", adapter="openai", base_url=b.url + "/v1", model="mb", key="sk-secondo-0123456789", status="attivo")
        _, tid = self.new_tenant("Gateway Fallback", "completo")
        who = self.caller(tid)
        for trouble in ([503, 503, 503], [429, 429, 429], [529, 529, 529], [500, 502, 504], ["cade", "cade", "cade"], [401], [403], [404], [402]):
            a.plan[:], before_a, before_b = list(trouble), len(a.seen), len(b.seen)
            res = self.ask("fallback-testo", who=who)
            self.assertEqual((res["text"], res["route"]["provider"], res["route"]["id"]), ("risposta da B", "Secondo", rid_b), trouble)
            self.assertEqual((len(a.seen) - before_a, len(b.seen) - before_b), (len(trouble), 1), "tre tentativi sul primo per i guasti di un attimo, uno per i rifiuti")
            self.assertEqual(res["route"]["fallback"][0]["provider"], "Primo")
            row = self.calls(tenant_id=tid)[-1]
            self.assertEqual((row["provider"], row["outcome"]), ("Secondo", "ok"))
            failed = json.loads(row["fallback"])
            self.assertEqual([f["provider"] for f in failed], ["Primo"])
            self.assertEqual(failed[0]["status"], None if trouble[0] == "cade" else trouble[-1])
            self.assertNotIn("sk-primo-0123456789", row["fallback"], "la chiave ripetuta dal fornitore nel suo errore non resta scritta")
        self.assertIn("[chiave nascosta]", row["fallback"])
        # un fornitore che non risponde in tempo: si passa al successivo
        config.OVERRIDES["SFB_LLM_TIMEOUT"] = "2"
        a.plan[:] = ["lento"]
        started = time.time()
        self.assertEqual(self.ask("fallback-testo", who=who)["route"]["provider"], "Secondo")
        self.assertLess(time.time() - started, 3.5)
        # nessuno risponde: l'errore dice chi è stato provato, e ognuno ha avuto i suoi tentativi
        a.plan[:], b.plan[:] = [503] * 3, [500] * 3
        with self.assertRaises(llm.LLMError) as e:
            self.ask("fallback-testo", who=who)
        self.assertIn("Nessun fornitore di «fallback-testo» ha risposto (2 provati). L'ultimo, «Secondo»: Il modello ha risposto con errore 500", str(e.exception))
        self.assertEqual(self.calls(tenant_id=tid)[-1]["outcome"], "errore")
        view = self.registry_view()
        self.assertTrue(any(c["alias"] == "fallback-testo" and c["company"] == "Gateway Fallback" and c["attempts"] for c in view["recent"]), "il gestore vede i cambi nel pannello")

    def test_fallback_di_visione(self):
        t, v1, v2 = self.provider("T"), self.provider("V1"), self.provider("V2")
        self.add(alias="fallback-visione", provider="Solo testo", adapter="openai", kind="testo", base_url=t.url + "/v1", model="mt", status="attivo")
        self.add(alias="fallback-visione", provider="Vede uno", adapter="openai", kind="visione", base_url=v1.url + "/v1", model="mv1", key="sk-v1-0123456789", status="attivo")
        self.add(alias="fallback-visione", provider="Vede due", adapter="anthropic", kind="visione", base_url=v2.url, model="mv2", key="sk-v2-0123456789", status="attivo")
        picture = [{"type": "text", "text": "Che cosa c'è nella foto?"}, {"type": "image", "media_type": "image/png", "data": "iVBORw0KGgo="}]
        v1.plan[:] = [500, 500, 500]
        res = self.ask("fallback-visione", content=picture)
        self.assertEqual((res["text"], res["route"]["provider"], [f["provider"] for f in res["route"]["fallback"]]), ("risposta da V2", "Vede due", ["Vede uno"]))
        self.assertEqual(t.seen, [], "chi legge solo testo non riceve immagini")
        self.assertEqual(v1.seen[0]["body"]["messages"][1]["content"],
                         [{"type": "text", "text": "Che cosa c'è nella foto?"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}])
        self.assertEqual(v2.seen[0]["body"]["messages"][0]["content"],
                         [{"type": "text", "text": "Che cosa c'è nella foto?"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}])
        row = self.calls(alias="fallback-visione")[-1]
        self.assertEqual((row["kind"], row["provider"], json.loads(row["fallback"])[0]["provider"]), ("visione", "Vede due", "Vede uno"))
        self.assertEqual(self.ask("fallback-visione")["route"]["provider"], "Solo testo", "il testo va al primo, anche se non vede")
        f = self.provider("Cieco")
        self.add(alias="senza-occhi", provider="Cieco", adapter="openai", base_url=f.url + "/v1", model="m", status="attivo")
        with self.assertRaises(llm.LLMError) as e:
            self.ask("senza-occhi", content=picture)
        self.assertIn("legge immagini", str(e.exception))
        self.assertEqual(f.seen, [])

    def test_dove_il_cambio_di_fornitore_non_deve_scattare(self):
        a, b = self.provider("A"), self.provider("B")
        self.add(alias="niente-cambio", provider="Primo", adapter="anthropic", base_url=a.url, model="ma", key="sk-a-0123456789", status="attivo")
        self.add(alias="niente-cambio", provider="Secondo", adapter="openai", base_url=b.url + "/v1", model="mb", status="attivo")
        # una richiesta sbagliata nostra: lo stesso errore arriverebbe da tutti, e non si va a cercare chi accetta quello che uno ha rifiutato
        for code in (400, 413, 422):
            a.plan[:] = [code]
            with self.assertRaises(llm.LLMError) as e:
                self.ask("niente-cambio")
            self.assertIn("errore %d" % code, str(e.exception))
            self.assertEqual(b.seen, [], code)
        # dentro un giro di strumenti si resta sul fornitore che l'ha cominciato, anche se cade
        tool = {"name": "ora_del_server", "description": "Ora.", "schema": {"type": "object", "properties": {}}}
        first = self.ask("niente-cambio", content="usa lo strumento", tools=[tool])
        self.assertEqual((first["route"]["provider"], first["tool_calls"][0]["name"]), ("Primo", "ora_del_server"))
        messages = [{"role": "user", "content": "usa lo strumento"}, {"role": "assistant", "content": first["text"], "tool_calls": first["tool_calls"], "raw": first["raw"]},
                    {"role": "tool", "tool_call_id": first["tool_calls"][0]["id"], "name": "ora_del_server", "content": "12:00"}]
        a.plan[:] = [503, 503, 503]
        before = len(a.seen)
        with self.assertRaises(llm.LLMError) as e:
            self.ask("niente-cambio", messages=messages, tools=[tool])
        self.assertIn("errore 503", str(e.exception))
        self.assertEqual((len(a.seen) - before, b.seen), (3, []), "il secondo non riceve i blocchi tool_use del primo")
        self.assertEqual(self.ask("niente-cambio", messages=messages, tools=[tool])["text"], "risposta da A", "rialzato, il primo finisce il suo giro")
        self.assertEqual(a.seen[-1]["body"]["messages"][1]["content"], first["raw"], "con i suoi blocchi originali, intatti")
        self.assertEqual(json.loads(json.dumps(first["raw"])), list(first["raw"]), "il segno di chi l'ha scritta non cambia quello che si manda")
        # lo stesso con un fornitore che ragiona (Chat Completions, reasoning_content): il suo messaggio torna a lui, intero
        self.route(id=[r["id"] for r in self.registry_view()["routes"] if r["provider"] == "Primo"][0], status="prova")
        first = self.ask("niente-cambio", content="usa lo strumento", tools=[tool])
        self.assertEqual((first["route"]["provider"], first["raw"]["reasoning_content"]), ("Secondo", "ragiono da B"))
        messages[1:] = [{"role": "assistant", "content": "", "tool_calls": first["tool_calls"], "raw": first["raw"]},
                        {"role": "tool", "tool_call_id": first["tool_calls"][0]["id"], "name": "ora_del_server", "content": "12:00"}]
        self.assertEqual(self.ask("niente-cambio", messages=messages, tools=[tool])["text"], "risposta da B")
        self.assertEqual(b.seen[-1]["body"]["messages"][2]["reasoning_content"], "ragiono da B")
        # una risposta originale senza segno (scritta a mano): si resta su un fornitore che parla il suo formato, senza cambi
        b.plan[:] = [503, 503, 503]
        plain = [messages[0], dict(messages[1], raw=dict(first["raw"])), messages[2]]
        with self.assertRaises(llm.LLMError):
            self.ask("niente-cambio", messages=plain, tools=[tool])
        # chi è «in prova» non serve le aziende; un'azienda con le sole chiavi proprie non usa i fornitori della piattaforma
        f = self.provider("Prova")
        self.add(alias="solo-prova", provider="In prova", adapter="openai", base_url=f.url + "/v1", model="m")
        with self.assertRaises(llm.LLMError) as e:
            self.ask("solo-prova")
        self.assertIn("serve le aziende", str(e.exception))
        self.route(id=[r["id"] for r in self.registry_view()["routes"] if r["provider"] == "In prova"][0], status="attivo")
        with self.assertRaises(llm.LLMError) as e:
            self.ask("solo-prova", allow_platform=False)
        self.assertIn("è della piattaforma", str(e.exception))
        self.assertEqual(f.seen, [])

    def test_con_i_crediti_accesi_un_alias_nuovo_senza_prezzo_non_serve_le_aziende(self):
        f = self.provider("Senza prezzo")
        rid = self.add(alias="chat-gratis", provider="Senza prezzo", adapter="openai", base_url=f.url + "/v1", model="m", status="attivo")
        _, tid = self.new_tenant("Gateway Crediti", "completo")
        config.OVERRIDES["SFB_CREDITS"] = "1"
        with self.assertRaises(llm.LLMError) as e:
            self.ask("chat-gratis", who=self.caller(tid))
        self.assertIn("senza prezzo", str(e.exception))
        self.assertEqual(f.seen, [])
        self.assertEqual(self.ask("chat-gratis")["text"], "risposta da Senza prezzo", "per la piattaforma (Prova dei modelli) sì")
        self.route(id=rid, price="0,5")
        self.assertEqual(self.ask("chat-gratis", who=self.caller(tid))["text"], "risposta da Senza prezzo", "con il prezzo sì")
        res = self.ask("claude", who=self.caller(tid))  # in demo risponde il modello finto
        self.assertEqual(res["route"]["provider"], "Anthropic", "per i quattro di sempre senza prezzo non cambia niente: i crediti si contano come prima")

    # ---------- consumi e costo stimato ----------

    def test_ogni_chiamata_registra_alias_fornitore_unita_e_costo_e_conta_nel_tetto(self):
        f = self.provider("Con prezzo")
        rid = self.add(alias="kimi", provider="Con prezzo", adapter="openai", base_url=f.url + "/v1", model="kimi-rivenduto", key="sk-prezzo-0123456789",
                       status="attivo", position="1", price="3", price_out="15")
        token, tid = self.new_tenant("Gateway Costi", "completo")
        self.assertEqual(self.chat(token, "quanto costa?", model="kimi")[0], 200)
        row = self.calls(tenant_id=tid)[-1]
        self.assertEqual((row["alias"], row["provider"], row["unit"], row["units"], row["cost_micro"]), ("kimi", "Con prezzo", "token", 15, 10 * 3 + 5 * 15),
                         "10 token a 3 euro al milione e 5 a 15: 105 milionesimi di euro")
        self.route(id=rid, price="", price_out="")
        self.assertEqual(self.chat(token, "e adesso?", model="kimi")[0], 200)
        self.assertIsNone(self.calls(tenant_id=tid)[-1]["cost_micro"], "senza prezzo il costo resta vuoto, non zero")
        self.route(id=rid, unit="richiesta", price="0,002")
        self.assertEqual(self.chat(token, "e a richiesta?", model="kimi")[0], 200)
        row = self.calls(tenant_id=tid)[-1]
        self.assertEqual((row["unit"], row["units"], row["cost_micro"]), ("richiesta", 1, 2000))
        # il tetto mensile conta come prima
        con = db.connect()
        con.execute("UPDATE tenants SET monthly_token_cap=40 WHERE id=?", (tid,))
        con.close()
        before = len(f.seen)
        status, out = self.chat(token, "ancora una", model="kimi")
        self.assertEqual(status, 402, out)
        self.assertIn("Tetto di consumo", out["error"])
        self.assertEqual(len(f.seen), before, "oltre il tetto non parte nessuna chiamata")
        prices = [m for m in self.registry_view()["routes"] if m["builtin"]]
        self.assertTrue(all(m["price"] == "" and "Prezzo mancante: il costo delle chiamate non si può stimare." in [n["warning"] for n in m["notes"]] for m in prices),
                        "il registro nasce senza prezzi inventati, e lo dice")

    # ---------- fallire chiuso ----------

    def test_senza_cifratura_fuori_dalla_demo_nessuna_chiave_si_salva(self):
        f = self.provider("Chiaro")
        rid = self.add(alias="chat-chiaro", provider="In chiaro", adapter="openai", base_url=f.url + "/v1", model="m", key=SEGRETO, status="attivo")
        self.assertTrue([r for r in self.registry_view()["routes"] if r["id"] == rid][0]["key_plain"], "in demo, con la scappatoia, si salva in chiaro e il pannello lo dice")
        os.environ.update({"SFB_DEMO": "0", "SFB_ALLOW_PLAINTEXT_TOKENS": "1", "SFB_SECRET_KEY": ""})
        status, out = self.route(alias="chat-chiaro", provider="Altro", adapter="openai", base_url=f.url + "/v1", model="m", key="sk-altra-0123456789")
        self.assertEqual(status, 400)
        self.assertIn("serve la cifratura", out["error"])
        self.assertEqual(self.route(id=rid, key="sk-nuova-0123456789")[0], 400, "nemmeno cambiandola")
        status, out = self.call("POST", "/api/admin/settings", {"values": {"OPENAI_API_KEY": "sk-prova-0123456789"}}, self.gestore)
        self.assertEqual(status, 400, "fuori dalla demo la scappatoia non vale nemmeno per le chiavi delle impostazioni")
        with self.assertRaises(llm.LLMError) as e:
            self.ask("chat-chiaro")
        self.assertIn("salvata in chiaro", str(e.exception))
        self.assertEqual(f.seen, [], "una chiave rimasta in chiaro, fuori dalla demo, non parte")
        import manage
        todo = [t for s, t in manage.production_report() if s == "DA FARE"]
        self.assertTrue(any("SFB_ALLOW_PLAINTEXT_TOKENS=1" in t for t in todo), todo)
        self.assertTrue(any("Segreti salvati in chiaro nel database: 1 nel registro dei fornitori" in t for t in todo), todo)
        # i collegamenti delle aziende: senza cifratura e senza scappatoia non si salvano più in chiaro
        admin, _ = self.new_tenant("Gateway Collegamenti", "completo")
        os.environ["SFB_ALLOW_PLAINTEXT_TOKENS"] = "0"
        status, out = self.call("PUT", "/api/connectors/telegram", {"bot_token": "123456:segreto-del-bot"}, admin)
        self.assertEqual(status, 400, out)
        self.assertIn("serve la cifratura", out["error"])
        self.assertEqual(self.call("PUT", "/api/connectors/telegram", {"default_chat_id": "42"}, admin)[0], 200, "i campi che non sono segreti si salvano")
        self.assertTrue(any("La scappatoia delle prove" in t for s, t in manage.production_report() if s == "OK"))

    @unittest.skipUnless(CRYPTO, NEEDS_CRYPTO)
    def test_con_cryptography_che_non_si_importa_nessuna_chiave_si_salva(self):
        os.environ.update({"SFB_SECRET_KEY": Fernet.generate_key().decode("ascii"), "SFB_ALLOW_PLAINTEXT_TOKENS": "1"})
        hidden = {k: sys.modules[k] for k in list(sys.modules) if k == "cryptography" or k.startswith("cryptography.")}
        self.addCleanup(lambda: sys.modules.update(hidden))
        for k in hidden:
            sys.modules[k] = None  # «import cryptography» ora fallisce, come su un server dove il pacchetto è rotto
        status, out = self.route(alias="chat-rotta", provider="Rotta", adapter="openai", base_url="https://api.esempio.it/v1", model="m", key=SEGRETO)
        self.assertEqual(status, 400)
        self.assertIn("cryptography", out["error"])
        self.assertEqual(self.call("POST", "/api/admin/settings", {"values": {"OPENAI_API_KEY": SEGRETO}}, self.gestore)[0], 400)
        admin, _ = self.new_tenant("Gateway Rotta", "completo")
        self.assertEqual(self.call("PUT", "/api/connectors/modelli", {"openai_api_key": SEGRETO}, admin)[0], 400, "nemmeno la chiave di un'azienda")
        self.assertEqual(self.call("GET", "/api/admin/settings", token=self.gestore)[0], 200, "il pannello si apre lo stesso e dice che la cifratura non va")
        con = db.connect()
        stored = b"".join(str(tuple(r)).encode() for t in ("model_routes", "platform_settings", "connectors") for r in con.execute("SELECT * FROM %s" % t))
        con.close()
        self.assertNotIn(SEGRETO.encode(), stored)

    @unittest.skipUnless(CRYPTO, NEEDS_CRYPTO)
    def test_con_la_cifratura_la_chiave_e_cifrata_e_non_esce_mai(self):
        from server import tenantdata
        os.environ.update({"SFB_SECRET_KEY": Fernet.generate_key().decode("ascii"), "SFB_ALLOW_PLAINTEXT_TOKENS": "0"})
        a, b = self.provider("Cifrato"), self.provider("Dopo")
        rid = self.add(alias="claude", provider="Cifrato", adapter="anthropic", base_url=a.url, model="m", key=SEGRETO, status="attivo", position="1")
        con = db.connect()
        secret, encrypted = con.execute("SELECT secret, secret_encrypted FROM model_routes WHERE id=?", (rid,)).fetchone()
        con.close()
        self.assertEqual(encrypted, 1)
        self.assertNotIn(SEGRETO, secret)
        token, tid = self.new_tenant("Gateway Cifrato", "completo")
        self.assertEqual(self.chat(token, "ciao", model="claude")[1]["reply"], "risposta da Cifrato")
        self.assertEqual(a.seen[-1]["headers"]["x-api-key"], SEGRETO)
        # il fornitore rifiuta la chiave e la ripete nel suo errore: si passa al successivo, e la chiave non resta da nessuna parte
        self.add(alias="claude", provider="Dopo", adapter="openai", base_url=b.url + "/v1", model="m2", status="attivo", position="2")
        a.plan[:] = [401]
        self.assertEqual(self.chat(token, "ancora", model="claude")[1]["reply"], "risposta da Dopo")
        builtin = [r for r in self.registry_view()["routes"] if r["builtin"] == "claude"][0]
        self.route(id=builtin["id"], status="prova")  # resta solo chi ha la chiave cifrata e il secondo
        a.plan[:], b.plan[:] = [401], [401]
        status, out = self.chat(token, "e se nessuno risponde?", model="claude")
        self.assertEqual(status, 502)
        self.assertNotIn(SEGRETO, json.dumps(out))
        con = db.connect()
        everywhere = json.dumps([[tuple(r) for r in con.execute("SELECT * FROM %s" % t)] for t in ("audit", "model_calls", "messages", "usage")])
        tenant = dict(con.execute("SELECT * FROM tenants WHERE id=?", (tid,)).fetchone())
        path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "esportazione.zip")
        tenantdata.export(con, tenant, path)
        con.close()
        self.assertNotIn(SEGRETO, everywhere, "né nel registro delle azioni, né nel registro delle chiamate, né nei messaggi")
        self.assertIn("[chiave nascosta]", everywhere)
        with zipfile.ZipFile(path) as z:
            blob = b"".join(z.read(n) for n in z.namelist())
            self.assertEqual(json.loads(z.read("dati/model_routes.json")), [], "il registro è della piattaforma: nell'esportazione di un'azienda non c'è")
            self.assertTrue(json.loads(z.read("dati/model_calls.json")), "le sue chiamate sì, senza chiavi")
        self.assertNotIn(SEGRETO.encode(), blob)
        self.assertNotIn(secret.encode(), blob)
        self.assertNotIn(SEGRETO, self.registry_view().__repr__())
        # la chiave di cifratura del server cambia: la chiave salvata non si decifra più, e il fornitore resta fermo
        os.environ["SFB_SECRET_KEY"] = Fernet.generate_key().decode("ascii")
        a.plan[:], b.plan[:] = [], []
        before = len(a.seen)
        self.assertEqual(self.chat(token, "dopo il cambio di chiave", model="claude")[1]["reply"], "risposta da Dopo")
        self.assertEqual(len(a.seen), before)
        self.assertIn("Non pronto: mancano indirizzo, nome del modello o chiave.", [n["warning"] for r in self.registry_view()["routes"] if r["id"] == rid for n in r["notes"]])

    # ---------- il posto per i media (fase 2) ----------

    def test_i_tipi_media_hanno_gia_il_posto_e_i_video_cambiano_fornitore_solo_con_avviso(self):
        from server import audit, gateway, registry
        self.assertEqual(self.route(alias="video-economico", provider="V", adapter="openai", kind="video", base_url="https://v.esempio.it", model="m")[0], 400,
                         "in questa versione non c'è un adattatore per i video")
        registry.ADAPTERS["finto-video"] = {"label": "Video finto", "kinds": ("video", "voce")}  # come arriverà un adattatore della fase 2
        self.addCleanup(lambda: registry.ADAPTERS.pop("finto-video", None))
        one = self.add(alias="video-economico", provider="Video uno", adapter="finto-video", kind="video", base_url="https://v1.esempio.it", model="v1", status="attivo")
        two = self.add(alias="video-economico", provider="Video due", adapter="finto-video", kind="video", base_url="https://v2.esempio.it", model="v2", status="attivo")
        self.assertEqual([r["unit"] for r in self.registry_view()["routes"] if r["alias"] == "video-economico"], ["secondo", "secondo"])
        status, out = self.route(alias="video-economico", provider="Testo", adapter="openai", kind="testo", base_url="https://t.esempio.it", model="t")
        self.assertEqual(status, 400, "un alias video ha solo fornitori video")
        self.assertIn("di un solo tipo", out["error"])
        with self.assertRaises(llm.LLMError) as e:
            self.ask("video-economico")
        self.assertIn("di tipo «video»", str(e.exception))
        con = db.connect()
        self.addCleanup(con.close)
        rows = registry.routes(con, "video-economico")

        def call(row, s):
            if row["id"] == one:
                err = llm.LLMError("guasto del primo")
                err.status = 503
                raise err
            return {"video": "fatto da %s" % row["provider"]}
        res, row, _, failures, error = gateway._dispatch(con, "video-economico", rows, False, lambda r: ({}, None), call)
        self.assertEqual((res, row["id"], [f["provider"] for f in failures], error), ({"video": "fatto da Video due"}, two, ["Video uno"], None))
        notice = audit.recent(con, 0, 5)
        self.assertTrue(any(n["action"] == "modello_cambio_fornitore" and "video-economico" in json.dumps(n, ensure_ascii=False) for n in notice), notice)
        con.execute("UPDATE model_routes SET adapter='finto-video', kind='testo' WHERE id=?", (two,))  # una riga di testo con un adattatore che il codice non ha
        con.execute("UPDATE model_routes SET alias='chat-sconosciuta' WHERE id=?", (two,))
        self.assertFalse(llm.configured("chat-sconosciuta", con=con))
        with self.assertRaises(llm.LLMError) as e:
            self.ask("chat-sconosciuta")
        self.assertIn("non sa chiamare", str(e.exception), "si salta, senza errore interno")
        for r in rows:
            r["kind"] = "voce"  # voce: di base nessun cambio di fornitore
        res, row, _, failures, error = gateway._dispatch(con, "video-economico", rows, False, lambda r: ({}, None), call)
        self.assertEqual((res, row["id"], len(failures), str(error)), (None, one, 1, "guasto del primo"))


if __name__ == "__main__":
    unittest.main()
