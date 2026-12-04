"""Facebook e Instagram: collegamento della pagina dell'azienda e pubblicazione dei post, sempre dopo approvazione.

Come funziona:
1. Un amministratore chiede il collegamento: il server crea uno `state` monouso (10 minuti) e un segno legato al suo
   browser (cookie), e restituisce l'indirizzo del consenso di Facebook.
2. Facebook rimanda il browser a /api/social/meta/callback con un codice. Il server controlla state e cookie, scambia il
   codice con un accesso di lunga durata, legge le pagine che quella persona può gestire e le salva tra i collegamenti
   dell'azienda (cifrate). Con una sola pagina la sceglie da sé; con più pagine la sceglie l'amministratore.
3. Un post parte solo quando un amministratore approva la richiesta dell'agente, e solo sulla pagina che era scelta
   al momento della richiesta.

Le credenziali dell'applicazione Meta (META_APP_ID, META_APP_SECRET) sono della piattaforma: le scrive il gestore nel pannello.
Gli accessi delle pagine non escono mai dal server: né nelle risposte, né nel registro, né negli indirizzi delle richieste.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
import urllib.parse

from . import config, connectors, google
from .connectors import ConnectorError

NAME = "meta"
MARK = "meta"  # nella tabella degli state: distingue questo collegamento da quello di Google
STATE_SECONDS = 600
SCOPES = ("pages_show_list", "pages_read_engagement", "pages_manage_posts", "instagram_basic", "instagram_content_publish")
VERSION = re.compile(r"v\d{1,3}\.\d")
FACEBOOK_MAX = 5000    # caratteri di un post: Facebook ne accetta molti di più, ma chi approva deve poterlo leggere tutto
INSTAGRAM_MAX = 2200   # caratteri di una didascalia
INSTAGRAM_TAGS = 30    # hashtag in una didascalia
NOT_CONNECTED = "Facebook non è collegato. Un amministratore collega la pagina nel Centro di controllo, scheda Collegamenti."


def version():
    v = config.get("META_GRAPH_VERSION", "").strip()
    return v if VERSION.fullmatch(v) else "v26.0"


def _graph():
    return config.get("META_GRAPH_BASE", "https://graph.facebook.com").rstrip("/") + "/" + version()


def _dialog():
    return config.get("META_DIALOG_BASE", "https://www.facebook.com").rstrip("/") + "/" + version() + "/dialog/oauth"


def configured():
    return bool(config.get("META_APP_ID") and config.get("META_APP_SECRET"))


def redirect_uri():
    return google.public_url() + "/api/social/meta/callback"


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _proof(token):
    """Prova che la richiesta viene dal nostro server e non da chi avesse solo copiato un accesso (appsecret_proof)."""
    return hmac.new(config.get("META_APP_SECRET").encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def _say(e):
    """L'errore di Meta in una frase. Ritorna (codice di Meta o None, testo)."""
    try:
        err = json.loads(e.detail or "")["error"]
        return err.get("code"), str(err.get("error_user_msg") or err.get("message") or "")[:300]
    except Exception:
        return None, ""


def _call(method, path, token, params=None):
    """Una chiamata alla Graph API con l'accesso nell'intestazione, mai nell'indirizzo."""
    fields = dict(params or {})
    fields["appsecret_proof"] = _proof(token)
    headers = {"Authorization": "Bearer " + token}
    if method == "GET":
        return connectors.http_json("GET", _graph() + path + "?" + urllib.parse.urlencode(fields), headers=headers)
    return connectors.http_json(method, _graph() + path, headers=headers, form=fields)


# ---------- collegamento ----------

