"""Chiamate media: voce, trascrizione, immagini e video passano dal gateway dei modelli, come il testo. Solo libreria standard.

Gli agenti chiamano un alias del registro (registry.MEDIA_ROLES), mai un fornitore: «voce» (Agente Voce), «trascrizione» (Agente
Ascolto), «immagini» e «video» (Video Editor). Chi risponde lo decide il registro, con lo stesso giro del testo (gateway._dispatch):
voce, trascrizione e immagini non cambiano mai fornitore; i video sì, ma solo con una riga nel registro delle azioni della piattaforma
e un avviso all'azienda (gateway._notice).

Adattatori, uno per tipo di API (ADAPTERS), con le forme della documentazione ufficiale dei fornitori (le pagine sono nel rapporto
della fase 2 e in LEGGIMI). L'indirizzo è quello scritto dal gestore nel registro:
- openai-voce          POST {indirizzo}/audio/speech, JSON {model, input, voice, response_format: mp3}; risponde con l'audio.
                       Lo parlano OpenAI e i motori in casa propria compatibili (Kokoro-FastAPI: http://localhost:8880/v1).
- elevenlabs           POST {indirizzo}/v1/text-to-speech/{voce}?output_format=mp3_44100_128, intestazione xi-api-key,
                       JSON {text, model_id}; risponde con l'audio.
- openai-trascrizione  POST {indirizzo}/audio/transcriptions, multipart: file, model, response_format=json, language facoltativa;
                       risponde {text, usage}. OpenAI accetta file fino a 25 MB (flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav, webm).
- openai-immagini      POST {indirizzo}/images/generations, JSON {model, prompt, n: 1}; risponde data[0].b64_json (oppure .url).
                       Finisce al primo passo: è un lavoro che si chiude all'invio.
- replicate            POST {indirizzo}/predictions {version: modello, input: {prompt}}; GET {indirizzo}/predictions/{id}:
                       starting, processing, succeeded (output), failed, canceled. I file restano da Replicate un'ora.
- fal                  POST {indirizzo}/{modello} {prompt}, intestazione «Authorization: Key …»;
                       GET {indirizzo}/{proprietario}/{app}/requests/{id}/status: IN_QUEUE, IN_PROGRESS, COMPLETED («error» se è fallito);
                       GET {indirizzo}/{proprietario}/{app}/requests/{id}: il risultato (images[].url, video.url, …).

Voce e trascrizione rispondono subito (la chat aspetta). Immagini e clip sono lavori asincroni (tabella media_jobs): l'agente li mette
in coda e risponde; tick() li manda al fornitore, li controlla con pause crescenti, scarica il risultato e lo salva nell'Archivio
Media, poi avvisa l'azienda nelle novità. Lo stato è nel database: dopo un riavvio un lavoro riprende da dove era. Un lavoro che si
stava inviando quando il server si è fermato non si rimanda da solo (il fornitore potrebbe averlo già preso: si pagherebbe due volte).
tick() la chiama il thread dei lavori media (start) e, direttamente, le prove: nessuna attesa vera.

Sicurezza:
- Le chiavi stanno solo nel registro, cifrate; qui si leggono per la chiamata e non finiscono mai in un errore salvato (_hide).
- Le chiamate alle API non seguono reindirizzamenti: la chiave non deve arrivare a un altro indirizzo.
- Gli indirizzi da cui scaricare i risultati li sceglie il fornitore: non sono fidati. Si scarica solo da https verso indirizzi
  pubblici (il nome si risolve una volta e ci si collega a quell'indirizzo), con tempo e dimensione limitati, senza mai mandare la
  chiave. La scappatoia delle prove SFB_ALLOW_LOCAL_MEDIA_URLS=1 (http e indirizzi della macchina) vale solo in demo, e
  controlla-produzione la segnala.
- Ogni file ricevuto si controlla dai primi byte (media.provider_type), non da quello che dice il fornitore; un file che non torna
  non entra nell'archivio.

Consumi: ogni chiamata lascia una riga in model_calls con la quantità nell'unità del fornitore (caratteri, secondi, minuti, immagini,
richieste) e il costo stimato dal prezzo del registro. Prima di ogni chiamata valgono arresto d'emergenza, scadenza, tetto in token,
tetto di spesa in euro e crediti (_blocked).
"""
from __future__ import annotations

import base64
import binascii
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import wave

from . import audit, config, connectors, credits, db, gateway, llm, media, news, registry
from .errors import ApiError
from .llm import LLMError

PLATFORM = 0
SPEECH_MAX = 4000                 # caratteri per una sintesi (OpenAI ne accetta 4096)
TRANSCRIBE_MAX = 25 * media.MB    # un file da trascrivere: limite di OpenAI
TRANSCRIPT_MAX = 200000           # caratteri di una trascrizione che si tengono
PROMPT_MAX = 2000                 # caratteri della descrizione di un'immagine o di una clip
IMAGE_MAX = 40 * media.MB         # un'immagine più grande non è un risultato sensato
JSON_MAX = 2 * media.MB           # una risposta JSON senza file dentro
MAX_ACTIVE = 3                    # lavori di immagini e clip non ancora finiti, per azienda
MAX_FILES = 4                     # file presi da un risultato
DOWNLOAD_SECONDS = 600            # tempo massimo per scaricare un file
POLL_DELAYS = (5, 10, 20, 30, 60)  # pause tra un controllo e l'altro, poi sempre l'ultima
JOB_MINUTES = {"immagine": 30, "video": 90}  # oltre, il lavoro si dà per perso
MAX_FAILURES = 8                  # controlli o scaricamenti non riusciti di fila prima di arrendersi
LOST_RESULT = ("Il risultato era arrivato subito dal fornitore, ma il server si è fermato mentre lo salvava e non si può chiedere di nuovo: "
               "se il file è entrato, lo trovi nell'Archivio Media. Se serve ancora, chiedi di nuovo il lavoro.")
STALE_SECONDS = 3600              # un passo preso e mai chiuso da tanto: il processo che lo faceva non c'è più
POLL = 3                          # secondi di pausa del thread quando non c'è niente da fare
JOB_SECONDS_GUESS = 5             # per il tetto in euro, una clip pagata a secondi già mandata al fornitore vale 5 secondi finché non arriva
PAUSES = (1.0, 3.0)               # pause tra i tentativi dentro un fornitore (le prove le accorciano)
OPEN = ("in_coda", "invio", "inviato", "controllo")
VOICE_RE = re.compile(r"[A-Za-z0-9_+.-]{1,64}")
REMOTE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")
LANG_RE = re.compile(r"[a-z]{2}")
# Formati che /audio/transcriptions accetta così come sono (documentazione di OpenAI), con il tipo MIME da dichiarare.
ACCEPTED = {"mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg", "mp4": "video/mp4", "webm": "video/webm"}
ROLE_OF = {"voce": "voce", "trascrizione": "trascrizione", "immagine": "immagini", "video": "video"}  # tipo di lavoro -> alias chiamato

_stop = threading.Event()
_thread = None


def _why(err, reason, status=None):
    err.reason = reason
    if status is not None:
        err.status = status
    return err


def _hide(text, secret, limit=None):
    """Un fornitore può ripetere la chiave nel suo messaggio d'errore: lì non deve restare, nemmeno a pezzi o in un'altra forma
    (llm.hide_secrets). Prima si nasconde la chiave, poi si accorcia a `limit`."""
    return llm.hide_secrets(text, [secret], limit)


def local_urls_allowed():
    """La scappatoia delle prove: scaricare i risultati anche in http e dalla macchina o dalla rete interna (i fornitori finti delle prove
    stanno su 127.0.0.1). Vale solo con SFB_ALLOW_LOCAL_MEDIA_URLS=1 E in modalità demo: fuori dalla demo mai, qualunque cosa dica il file."""
    return config.get("SFB_ALLOW_LOCAL_MEDIA_URLS") == "1" and config.demo_mode()


