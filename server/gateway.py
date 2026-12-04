"""Gateway dei modelli: ogni chiamata a un modello passa da qui (llm.chat la gira a chat()). Solo libreria standard.

Come va una chiamata:
1. L'alias chiesto diventa l'elenco dei suoi fornitori (registry.routes), nell'ordine del registro: prima gli attivi, poi quelli in
   dismissione. Quelli «in prova» li usa solo la Prova dei modelli, che prova i fornitori uno per uno (`route`).
2. Si salta un fornitore che a questa richiesta non può rispondere (_problem): non configurato; chiave che non si decifra o salvata in
   chiaro fuori dalla demo; della piattaforma, quando l'azienda usa solo le proprie chiavi; che non legge immagini, quando la richiesta
   ne ha; senza prezzo, per un alias nuovo chiamato per un'azienda con i crediti accesi.
3. Si chiama il primo che resta, con l'adattatore del suo tipo di API (CALLS). Dentro un fornitore restano i tentativi di sempre
   (llm._post: 429, 5xx, 529 e connessione caduta, tre tentativi con pause brevi).
4. Se il fornitore fallisce per colpa sua si passa al successivo dello stesso alias (switchable): limite (429), guasto (5xx, 529),
   attesa scaduta, connessione caduta, chiave rifiutata (401, 403), pagamento richiesto (402), modello o indirizzo sbagliato (404, 405),
   risposta illeggibile. Non si passa se la richiesta è sbagliata nostra (400, 413, 422): darebbe lo stesso errore ovunque, o peggio
   si andrebbe a cercare un fornitore che accetta quello che un altro ha rifiutato.
5. Dentro un giro di strumenti non si cambia fornitore (_pinned): se nella conversazione c'è già la risposta originale di un fornitore
   (`raw`, nel suo formato), si resta su quello e, se cade, la richiesta finisce con il suo errore. Un altro fornitore riceverebbe
   blocchi non suoi: Kimi vuole indietro il suo `reasoning_content`, Claude i suoi blocchi tool_use. E rifare il giro da capo ripeterebbe
   azioni già fatte dagli strumenti.
6. Ogni chiamata lascia una riga in `model_calls`: alias, chi ha risposto, i tentativi falliti prima (fornitore ed errore, mai chiavi),
   token, unità, quantità e costo stimato se il fornitore ha un prezzo. Il tetto mensile delle aziende si conta come prima, in agents.py,
   sulla tabella `usage`.

Tipi di lavoro e cambio di fornitore (SWITCH). Testo e visione cambiano da soli. Immagini, voce e trascrizione, per ora, non cambiano.
I video cambiano fornitore solo lasciando una riga nel registro delle azioni della piattaforma (_notice): un video fatto da un altro
fornitore costa e appare diverso. Gli adattatori di questi tipi, anche a lavori asincroni (invio, poi controllo), si aggiungono a CALLS
e a registry.ADAPTERS e usano lo stesso giro (_dispatch): il registro non cambia.
"""
from __future__ import annotations

import json
import sqlite3
import sys

from . import audit, config, db, llm, registry
from .llm import LLMError

PLATFORM = 0
NO_SWITCH = (400, 413, 422)  # richiesta sbagliata nostra: nessun cambio di fornitore
SWITCH = {"testo": "automatico", "visione": "automatico", "immagine": "mai", "voce": "mai", "trascrizione": "mai", "video": "con_avviso"}
# Un adattatore per ogni tipo di API: riceve le impostazioni del fornitore e la richiesta nel formato interno (llm.py).
CALLS = {
    "anthropic": lambda s, system, messages, tools, post: llm._call_anthropic(s, system, messages, tools),
    "openai": lambda s, system, messages, tools, post: llm._call_openai(s, system, messages, tools, post),
}


class _Blocks(list):
    """La risposta originale di un fornitore in formato Messages (una lista di blocchi): ricorda quale riga del registro l'ha scritta."""
    route = None


class _Message(dict):
    """La risposta originale di un fornitore in formato Chat Completions: ricorda quale riga del registro l'ha scritta."""
    route = None