def start(con, tenant_id, user_id):
    """Prepara il collegamento. Ritorna (indirizzo di Facebook, segno per il cookie del browser)."""
    if not configured():
        raise ConnectorError("Facebook e Instagram non sono configurati sulla piattaforma: il gestore inserisce ID e segreto dell'applicazione Meta "
                             "nel pannello, Impostazioni della piattaforma, gruppo «Social».")
    if not google.storage_ok():
        raise ConnectorError("Per collegare Facebook gli accessi devono essere cifrati: sul server servono la chiave di cifratura e il pacchetto «cryptography» (vedi GUIDA).")
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    con.execute("DELETE FROM oauth_states WHERE expires_at<? OR (tenant_id=? AND user_id=? AND scopes=?)", (int(time.time()), tenant_id, user_id, MARK))
    con.execute("INSERT INTO oauth_states(state_hash,tenant_id,user_id,verifier,browser_hash,scopes,expires_at) VALUES(?,?,?,?,?,?,?)",
                (_sha(state), tenant_id, user_id, "", _sha(browser), MARK, int(time.time()) + STATE_SECONDS))
    query = urllib.parse.urlencode({"client_id": config.get("META_APP_ID"), "redirect_uri": redirect_uri(), "response_type": "code",
                                    "scope": ",".join(SCOPES), "state": state})
    return _dialog() + "?" + query, browser


def _pages(user_token):
    """Le pagine che questa persona può usare per pubblicare, ognuna con il suo accesso e l'eventuale profilo Instagram."""
    out, path, params = [], "/me/accounts", {"fields": "id,name,access_token,tasks,instagram_business_account{id,username}", "limit": "100"}
    for _ in range(5):  # al massimo 500 pagine: oltre non serve a nessuna azienda
        res = _call("GET", path, user_token, params)
        for p in res.get("data") or []:
            tasks = p.get("tasks")
            if not p.get("id") or not p.get("access_token") or (isinstance(tasks, list) and "CREATE_CONTENT" not in tasks):
                continue
            ig = p.get("instagram_business_account") or {}
            out.append({"id": str(p["id"])[:40], "name": str(p.get("name") or "")[:200], "token": p["access_token"],
                        "ig_id": str(ig.get("id") or "")[:40], "ig_name": str(ig.get("username") or "")[:100]})
        after = ((res.get("paging") or {}).get("cursors") or {}).get("after")
        if not after or not (res.get("paging") or {}).get("next"):
            break
        params = dict(params, after=after)
    return out


def finish(con, state, code, error, browser):
    """Conclude il collegamento. Ritorna (esito, tenant_id, user_id): esito 'ok' oppure un codice di errore."""
    row = con.execute("SELECT * FROM oauth_states WHERE state_hash=? AND scopes=?", (_sha(state or ""), MARK)).fetchone()
    if not row:
        return "stato", None, None
    con.execute("DELETE FROM oauth_states WHERE state_hash=?", (row["state_hash"],))  # monouso
    tenant_id, user_id = row["tenant_id"], row["user_id"]
    if row["expires_at"] < time.time():
        return "scaduto", tenant_id, user_id
    if not browser or not hmac.compare_digest(_sha(browser), row["browser_hash"]):
        return "browser", tenant_id, user_id
    if error or not code:
        return "negato", tenant_id, user_id
    if not configured():
        return "scambio", tenant_id, user_id
    app = {"client_id": config.get("META_APP_ID"), "client_secret": config.get("META_APP_SECRET")}
    try:
        first = connectors.http_json("GET", _graph() + "/oauth/access_token?" + urllib.parse.urlencode(dict(app, redirect_uri=redirect_uri(), code=code)))
        if not first.get("access_token"):
            return "scambio", tenant_id, user_id
        # L'accesso appena ricevuto dura un'ora: quello di lunga durata dà alle pagine un accesso che non scade.
        long = connectors.http_json("GET", _graph() + "/oauth/access_token?" + urllib.parse.urlencode(
            dict(app, grant_type="fb_exchange_token", fb_exchange_token=first["access_token"])))
        user_token = long.get("access_token") or ""
        if not user_token:
            return "scambio", tenant_id, user_id
    except ConnectorError:
        return "scambio", tenant_id, user_id
    try:
        pages = _pages(user_token)
        who = _call("GET", "/me", user_token, {"fields": "name"})
    except ConnectorError:
        return "permessi", tenant_id, user_id
    if not pages:
        return "pagine", tenant_id, user_id
    try:
        connectors.store_raw(con, tenant_id, NAME, {
            "user_token": user_token, "user_name": str(who.get("name") or "")[:200], "pages": pages,
            "page_id": pages[0]["id"] if len(pages) == 1 else "", "connected_at": int(time.time()), "broken": ""})
    except ConnectorError:
        return "cifratura", tenant_id, user_id
    return "ok", tenant_id, user_id


