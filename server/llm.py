"""Chiamate ai modelli: gli adattatori di testo e visione (API Messages di Anthropic; Chat Completions per Kimi, ChatGPT, Ollama e
qualunque servizio compatibile) e il trasporto, con i tentativi ripetuti.

Chi chiama usa sempre un alias (claude, kimi, chatgpt, locale, o uno scritto dal gestore nel registro dei modelli): chat() passa la
richiesta al gateway (gateway.py), che sceglie il fornitore dal registro (registry.py) e, se serve, passa al successivo.

Formato interno dei messaggi, uguale per tutti i provider:
  {"role": "user", "content": "..."}
  {"role": "user", "content": [{"type": "text", "text": "..."}, {"type": "image", "media_type": "image/png", "data": "<base64>"}
                               oppure {"type": "image", "url": "https://..."}]}          (visione)
  {"role": "assistant", "content": "...", "tool_calls": [{"id","name","input"}], "raw": <messaggio originale>}
  {"role": "tool", "tool_call_id": "...", "name": "...", "content": "..."}
"""
from __future__ import annotations

import collections
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

DEMO_BASE = None  # impostato da app.py quando parte il modello finto
DEMO_SERVER = None  # il modello finto stesso: le prove ne leggono le richieste ricevute


class LLMError(Exception):
    """Errore di un modello. Quando nasce da una chiamata porta `status` (codice HTTP del fornitore) o `reason`
    («attesa», «connessione», «risposta», «configurazione»): il gateway li usa per decidere se passare al fornitore successivo."""
    status = None
    reason = None


# Chi sta chiamando un modello: la connessione al database, l'azienda (0 = la piattaforma) e la persona. `purpose` «clienti» per gli
# agenti, «prova» per la Prova dei modelli (che prova anche i fornitori «in prova»). Serve al gateway per scrivere ogni chiamata.
Caller = collections.namedtuple("Caller", "con tenant_id user_id purpose", defaults=(None, 0, None, "clienti"))


def settings(model_id, tenant_keys=None, allow_platform=True, demo=True):
    """Ritorna tipo di API, indirizzo, chiave e nome del modello per kimi / claude / chatgpt / locale (i quattro fornitori di sempre).
    `allow_platform` falso = vale solo la chiave dell'azienda (aziende registrate da sole).
    `demo` falso = i valori scritti nelle impostazioni, anche in demo (il pannello li mostra così)."""
    keys = tenant_keys or {}
    platform = config.get if allow_platform else (lambda name, default="": default)
    if model_id == "claude":
        s = {"kind": "anthropic", "base": config.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
             "key": keys.get("anthropic_api_key") or platform("ANTHROPIC_API_KEY"),
             "model": config.get("CLAUDE_MODEL", "claude-sonnet-5-5"), "key_name": "ANTHROPIC_API_KEY"}
    elif model_id == "kimi":
        s = {"kind": "openai", "base": config.get("KIMI_BASE_URL", "https://api.moonshot.ai/v1"),
             "key": keys.get("moonshot_api_key") or platform("MOONSHOT_API_KEY"),
             "model": config.get("KIMI_MODEL", "kimi-k3"), "key_name": "MOONSHOT_API_KEY",
             # Kimi K3 ragiona sempre, e di suo al massimo: per i lavori d'ufficio il gestore può chiedergli di ragionare meno (più svelto, meno token)
             "effort": config.get("KIMI_REASONING_EFFORT", "").strip().lower()}
    elif model_id == "chatgpt":
        s = {"kind": "openai", "base": config.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
             "key": keys.get("openai_api_key") or platform("OPENAI_API_KEY"),
             "model": config.get("OPENAI_MODEL", ""), "key_name": "OPENAI_API_KEY"}
    elif model_id == "locale":  # Ollama o qualunque servizio compatibile con Chat Completions, accanto al server
        s = {"kind": "openai", "base": platform("OLLAMA_BASE_URL"), "key": "ollama",
             "model": config.get("OLLAMA_MODEL", "llama3.1"), "key_name": "OLLAMA_BASE_URL"}
    else:
        raise LLMError("Modello sconosciuto.")
    if demo and config.demo_mode() and DEMO_BASE:
        s.update(base=DEMO_BASE if s["kind"] == "anthropic" else DEMO_BASE + "/v1", key="demo",
                 model=s["model"] or "demo")
    return s