def _tag(raw, route_id):
    """La stessa risposta, con il segno di chi l'ha scritta. Si serializza come prima: è ancora una lista o un dizionario."""
    if isinstance(raw, list):
        out = _Blocks(raw)
    elif isinstance(raw, dict):
        out = _Message(raw)
    else:
        return raw
    out.route = route_id
    return out


def _pinned(messages):
    """Chi ha cominciato il giro di strumenti di questa richiesta: (id della riga, None); (None, tipo di API) se la risposta originale
    non porta il segno; (None, None) se il giro non è cominciato. Vale l'ultima risposta originale nella conversazione."""
    found = (None, None)
    for m in messages:
        raw = m.get("raw") if m.get("role") == "assistant" else None
        if raw is None:
            continue
        rid = getattr(raw, "route", None)
        found = (rid, None) if rid is not None else (None, "anthropic" if isinstance(raw, list) else "openai")
    return found


def has_images(messages):
    return any(m.get("role") == "user" and isinstance(m.get("content"), list)
               and any(isinstance(p, dict) and p.get("type") == "image" for p in m["content"]) for m in messages)


def switchable(err):
    """Vero se dopo questo errore si può provare il fornitore successivo dello stesso alias."""
    if err.status is not None:
        return err.status not in NO_SWITCH
    return err.reason != "configurazione"  # attesa, connessione, risposta illeggibile, o un errore senza dettagli (il launcher): sì


def _why(err, reason):
    err.reason = reason
    return err


def _settings(row, tenant_keys=None, allow_platform=True):
    """Tipo di API, indirizzo, chiave e nome del modello di un fornitore del registro."""
    if row["builtin"]:  # i quattro di sempre: dalle Impostazioni (e dalle chiavi dell'azienda), come prima del registro
        return llm.settings(row["builtin"], tenant_keys, allow_platform)
    key, _ = registry.secret_of(row)
    return {"kind": row["adapter"], "base": row["base_url"], "key": key, "model": row["model"], "key_name": ""}


def _ready(row, tenant_keys=None, allow_platform=True):
    if row["adapter"] not in CALLS:
        return False
    s = _settings(row, tenant_keys, allow_platform)
    if row["builtin"]:
        return bool(s["key"] and s["model"] and s["base"])
    return bool(allow_platform and s["base"] and s["model"] and registry.secret_of(row)[1] is None)


def route_ready(row):
    """Il fornitore è pronto a rispondere con le chiavi della piattaforma (lo mostra il pannello)."""
    return _ready(row)


def _connection(con):
    """La connessione da usare e se va chiusa qui. Senza database (prima di «manage.py init») valgono le righe di sempre."""
    if con is None and config.db_path().is_file():
        return db.connect(), True
    return con, False


def configured(alias, tenant_keys=None, allow_platform=True, con=None):
    """Vero se almeno un fornitore che serve le aziende per questo alias è pronto a rispondere."""
    con, own = _connection(con)
    try:
        return any(_ready(r, tenant_keys, allow_platform) for r in registry.serving(registry.routes(con, alias)))
    finally:
        if own:
            con.close()


def _problem(row, s, alias, needs, allow_platform, post, caller):
    """Perché questo fornitore non può rispondere a questa richiesta (un LLMError da mostrare se nessuno risponde), oppure None."""
    if row["adapter"] not in CALLS:  # una riga scritta da una versione con più adattatori: si salta, non si rompe la richiesta
        return _why(LLMError("Il fornitore «%s» usa un tipo di API che questa versione non sa chiamare." % row["provider"]), "configurazione")
    if row["builtin"]:
        err = llm.builtin_problem(row["builtin"], s, allow_platform, post)
        if err is not None:
            return err
    else:
        if not allow_platform:
            return _why(LLMError("Il fornitore «%s» è della piattaforma: questa azienda usa solo le proprie chiavi dei modelli." % row["provider"]), "configurazione")
        _, trouble = registry.secret_of(row)
        if trouble == "chiaro":
            return _why(LLMError("La chiave del fornitore «%s» è salvata in chiaro e fuori dalla demo non si usa: il gestore la riscrive nel pannello, "
                                 "sezione «Registro dei modelli», con la cifratura attiva." % row["provider"]), "configurazione")
        if trouble == "cifratura":
            return _why(LLMError("La chiave del fornitore «%s» non si decifra (la chiave di cifratura del server manca o è cambiata): il gestore la "
                                 "riscrive nel pannello, sezione «Registro dei modelli»." % row["provider"]), "configurazione")
        if not row["base_url"] or not row["model"]:
            return _why(LLMError("Il fornitore «%s» non è configurato: il gestore completa indirizzo e nome del modello nel pannello, "
                                 "sezione «Registro dei modelli»." % row["provider"]), "configurazione")
    if needs == "visione" and row["kind"] != "visione":
        return _why(LLMError("Il fornitore «%s» non legge immagini: nel registro è di tipo «testo»." % row["provider"]), "configurazione")
    if caller.tenant_id and alias not in registry.BUILTINS and row["price_micro"] is None:
        from . import credits
        if credits.enabled():  # scelta prudente, da confermare: un alias nuovo senza prezzo non si regala alle aziende con i crediti accesi
            return _why(LLMError("Con i crediti attivi un fornitore senza prezzo non serve le aziende: il gestore scrive il prezzo di «%s» nel pannello, "
                                 "sezione «Registro dei modelli»." % row["provider"]), "configurazione")
    return None