def _load(con, tenant_id):
    try:
        return connectors.load(con, tenant_id, NAME)
    except ConnectorError:
        return {}


def _page(cfg):
    for p in cfg.get("pages") or []:
        if p["id"] == cfg.get("page_id"):
            return p
    return None


def status(con, tenant_id):
    """Quello che l'interfaccia può sapere. Nessun accesso esce da qui."""
    cfg = _load(con, tenant_id)
    page = _page(cfg)
    return {"configured": configured(), "storage_ok": google.storage_ok(), "redirect_uri": redirect_uri(),
            "connected": bool(cfg.get("pages")), "broken": cfg.get("broken", ""), "user_name": cfg.get("user_name", ""),
            "pages": [{"id": p["id"], "name": p["name"], "instagram": p["ig_name"]} for p in cfg.get("pages") or []],
            "page_id": page["id"] if page else "", "page_name": page["name"] if page else "", "instagram": page["ig_name"] if page else ""}


def has(con, tenant_id, what):
    """`what`: "facebook" oppure "instagram". Vero se c'è una pagina scelta (e, per Instagram, un profilo professionale legato a quella pagina)."""
    cfg = _load(con, tenant_id)
    page = _page(cfg)
    return bool(page) and not cfg.get("broken") and (what == "facebook" or bool(page["ig_id"]))


def choose(con, tenant_id, page_id):
    cfg = _load(con, tenant_id)
    if not cfg.get("pages"):
        raise ConnectorError(NOT_CONNECTED)
    if str(page_id) not in [p["id"] for p in cfg["pages"]]:
        raise ConnectorError("Questa pagina non è tra quelle collegate.")
    cfg["page_id"] = str(page_id)
    connectors.store_raw(con, tenant_id, NAME, cfg)
    return status(con, tenant_id)


def disconnect(con, tenant_id):
    cfg = _load(con, tenant_id)
    if cfg.get("user_token") and configured():
        try:  # toglie i permessi presso Facebook; se non riesce, gli accessi vengono comunque cancellati qui
            _call("DELETE", "/me/permissions", cfg["user_token"])
        except ConnectorError:
            pass
    connectors.delete(con, tenant_id, NAME)


# ---------- pubblicazione ----------

def target(con, tenant_id, what):
    """La pagina su cui si pubblicherebbe adesso: (id, nome da mostrare). Alza ConnectorError con una frase utile se non si può."""
    cfg = _load(con, tenant_id)
    if not cfg.get("pages"):
        raise ConnectorError(NOT_CONNECTED)
    if cfg.get("broken"):
        raise ConnectorError(cfg["broken"])
    page = _page(cfg)
    if not page:
        raise ConnectorError("Più pagine Facebook sono collegate: un amministratore sceglie quella da usare nel Centro di controllo, scheda Collegamenti.")
    if what == "instagram":
        if not page["ig_id"]:
            raise ConnectorError("Alla pagina Facebook «%s» non è collegato un profilo Instagram professionale. Si collega dalle impostazioni della pagina su Facebook, poi si ricollega qui." % page["name"])
        return page["id"], "@" + page["ig_name"] if page["ig_name"] else page["name"]
    return page["id"], page["name"]


def _fail(con, tenant_id, e, where):
    """Trasforma un errore di Meta in una frase; se l'accesso non vale più, lo segna perché l'amministratore lo veda."""
    code, said = _say(e)
    if code in (190, 102) or e.status == 401:
        cfg = _load(con, tenant_id)
        if cfg.get("pages"):
            cfg["broken"] = "Il collegamento con Facebook non è più valido (revocato, o è cambiata la password): un amministratore deve ricollegarlo."
            connectors.store_raw(con, tenant_id, NAME, cfg)
            return ConnectorError(cfg["broken"])
    if code in (10, 200) or (isinstance(code, int) and 200 < code < 300):
        return ConnectorError("%s non ha dato il permesso di pubblicare: %s" % (where, said or "permesso mancante"))
    if e.status is None:
        return e
    return ConnectorError("%s ha rifiutato il post: %s" % (where, said or "errore %s" % e.status))