def configured(model_id, tenant_keys=None, allow_platform=True, con=None):
    """Vero se almeno un fornitore dell'alias che serve le aziende è pronto a rispondere (vedi gateway.configured)."""
    from . import gateway
    return gateway.configured(model_id, tenant_keys, allow_platform, con)


def builtin_problem(model_id, s, allow_platform, post=None):
    """Che cosa manca a uno dei quattro fornitori di sempre per rispondere (un LLMError da alzare), oppure None.
    Sono i controlli e i messaggi di prima del registro, nello stesso ordine."""
    if model_id == "locale" and not s["base"] and not post:
        err = LLMError("Nessun modello locale disponibile: serve Ollama accanto al server (il gestore ne scrive l'indirizzo nel pannello, "
                       "Impostazioni della piattaforma, gruppo «Modelli») oppure sul computer dell'azienda, con il launcher aperto.")
    elif not s["key"]:
        if not allow_platform:
            err = LLMError("Manca la chiave API di questo modello: un amministratore la inserisce nel Centro di controllo, "
                           "scheda Collegamenti, alla voce «Chiavi API dei modelli».")
        else:
            err = LLMError("Manca la chiave API per questo modello (%s): il gestore la inserisce nel pannello, Impostazioni della piattaforma, "
                           "gruppo «Modelli»; oppure un amministratore mette la chiave dell'azienda nei Collegamenti." % s["key_name"])
    elif not s["model"]:
        err = LLMError("Manca il nome del modello ChatGPT: il gestore lo scrive nel pannello, Impostazioni della piattaforma, "
                       "gruppo «Modelli» (i nomi cambiano spesso: va copiato dal sito di OpenAI).")
    else:
        return None
    err.reason = "configurazione"
    return err


def timeout():
    """Secondi di attesa per una risposta: dal pannello o dal file, sempre tra 2 e 900."""
    return max(2, min(900, config.get_int("SFB_LLM_TIMEOUT", 120)))


# I fornitori dei modelli ogni tanto rispondono «sono sovraccarico, riprova» oppure la connessione cade prima della risposta.
# Sono guasti di un attimo: si riprova due volte, con una piccola pausa, prima di dirlo a chi sta lavorando. Una chiave sbagliata
# o una richiesta rifiutata non si riprovano (darebbero lo stesso errore), e nemmeno un'attesa scaduta (si è già aspettato abbastanza).
RETRY_STATUS = (429, 500, 502, 503, 504, 529)
PAUSES = (1.0, 3.0)


def _pause(attempt, retry_after=None):
    try:
        asked = float(retry_after)
    except (TypeError, ValueError):
        asked = 0
    return asked if 0 < asked <= 10 else PAUSES[attempt]


HIDDEN = "[chiave nascosta]"


def hide_secrets(text, secrets, limit=None):
    """Toglie da un testo scritto da un fornitore le chiavi che gli abbiamo mandato, poi (se c'è `limit`) lo accorcia. In quest'ordine:
    accorciando prima, una chiave a cavallo del taglio lascerebbe fuori il suo inizio. Si toglie anche la chiave ripetuta in un'altra forma
    (dentro un JSON, con «\\/», codificata con %) e l'inizio di una chiave rimasto in fondo al pezzo di risposta che si legge."""
    text = str(text or "")
    for secret in secrets:
        secret = str(secret or "")
        if len(secret) < 8:
            continue
        forms = {secret, json.dumps(secret)[1:-1], secret.replace("/", "\\/"), urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret)}
        for form in sorted(forms, key=len, reverse=True):
            text = text.replace(form, HIDDEN)
        for n in range(len(secret) - 1, 7, -1):
            if text.endswith(secret[:n]):
                text = text[:-n] + HIDDEN
                break
    return text[:limit] if limit else text


