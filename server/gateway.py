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

Tipi di lavoro e cambio di fornitore (SWITCH). Testo e visione cambiano da soli. Immagini, voce e trascrizione non cambiano.
I video cambiano fornitore solo lasciando una riga nel registro delle azioni della piattaforma e un avviso all'azienda (_notice): un video
fatto da un altro fornitore costa e appare diverso. Gli adattatori di voce, trascrizione, immagini e video (anche a lavori asincroni:
invio, poi controllo) stanno in mediacalls.py e usano lo stesso giro (_dispatch) e lo stesso registro delle chiamate (_record, con la
quantità nell'unità del fornitore: caratteri, secondi, minuti, immagini). Un errore «incerto» (il fornitore potrebbe aver già accettato
il lavoro: connessione caduta dopo l'invio) non fa mai cambiare fornitore: si rischierebbe di pagarlo due volte.

Tetto di spesa in euro (facoltativo, per azienda, spento di default): conta il costo stimato di tutte le chiamate del mese, testo e media
(month_cost_micro). Con il tetto acceso un fornitore senza prezzo non serve quell'azienda, tranne il modello «Locale», che non costa.

Richieste contemporanee e tetti (hold): il controllo di un tetto guarda quanto è già scritto, ma una chat o una voce in corso ha già speso
senza averlo ancora scritto. Senza altro, dieci richieste partite nello stesso istante passavano tutte il controllo (provato: dieci volte
il tetto in token, otto volte il tetto in euro). Per questo chi sta per spendere prenota una stima (token, euro, crediti) e il controllo,
fatto insieme alla prenotazione, conta anche le prenotazioni delle altre richieste in corso della stessa azienda. Le prenotazioni stanno
in memoria: il server è un processo solo, e dopo un riavvio non c'è niente in corso.
"""
from __future__ import annotations

import collections
import contextlib
import json
import sqlite3
import sys
import threading

from . import audit, config, db, llm, news, registry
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
    if err.reason == "incerto":  # il fornitore potrebbe aver già accettato il lavoro: un altro lo rifarebbe, e lo si pagherebbe due volte
        return False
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


def _media_adapter(adapter):
    """Vero se il tipo di API è uno degli adattatori media (voce, trascrizione, immagini, video)."""
    from . import mediacalls  # qui dentro: mediacalls usa questo modulo
    return adapter in mediacalls.ADAPTERS


def _ready(row, tenant_keys=None, allow_platform=True):
    if row["adapter"] not in CALLS:
        if row["kind"] in registry.MEDIA_KINDS and _media_adapter(row["adapter"]):
            return bool(allow_platform and row["base_url"] and row["model"] and registry.secret_of(row)[1] is None)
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


def _problem(row, s, alias, needs, allow_platform, post, caller, known=None):
    """Perché questo fornitore non può rispondere a questa richiesta (un LLMError da mostrare se nessuno risponde), oppure None.
    `known`: gli adattatori che questa richiesta sa chiamare (di base quelli di testo e visione; mediacalls passa i suoi)."""
    if row["adapter"] not in (CALLS if known is None else known):  # una riga scritta da una versione con più adattatori: si salta, non si rompe la richiesta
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
    return price_problem(row, alias, caller)


def price_problem(row, alias, caller, con=None):
    """Un fornitore senza prezzo per un'azienda che deve contare quanto spende: un LLMError da mostrare, oppure None.
    Con i crediti accesi un alias nuovo senza prezzo non si regala (scelta prudente, da confermare); con il tetto di spesa in euro acceso
    nessun fornitore senza prezzo serve quell'azienda, perché la sua spesa non si potrebbe contare. Il modello «Locale» non costa."""
    if not caller.tenant_id or row["price_micro"] is not None or alias == "locale":
        return None
    if alias not in registry.BUILTINS:
        from . import credits
        if credits.enabled():
            return _why(LLMError("Con i crediti attivi un fornitore senza prezzo non serve le aziende: il gestore scrive il prezzo di «%s» nel pannello, "
                                 "sezione «Registro dei modelli»." % row["provider"]), "configurazione")
    if euro_cap_micro(con or caller.con, caller.tenant_id):
        return _why(LLMError("Con il tetto di spesa in euro attivo, un fornitore senza prezzo non serve questa azienda: il gestore scrive il prezzo di «%s» "
                             "nel pannello, sezione «Registro dei modelli»." % row["provider"]), "configurazione")
    return None


def euro_cap_micro(con, tenant_id):
    """Il tetto di spesa del mese di un'azienda, in milionesimi di euro: 0 = spento (è così di default)."""
    if con is None or not tenant_id:
        return 0
    try:
        row = con.execute("SELECT monthly_euro_cap_micro FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    except sqlite3.OperationalError:  # database di una versione precedente, non ancora aggiornato
        return 0
    return int(row[0] or 0) if row else 0


def month_cost_micro(con, tenant_id):
    """Spesa stimata del mese in corso (UTC) di un'azienda, in milionesimi di euro: testo e media, dal registro delle chiamate.
    Le chiamate senza prezzo non entrano (il loro costo non si conosce); quelle della Prova dei modelli sono della piattaforma."""
    month = db.now()[:7]
    waiting = _unwritten_cost(con, tenant_id, month)  # anche le chiamate non ancora scritte, con il database occupato. Prima la memoria:
    spent = con.execute(                              # una riga scritta tra le due letture conta due volte (per un attimo), mai zero
        "SELECT COALESCE(SUM(cost_micro),0) FROM model_calls WHERE tenant_id=? AND purpose='clienti' AND substr(created_at,1,7)=?",
        (tenant_id, month)).fetchone()[0]
    return spent + waiting


# ---------- prenotazioni di spesa delle richieste in corso ----------

_holds = {}                                    # azienda -> {numero: {"token": n, "euro": milionesimi, "crediti": n}}
_hold_locks = collections.defaultdict(threading.Lock)
_holds_lock = threading.Lock()
_hold_count = [0]
HELD = ("token", "euro", "crediti")


def held(tenant_id):
    """Quanto prenotano adesso le richieste in corso dell'azienda: {"token", "euro", "crediti"}."""
    with _holds_lock:
        mine = list(_holds.get(tenant_id, {}).values())
    return {w: sum(h.get(w, 0) or 0 for h in mine) for w in HELD}


@contextlib.contextmanager
def hold(tenant_id, amounts, check=None):
    """Prenota `amounts` per la durata del blocco. Prima, sotto il lucchetto dell'azienda, `check(altri)` riceve quanto prenotano le altre
    richieste in corso e alza un errore se, contandole, un tetto è già raggiunto: controllo e prenotazione sono una cosa sola, così due
    richieste della stessa azienda partite insieme non passano tutte e due prima che una abbia speso. Le altre aziende non aspettano."""
    with _holds_lock:
        lock = _hold_locks[tenant_id]
    with lock:
        if check is not None:
            check(held(tenant_id))
        with _holds_lock:
            _hold_count[0] += 1
            key = _hold_count[0]
            _holds.setdefault(tenant_id, {})[key] = {w: int(amounts.get(w) or 0) for w in HELD}
    try:
        yield key
    finally:
        with _holds_lock:
            mine = _holds.get(tenant_id, {})
            mine.pop(key, None)
            if not mine:
                _holds.pop(tenant_id, None)


def estimate_micro(con, alias, tokens):
    """Costo stimato di `tokens` token con il primo fornitore dell'alias che ha un prezzo, in milionesimi di euro (0 se nessuno ha prezzo)."""
    for r in registry.serving(registry.routes(con, alias)):
        if r["price_micro"] is None:
            continue
        if r["unit"] == "token":
            return cost_micro(r, tokens // 2, tokens - tokens // 2) or 0
        return r["price_micro"] * 2  # «richiesta»: di solito una o due chiamate per chat
    return 0


def _notice(con, alias, row, err, caller=None, nxt=None):
    """Cambio di fornitore «con avviso» (i video), subito prima di chiamare il successivo `nxt`: resta una riga nel registro delle azioni
    della piattaforma (la vede il gestore; la chiamata finisce anche in fondo al registro dei modelli) e, se il lavoro è di un'azienda,
    una nel suo registro e un avviso nelle sue novità. Mai la chiave: l'errore arriva già ripulito dall'adattatore."""
    if con is None:
        return
    tenant_id = getattr(caller, "tenant_id", 0) or 0
    then = (nxt or {}).get("provider", "")
    audit.record(con, PLATFORM, None, "modello_cambio_fornitore", {"alias": alias, "fornitore": row["provider"], "errore": str(err)[:200],
                                                                    "successivo": then, "azienda": tenant_id})
    if tenant_id:
        audit.record(con, tenant_id, getattr(caller, "user_id", None), "modello_cambio_fornitore",
                     {"alias": alias, "fornitore": row["provider"], "successivo": then})
        news.add(con, tenant_id, "avviso", "Cambio di fornitore per un video",
                 "Il fornitore «%s» non ha preso il lavoro (%s): lo prepara «%s», il successivo del registro. Un video fatto da un altro "
                 "fornitore può costare e apparire diverso." % (row["provider"], str(err)[:200], then))


def _final(alias, failures, first_problem, failure):
    """L'errore da dare quando nessun fornitore ha risposto. Con un solo fornitore provato è il suo, identico a prima del registro."""
    if not failures:
        return first_problem or _why(LLMError("Nessun fornitore di «%s» serve le aziende in questo momento: il gestore ne mette uno «Attivo» "
                                              "nel pannello, sezione «Registro dei modelli»." % alias), "configurazione")
    if len(failures) == 1:
        return failure
    err = LLMError("Nessun fornitore di «%s» ha risposto (%d provati). L'ultimo, «%s»: %s" % (alias, len(failures), failures[-1]["provider"], failure))
    err.status, err.reason = failure.status, failure.reason
    err.untrusted = getattr(failure, "untrusted", "")  # il testo scritto dal fornitore resta riconoscibile (lavori media)
    return err


def _dispatch(con, alias, chain, locked, prepare, call, caller=None):
    """Il giro sui fornitori, uguale per ogni tipo di lavoro. `prepare(row)` ritorna (impostazioni, problema); `call(row, impostazioni)`
    chiama il fornitore e alza LLMError se fallisce. `locked` = un solo fornitore, senza cambi. `caller`: per chi è il lavoro (l'avviso
    di un cambio di fornitore va anche all'azienda).
    Ritorna (risposta, riga, impostazioni, tentativi falliti, errore): errore None se qualcuno ha risposto."""
    failures, first_problem, failure, last, skipped, pending = [], None, None, None, None, None
    for row in chain:
        s, problem = prepare(row)
        if problem is not None:
            first_problem, skipped = first_problem or problem, skipped or (row, s)
            continue
        if pending is not None:  # «con avviso»: prima l'avviso, poi il fornitore successivo; senza un successivo pronto, nessun cambio
            _notice(con, alias, pending[0], pending[1], caller, row)
            pending = None
        try:
            return call(row, s), row, s, failures, None
        except LLMError as e:
            failures.append({"route_id": row["id"], "provider": row["provider"], "status": e.status, "error": str(e)[:300]})
            failure, last = e, (row, s)
            policy = SWITCH.get(row["kind"], "mai")
            if locked or policy == "mai" or not switchable(e):
                break
            if policy == "con_avviso":
                pending = (row, e)
    row, s = last or skipped or (None, None)  # nel registro delle chiamate: l'ultimo che ha fallito, o il primo che non era pronto
    return None, row, s, failures, _final(alias, failures, first_problem, failure)


_COLUMNS = ("tenant_id", "user_id", "purpose", "alias", "kind", "route_id", "provider", "adapter", "model", "outcome", "input_tokens",
            "output_tokens", "unit", "units", "cost_micro", "fallback", "error", "created_at")
_INSERT = "INSERT INTO model_calls(%s) VALUES(%s)" % (",".join(_COLUMNS), ",".join("?" * len(_COLUMNS)))


def _record(con, caller, alias, kind, row, s, outcome, usage, failures, error="", quantity=None):
    """Una riga in model_calls per ogni chiamata. Se il database è troppo carico per scriverla, la risposta vale lo stesso e la riga
    aspetta in memoria (vedi _keep): la scrive la chiamata dopo o il giro periodico, e intanto conta nella spesa del mese.
    `quantity`: per i lavori media, quanto è stato prodotto nell'unità del fornitore (vedi cost_micro); None se non si conosce."""
    if con is None:
        return
    tokens_in, tokens_out = usage
    unit = row["unit"] if row else ""
    if row and row["kind"] in registry.MEDIA_KINDS:
        units = (1 if unit == "richiesta" else (quantity or 0)) if outcome == "ok" else 0
        cost = cost_micro(row, quantity=quantity) if outcome == "ok" else None
    else:
        units = tokens_in + tokens_out if unit == "token" else (1 if unit == "richiesta" and outcome == "ok" else 0)
        cost = cost_micro(row, tokens_in, tokens_out) if row and outcome == "ok" else None
    line = dict(zip(_COLUMNS, (caller.tenant_id or PLATFORM, caller.user_id, caller.purpose, alias, kind, row["id"] if row else None,
                               row["provider"] if row else "", row["adapter"] if row else "", (s or {}).get("model") or "", outcome,
                               tokens_in, tokens_out, unit, units, cost, json.dumps(failures, ensure_ascii=False), str(error)[:300], db.now())))
    try:
        con.execute(_INSERT, tuple(line[c] for c in _COLUMNS))
    except sqlite3.OperationalError as e:
        if busy(e):
            _keep(con, line)
        if config.get("SFB_QUIET") != "1":
            sys.stderr.write(("chiamata a un modello non ancora scritta nel registro delle chiamate (%s): la scrivo appena il database si libera\n"
                              if busy(e) else "chiamata a un modello non scritta nel registro delle chiamate: %s\n") % e)
        return
    if _unwritten and not con.in_transaction:  # il database ha risposto: si scrivono anche le righe rimaste indietro (fuori da una
        flush_unwritten(con)                   # transazione, che se tornasse indietro se le porterebbe via). Prima la riga nuova: con il
                                               # database occupato si aspetta una volta sola, non due.


def busy(e):
    """Il database è rimasto occupato oltre l'attesa della connessione (15 secondi): un errore che passa, non un guasto."""
    return isinstance(e, sqlite3.OperationalError) and ("locked" in str(e) or "busy" in str(e))


# ---------- righe del registro rimaste indietro con il database occupato ----------
# Sotto un carico oltre la capacità SQLite può restare occupato più dell'attesa di una connessione (15 secondi): la chiamata al fornitore
# è già avvenuta, quindi la riga non si butta. Aspetta qui, per file del database (le prove ne usano più d'uno), e conta già nella spesa
# del mese (month_cost_micro), così il tetto in euro resta giusto. Un server spento prima di riscriverle le perde: le righe che aspettano
# sono poche e per poco (il giro periodico riprova ogni 20 secondi).

_unwritten = {}                     # file del database -> [riga, ...] nell'ordine delle chiamate
_unwritten_lock = threading.Lock()
UNWRITTEN_MAX = 10000               # oltre, la riga più vecchia si perde, con una riga nel log


def _db_file(con):
    try:
        return con.execute("PRAGMA database_list").fetchone()[2] or ""
    except (sqlite3.Error, TypeError, IndexError):
        return ""


def _keep(con, line):
    key = _db_file(con)
    with _unwritten_lock:
        waiting = _unwritten.setdefault(key, [])
        waiting.append(line)
        lost = None
        if len(waiting) > UNWRITTEN_MAX:  # la più vecchia che nessuno sta scrivendo: una «presa» può finire nel database proprio ora
            for i, w in enumerate(waiting):
                if not w.get("_presa"):
                    lost = waiting.pop(i)
                    break
    if lost and config.get("SFB_QUIET") != "1":
        sys.stderr.write("troppe chiamate non scritte nel registro delle chiamate: persa quella delle %s\n" % lost["created_at"])


def flush_unwritten(con):
    """Scrive le righe rimaste indietro, nell'ordine in cui aspettano (ognuna con l'ora della sua chiamata). Ritorna quante ne ha
    scritte; se il database è ancora occupato, le altre restano ad aspettare. Una riga esce dalla memoria solo dopo che il database l'ha
    presa: durante il tentativo, che può aspettare fino a 15 secondi, conta ancora nella spesa del mese. Chi scrive la segna come presa,
    così due giri insieme (una chiamata e il giro periodico) non la scrivono due volte."""
    key = _db_file(con)
    with _unwritten_lock:
        mine = [w for w in _unwritten.get(key, ()) if not w.get("_presa")]
        for w in mine:
            w["_presa"] = True
    done = 0
    try:
        for line in mine:
            con.execute(_INSERT, tuple(line[c] for c in _COLUMNS))
            with _unwritten_lock:
                waiting = _unwritten.get(key, [])
                for i, w in enumerate(waiting):
                    if w is line:
                        del waiting[i]
                        break
                if not waiting:
                    _unwritten.pop(key, None)
            done += 1
    except sqlite3.OperationalError:
        pass  # ancora occupato: le altre restano ad aspettare
    finally:
        taken = {id(w) for w in mine}
        with _unwritten_lock:
            for w in _unwritten.get(key, ()):
                if id(w) in taken:
                    w.pop("_presa", None)
    return done


def _unwritten_cost(con, tenant_id, month):
    if not _unwritten:
        return 0
    key = _db_file(con)
    with _unwritten_lock:
        waiting = list(_unwritten.get(key, ()))
    return sum(w["cost_micro"] or 0 for w in waiting
               if w["tenant_id"] == tenant_id and w["purpose"] == "clienti" and w["created_at"][:7] == month)


PER = {"caratteri": 1000, "secondo": 1, "minuto": 1, "immagine": 1}  # il prezzo dei caratteri è per 1.000; gli altri per unità


def cost_micro(row, tokens_in=0, tokens_out=0, quantity=None):
    """Costo stimato in milionesimi di euro, dal prezzo del registro. None se il prezzo non c'è, o se non si sa quanto è stato prodotto.
    `quantity` (lavori media) è nell'unità della riga: caratteri, secondi, minuti (anche frazioni) o immagini."""
    if row is None or row["price_micro"] is None:
        return None
    if row["unit"] == "token":  # prezzo per milione di token; quello in uscita, se c'è, vale per i token generati
        out_price = row["price_out_micro"] if row["price_out_micro"] is not None else row["price_micro"]
        return (tokens_in * row["price_micro"] + tokens_out * out_price + registry.MICRO // 2) // registry.MICRO
    if row["unit"] == "richiesta":
        return row["price_micro"]
    if quantity is None or row["unit"] not in PER:
        return None
    return int(round(float(quantity) * row["price_micro"] / PER[row["unit"]]))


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
        raise LLMError("«%s» è un alias di tipo «%s»: la chat e la Prova dei modelli chiamano solo modelli di testo e visione; voce, "
                       "trascrizione, immagini e video li chiamano gli agenti con i loro strumenti." % (alias, other[0]))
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