def _ready(con, tenant_id, what, page_id):
    cfg = _load(con, tenant_id)
    target(con, tenant_id, what)
    page = _page(cfg)
    if page_id and page["id"] != str(page_id):  # si pubblica solo dove era stato chiesto e approvato
        raise ConnectorError("La pagina collegata è cambiata dopo la richiesta: l'azione non parte. Va chiesta di nuovo.")
    return page


def publish_facebook(con, tenant_id, text, image_url="", page_id=""):
    page = _ready(con, tenant_id, "facebook", page_id)
    try:
        if image_url:
            res = _call("POST", "/%s/photos" % page["id"], page["token"], {"url": image_url, "caption": text})
        else:
            res = _call("POST", "/%s/feed" % page["id"], page["token"], {"message": text})
    except ConnectorError as e:
        raise _fail(con, tenant_id, e, "Facebook")
    if not (res.get("post_id") or res.get("id")):
        raise ConnectorError("Facebook non ha confermato la pubblicazione.")
    return "Post pubblicato sulla pagina Facebook «%s»." % page["name"]


def publish_instagram(con, tenant_id, text, image_url, page_id=""):
    page = _ready(con, tenant_id, "instagram", page_id)
    # La documentazione di Meta parla dell'accesso della persona, ma di solito basta quello della pagina, che non scade:
    # si prova con la pagina e, solo se Instagram lo rifiuta per i permessi, con quello della persona che ha collegato.
    tokens = [page["token"]] + ([t for t in [_load(con, tenant_id).get("user_token")] if t and t != page["token"]])
    for n, token in enumerate(tokens):
        try:
            box = _call("POST", "/%s/media" % page["ig_id"], token, {"image_url": image_url, "caption": text})
            if not box.get("id"):
                raise ConnectorError("Instagram non ha accettato l'immagine.")
            pause = float(config.get("META_POLL_SECONDS", "2.5") or 2.5)
            for _ in range(12):  # Instagram scarica l'immagine da sé: si pubblica quando ha finito
                state = str(_call("GET", "/%s" % box["id"], token, {"fields": "status_code"}).get("status_code") or "")
                if state in ("FINISHED", "PUBLISHED"):
                    break
                if state in ("ERROR", "EXPIRED"):
                    raise ConnectorError("Instagram non è riuscito a usare l'immagine (deve essere un JPEG, con proporzioni tra 4:5 e 1,91:1).")
                time.sleep(max(0.0, min(pause, 10.0)))
            else:
                raise ConnectorError("Instagram sta ancora preparando l'immagine: il post non è stato pubblicato. Riprova tra qualche minuto.")
            res = _call("POST", "/%s/media_publish" % page["ig_id"], token, {"creation_id": box["id"]})
            break
        except ConnectorError as e:
            refused = _say(e)[0] in (10, 190, 200) or e.status in (401, 403)
            if refused and n + 1 < len(tokens):
                continue
            raise _fail(con, tenant_id, e, "Instagram")
    if not res.get("id"):
        raise ConnectorError("Instagram non ha confermato la pubblicazione.")
    return "Post pubblicato sul profilo Instagram %s." % ("@" + page["ig_name"] if page["ig_name"] else "«%s»" % page["name"])


def check():
    """Per la «Prova dei servizi»: una lettura che non pubblica niente e dice se ID e segreto dell'applicazione sono accettati."""
    app = config.get("META_APP_ID")
    try:
        res = connectors.http_json("GET", _graph() + "/" + urllib.parse.quote(app, safe="") + "?fields=name",
                                   headers={"Authorization": "Bearer %s|%s" % (app, config.get("META_APP_SECRET"))}, timeout=15)
    except ConnectorError as e:
        code, said = _say(e)
        return False, said or str(e)
    return True, str(res.get("name") or app)[:80]