def _notice(con, alias, row, err):
    """Cambio di fornitore «con avviso» (i video): resta una riga nel registro delle azioni della piattaforma, prima di passare oltre."""
    if con is not None:
        audit.record(con, PLATFORM, None, "modello_cambio_fornitore", {"alias": alias, "fornitore": row["provider"], "errore": str(err)[:200]})


def _final(alias, failures, first_problem, failure):
    """L'errore da dare quando nessun fornitore ha risposto. Con un solo fornitore provato è il suo, identico a prima del registro."""
    if not failures:
        return first_problem or _why(LLMError("Nessun fornitore di «%s» serve le aziende in questo momento: il gestore ne mette uno «Attivo» "
                                              "nel pannello, sezione «Registro dei modelli»." % alias), "configurazione")
    if len(failures) == 1:
        return failure
    err = LLMError("Nessun fornitore di «%s» ha risposto (%d provati). L'ultimo, «%s»: %s" % (alias, len(failures), failures[-1]["provider"], failure))
    err.status, err.reason = failure.status, failure.reason
    return err


def _dispatch(con, alias, chain, locked, prepare, call):
    """Il giro sui fornitori, uguale per ogni tipo di lavoro. `prepare(row)` ritorna (impostazioni, problema); `call(row, impostazioni)`
    chiama il fornitore e alza LLMError se fallisce. `locked` = un solo fornitore, senza cambi.
    Ritorna (risposta, riga, impostazioni, tentativi falliti, errore): errore None se qualcuno ha risposto."""
    failures, first_problem, failure, last, skipped = [], None, None, None, None
    for row in chain:
        s, problem = prepare(row)
        if problem is not None:
            first_problem, skipped = first_problem or problem, skipped or (row, s)
            continue
        try:
            return call(row, s), row, s, failures, None
        except LLMError as e:
            failures.append({"route_id": row["id"], "provider": row["provider"], "status": e.status, "error": str(e)[:300]})
            failure, last = e, (row, s)
            policy = SWITCH.get(row["kind"], "mai")
            if locked or policy == "mai" or not switchable(e):
                break
            if policy == "con_avviso":
                _notice(con, alias, row, e)
    row, s = last or skipped or (None, None)  # nel registro delle chiamate: l'ultimo che ha fallito, o il primo che non era pronto
    return None, row, s, failures, _final(alias, failures, first_problem, failure)


def _record(con, caller, alias, kind, row, s, outcome, usage, failures, error=""):
    """Una riga in model_calls per ogni chiamata. Se il database è troppo carico per scriverla, la risposta vale lo stesso."""
    if con is None:
        return
    tokens_in, tokens_out = usage
    unit = row["unit"] if row else ""
    units = tokens_in + tokens_out if unit == "token" else (1 if unit == "richiesta" and outcome == "ok" else 0)
    cost = cost_micro(row, tokens_in, tokens_out) if row and outcome == "ok" else None
    try:
        con.execute("INSERT INTO model_calls(tenant_id,user_id,purpose,alias,kind,route_id,provider,adapter,model,outcome,input_tokens,output_tokens,"
                    "unit,units,cost_micro,fallback,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (caller.tenant_id or PLATFORM, caller.user_id, caller.purpose, alias, kind, row["id"] if row else None,
                     row["provider"] if row else "", row["adapter"] if row else "", (s or {}).get("model") or "", outcome, tokens_in, tokens_out,
                     unit, units, cost, json.dumps(failures, ensure_ascii=False), str(error)[:300], db.now()))
    except sqlite3.OperationalError as e:
        if config.get("SFB_QUIET") != "1":
            sys.stderr.write("chiamata a un modello non scritta nel registro delle chiamate: %s\n" % e)