# ---------- chiamate alle API dei fornitori (indirizzo scritto dal gestore nel registro) ----------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # un reindirizzamento diventa un errore: la chiave non segue l'indirizzo nuovo
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _pause(attempt, retry_after=None):
    try:
        asked = float(retry_after)
    except (TypeError, ValueError):
        asked = 0
    return asked if 0 < asked <= 10 else PAUSES[attempt]


def _bearer(s):
    return {"Authorization": "Bearer " + s["key"]} if s.get("key") else {}


def _save(response, path, limit):
    """Scrive la risposta su disco a pezzi, senza superare `limit` byte né l'attesa massima per un modello (llm.timeout) in tutto: con
    read() un fornitore che manda un byte ogni tanto teneva appesa la chat ben oltre, perché l'attesa valeva per ogni byte. read1 rende
    quello che è già arrivato, e il tempo si controlla tra un pezzo e l'altro. Ritorna i byte scritti."""
    size, deadline = 0, time.time() + llm.timeout()
    with open(path, "wb") as f:
        while True:
            if time.time() > deadline:
                raise _why(LLMError("Il fornitore non ha finito di mandare il file entro %d secondi." % llm.timeout()), "attesa")
            chunk = response.read1(media.CHUNK)
            if not chunk:
                return size
            size += len(chunk)
            if size > limit:
                raise _why(LLMError("Il file del fornitore supera la dimensione massima di %d MB: non entra nell'Archivio Media." % (limit // media.MB)),
                           "rifiutato")
            f.write(chunk)


def _api(method, url, s, headers=None, payload=None, raw=None, content_type=None, sink=None, idempotent=False, limit=JSON_MAX):
    """Una chiamata all'API di un fornitore. Ritorna il JSON della risposta; con `sink` (un percorso) vi scrive la risposta e ritorna i byte.
    Tentativi: un limite (429) si riprova sempre (la richiesta non è stata presa); guasti (5xx) e connessioni cadute solo se ripetere non
    fa danni (`idempotent`: i controlli dello stato). Per un invio, una connessione caduta dopo aver mandato la richiesta o un'attesa
    scaduta sono «incerte»: il fornitore potrebbe aver già preso il lavoro, e non lo si rimanda né lo si passa a un altro fornitore."""
    data = raw if raw is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
    hdrs = dict(headers or {})
    if data is not None:
        hdrs["Content-Type"] = content_type or "application/json"
    secret = s.get("key") or ""
    for attempt in range(len(PAUSES) + 1):
        last = attempt == len(PAUSES)
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with _OPENER.open(req, timeout=llm.timeout()) as r:
                if sink:
                    return _save(r, sink, limit)
                body = r.read(limit + 1)
            if len(body) > limit:
                raise _why(LLMError("La risposta del fornitore è troppo grande."), "risposta")
            return json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read(800).decode("utf-8", "replace")
            if (e.code == 429 or (idempotent and e.code in llm.RETRY_STATUS)) and not last:
                time.sleep(_pause(attempt, e.headers.get("Retry-After")))
                continue
            said = _hide(detail, secret, 300)
            err = _why(LLMError("Il fornitore ha risposto con errore %d: %s" % (e.code, said)), "risposta", e.code)
            err.untrusted = said  # scritto dal fornitore: all'agente arriva come dato (tools._media_error)
            raise err
        except (urllib.error.URLError, socket.timeout, http.client.HTTPException, OSError) as e:
            reason = getattr(e, "reason", e)
            timed = isinstance(e, socket.timeout) or isinstance(reason, socket.timeout) or "timed out" in str(e)
            refused = isinstance(reason, (ConnectionRefusedError, socket.gaierror))  # la richiesta non è nemmeno partita
            if (idempotent or refused) and not last and not timed:
                time.sleep(_pause(attempt))
                continue
            if timed:
                raise _why(LLMError("Il fornitore non ha risposto entro %d secondi." % llm.timeout()), "attesa" if idempotent else "incerto")
            raise _why(LLMError("Fornitore non raggiungibile: %s" % _hide(reason, secret)), "connessione" if idempotent or refused else "incerto")
        except ValueError:
            raise _why(LLMError("Risposta del fornitore non leggibile."), "risposta")


def _multipart(fields, name, mime, data):
    """Un modulo multipart/form-data con i campi di testo e il file nel campo «file»."""
    boundary = "----alvea" + secrets.token_hex(12)
    out = [("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode("utf-8") for k, v in fields]
    out.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (boundary, name, mime)).encode("utf-8")
               + data + b"\r\n")
    out.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(out), "multipart/form-data; boundary=" + boundary


def _refs(obj):
    """Gli indirizzi dei file in un risultato: una stringa, un elenco, oppure i campi dove i fornitori li mettono (url, images, image,
    video, videos, audio, output, file, files). Si tengono https://, http:// (rifiutati dopo, fuori dalle prove) e data:."""
    out = []

    def walk(o, depth):
        if len(out) >= MAX_FILES or depth > 5:
            return
        if isinstance(o, str):
            if o.startswith(("https://", "http://", "data:")):
                out.append(o)
        elif isinstance(o, list):
            for x in o[:MAX_FILES * 4]:
                walk(x, depth + 1)
        elif isinstance(o, dict):
            for k in ("url", "images", "image", "video", "videos", "audio", "output", "file", "files"):
                if k in o:
                    walk(o[k], depth + 1)
    walk(obj, 0)
    return out


# ---------- adattatori ----------

def _speak_openai(s, text, target):
    return _api("POST", s["base"] + "/audio/speech", s, headers=_bearer(s),
                payload={"model": s["model"], "input": text, "voice": s["voice"], "response_format": "mp3"}, sink=target, limit=media.max_file_bytes())


def _speak_elevenlabs(s, text, target):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s["voice"] or ""):  # l'ID della voce va nel percorso: solo lettere, cifre, _ e -
        raise _why(LLMError("La voce indicata non è valida per ElevenLabs: serve l'ID della voce (lettere, cifre, _ e -)."), "configurazione")
    url = "%s/v1/text-to-speech/%s?output_format=mp3_44100_128" % (s["base"], urllib.parse.quote(s["voice"], safe=""))
    headers = {"xi-api-key": s["key"]} if s.get("key") else {}
    return _api("POST", url, s, headers=dict(headers, Accept="audio/mpeg"), payload={"text": text, "model_id": s["model"]}, sink=target,
                limit=media.max_file_bytes())


def _transcribe_openai(s, path, name, mime, language):
    with open(path, "rb") as f:
        data = f.read(TRANSCRIBE_MAX + 1)
    fields = [("model", s["model"]), ("response_format", "json")] + ([("language", language)] if language else [])
    body, ctype = _multipart(fields, name, mime, data)
    res = _api("POST", s["base"] + "/audio/transcriptions", s, headers=_bearer(s), raw=body, content_type=ctype)
    text = res.get("text") if isinstance(res, dict) else None
    if not isinstance(text, str):
        raise _why(LLMError("Risposta del fornitore senza testo trascritto."), "risposta")
    usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
    seconds = usage.get("seconds") if usage.get("type") == "duration" else res.get("duration")
    return {"text": text, "seconds": float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= 0 else None}


def _images_openai(s, kind, prompt):
    res = _api("POST", s["base"] + "/images/generations", s, headers=_bearer(s), payload={"model": s["model"], "prompt": prompt, "n": 1},
               limit=_file_limit("immagine") * 4 // 3 + JSON_MAX)
    refs = []
    for item in (res.get("data") if isinstance(res, dict) and isinstance(res.get("data"), list) else [])[:MAX_FILES]:
        if isinstance(item, dict) and isinstance(item.get("b64_json"), str):
            refs.append("data:application/octet-stream;base64," + item["b64_json"])
        elif isinstance(item, dict) and isinstance(item.get("url"), str):
            refs.append(item["url"])
    if not refs:
        raise _why(LLMError("Risposta del fornitore senza immagine."), "risposta")
    return {"files": refs}


def _remote_id(value):
    rid = str(value or "")
    if not REMOTE_ID.fullmatch(rid):  # senza un numero valido il lavoro non si può seguire, ma il fornitore potrebbe averlo preso
        raise _why(LLMError("Il fornitore non ha dato un numero di lavoro valido."), "incerto")
    return rid


def _submit_replicate(s, kind, prompt):
    res = _api("POST", s["base"] + "/predictions", s, headers=_bearer(s), payload={"version": s["model"], "input": {"prompt": prompt}})
    return {"remote_id": _remote_id(res.get("id") if isinstance(res, dict) else None)}


def _status_replicate(s, rid):
    res = _api("GET", s["base"] + "/predictions/" + rid, s, headers=_bearer(s), idempotent=True)
    status = str(res.get("status") or "") if isinstance(res, dict) else ""
    if status == "succeeded":
        refs = _refs(res.get("output"))
        if not refs:
            raise _why(LLMError("Il fornitore ha finito il lavoro ma il risultato non c'è più (Replicate tiene i file per un'ora)."), "fallito")
        return "fatto", refs
    if status in ("failed", "canceled", "aborted"):
        said = _hide(str(res.get("error") or status), s.get("key"), 300)
        err = _why(LLMError("Il fornitore non è riuscito a fare il lavoro: %s" % said), "fallito")
        err.untrusted = said
        raise err
    return "in_corso", None


def _fal_key(s):
    return {"Authorization": "Key " + s["key"]} if s.get("key") else {}


def _fal_requests(s, rid):
    """Gli indirizzi di stato e risultato di fal usano solo proprietario e app («fal-ai/flux»), non il percorso intero del modello."""
    return "%s/%s/requests/%s" % (s["base"], "/".join(s["model"].split("/")[:2]), rid)


def _submit_fal(s, kind, prompt):
    res = _api("POST", s["base"] + "/" + s["model"], s, headers=_fal_key(s), payload={"prompt": prompt})
    return {"remote_id": _remote_id(res.get("request_id") if isinstance(res, dict) else None)}


def _status_fal(s, rid):
    where = _fal_requests(s, rid)
    st = _api("GET", where + "/status", s, headers=_fal_key(s), idempotent=True)
    if not isinstance(st, dict) or st.get("status") != "COMPLETED":
        return "in_corso", None
    if st.get("error"):
        said = _hide(str(st.get("error")), s.get("key"), 300)
        err = _why(LLMError("Il fornitore non è riuscito a fare il lavoro: %s" % said), "fallito")
        err.untrusted = said
        raise err
    refs = _refs(_api("GET", where, s, headers=_fal_key(s), idempotent=True))
    if not refs:
        raise _why(LLMError("Il fornitore ha finito il lavoro ma nel risultato non c'è nessun file."), "fallito")
    return "fatto", refs


ADAPTERS = {
    "openai-voce": {"speak": _speak_openai},
    "elevenlabs": {"speak": _speak_elevenlabs},
    "openai-trascrizione": {"transcribe": _transcribe_openai},
    "openai-immagini": {"submit": _images_openai},
    "replicate": {"submit": _submit_replicate, "status": _status_replicate},
    "fal": {"submit": _submit_fal, "status": _status_fal},
}
VOICE_ADAPTERS = ("openai-voce", "elevenlabs")


# ---------- scaricare un risultato: indirizzo scelto dal fornitore, quindi non fidato ----------

def _file_limit(kind):
    return min(media.max_file_bytes(), IMAGE_MAX) if kind == "immagine" else media.max_file_bytes()


def _target(url):
    """Controlla un indirizzo da cui scaricare e risolve il nome una volta sola. Ritorna (parti, indirizzo IP a cui collegarsi)."""
    parts = urllib.parse.urlsplit(url)
    escape = local_urls_allowed()
    try:
        port = parts.port
    except ValueError:
        port = -1
    if parts.scheme not in (("https", "http") if escape else ("https",)) or not parts.hostname or parts.username or parts.password or port == -1:
        raise _why(LLMError("Il fornitore ha indicato per il risultato un indirizzo non ammesso: si scarica solo da indirizzi https pubblici."), "rifiutato")
    try:
        infos = socket.getaddrinfo(parts.hostname, port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    except (socket.gaierror, UnicodeError, ValueError):
        raise _why(LLMError("L'indirizzo del risultato non si trova."), "connessione")
    if not ips or (not escape and any(not connectors.public_address(ip) for ip in ips)):
        raise _why(LLMError("Il fornitore ha indicato per il risultato un indirizzo della macchina o della rete interna: non si scarica."), "rifiutato")
    return parts, str(ips[0])


def _fetch(ref, dest, limit):
    """Scarica un risultato in `dest`: un indirizzo (https pubblico, al massimo tre reindirizzamenti, ognuno ricontrollato, tempo e dimensione
    limitati, nessuna chiave) oppure un «data:» in base64. Ritorna i byte scritti."""
    if ref.startswith("data:"):
        meta, _, payload = ref.partition(",")
        if ";base64" not in meta.lower():
            raise _why(LLMError("Il fornitore ha mandato il risultato in una forma che non si legge."), "rifiutato")
        if len(payload) > limit * 4 // 3 + 8:
            raise _why(LLMError("Il file del fornitore supera la dimensione massima di %d MB: non entra nell'Archivio Media." % (limit // media.MB)), "rifiutato")
        try:
            data = base64.b64decode(payload.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise _why(LLMError("Il fornitore ha mandato il risultato in una forma che non si legge."), "rifiutato")
        with open(dest, "wb") as f:
            f.write(data)
        return len(data)
    url, deadline = ref, time.time() + DOWNLOAD_SECONDS
    for _hop in range(4):
        parts, ip = _target(url)
        host = "[%s]" % parts.hostname if ":" in parts.hostname else parts.hostname
        try:
            conn = (connectors._PinnedHTTPS if parts.scheme == "https" else connectors._PinnedHTTP)(host, parts.port, timeout=30)
        except http.client.InvalidURL:
            raise _why(LLMError("Il fornitore ha indicato per il risultato un indirizzo non ammesso: si scarica solo da indirizzi https pubblici."), "rifiutato")
        conn.pinned = ip  # ci si collega all'indirizzo controllato, non a quello che il nome darebbe una seconda volta
        r = None
        try:
            conn.request("GET", (parts.path or "/") + ("?" + parts.query if parts.query else ""), headers={"User-Agent": "Alvea/1.0", "Accept": "*/*"})
            sock = conn.sock  # la risposta può prendersi il collegamento (Connection: close) e lasciare conn.sock vuoto: il socket resta questo
            r = conn.getresponse()
            location = r.getheader("Location")
            if r.status in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            if r.status in (401, 403, 404, 410):
                raise _why(LLMError("Il risultato non è più disponibile presso il fornitore (errore %d)." % r.status), "rifiutato", r.status)
            if r.status != 200:
                raise _why(LLMError("Lo scaricamento del risultato non è riuscito (errore %d)." % r.status), "connessione", r.status)
            length = r.getheader("Content-Length") or ""
            if length.isdigit() and int(length) > limit:
                raise _why(LLMError("Il file del fornitore supera la dimensione massima di %d MB: non entra nell'Archivio Media." % (limit // media.MB)), "rifiutato")
            size = 0
            with open(dest, "wb") as f:
                while True:
                    left = deadline - time.time()
                    if left <= 0:
                        raise _why(LLMError("Lo scaricamento del risultato ha superato i %d minuti." % (DOWNLOAD_SECONDS // 60)), "attesa")
                    # read1 rende quello che è già arrivato, senza aspettare di riempire il pezzo; con read() un server che manda un byte
                    # ogni tanto teneva fermo il thread dei lavori media (di tutte le aziende) ben oltre il tempo massimo
                    if not r.isclosed():  # finito il corpo la risposta chiude il socket da sola
                        sock.settimeout(min(30, left))
                    chunk = r.read1(media.CHUNK)
                    if not chunk:
                        return size
                    size += len(chunk)
                    if size > limit:
                        raise _why(LLMError("Il file del fornitore supera la dimensione massima di %d MB: non entra nell'Archivio Media." % (limit // media.MB)),
                                   "rifiutato")
                    f.write(chunk)
        except (http.client.HTTPException, socket.timeout, OSError) as e:
            if isinstance(e, socket.timeout) and time.time() >= deadline - 0.05:  # l'attesa finita è quella del tempo massimo
                raise _why(LLMError("Lo scaricamento del risultato ha superato i %d minuti." % (DOWNLOAD_SECONDS // 60)), "attesa")
            raise _why(LLMError("Lo scaricamento del risultato non è riuscito: %s" % getattr(e, "reason", e)), "connessione")
        finally:
            if r is not None:
                r.close()  # anche a metà: altrimenti il socket resta aperto finché non passa il raccoglitore
            conn.close()
    raise _why(LLMError("Troppi reindirizzamenti per scaricare il risultato."), "rifiutato")


# ---------- durata di audio e video, e controllo dei file ----------

def _ffprobe():
    return shutil.which("ffprobe")


def _probe(path):
    """Durata e tracce di un audio o di un video con ffprobe: {"duration", "video", "audio", "read"}. None se ffprobe non c'è."""
    exe = _ffprobe()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", path],
                             capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"duration": None, "video": False, "audio": False, "read": False}
    kinds = [st.get("codec_type") for st in data.get("streams") or [] if isinstance(st, dict)]
    try:
        duration = float((data.get("format") or {}).get("duration") or 0) or None
    except (TypeError, ValueError):
        duration = None
    return {"duration": duration, "video": "video" in kinds, "audio": "audio" in kinds, "read": out.returncode == 0 and bool(kinds)}


def _mp4_seconds(path):
    """Durata di un MP4 (o MOV, M4A) dal suo riquadro «mvhd», senza programmi esterni. None se non si legge."""
    try:
        with open(path, "rb") as f:
            end = os.fstat(f.fileno()).st_size

            def boxes(start, stop):
                pos = start
                while pos + 8 <= stop:
                    f.seek(pos)
                    size, kind = struct.unpack(">I4s", f.read(8))
                    head = 8
                    if size == 1:
                        size, head = struct.unpack(">Q", f.read(8))[0], 16
                    elif size == 0:
                        size = stop - pos
                    if size < head:
                        return
                    yield kind, pos + head, pos + size
                    pos += size
            for kind, a, b in boxes(0, end):
                if kind != b"moov":
                    continue
                for inner, c, _d in boxes(a, b):
                    if inner == b"mvhd":
                        f.seek(c)
                        version = f.read(4)[0]
                        if version == 1:
                            f.seek(16, 1)
                            scale, duration = struct.unpack(">IQ", f.read(12))
                        else:
                            f.seek(8, 1)
                            scale, duration = struct.unpack(">II", f.read(8))
                        return duration / float(scale) if scale else None
    except (OSError, struct.error, IndexError):
        return None
    return None


def _seconds(path, info=None):
    """Durata in secondi di un audio o di un video: ffprobe se c'è, altrimenti dall'intestazione (MP4, M4A, MOV, WAV). None se non si sa."""
    if info and info.get("duration"):
        return info["duration"]
    with open(path, "rb") as f:
        family = media.sniff(f.read(64))
    if family == "iso":
        return _mp4_seconds(path)
    if family == "wav":
        try:
            with wave.open(path, "rb") as w:
                return w.getnframes() / float(w.getframerate()) if w.getframerate() else None
        except (wave.Error, EOFError, OSError):
            return None
    return None


def _file_name(title, ext, default):
    name = re.sub(r"[^\w \-]+", "_", str(title or "")).strip(" _")[:60]
    return (name or default) + "." + ext


def _store(con, tenant, user_id, path, expected, title, default):
    """Il file di un fornitore nell'Archivio Media, se è del tipo atteso (dai primi byte; per audio e video anche con ffprobe, se c'è).
    Ritorna (file registrato, informazioni di ffprobe o None). Alza LLMError «rifiutato» se il file non torna."""
    with open(path, "rb") as f:
        head = f.read(64)
    found = media.provider_type(head, expected)
    if not found:
        if expected == "immagine":
            raise _why(LLMError("Il file mandato dal fornitore non è un'immagine (controllato dai primi byte): non entra nell'Archivio Media."), "rifiutato")
        if expected == "video":
            raise _why(LLMError("Il file mandato dal fornitore non è un video (controllato dai primi byte): non entra nell'Archivio Media."), "rifiutato")
        raise _why(LLMError("Il file mandato dal fornitore non è un audio (controllato dai primi byte): non entra nell'Archivio Media."), "rifiutato")
    info = _probe(path) if expected in ("video", "audio") else None
    if info is not None and (not info["read"] or not info[expected]):  # ffprobe c'è e non ci trova la traccia che serve
        if expected == "video":
            raise _why(LLMError("Il file mandato dal fornitore non si legge come video: non entra nell'Archivio Media."), "rifiutato")
        raise _why(LLMError("Il file mandato dal fornitore non si legge come audio: non entra nell'Archivio Media."), "rifiutato")
    try:
        asset = media.store_path(con, tenant, user_id, path, _file_name(title, found[0], default), origin="generato")
    except ApiError as e:
        raise _why(LLMError("Il file non è entrato nell'Archivio Media: %s" % e.message), "rifiutato")
    return asset, info


# ---------- regole comuni: chi può chiamare, quale fornitore ----------

def _tenant(con, tenant_id):
    row = con.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    return dict(row) if row else None


def _blocked(con, tenant):
    """Perché questa azienda adesso non può fare lavori media (un messaggio), oppure None: arresto d'emergenza, abbonamento scaduto,
    tetto in token o tetto di spesa raggiunto, crediti finiti. Si controlla prima di ogni chiamata a un fornitore."""
    from . import agents  # qui dentro: agents usa gli strumenti, che usano questo modulo
    try:
        if not tenant or not tenant.get("active", 1):
            raise ApiError(403, "Azienda sospesa: i lavori media non partono.")
        agents.check_not_stopped(tenant)
        agents.check_subscription(tenant)
        agents.check_budget(con, tenant, "media")
        agents.check_euro_cap(con, tenant, "media", _pending_micro(con, tenant["id"]))
        if credits.enabled() and credits.balance(con, tenant)["available"] <= 0:
            raise ApiError(402, "Crediti finiti: voce, trascrizione, immagini e video si fermano finché i crediti non si ricaricano o un amministratore "
                                "non ne compra altri nella scheda Crediti.")
    except ApiError as e:
        return e.message
    return None


def _pending_micro(con, tenant_id):
    """Costo stimato dei lavori di immagini e clip già mandati al fornitore e non ancora arrivati. Nel registro delle chiamate si scrive
    quando il file arriva (_deliver), ma il fornitore lo fa pagare già: per il tetto in euro conta da subito. Prima tre lavori mandati uno
    dopo l'altro passavano tutti il controllo con la spesa del mese ancora a zero."""
    # Una lettura sola, così un lavoro che passa da «invio» a «controllo» proprio adesso si conta comunque una volta.
    total, unsaved = 0, set()
    for r in con.execute("SELECT id, status, unit, price_micro FROM media_jobs WHERE tenant_id=? AND status IN ('invio','inviato','controllo')",
                         (tenant_id,)):
        if r["status"] == "invio":
            unsaved.add(r["id"])
        elif r["price_micro"] is not None:
            total += r["price_micro"] * (JOB_SECONDS_GUESS if r["unit"] == "secondo" else 1)
    # E quelli inviati che aspettano di essere salvati, con il database occupato: solo finché nel database sono ancora «invio». Appena
    # salvati li conta la riga qui sopra, e appena chiusi la riga del registro delle chiamate: mai due volte.
    with _pending_lock:
        sent = [j for j, _, what in _pending.values()
                if what == "invio" and j["id"] in unsaved and j.get("price_micro") is not None]
    for j in sent:
        total += j["price_micro"] * (JOB_SECONDS_GUESS if j.get("unit") == "secondo" else 1)
    return total


class _Spend:
    """La prenotazione del costo di una voce o di una trascrizione (gateway.hold), presa quando si sa quale fornitore risponde e a che
    prezzo, e tenuta finché il costo vero non è scritto nel registro delle chiamate. Serve solo con il tetto in euro acceso: il controllo,
    fatto insieme alla prenotazione, conta anche quello che le altre richieste dell'azienda stanno spendendo in quel momento."""

    def __init__(self, con, tenant):
        self.con, self.tenant, self.ctx = con, tenant, None

    def take(self, row, quantity):
        """None se si può chiamare il fornitore; altrimenti l'LLMError da mostrare (tetto raggiunto contando le spese in corso)."""
        if self.ctx is not None or not (self.tenant.get("monthly_euro_cap_micro") or 0):
            return None
        from . import agents

        def check(others):
            if others["euro"]:
                agents.check_euro_cap(self.con, self.tenant, "media", others["euro"])
        ctx = gateway.hold(self.tenant["id"], {"euro": gateway.cost_micro(row, quantity=quantity) or 0}, check)
        try:
            ctx.__enter__()
        except ApiError:
            return _why(LLMError(agents.BUSY), "configurazione")
        self.ctx = ctx
        return None

    def release(self):
        if self.ctx is not None:
            self.ctx.__exit__(None, None, None)
            self.ctx = None


def _settings(row, voice=""):
    """Indirizzo, chiave, nome del modello e voce di un fornitore. Per la voce il registro può scrivere «modello@voce»."""
    key, _ = registry.secret_of(row)
    model, extra = row["model"], ""
    if row["adapter"] in VOICE_ADAPTERS and "@" in model:
        model, _, extra = model.partition("@")
    return {"base": row["base_url"].rstrip("/"), "key": key, "model": model, "voice": voice or extra}


def _problem(row, s, alias, caller, tenant):
    err = gateway._problem(row, s, alias, row["kind"], bool(tenant.get("platform_keys", 1)), None, caller, known=ADAPTERS)
    if err is None and row["kind"] == "voce" and not VOICE_RE.fullmatch(s["voice"] or ""):
        err = gateway._why(LLMError("Manca la voce del fornitore «%s»: il gestore la scrive nel registro dopo il nome del modello, con una @ (per esempio "
                                    "tts-1@alloy)." % row["provider"]), "configurazione")
    return err


def _chain(con, kind):
    """I fornitori dell'alias di questo tipo di lavoro, nell'ordine in cui servono le aziende."""
    alias = ROLE_OF[kind]
    rows = registry.routes(con, alias)
    if not rows:
        raise gateway._why(LLMError("Nessun fornitore per «%s»: il gestore ne aggiunge uno nel pannello, sezione «Registro dei modelli», con alias «%s»."
                                    % (alias, alias)), "configurazione")
    wrong = [r["kind"] for r in rows if r["kind"] != kind]
    if wrong:
        raise gateway._why(LLMError("«%s» nel registro è un alias di tipo «%s», non «%s»: il gestore lo corregge nel pannello, sezione «Registro dei modelli»."
                                    % (alias, wrong[0], kind)), "configurazione")
    return alias, registry.serving(rows)


def _quantity(row, chars=0, seconds=None, files=0):
    """Quanto è stato prodotto, nell'unità di costo del fornitore."""
    unit = row["unit"]
    if unit == "caratteri":
        return chars
    if unit == "secondo":
        return round(seconds, 3) if seconds is not None else None
    if unit == "minuto":
        return round(seconds / 60.0, 4) if seconds is not None else None
    if unit == "immagine":
        return files
    return 1


# ---------- voce e trascrizione: rispondono subito ----------

def speak(con, tenant, user, text, voice="", title=""):
    """Dal testo all'audio nell'Archivio Media. Ritorna {"asset", "seconds", "chars", "provider"}; alza LLMError se non si può."""
    tenant = _tenant(con, tenant["id"]) or tenant
    blocked = _blocked(con, tenant)
    if blocked:
        raise _why(LLMError(blocked), "configurazione")
    text = str(text or "").strip()
    if not text:
        raise LLMError("Manca il testo da leggere.")
    if len(text) > SPEECH_MAX:
        raise LLMError("Il testo è troppo lungo per una sola sintesi: al massimo %d caratteri. Dividilo in parti." % SPEECH_MAX)
    voice = str(voice or "").strip()
    if voice and not VOICE_RE.fullmatch(voice):
        raise LLMError("La voce indicata non è valida: lettere, cifre e _ + . - (per esempio alloy).")
    caller = llm.Caller(con, tenant["id"], user["id"])
    alias, chain = _chain(con, "voce")
    work = tempfile.mkdtemp(prefix="sfb-voce-")
    target = os.path.join(work, "voce.bin")
    spend = _Spend(con, tenant)
    try:
        def prepare(row):  # a secondi la durata si sa solo dopo: per la prenotazione si stimano 10 caratteri letti al secondo
            s = _settings(row, voice)
            return s, _problem(row, s, alias, caller, tenant) or spend.take(row, _quantity(row, chars=len(text), seconds=len(text) / 10.0))

        def call(row, s):
            return ADAPTERS[row["adapter"]]["speak"](s, text, target)
        res, row, s, failures, error = gateway._dispatch(con, alias, chain, False, prepare, call, caller)
        if error is not None:
            gateway._record(con, caller, alias, "voce", row, s, "errore", (0, 0), failures, error)
            raise error
        try:
            asset, info = _store(con, tenant, user["id"], target, "audio", title, "Voce")
        except LLMError as e:  # il file non è un audio valido: il fornitore non ha dato quello che serviva
            gateway._record(con, caller, alias, "voce", row, s, "errore", (0, 0), failures, e)
            raise
        except Exception as e:
            # Il fornitore ha consegnato l'audio e lo fa pagare, ma salvarlo non è riuscito (per esempio il database occupato oltre
            # l'attesa, che per chi chiede diventa «riprova»): la chiamata si conta lo stesso, con quello che è stato prodotto.
            gateway._record(con, caller, alias, "voce", row, s, "ok", (0, 0), failures,
                            "audio prodotto ma non salvato nell'Archivio Media (%s)" % type(e).__name__,
                            quantity=_quantity(row, chars=len(text), seconds=_seconds(target)))
            raise
        seconds = _seconds(target, info)
        gateway._record(con, caller, alias, "voce", row, s, "ok", (0, 0), failures, quantity=_quantity(row, chars=len(text), seconds=seconds))
        return {"asset": asset, "seconds": seconds, "chars": len(text), "provider": row["provider"]}
    finally:
        spend.release()  # dopo che il costo vero è scritto: in mezzo non resta un momento in cui non si vede né l'uno né l'altra
        shutil.rmtree(work, ignore_errors=True)


def _for_transcription(path, ext, kind, work):
    """Il file da mandare: un audio accettato e entro 25 MB va com'è; un video, un .mov o un audio troppo grande passa da FFmpeg, che ne
    estrae l'audio (mono, 16 kHz, AAC in M4A: piccolo e accettato da tutti). Senza FFmpeg MP4 e WebM entro 25 MB vanno com'è.
    Ritorna (percorso, nome, tipo MIME)."""
    size, ffmpeg = os.path.getsize(path), shutil.which("ffmpeg")
    if kind == "audio" and size <= TRANSCRIBE_MAX and ext in ACCEPTED:
        return path, "audio." + ext, ACCEPTED[ext]
    if ffmpeg:
        out = os.path.join(work, "audio.m4a")
        try:
            r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "48k", out],
                               capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired):
            r = None
        if r is None or r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
            raise LLMError("FFmpeg non riesce a estrarre l'audio dal file: forse non ha una traccia audio.")
        if os.path.getsize(out) > TRANSCRIBE_MAX:
            raise LLMError("L'audio è troppo lungo per una sola trascrizione (oltre 25 MB anche compresso): dividilo in parti più brevi.")
        return out, "audio.m4a", "audio/mp4"
    if size <= TRANSCRIBE_MAX and ext in ACCEPTED:
        return path, ("video." if kind == "video" else "audio.") + ext, ACCEPTED[ext]
    raise LLMError("Per trascrivere questo file (un video .mov, o un audio oltre 25 MB) serve FFmpeg sul server: l'installazione lo mette da sola.")


def transcribe(con, tenant, user, asset_id, language=""):
    """Trascrive un audio o un video dell'Archivio Media dell'azienda. Ritorna {"text", "seconds", "asset", "provider"}.
    Il testo è un dato che arriva da fuori: chi lo passa a un agente lo delimita come tale (vedi tools.ascolto_trascrivi)."""
    tenant = _tenant(con, tenant["id"]) or tenant
    blocked = _blocked(con, tenant)
    if blocked:
        raise _why(LLMError(blocked), "configurazione")
    asset = con.execute("SELECT * FROM media_assets WHERE id=? AND tenant_id=?", (asset_id, tenant["id"])).fetchone()
    if not asset or asset["kind"] not in ("audio", "video"):
        raise LLMError("Il file n. %d non è un audio o un video dell'Archivio Media di questa azienda." % asset_id)
    language = str(language or "").strip().lower()
    if language and not LANG_RE.fullmatch(language):
        raise LLMError("La lingua si scrive con il suo codice di due lettere (it, en, fr...).")
    path = str(media.tenant_dir(tenant["id"]) / asset["stored_name"])
    if not media.STORED_NAME.fullmatch(asset["stored_name"]) or not os.path.isfile(path):
        raise LLMError("Il file n. %d non è più sul disco." % asset_id)
    ext = asset["stored_name"].rsplit(".", 1)[-1]
    caller = llm.Caller(con, tenant["id"], user["id"])
    alias, chain = _chain(con, "trascrizione")
    work = tempfile.mkdtemp(prefix="sfb-ascolto-")
    spend = _Spend(con, tenant)
    try:
        upload, name, mime = _for_transcription(path, ext, asset["kind"], work)
        measured = _seconds(path, _probe(path))

        def prepare(row):
            s = _settings(row)
            return s, _problem(row, s, alias, caller, tenant) or spend.take(row, _quantity(row, seconds=measured))

        def call(row, s):
            return ADAPTERS[row["adapter"]]["transcribe"](s, upload, name, mime, language)
        res, row, s, failures, error = gateway._dispatch(con, alias, chain, False, prepare, call, caller)
        if error is not None:
            gateway._record(con, caller, alias, "trascrizione", row, s, "errore", (0, 0), failures, error)
            raise error
        seconds = measured if measured is not None else res["seconds"]
        gateway._record(con, caller, alias, "trascrizione", row, s, "ok", (0, 0), failures, quantity=_quantity(row, seconds=seconds))
        text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", res["text"]).strip()[:TRANSCRIPT_MAX]
        return {"text": text, "seconds": seconds, "asset": dict(asset), "provider": row["provider"]}
    finally:
        spend.release()
        shutil.rmtree(work, ignore_errors=True)


# ---------- immagini e clip: lavori asincroni ----------

def enqueue(con, tenant, user, agent_id, kind, prompt, title=""):
    """Mette in coda un'immagine («immagine») o una clip («video»). Controlla subito che almeno un fornitore sia pronto, così chi chiede
    sa adesso se qualcosa manca. Ritorna il numero del lavoro."""
    tenant = _tenant(con, tenant["id"]) or tenant
    blocked = _blocked(con, tenant)
    if blocked:
        raise _why(LLMError(blocked), "configurazione")
    prompt = str(prompt or "").strip()
    if not prompt:
        raise LLMError("Manca la descrizione di quello che va creato.")
    if len(prompt) > PROMPT_MAX:
        raise LLMError("La descrizione è troppo lunga: al massimo %d caratteri." % PROMPT_MAX)
    caller = llm.Caller(con, tenant["id"], user["id"])
    alias, chain = _chain(con, kind)
    problems = [_problem(row, _settings(row), alias, caller, tenant) for row in chain]
    if not chain or all(p is not None for p in problems):
        raise next((p for p in problems if p is not None), None) or gateway._why(LLMError(
            "Nessun fornitore di «%s» serve le aziende in questo momento: il gestore ne mette uno «Attivo» nel pannello, sezione «Registro dei modelli»." % alias),
            "configurazione")
    with db.transaction(con):  # contare e mettere in coda insieme: richieste contemporanee non superano il limite
        active = con.execute("SELECT COUNT(*) FROM media_jobs WHERE tenant_id=? AND status IN ('in_coda','invio','inviato','controllo')",
                             (tenant["id"],)).fetchone()[0]
        if active >= MAX_ACTIVE:
            raise LLMError("Ci sono già %d immagini o clip in preparazione per questa azienda: aspetta che ne finisca una." % MAX_ACTIVE)
        cur = con.execute("INSERT INTO media_jobs(tenant_id,requested_by,agent_id,kind,alias,prompt,title,created_at) VALUES(?,?,?,?,?,?,?,?)",
                          (tenant["id"], user["id"], agent_id, kind, alias, prompt, str(title or "")[:120], db.now()))
        audit.record(con, tenant["id"], user["id"], "generazione_richiesta", {"id": cur.lastrowid, "tipo": kind})
    return cur.lastrowid


def jobs(con, tenant_id, limit=10):
    return db.rows(con.execute("SELECT id, kind, title, status, provider, asset_ids, error, polls, created_at, done_at FROM media_jobs "
                               "WHERE tenant_id=? ORDER BY id DESC LIMIT ?", (tenant_id, limit)))


# ---------- passi dei lavori rimasti a metà con il database occupato ----------
# Dopo una risposta del fornitore, che fa pagare, il lavoro va salvato: il suo numero presso il fornitore, i file arrivati, la riga nel
# registro delle chiamate. Se in quel momento il database resta occupato oltre l'attesa (succede solo oltre la capacità del server), il
# passo che manca aspetta qui e lo rifà il giro successivo (tick), prima di ogni altra cosa; recover non tocca questi lavori. Un server
# spento prima perde il passo: allora vale recover (un invio a metà si chiude con un errore, un controllo a metà si rifà).

_pending = {}                    # lavoro -> (lavoro, funzione(con) che finisce il passo, «invio» o «consegna»)
_pending_lock = threading.Lock()


def _wait(job, step, what):
    with _pending_lock:
        _pending[job["id"]] = (job, step, what)


def _resume(con):
    """Rifà i passi rimasti a metà, nell'ordine in cui aspettano. Si ferma al primo che trova il database ancora occupato. Ritorna
    (quanti ne ha finiti, True se si è fermato sul database occupato). Un errore che non è il database occupato chiude il lavoro."""
    with _pending_lock:
        waiting = list(_pending.items())
    done = 0
    for job_id, (job, step, what) in waiting:
        try:
            step(con)
        except Exception as e:
            if gateway.busy(e):
                return done, True
            if config.get("SFB_QUIET") != "1":
                traceback.print_exc()
            _forget(job_id, step)
            err = LLMError("Errore imprevisto: %s" % type(e).__name__)
            try:
                _fail(con, job, err)
            except Exception as again:
                if not gateway.busy(again):
                    raise
                _wait(job, lambda c, j=job: _fail(c, j, err), "errore")
                return done, True
            continue
        _forget(job_id, step)
        done += 1
    return done, False


def _forget(job_id, step):
    with _pending_lock:
        if job_id in _pending and _pending[job_id][1] is step:  # il passo può averne lasciato un altro al suo posto
            _pending.pop(job_id, None)


def _route_of(job):
    """La riga del registro com'era all'invio (unità e prezzo dell'invio): serve per il registro delle chiamate anche se nel frattempo
    il gestore l'ha cambiata o tolta."""
    if not job["provider"]:
        return None, None
    return ({"id": job["route_id"], "provider": job["provider"], "adapter": job["adapter"], "kind": job["kind"], "unit": job["unit"],
             "price_micro": job["price_micro"], "price_out_micro": None}, {"model": job["model"]})


def _fail(con, job, message, record=True, failures=None):
    """Il lavoro finisce con un errore: resta scritto, l'azienda lo legge nelle novità, e (se c'era una chiamata) nel registro delle chiamate."""
    done = con.execute("UPDATE media_jobs SET status='errore', error=?, done_at=? WHERE id=? AND status<>'fatto' AND status<>'errore'",
                       (str(message)[:600], db.now(), job["id"])).rowcount
    if not done:
        return
    if record:
        row, s = _route_of(job)
        gateway._record(con, llm.Caller(con, job["tenant_id"], job["requested_by"]), job["alias"], job["kind"], row, s, "errore", (0, 0),
                        failures if failures is not None else json.loads(job["fallback"] or "[]"), message)
    if job["kind"] == "immagine":
        news.add(con, job["tenant_id"], "video", "Immagine non riuscita (lavoro n. %d)" % job["id"], str(message)[:600])
    else:
        news.add(con, job["tenant_id"], "video", "Clip non riuscita (lavoro n. %d)" % job["id"], str(message)[:600])
    audit.record(con, job["tenant_id"], job["requested_by"], "generazione_finita", {"id": job["id"], "tipo": job["kind"], "esito": "errore"})


def _later(con, job, now, failed=False):
    """Il lavoro torna ad aspettare: si ricontrolla tra un po' (pause crescenti), o dopo un minuto se il controllo non è riuscito."""
    if failed:
        con.execute("UPDATE media_jobs SET status='inviato', failures=failures+1, next_check_at=? WHERE id=? AND status='controllo'", (now + 60, job["id"]))
    else:  # il primo controllo arriva dopo POLL_DELAYS[0] dall'invio; i successivi dopo le pause seguenti
        delay = POLL_DELAYS[min(job["polls"] + 1, len(POLL_DELAYS) - 1)]
        con.execute("UPDATE media_jobs SET status='inviato', failures=0, polls=polls+1, next_check_at=? WHERE id=? AND status='controllo'",
                    (now + delay, job["id"]))


def _submit(con, job, now):
    tenant = _tenant(con, job["tenant_id"])
    blocked = _blocked(con, tenant)
    if blocked:  # nessuna chiamata è partita: niente da scrivere nel registro delle chiamate
        return _fail(con, job, blocked, record=False)
    caller = llm.Caller(con, job["tenant_id"], job["requested_by"])
    try:
        alias, chain = _chain(con, job["kind"])
    except LLMError as e:
        return _fail(con, job, e, record=False)

    def prepare(row):
        s = _settings(row)
        return s, _problem(row, s, alias, caller, tenant)

    def call(row, s):
        return ADAPTERS[row["adapter"]]["submit"](s, job["kind"], job["prompt"])
    res, row, s, failures, error = gateway._dispatch(con, alias, chain, False, prepare, call, caller)
    if error is not None:
        gateway._record(con, caller, alias, job["kind"], row, s, "errore", (0, 0), failures, error)
        try:
            return _fail(con, job, error, record=False)
        except Exception as e:
            if not gateway.busy(e):
                raise
            _wait(job, lambda c: _fail(c, job, error, record=False), "errore")
            return None
    snapshot = {"route_id": row["id"], "provider": row["provider"], "adapter": row["adapter"], "model": s["model"], "unit": row["unit"],
                "price_micro": row["price_micro"], "fallback": json.dumps(failures, ensure_ascii=False)}
    job.update(snapshot)
    files = res.get("files")  # il fornitore ha risposto subito con il risultato (immagini), oppure ha preso il lavoro (remote_id)
    status, remote, check_at = ("controllo", None, None) if files is not None else ("inviato", res["remote_id"], now + POLL_DELAYS[0])

    def save(c):
        """Fornitore, prezzo e stato del lavoro in una scrittura sola: senza, un lavoro inviato (e pagato) non si potrebbe più seguire."""
        if c.execute("UPDATE media_jobs SET route_id=?, provider=?, adapter=?, model=?, unit=?, price_micro=?, fallback=?, submitted_at=?, "
                     "status=?, remote_id=COALESCE(?, remote_id), next_check_at=COALESCE(?, next_check_at), claimed_at=? WHERE id=? AND status='invio'",
                     (row["id"], row["provider"], row["adapter"], s["model"], row["unit"], row["price_micro"], snapshot["fallback"], now,
                      status, remote, check_at, now, job["id"])).rowcount != 1:
            return  # il lavoro non è più da inviare (cancellato con l'azienda, o chiuso)
        if files is not None:
            _deliver(c, dict(job, status="controllo"), files, now, final=True)
    try:
        save(con)
    except Exception as e:
        if not gateway.busy(e):
            raise
        _wait(job, save, "invio")
    return None


def _check(con, job, now):
    route = con.execute("SELECT * FROM model_routes WHERE id=?", (job["route_id"],)).fetchone()
    if "status" not in ADAPTERS.get(job["adapter"], {}):  # risultato arrivato subito (immagini compatibili OpenAI): niente da ricontrollare
        return _fail(con, job, LLMError(LOST_RESULT))
    if not route or route["adapter"] != job["adapter"]:
        return _fail(con, job, LLMError("Il fornitore di questo lavoro non è più nel registro: il lavoro non si può più controllare."))
    s = _settings(dict(route))
    if registry.secret_of(dict(route))[1] is not None:
        return _fail(con, job, LLMError("La chiave del fornitore di questo lavoro non si legge più: il gestore la riscrive nel pannello, sezione "
                                        "«Registro dei modelli», e chiede di nuovo il lavoro."))
    if now - (job["submitted_at"] or now) > JOB_MINUTES[job["kind"]] * 60:
        return _fail(con, job, LLMError("Il fornitore non ha finito il lavoro entro %d minuti: lo si dà per perso." % JOB_MINUTES[job["kind"]]))
    try:
        state, refs = ADAPTERS[job["adapter"]]["status"](s, job["remote_id"])
    except LLMError as e:
        if e.reason == "fallito" or e.status in (400, 401, 403, 404, 410, 422):
            return _fail(con, job, e)
        if job["failures"] + 1 >= MAX_FAILURES:
            return _fail(con, job, LLMError("Il fornitore non risponde ai controlli del lavoro (%d volte di fila): %s" % (MAX_FAILURES, e)))
        return _later(con, job, now, failed=True)
    if state != "fatto":
        return _later(con, job, now)
    return _deliver(con, job, refs, now, final=False)


def _deliver(con, job, refs, now, final):
    """Scarica i file del risultato, li controlla e li mette nell'Archivio Media. `final`: il risultato non si può chiedere di nuovo al
    fornitore (immagini che rispondono subito), quindi uno scaricamento non riuscito chiude il lavoro invece di farlo riprovare.
    Con il database occupato oltre l'attesa il passo aspetta (_wait) e il giro dopo lo rifà: i file già entrati nell'archivio non si
    doppiano (stesso contenuto, stesso file) e la chiamata si scrive una volta sola, insieme alla chiusura del lavoro."""
    try:
        return _deliver_once(con, job, refs, now, final)
    except Exception as e:
        if not gateway.busy(e):
            raise
        _wait(job, lambda c: _deliver_once(c, job, refs, int(time.time()), final), "consegna")
        return None


def _deliver_once(con, job, refs, now, final):
    tenant = _tenant(con, job["tenant_id"])
    expected = "immagine" if job["kind"] == "immagine" else "video"
    stored, seconds, problem, transient = [], 0.0, None, False
    work = tempfile.mkdtemp(prefix="sfb-generato-")
    try:
        for n, ref in enumerate(refs[:MAX_FILES]):
            path = os.path.join(work, "file-%d" % n)
            try:
                _fetch(ref, path, _file_limit(job["kind"]))
                asset, info = _store(con, tenant, job["requested_by"], path, expected, job["title"],
                                     "Immagine generata" if expected == "immagine" else "Clip generata")
            except LLMError as e:
                problem, transient = e, transient or e.reason in ("connessione", "attesa")
                continue
            stored.append(asset["id"])
            if expected == "video":
                seconds += _seconds(path, info) or 0.0
            if expected == "video" or len(stored) >= MAX_FILES:
                break  # di un video basta il primo che torna
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not stored:
        if transient and not final and job["failures"] + 1 < MAX_FAILURES:
            return _later(con, job, now, failed=True)  # il risultato resta dal fornitore: si riprova a scaricarlo tra un minuto
        return _fail(con, job, problem or LLMError("Il fornitore ha finito il lavoro ma nel risultato non c'è nessun file."))
    row, s = _route_of(job)
    quantity = _quantity(row, seconds=seconds if seconds else None, files=len(stored)) if row else None
    cap = (tenant or {}).get("monthly_euro_cap_micro") or 0
    before = gateway.month_cost_micro(con, job["tenant_id"]) if cap else 0
    with db.transaction(con):  # chiusura del lavoro e riga del registro insieme: rifatte dopo un database occupato, non contano due volte
        if con.execute("UPDATE media_jobs SET status='fatto', asset_ids=?, error='', done_at=? WHERE id=? AND status NOT IN ('fatto','errore')",
                       (json.dumps(stored), db.now(), job["id"])).rowcount != 1:
            return None
        gateway._record(con, llm.Caller(con, job["tenant_id"], job["requested_by"]), job["alias"], job["kind"], row, s, "ok", (0, 0),
                        json.loads(job["fallback"] or "[]"), quantity=quantity)
    try:
        _delivered(con, job, stored, cap, before)
    except Exception as e:  # il lavoro è chiuso e scritto: con il database occupato si perde solo l'avviso
        if not gateway.busy(e):
            raise
        if config.get("SFB_QUIET") != "1":
            sys.stderr.write("lavoro media n. %d finito, avviso non scritto: database occupato\n" % job["id"])
    return None


def _delivered(con, job, stored, cap, before):
    """Gli avvisi di un lavoro finito: alla soglia dell'80% del tetto in euro, e il file pronto."""
    if cap and before < 0.8 * cap <= gateway.month_cost_micro(con, job["tenant_id"]):  # come in chat: una volta sola, alla soglia
        news.add(con, job["tenant_id"], "consumi", "Spesa all'80% del tetto del mese",
                 "L'azienda ha speso l'80%% dei %s euro del mese (costo stimato di testo, voce, trascrizioni, immagini e video). Al 100%% "
                 "gli agenti si fermano fino al mese prossimo, salvo che il gestore alzi il tetto." % registry.money(cap))
    numbers = ", ".join(str(a) for a in stored)
    if job["kind"] == "immagine":
        news.add(con, job["tenant_id"], "video", "Immagine pronta (lavoro n. %d)" % job["id"],
                 "È nell'Archivio Media, file n. %s. Il Video Editor la usa come le altre immagini." % numbers)
    else:
        news.add(con, job["tenant_id"], "video", "Clip pronta (lavoro n. %d)" % job["id"],
                 "È nell'Archivio Media, file n. %s. Il Video Editor la monta come le altre clip." % numbers)
    audit.record(con, job["tenant_id"], job["requested_by"], "generazione_finita", {"id": job["id"], "tipo": job["kind"], "esito": "ok", "file": stored})


def recover(con, now, at_start=False):
    """Lavori rimasti a metà di un passo. All'avvio del server nessun passo può essere in corso; durante, vale chi è fermo da troppo.
    - «invio»: non si sa se il fornitore l'abbia preso. Non si rimanda (si pagherebbe due volte): finisce con un errore che lo spiega.
    - «controllo»: controllare e scaricare si possono ripetere senza danni: il lavoro torna ad aspettare il prossimo controllo. Tranne un
      risultato arrivato subito (immagini compatibili OpenAI), che non si può chiedere di nuovo: finisce con un errore che lo spiega."""
    limit = now if at_start else now - STALE_SECONDS
    with _pending_lock:
        waiting = sorted(_pending)  # questi hanno un passo che aspetta il database (vedi _resume): non sono fermi
    for job in db.rows(con.execute("SELECT * FROM media_jobs WHERE status='invio' AND claimed_at<=?", (limit,))):
        if job["id"] in waiting:
            continue
        _fail(con, job, LLMError("Il server si è fermato mentre mandava il lavoro al fornitore: per non pagarlo due volte non lo rimando da solo. "
                                 "Se serve ancora, chiedilo di nuovo."))
    for job in db.rows(con.execute("SELECT * FROM media_jobs WHERE status='controllo' AND claimed_at<=?", (limit,))):
        if job["id"] in waiting:
            continue
        if "status" in ADAPTERS.get(job["adapter"], {}):
            con.execute("UPDATE media_jobs SET status='inviato', next_check_at=? WHERE id=? AND status='controllo'", (now, job["id"]))
        else:
            _fail(con, job, LLMError(LOST_RESULT))


def _claim(con, now):
    """Il prossimo lavoro da far avanzare, preso in modo che nessun altro lo prenda: in coda da inviare, o inviato e da ricontrollare."""
    row = con.execute("SELECT j.* FROM media_jobs j JOIN tenants t ON t.id=j.tenant_id WHERE t.active=1 AND t.stopped=0 AND "
                      "(j.status='in_coda' OR (j.status='inviato' AND j.next_check_at<=?)) ORDER BY j.next_check_at, j.id LIMIT 1", (now,)).fetchone()
    if not row:
        return None
    step = "invio" if row["status"] == "in_coda" else "controllo"
    if con.execute("UPDATE media_jobs SET status=?, claimed_at=? WHERE id=? AND status=?", (step, now, row["id"], row["status"])).rowcount != 1:
        return None
    return dict(row, status=step, claimed_at=now)


def tick(now=None, limit=10):
    """Fa avanzare di un passo i lavori pronti (al massimo `limit`): invio, controllo, scaricamento. Ritorna quanti passi ha fatto.
    `now` (secondi) serve alle prove: fa passare il tempo delle pause senza aspettarle."""
    now = int(time.time() if now is None else now)
    con = db.connect()
    try:
        done, stuck = _resume(con)
        if stuck:  # il database è ancora occupato: il resto del giro aspetterebbe una seconda volta
            return done
        try:
            recover(con, now)
            while done < limit:
                job = _claim(con, now)
                if job is None:
                    break
                done += _step(con, job, now)
        except Exception as e:
            if not gateway.busy(e):
                raise
        return done
    finally:
        con.close()


def _step(con, job, now):
    """Un passo di un lavoro preso da _claim. Ritorna 1; con il database occupato alza l'errore, così il giro si ferma lì."""
    try:
        (_submit if job["status"] == "invio" else _check)(con, job, now)
    except Exception as e:  # un lavoro rotto non ferma gli altri
        if gateway.busy(e):  # il database è rimasto occupato oltre l'attesa: nessun errore da scrivere, si riprova al giro dopo
            if job["status"] == "controllo" and job["id"] not in _pending:
                _wait(job, lambda c, j=job: _later(c, j, int(time.time()), failed=True), "consegna")
            if config.get("SFB_QUIET") != "1":
                sys.stderr.write("lavoro media n. %d: database occupato, riprovo al giro dopo\n" % job["id"])
            raise
        if config.get("SFB_QUIET") != "1":
            traceback.print_exc()
        _fail(con, job, LLMError("Errore imprevisto: %s" % type(e).__name__))
    return 1


def start():
    """Il thread dei lavori media. SFB_MEDIA_RUNNER=0 lo spegne (le prove chiamano tick() da sole)."""
    global _thread
    if config.get("SFB_MEDIA_RUNNER", "1") == "0" or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    con = db.connect()
    try:
        recover(con, int(time.time()), at_start=True)
    finally:
        con.close()

    def loop():
        while not _stop.is_set():
            try:
                if not tick():
                    _stop.wait(POLL)
            except Exception:
                traceback.print_exc()
                _stop.wait(10)
    _thread = threading.Thread(target=loop, name="sfb-media", daemon=True)
    _thread.start()
    return True


def stop():
    _stop.set()