def header_secrets(headers):
    """Le chiavi che una richiesta porta nelle intestazioni (Authorization senza «Bearer »/«Key », x-api-key, xi-api-key e simili)."""
    out = []
    for name, value in (headers or {}).items():
        low = str(name).lower()
        if low == "authorization" or any(w in low for w in ("key", "token", "secret")):
            value = str(value or "")
            out.append(value.split(" ", 1)[1] if value.startswith(("Bearer ", "Key ", "Basic ")) else value)
    return out


def _hide(text, headers, limit=None):
    """Un fornitore può ripetere la chiave nel suo messaggio d'errore: lì non deve restare (finirebbe nel registro e a chi lavora)."""
    return hide_secrets(text, header_secrets(headers), limit)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # un reindirizzamento diventa un errore: la chiave non segue l'indirizzo nuovo
        return None


# Le chiamate ai modelli non seguono i reindirizzamenti: urllib li seguirebbe portandosi dietro l'intestazione con la chiave, verso
# qualunque indirizzo scelto dal fornitore (anche della rete interna, come 169.254.169.254).
_OPENER = urllib.request.build_opener(_NoRedirect)


def _post(url, headers, body):
    data = json.dumps(body).encode("utf-8")
    for attempt in range(len(PAUSES) + 1):
        last = attempt == len(PAUSES)
        req = urllib.request.Request(url, data=data, method="POST", headers=dict({"Content-Type": "application/json"}, **headers))
        try:
            with _OPENER.open(req, timeout=timeout()) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read(800).decode("utf-8", "replace")
            if e.code in RETRY_STATUS and not last:
                time.sleep(_pause(attempt, e.headers.get("Retry-After")))
                continue
            err = LLMError("Il modello ha risposto con errore %d: %s" % (e.code, _hide(detail, headers, 400)))
            err.status = e.code
            raise err
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            if isinstance(e, socket.timeout) or isinstance(getattr(e, "reason", None), socket.timeout) or "timed out" in str(e):
                err = LLMError("Il modello non ha risposto entro %d secondi. Riprova; se succede spesso con un modello che ragiona a lungo, il gestore può "
                               "alzare l'attesa o abbassare il ragionamento nel pannello, Impostazioni della piattaforma, gruppo «Modelli»." % timeout())
                err.reason = "attesa"
                raise err
            if not last:
                time.sleep(_pause(attempt))
                continue
            err = LLMError("Modello non raggiungibile: %s" % getattr(e, "reason", e))
            err.reason = "connessione"
            raise err
        except ValueError:
            err = LLMError("Risposta del modello non leggibile.")
            err.reason = "risposta"
            raise err


# ---------- Anthropic Messages ----------

def _anthropic_content(content):
    """Testo e immagini (formato interno) nei blocchi di Anthropic. Un testo semplice resta com'è."""
    if not isinstance(content, list):
        return content
    out = []
    for p in content:
        if p.get("type") == "image" and "source" not in p:
            out.append({"type": "image", "source": {"type": "base64", "media_type": p.get("media_type"), "data": p.get("data")} if p.get("data")
                        else {"type": "url", "url": p.get("url")}})
        elif p.get("type") == "text" and set(p) <= {"type", "text"}:
            out.append({"type": "text", "text": p.get("text") or ""})
        else:
            out.append(p)  # già nel formato di Anthropic
    return out