def cost_micro(row, tokens_in, tokens_out):
    """Costo stimato di una risposta in milionesimi di euro, dal prezzo del registro. None se il prezzo non c'è."""
    if row is None or row["price_micro"] is None:
        return None
    if row["unit"] == "token":  # prezzo per milione di token; quello in uscita, se c'è, vale per i token generati
        out_price = row["price_out_micro"] if row["price_out_micro"] is not None else row["price_micro"]
        return (tokens_in * row["price_micro"] + tokens_out * out_price + registry.MICRO // 2) // registry.MICRO
    if row["unit"] == "richiesta":
        return row["price_micro"]
    return None  # le unità dei lavori media arrivano con i loro adattatori


def chat(alias, system, messages, tools, tenant_keys=None, allow_platform=True, post=None, who=None, route=None):
    """Una risposta di testo (o testo e immagini) dall'alias. Vedi la descrizione in cima al file."""
    caller = who or llm.Caller()
    con, own = _connection(caller.con)
    try:
        return _chat(con, caller, alias, system, messages, tools, tenant_keys, allow_platform, post, route)
    finally:
        if own:
            con.close()


def _chat(con, caller, alias, system, messages, tools, tenant_keys, allow_platform, post, route):
    rows = registry.routes(con, alias)
    if not rows:
        raise LLMError("Modello sconosciuto.")
    other = [r["kind"] for r in rows if r["kind"] not in registry.TEXT_KINDS]
    if other:
        raise LLMError("«%s» è un alias di tipo «%s»: in questa versione il gateway chiama solo modelli di testo e visione." % (alias, other[0]))
    needs = "visione" if has_images(messages) else "testo"
    pin_id, pin_adapter = _pinned(messages)
    if route is not None:  # un fornitore preciso (Prova dei modelli), qualunque sia il suo stato
        chain, locked = [r for r in rows if r["id"] == route], True
        if not chain:
            raise LLMError("Fornitore non trovato nel registro.")
    elif pin_id is not None:
        chain, locked = [r for r in rows if r["id"] == pin_id], True
        if not chain:
            raise LLMError("Il fornitore che aveva cominciato questa risposta non è più nel registro di «%s»: riprova." % alias)
    elif pin_adapter is not None:  # risposta originale senza segno: si resta su un fornitore che parla il suo formato
        chain, locked = [r for r in registry.serving(rows) if r["adapter"] == pin_adapter][:1], True
    else:
        chain, locked = registry.serving(rows), False
    if needs == "visione" and not any(r["kind"] == "visione" for r in chain):
        raise _why(LLMError("Nessun fornitore di «%s» legge immagini: il gestore ne segna uno di tipo «visione» nel pannello, "
                            "sezione «Registro dei modelli»." % alias), "configurazione")

    def prepare(row):
        s = _settings(row, tenant_keys, allow_platform)
        return s, _problem(row, s, alias, needs, allow_platform, post, caller)

    def call(row, s):
        return CALLS[row["adapter"]](s, system, messages, tools, post if row["builtin"] else None)

    res, row, s, failures, error = _dispatch(con, alias, chain, locked, prepare, call)
    if error is not None:
        _record(con, caller, alias, needs, row, s, "errore", (0, 0), failures, error)
        raise error
    res["raw"] = _tag(res.get("raw"), row["id"])
    res["route"] = {"alias": alias, "id": row["id"], "provider": row["provider"], "adapter": row["adapter"], "model": s["model"], "fallback": failures}
    _record(con, caller, alias, needs, row, s, "ok", res["usage"], failures)
    return res
