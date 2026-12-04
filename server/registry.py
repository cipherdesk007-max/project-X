"""Registro dei modelli: per ogni alias, i fornitori che lo servono e l'ordine in cui si provano. Lo cambia solo il gestore, dal pannello.

Un alias è il nome di un ruolo: «claude», «kimi», «chatgpt», «locale» (i quattro modelli che le aziende scelgono nella chat), uno dei
quattro dei lavori media che gli agenti chiamano («voce», «trascrizione», «immagini», «video»: MEDIA_ROLES) oppure uno scritto dal
gestore, come «chat-standard». L'applicazione chiama sempre un alias, mai un fornitore: chi risponde lo decide il registro.
Ogni riga della tabella `model_routes` è un fornitore di un alias: tipo di API (adattatore), tipo di lavoro (testo, visione, immagine,
video, voce, trascrizione), indirizzo, nome del modello presso il fornitore, chiave, unità di costo e prezzo, stato, posizione.

Le quattro righe «di sempre» nascono da sole (seed): indirizzo, nome del modello e chiave restano quelli delle Impostazioni della
piattaforma (gruppo «Modelli») e delle chiavi proprie delle aziende (Collegamenti), e in demo rispondono dal modello finto, come prima
del registro. Di loro dal pannello si cambiano solo nome, tipo, unità, prezzi, stato e posizione; non si tolgono.

Stati: «attivo» serve le aziende nell'ordine delle posizioni; «dismissione» le serve solo dopo tutti gli attivi; «prova» non le serve
mai, lo usa solo la Prova dei modelli. Un fornitore nuovo nasce «in prova», se il gestore non sceglie altro.

Chiavi: si salvano solo cifrate (SFB_SECRET_KEY e il pacchetto cryptography). La scappatoia delle prove (SFB_ALLOW_PLAINTEXT_TOKENS=1)
vale solo in demo, e una chiave rimasta in chiaro fuori dalla demo non si usa. Una chiave non esce mai: il pannello sa solo se c'è.
Prezzi: in euro per unità, salvati in milionesimi di euro. Il registro nasce senza prezzi: dove manca, il costo stimato resta vuoto.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
import urllib.parse

from . import audit, catalog, config, connectors, db
from .errors import ApiError

PLATFORM = 0
MICRO = 1000000                     # milionesimi di euro in un euro
MAX_PRICE = 10000 * MICRO           # nessun prezzo per unità oltre 10.000 euro: sarebbe un errore di battitura
MAX_PER_ALIAS = 10
MAX_ROUTES = 200

# I quattro di sempre: alias -> (fornitore, tipo di API). Sono anche gli alias che le aziende scelgono nella chat (catalog.json, «models»).
BUILTINS = {"kimi": ("Moonshot", "openai"), "claude": ("Anthropic", "anthropic"), "chatgpt": ("OpenAI", "openai"), "locale": ("Ollama", "openai")}
BUILTIN_ORDER = ("kimi", "claude", "chatgpt", "locale")
VIRTUAL_IDS = {"kimi": -1, "claude": -2, "chatgpt": -3, "locale": -4}  # righe di sempre quando il database non c'è ancora

# Tabelle che il pannello mostra. Scritte come dizionari con «label»: così strumenti/traduzioni.py le trova e controlla l'inglese.
KINDS = {
    "testo": {"label": "Testo"},
    "visione": {"label": "Testo e immagini (visione)"},
    "immagine": {"label": "Immagini"},
    "video": {"label": "Video"},
    "voce": {"label": "Voce"},
    "trascrizione": {"label": "Trascrizione"},
}
TEXT_KINDS = ("testo", "visione")   # testo e visione possono servire lo stesso alias; gli altri tipi stanno da soli
MEDIA_KINDS = ("immagine", "video", "voce", "trascrizione")
# Tipi di API. Per aggiungerne uno basta una voce qui e la sua funzione: gateway.CALLS per testo e visione, mediacalls.ADAPTERS per voce,
# trascrizione, immagini e video (anche a lavori asincroni). Il registro non cambia.
ADAPTERS = {
    "anthropic": {"label": "Messages di Anthropic (Claude)", "kinds": ("testo", "visione")},
    "openai": {"label": "Chat Completions (Kimi, ChatGPT, Ollama e servizi compatibili)", "kinds": ("testo", "visione")},
    "openai-voce": {"label": "Voce compatibile OpenAI (/audio/speech: OpenAI, Kokoro e servizi compatibili)", "kinds": ("voce",)},
    "elevenlabs": {"label": "Voce di ElevenLabs (text-to-speech)", "kinds": ("voce",)},
    "openai-trascrizione": {"label": "Trascrizione compatibile OpenAI (/audio/transcriptions: OpenAI, faster-whisper e servizi compatibili)",
                            "kinds": ("trascrizione",)},
    "openai-immagini": {"label": "Immagini compatibili OpenAI (/images/generations)", "kinds": ("immagine",)},
    "replicate": {"label": "Replicate (previsioni a lavori asincroni)", "kinds": ("immagine", "video")},
    "fal": {"label": "fal (coda di lavori asincroni)", "kinds": ("immagine", "video")},
}
# Gli alias che gli agenti chiamano per i lavori media, con il tipo che devono avere. Il registro non li crea da solo (niente fornitori né
# prezzi inventati): finché il gestore non ne aggiunge uno, il pannello li mostra vuoti, con l'avviso di chi li aspetta.
MEDIA_ROLES = {"voce": "voce", "trascrizione": "trascrizione", "immagini": "immagine", "video": "video"}
# Come si scrive il nome del modello per i tipi di API che ne vogliono uno preciso: (espressione, messaggio se non torna).
MODEL_FORMS = {
    "replicate": (re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(:[0-9a-f]{64})?|[0-9a-f]{64}"), "replicate"),
    "fal": (re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*"), "fal"),
    "elevenlabs": (re.compile(r"[A-Za-z0-9._-]+@[A-Za-z0-9_-]{1,64}"), "elevenlabs"),
    "openai-voce": (re.compile(r"[A-Za-z0-9._:/-]+(@[A-Za-z0-9_+.-]{1,64})?"), "openai-voce"),
}
UNITS = {
    "token": {"label": "milione di token"},
    "richiesta": {"label": "richiesta"},
    "immagine": {"label": "immagine"},
    "secondo": {"label": "secondo"},
    "minuto": {"label": "minuto"},
    "caratteri": {"label": "1.000 caratteri"},
}
KIND_UNITS = {"testo": ("token", "richiesta"), "visione": ("token", "richiesta"), "immagine": ("immagine", "richiesta"),
              "video": ("secondo", "richiesta"), "voce": ("caratteri", "secondo", "richiesta"), "trascrizione": ("minuto", "secondo", "richiesta")}
STATUSES = {
    "attivo": {"label": "Attivo"},
    "prova": {"label": "In prova: lo usa solo la Prova dei modelli"},
    "dismissione": {"label": "In dismissione: risponde solo se gli attivi non rispondono"},
}
# Avvisi che il pannello mostra accanto a un fornitore.
NOTES = {
    "prezzo": {"warning": "Prezzo mancante: il costo delle chiamate non si può stimare."},
    "chiaro": {"warning": "Chiave salvata in chiaro: fuori dalla demo non si usa. Riscrivila con la cifratura attiva."},
    "configura": {"warning": "Non pronto: mancano indirizzo, nome del modello o chiave."},
    "impostazioni": {"warning": "Non pronto: manca la chiave o l'indirizzo nelle Impostazioni della piattaforma, gruppo «Modelli»."},
    "prova": {"warning": "In prova: le aziende non lo usano finché non lo metti «Attivo»."},
    "dismissione": {"warning": "In dismissione: risponde solo se i fornitori attivi non rispondono."},
    "nessuno": {"warning": "Nessun fornitore di questo alias serve le aziende: le richieste avranno un errore."},
    "voce": {"warning": "Nessun fornitore: questo alias lo chiama l'Agente Voce per trasformare un testo in audio. Aggiungine uno qui sotto, con alias «voce» e tipo «Voce»."},
    "trascrizione": {"warning": "Nessun fornitore: questo alias lo chiama l'Agente Ascolto per trascrivere audio e video. Aggiungine uno qui sotto, con alias «trascrizione» e tipo «Trascrizione»."},
    "immagini": {"warning": "Nessun fornitore: questo alias lo chiama il Video Editor per creare immagini. Aggiungine uno qui sotto, con alias «immagini» e tipo «Immagini»."},
    "video": {"warning": "Nessun fornitore: questo alias lo chiama il Video Editor per creare clip. Aggiungine uno qui sotto, con alias «video» e tipo «Video»."},
}
FIELDS = ("alias", "provider", "adapter", "kind", "base_url", "model", "key", "clear_key", "unit", "price", "price_out", "status", "position")
BUILTIN_FIXED = ("alias", "adapter", "base_url", "model", "key", "clear_key")  # dei quattro di sempre questi vengono dalle Impostazioni
ALIAS_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,119}")
LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa", ".localhost")


# ---------- lettura ----------

def _virtual(alias):
    provider, adapter = BUILTINS[alias]
    return {"id": VIRTUAL_IDS[alias], "tenant_id": PLATFORM, "alias": alias, "position": 1, "provider": provider, "adapter": adapter,
            "kind": "testo", "base_url": "", "model": "", "secret": "", "secret_encrypted": 0, "unit": "token", "price_micro": None,
            "price_out_micro": None, "status": "attivo", "builtin": alias, "created_at": "", "updated_at": ""}


def _alias_order(alias):
    return (BUILTIN_ORDER.index(alias), "") if alias in BUILTIN_ORDER else (len(BUILTIN_ORDER), alias)


def all_rows(con):
    """Tutte le righe del registro: prima gli alias di sempre (nell'ordine della chat), poi gli altri in ordine alfabetico."""
    try:
        rows = db.rows(con.execute("SELECT * FROM model_routes ORDER BY position, id")) if con is not None else []
    except sqlite3.OperationalError:  # database di una versione precedente, non ancora aggiornato
        rows = []
    have = {r["builtin"] for r in rows if r["builtin"]}
    rows += [_virtual(a) for a in BUILTIN_ORDER if a not in have and not any(r["alias"] == a for r in rows)]
    return sorted(rows, key=lambda r: (_alias_order(r["alias"]), r["position"], r["id"]))


def routes(con, alias):
    """I fornitori di un alias, in ordine di posizione (tutti gli stati). Un alias di sempre senza righe ha la sua riga di sempre."""
    try:
        rows = db.rows(con.execute("SELECT * FROM model_routes WHERE alias=? ORDER BY position, id", (alias,))) if con is not None else []
    except sqlite3.OperationalError:
        rows = []
    if not rows and alias in BUILTINS:
        rows = [_virtual(alias)]
    return rows


def serving(rows):
    """L'ordine in cui le aziende vengono servite: prima gli attivi, poi quelli in dismissione. Quelli in prova no."""
    return [r for r in rows if r["status"] == "attivo"] + [r for r in rows if r["status"] == "dismissione"]


def secret_of(row):
    """La chiave di un fornitore del registro, decifrata: (chiave, problema). Problema: None, «cifratura» (non si decifra) o «chiaro»
    (salvata in chiaro e fuori dalla demo, dove non si usa)."""
    blob = row.get("secret") or ""
    if not blob:
        return "", None
    if not row.get("secret_encrypted"):
        return (blob, None) if connectors.plaintext_allowed() else ("", "chiaro")
    try:
        f = connectors._fernet()
        if not f:
            return "", "cifratura"
        return f.decrypt(blob.encode("ascii")).decode("utf-8"), None
    except Exception:  # chiave di cifratura cambiata o pacchetto rotto: il fornitore non è pronto
        return "", "cifratura"


def seed(con):
    """Crea le quattro righe di sempre che mancano. Chiamata da db.init: si può rilanciare."""
    have = {r[0] for r in con.execute("SELECT builtin FROM model_routes WHERE builtin<>''")}
    for alias in BUILTIN_ORDER:
        if alias in have:
            continue
        provider, adapter = BUILTINS[alias]
        position = con.execute("SELECT COALESCE(MAX(position),0) FROM model_routes WHERE alias=?", (alias,)).fetchone()[0] + 1
        con.execute("INSERT INTO model_routes(alias,position,provider,adapter,kind,unit,status,builtin,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (alias, position, provider, adapter, "testo", "token", "attivo", alias, db.now(), db.now()))


# ---------- controlli dei valori ----------

def _text(value):
    return str(value if value is not None else "").strip()


def _price(value):
    """Euro per unità, scritti con la virgola o con il punto, fino a 6 decimali. Ritorna milionesimi di euro, o None se vuoto."""
    v = _text(value).replace(",", ".")
    if v == "":
        return None
    if not re.fullmatch(r"\d{1,5}(\.\d{1,6})?", v):
        raise ApiError(400, "Prezzo non valido: un numero in euro, da 0 a 10000, con al massimo 6 decimali (per esempio 2,5 oppure 0,0003).")
    whole, _, frac = v.partition(".")
    micro = int(whole) * MICRO + int((frac + "000000")[:6])
    if micro > MAX_PRICE:
        raise ApiError(400, "Prezzo non valido: un numero in euro, da 0 a 10000, con al massimo 6 decimali (per esempio 2,5 oppure 0,0003).")
    return micro


def money(micro):
    """Milionesimi di euro come testo in euro, senza zeri inutili: 2500000 -> «2.5». None -> «»."""
    if micro is None:
        return ""
    whole, frac = divmod(int(micro), MICRO)
    return ("%d.%06d" % (whole, frac)).rstrip("0").rstrip(".")


def _local_host(host):
    """Vero per un servizio sulla stessa macchina o nella rete interna: lì si può parlare in http (Ollama di solito è così)."""
    host = (host or "").lower().strip("[]")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:  # un nome: locale se è «localhost», un nome senza punti (come i servizi di Docker) o un dominio interno
        return host == "localhost" or "." not in host or host.endswith(LOCAL_SUFFIXES)
    return not ip.is_global


def _base_url(value):
    v = _text(value).rstrip("/")
    if not v:
        raise ApiError(400, "Scrivi l'indirizzo del fornitore (per esempio https://api.fornitore.com/v1).")
    if len(v) > 300 or any(c in v for c in " \t\r\n\x00"):
        raise ApiError(400, "Indirizzo non valido: niente nome utente, password, parametri o # dopo l'indirizzo.")
    parts = urllib.parse.urlsplit(v)
    try:
        parts.port  # una porta scritta male alza ValueError
    except ValueError:
        raise ApiError(400, "Indirizzo non valido: niente nome utente, password, parametri o # dopo l'indirizzo.")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ApiError(400, "Indirizzo non valido: niente nome utente, password, parametri o # dopo l'indirizzo.")
    if parts.scheme == "http" and not _local_host(parts.hostname):
        raise ApiError(400, "L'indirizzo deve iniziare con https:// (http:// è ammesso solo per un servizio sulla stessa macchina o nella rete interna, come Ollama).")
    return v


def _store_key(value):
    """La chiave come va nel database: (testo, cifrata). Senza cifratura non si salva: fuori dalla demo nemmeno con la scappatoia."""
    try:
        f = connectors._fernet()
    except connectors.ConnectorError as e:
        raise ApiError(400, str(e))
    if f:
        return f.encrypt(value.encode("utf-8")).decode("ascii"), 1
    if connectors.plaintext_allowed():
        return value, 0
    raise ApiError(400, "Per salvare la chiave di un fornitore serve la cifratura: sul server vanno impostati SFB_SECRET_KEY e il pacchetto "
                        "cryptography (vedi GUIDA). Senza, la chiave non si salva.")


def _clean(con, body, row=None):
    """Controlla i valori mandati dal pannello. `row` è la riga che si cambia (None = fornitore nuovo). Ritorna le colonne da scrivere."""
    if not isinstance(body, dict):
        raise ApiError(400, "Nessun valore da salvare.")
    unknown = sorted(str(k) for k in body if k not in FIELDS)
    if unknown:
        raise ApiError(400, "Campo sconosciuto: %s." % ", ".join(unknown)[:200])
    builtin = (row or {}).get("builtin") or ""
    if builtin:
        touched = []
        for k in BUILTIN_FIXED:
            v = body.get(k)
            if k not in body or (k == "clear_key" and v is not True) or (k in ("base_url", "model", "key") and _text(v) == "") \
                    or (k == "alias" and _text(v) == builtin) or (k == "adapter" and _text(v) == row["adapter"]):
                continue
            touched.append(k)
        if touched:
            raise ApiError(400, "Questo fornitore è uno dei quattro di sempre: indirizzo, nome del modello e chiave si cambiano nelle Impostazioni "
                                "della piattaforma, gruppo «Modelli».")
    get = lambda k, default="": _text(body[k]) if k in body else (default if row is None else _text(row.get(k)))  # noqa: E731
    out = {}
    alias = get("alias").lower() if not builtin else builtin
    if not ALIAS_RE.fullmatch(alias):
        raise ApiError(400, "Alias non valido: lettere minuscole, cifre e trattini, da 2 a 40 caratteri (per esempio chat-standard).")
    if alias == "locale" and not builtin:
        raise ApiError(400, "All'alias «locale» non si aggiungono fornitori: è il modello sul computer dell'azienda o accanto al server, "
                            "e non entra nel tetto di consumo.")
    out["alias"] = alias
    provider = get("provider")
    if not provider or len(provider) > 60 or any(ord(c) < 32 for c in provider):
        raise ApiError(400, "Scrivi il nome del fornitore (al massimo 60 caratteri).")
    out["provider"] = provider
    adapter = row["adapter"] if builtin else get("adapter", "openai")
    if adapter not in ADAPTERS:
        raise ApiError(400, "Tipo di API sconosciuto: scegli tra quelli dell'elenco.")
    out["adapter"] = adapter
    kind = get("kind", "testo")
    if kind not in KINDS:
        raise ApiError(400, "Tipo sconosciuto: testo, visione, immagine, video, voce oppure trascrizione.")
    if not any(kind in a["kinds"] for a in ADAPTERS.values()):
        raise ApiError(400, "Per il tipo «%s» non c'è ancora un adattatore: in questa versione il gateway chiama solo modelli di testo e visione." % kind)
    if kind not in ADAPTERS[adapter]["kinds"]:
        raise ApiError(400, "Questo tipo di API non serve il tipo «%s»." % kind)
    others = [r for r in routes(con, alias) if not row or r["id"] != row["id"]]
    family = lambda k: "testo" if k in TEXT_KINDS else k  # noqa: E731
    clash = [r for r in others if family(r["kind"]) != family(kind)]
    if clash:
        raise ApiError(400, "Un alias ha fornitori di un solo tipo: «%s» è già di tipo «%s» (testo e visione possono stare insieme)." % (alias, clash[0]["kind"]))
    out["kind"] = kind
    if builtin:
        out["base_url"], out["model"] = "", ""
    else:
        out["base_url"] = _base_url(get("base_url"))
        model = get("model")
        if not MODEL_RE.fullmatch(model):
            raise ApiError(400, "Scrivi il nome del modello come lo chiama il fornitore (lettere, cifre e . _ : / @ + -).")
        form = MODEL_FORMS.get(adapter)
        if form and (not form[0].fullmatch(model) or any(part in (".", "..") for part in re.split(r"[/:@]", model))):  # va nel percorso dell'indirizzo
            if adapter == "replicate":
                raise ApiError(400, "Per Replicate il nome del modello è proprietario/nome (per esempio black-forest-labs/flux-schnell), "
                                    "con «:versione» in fondo se vuoi una versione precisa.")
            if adapter == "fal":
                raise ApiError(400, "Per fal il nome del modello è il suo percorso, per esempio fal-ai/flux/schnell.")
            if adapter == "elevenlabs":
                raise ApiError(400, "Per ElevenLabs scrivi il modello e, dopo una @, l'ID della voce (per esempio eleven_multilingual_v2@ID-della-voce).")
            raise ApiError(400, "Per la voce scrivi il modello e, se vuoi, dopo una @ la voce (per esempio tts-1@alloy oppure kokoro@af_bella).")
        out["model"] = model
    unit = get("unit", KIND_UNITS[kind][0])
    if unit not in KIND_UNITS[kind]:
        raise ApiError(400, "Unità di costo non valida per il tipo «%s»." % kind)
    out["unit"] = unit
    if "price" in body:
        out["price_micro"] = _price(body["price"])
    elif row is None:
        out["price_micro"] = None
    if "price_out" in body:
        out["price_out_micro"] = _price(body["price_out"])
    elif row is None:
        out["price_out_micro"] = None
    if unit != "token" and (out.get("price_out_micro") if "price_out_micro" in out else (row or {}).get("price_out_micro")) is not None:
        raise ApiError(400, "Il prezzo dei token in uscita vale solo con l'unità «milione di token».")
    status = get("status", "prova")
    if status not in STATUSES:
        raise ApiError(400, "Stato sconosciuto: attivo, prova oppure dismissione.")
    out["status"] = status
    if "position" in body or row is None:
        raw = body.get("position", "")
        if row is None and _text(raw) == "":
            position = max([r["position"] for r in others] or [0]) + 1
        else:
            try:
                position = int(_text(raw))
            except ValueError:
                position = 0
        if not 1 <= position <= 99:
            raise ApiError(400, "La posizione è un numero da 1 a 99.")
        out["position"] = position
    if not builtin:
        key = body.get("key")
        if body.get("clear_key") is True:
            out["secret"], out["secret_encrypted"] = "", 0
        elif key not in (None, ""):
            key = str(key).strip()
            if not key or len(key) > 500 or any(c.isspace() or ord(c) < 32 for c in key):
                raise ApiError(400, "La chiave non è valida: niente spazi o a capo, al massimo 500 caratteri.")
            out["secret"], out["secret_encrypted"] = _store_key(key)
    if row is None or alias != row["alias"]:
        if len(others) >= MAX_PER_ALIAS:
            raise ApiError(400, "Un alias ha al massimo %d fornitori." % MAX_PER_ALIAS)
    return out


# ---------- scrittura (solo il gestore: POST /api/admin/settings con {"model_route": {...}}) ----------

def apply(con, user, spec):
    """Una modifica al registro dal pannello: senza «id» si aggiunge un fornitore, con «id» lo si cambia, con «id» e «delete» lo si toglie."""
    if not isinstance(spec, dict) or not spec:
        raise ApiError(400, "Nessun valore da salvare.")
    spec = dict(spec)
    rid, gone = spec.pop("id", None), spec.pop("delete", None)
    if rid in (None, ""):
        if gone is not None:
            raise ApiError(400, "Per togliere un fornitore serve il suo numero.")
        return create(con, user, spec)
    if isinstance(rid, bool) or not isinstance(rid, (int, str)) or not str(rid).isdigit() or len(str(rid)) > 9:
        raise ApiError(404, "Fornitore non trovato nel registro.")
    if gone is True:
        if spec:
            raise ApiError(400, "Per togliere un fornitore basta il suo numero.")
        return delete(con, user, int(rid))
    if gone is not None:
        raise ApiError(400, "Campo sconosciuto: %s." % "delete")
    return update(con, user, int(rid), spec)


def _place(con, alias, route_id=None, position=None):
    """Mette il fornitore `route_id` alla posizione chiesta dentro il suo alias e rinumera tutti 1, 2, 3... senza buchi:
    «posizione 1» vuol dire davvero il primo, e chi c'era scala di un posto. Senza `route_id` rinumera soltanto (dopo una rimozione)."""
    ids = [r[0] for r in con.execute("SELECT id FROM model_routes WHERE alias=? AND id<>? ORDER BY position, id", (alias, route_id or 0))]
    if route_id is not None:
        ids.insert(max(0, min(int(position) - 1, len(ids))), route_id)
    for n, rid in enumerate(ids, 1):
        con.execute("UPDATE model_routes SET position=? WHERE id=? AND position<>?", (n, rid, n))


def _row(con, route_id):
    row = con.execute("SELECT * FROM model_routes WHERE id=?", (route_id,)).fetchone()
    if not row:
        raise ApiError(404, "Fornitore non trovato nel registro.")
    return dict(row)


def create(con, user, body):
    with db.transaction(con):
        if con.execute("SELECT COUNT(*) FROM model_routes").fetchone()[0] >= MAX_ROUTES:
            raise ApiError(400, "Il registro ha già %d fornitori: togline uno prima di aggiungerne altri." % MAX_ROUTES)
        v = _clean(con, body)
        v.setdefault("secret", "")
        v.setdefault("secret_encrypted", 0)
        cols = ["alias", "position", "provider", "adapter", "kind", "base_url", "model", "secret", "secret_encrypted", "unit", "price_micro",
                "price_out_micro", "status"]
        cur = con.execute("INSERT INTO model_routes(%s,created_at,updated_at) VALUES(%s,?,?)" % (",".join(cols), ",".join("?" * len(cols))),
                          [v[c] for c in cols] + [db.now(), db.now()])
        _place(con, v["alias"], cur.lastrowid, v["position"])
        # nel registro delle azioni: chi, quale alias e quale fornitore; mai la chiave, solo se c'è
        audit.record(con, PLATFORM, user["id"], "modello_aggiunto", {"id": cur.lastrowid, "alias": v["alias"], "fornitore": v["provider"],
                                                                     "chiave": bool(v["secret"])})
    return {"id": cur.lastrowid, "route": public(con, _row(con, cur.lastrowid))}


def update(con, user, route_id, body):
    with db.transaction(con):
        row = _row(con, route_id)
        v = _clean(con, body, row)
        changed = sorted(k for k, value in v.items() if row.get(k) != value)
        if changed:
            con.execute("UPDATE model_routes SET %s, updated_at=? WHERE id=?" % ", ".join("%s=?" % k for k in changed),
                        [v[k] for k in changed] + [db.now(), route_id])
            names = sorted({"chiave" if k in ("secret", "secret_encrypted") else k for k in changed})  # i nomi dei campi, mai i valori della chiave
            audit.record(con, PLATFORM, user["id"], "modello_cambiato", {"id": route_id, "alias": v["alias"], "fornitore": v["provider"], "campi": names})
        if "position" in v or v["alias"] != row["alias"]:
            _place(con, v["alias"], route_id, v.get("position", row["position"]))
            if v["alias"] != row["alias"]:
                _place(con, row["alias"])
    return {"ok": True, "changed": sorted({"key" if k in ("secret", "secret_encrypted") else k for k in changed}), "route": public(con, _row(con, route_id))}


def delete(con, user, route_id):
    with db.transaction(con):
        row = _row(con, route_id)
        if row["builtin"]:
            raise ApiError(400, "Questo fornitore è uno dei quattro di sempre e non si toglie: si può mettere «in prova» o spostare più in basso.")
        con.execute("DELETE FROM model_routes WHERE id=?", (route_id,))
        _place(con, row["alias"])
        audit.record(con, PLATFORM, user["id"], "modello_tolto", {"id": route_id, "alias": row["alias"], "fornitore": row["provider"]})
    return {"ok": True}


# ---------- quello che il pannello vede ----------

def public(con, row):
    """Una riga del registro come la vede il pannello: mai la chiave, solo se c'è. Per i quattro di sempre, i valori delle Impostazioni."""
    from . import gateway, llm
    out = {k: row[k] for k in ("id", "alias", "position", "provider", "adapter", "kind", "unit", "status", "builtin")}
    out.update(price=money(row["price_micro"]), price_out=money(row["price_out_micro"]))
    notes = []
    if row["builtin"]:
        s = llm.settings(row["builtin"], None, True, demo=False)
        out.update(base_url=s["base"], model=s["model"], key_set=bool(s["key"]) and row["builtin"] != "locale", key_plain=False, source="impostazioni")
        ready = gateway.route_ready(row)
        if not ready:
            notes.append("impostazioni")
    else:
        _, problem = secret_of(row)
        out.update(base_url=row["base_url"], model=row["model"], key_set=bool(row["secret"]), key_plain=bool(row["secret"]) and not row["secret_encrypted"],
                   source="registro")
        ready = gateway.route_ready(row)
        if problem == "chiaro" or out["key_plain"]:
            notes.append("chiaro")
        elif not ready:
            notes.append("configura")
    out["configured"] = ready
    if row["price_micro"] is None:
        notes.append("prezzo")
    if row["status"] in ("prova", "dismissione"):
        notes.append(row["status"])
    out["notes"] = [dict(NOTES[n], code=n) for n in notes]  # «code» per l'interfaccia, che non deve confrontare testi tradotti
    return out


def view(con):
    rows = all_rows(con)
    aliases, names = [], {m["id"]: m["name"] for m in catalog.load()["models"]}
    for alias in sorted({r["alias"] for r in rows}, key=_alias_order):
        mine = [r for r in rows if r["alias"] == alias]
        aliases.append({"alias": alias, "chat_name": names.get(alias, ""), "kind": mine[0]["kind"], "builtin": alias in BUILTINS,
                        "notes": [] if serving(mine) else [dict(NOTES["nessuno"], code="nessuno")]})
    for alias, kind in MEDIA_ROLES.items():  # gli alias che gli agenti aspettano e che nessun fornitore serve ancora: posti vuoti, segnalati
        if not any(r["alias"] == alias for r in rows):
            aliases.append({"alias": alias, "chat_name": "", "kind": kind, "builtin": False, "notes": [dict(NOTES[alias], code="ruolo")]})
    recent = db.rows(con.execute(
        "SELECT c.created_at, c.alias, c.provider, c.outcome, c.fallback, c.error, c.purpose, t.name AS company FROM model_calls c "
        "LEFT JOIN tenants t ON t.id=c.tenant_id WHERE c.fallback<>'[]' OR c.outcome<>'ok' ORDER BY c.id DESC LIMIT 20"))
    for r in recent:
        r["attempts"] = [{"provider": a.get("provider", ""), "detail": a.get("error", "")} for a in json.loads(r.pop("fallback") or "[]")]
        r["detail"] = r.pop("error")
    return {"routes": [public(con, r) for r in rows], "aliases": aliases,
            "adapters": [{"id": k, "label": v["label"], "kinds": list(v["kinds"])} for k, v in ADAPTERS.items()],
            "kinds": [{"id": k, "label": v["label"], "ready": any(k in a["kinds"] for a in ADAPTERS.values()), "units": list(KIND_UNITS[k])} for k, v in KINDS.items()],
            "units": [{"id": k, "label": v["label"]} for k, v in UNITS.items()],
            "statuses": [{"id": k, "label": v["label"]} for k, v in STATUSES.items()],
            "encrypted": connectors.encryption_active(), "plaintext": connectors.plaintext_allowed(), "demo": config.demo_mode(),
            "missing_prices": sum(1 for r in rows if r["price_micro"] is None), "recent": recent}


# ---------- controlli per manage.py controlla-produzione ----------

def plaintext_secrets(con):
    """Quanti segreti sono nel database senza cifratura: {"registro": n, "impostazioni": n, "collegamenti": n}."""
    out = {"registro": 0, "impostazioni": 0, "collegamenti": 0}
    try:
        out["registro"] = con.execute("SELECT COUNT(*) FROM model_routes WHERE secret<>'' AND secret_encrypted=0").fetchone()[0]
    except sqlite3.OperationalError:
        pass
    from . import settings
    row = con.execute("SELECT config, encrypted FROM platform_settings WHERE name='impostazioni'").fetchone()
    if row and not row["encrypted"]:
        try:
            stored = json.loads(row["config"])
        except ValueError:
            stored = {}
        out["impostazioni"] = sum(1 for k, v in stored.items() if v and k in settings.BY_KEY and settings.BY_KEY[k][3])
    secret_fields = {name: [f[0] for f in spec["fields"] if f[2]] for name, spec in connectors.DEFS.items()}
    for r in con.execute("SELECT name, config FROM connectors WHERE encrypted=0"):
        try:
            cfg = json.loads(r["config"])
        except ValueError:
            continue
        # i collegamenti senza modulo (Google, Facebook) tengono solo accessi: tutto il loro contenuto è segreto
        keys = secret_fields.get(r["name"])
        if (keys is None and cfg) or any(cfg.get(k) for k in keys or ()):
            out["collegamenti"] += 1
    return out


def missing_prices(con):
    """I fornitori senza prezzo, come «alias: fornitore»."""
    return ["%s: %s" % (r["alias"], r["provider"]) for r in all_rows(con) if r["price_micro"] is None]