def _anthropic_messages(messages):
    out = []
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": _anthropic_content(m["content"])})
        elif m["role"] == "assistant":
            if m.get("raw") is not None:
                content = m["raw"]  # blocchi originali, da rimandare invariati
            else:
                content = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                for tc in m.get("tool_calls") or []:
                    content.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["input"]})
            out.append({"role": "assistant", "content": content or [{"type": "text", "text": "."}]})
        else:  # risultati degli strumenti: tutti nello stesso messaggio utente
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
    return out


def _call_anthropic(s, system, messages, tools):
    body = {"model": s["model"], "max_tokens": config.get_int("SFB_MAX_TOKENS", 2048), "system": system,
            "messages": _anthropic_messages(messages)}
    if tools:
        body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["schema"]} for t in tools]
    res = _post(s["base"].rstrip("/") + "/v1/messages",
                {"x-api-key": s["key"], "anthropic-version": "2023-06-01"}, body)
    content = res.get("content") or []
    text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
    calls = [{"id": b["id"], "name": b["name"], "input": b.get("input") or {}} for b in content if b.get("type") == "tool_use"]
    usage = res.get("usage") or {}
    return {"text": text, "tool_calls": calls, "raw": content,
            "usage": (int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0))}


# ---------- Chat Completions (Kimi, ChatGPT, Ollama e servizi compatibili) ----------

def _openai_content(content):
    """Testo e immagini (formato interno) nelle parti di Chat Completions. Un testo semplice resta com'è."""
    if not isinstance(content, list):
        return content
    out = []
    for p in content:
        if p.get("type") == "image":
            url = "data:%s;base64,%s" % (p.get("media_type"), p.get("data")) if p.get("data") else p.get("url")
            out.append({"type": "image_url", "image_url": {"url": url}})
        elif p.get("type") == "text":
            out.append({"type": "text", "text": p.get("text") or ""})
        else:
            out.append(p)
    return out


def _openai_messages(system, messages):
    out = [{"role": "system", "content": system}]
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": _openai_content(m["content"])})
        elif m["role"] == "assistant":
            if m.get("raw") is not None:
                out.append(m["raw"])  # invariato: alcuni modelli richiedono i loro campi di ragionamento
            else:
                msg = {"role": "assistant", "content": m.get("content") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": tc["id"], "type": "function",
                                          "function": {"name": tc["name"], "arguments": json.dumps(tc["input"], ensure_ascii=False)}}
                                         for tc in m["tool_calls"]]
                out.append(msg)
        else:
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
    return out


def _call_openai(s, system, messages, tools, post=None):
    body = {"model": s["model"], "messages": _openai_messages(system, messages)}
    if s.get("effort") in ("low", "high", "max"):
        body["reasoning_effort"] = s["effort"]
    if tools:
        body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                         "parameters": t["schema"]}} for t in tools]
    res = (post or _post)(s["base"].rstrip("/") + "/chat/completions", {"Authorization": "Bearer " + s["key"]}, body)
    try:
        msg = res["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        err = LLMError("Risposta del modello senza contenuto.")
        err.reason = "risposta"
        raise err
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {"_argomenti_non_validi": str(fn.get("arguments"))[:500]}
        calls.append({"id": tc.get("id") or "call", "name": fn.get("name") or "", "input": args})
    usage = res.get("usage") or {}
    return {"text": msg.get("content") or "", "tool_calls": calls, "raw": msg,
            "usage": (int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))}


def chat(model_id, system, messages, tools, tenant_keys=None, allow_platform=True, post=None, who=None, route=None):
    """Chiede una risposta all'alias `model_id` attraverso il gateway, che sceglie il fornitore dal registro dei modelli.
    `post`: funzione che recapita la richiesta al posto della chiamata diretta (modello sul computer del cliente).
    `who`: chi chiama (Caller), per scrivere la chiamata nel registro delle chiamate. `route`: un fornitore preciso del registro, senza
    passare ad altri (la Prova dei modelli prova i fornitori uno per uno)."""
    from . import gateway
    return gateway.chat(model_id, system, messages, tools, tenant_keys, allow_platform, post, who, route)
