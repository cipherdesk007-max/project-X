# Alvea — server, schermata e launcher (versione 31)

> Per installarlo su un server e collegarlo al sito segui **`GUIDA.md`**: undici passi, con il controllo finale `python3 manage.py controlla-produzione`. Questo file descrive ogni funzione nel dettaglio.

Piattaforma di agenti AI per aziende, venduta a pacchetti. Questo archivio contiene tutto il server e la schermata collegata. Gira con il solo Python: per provarlo non c'è niente da installare (sul server serve anche il modulo `cryptography`, per cifrare chiavi e password).

## Avvio

Serve Python 3.9 o più recente (`python3 --version`).

```bash
./START_MAC_LINUX.sh          # Windows: .\START_WINDOWS.ps1
                              # se dice "permesso negato": bash START_MAC_LINUX.sh
```

La prima volta chiede email e password del **gestore** (tu: crei le aziende e assegni i pacchetti), poi avvia il server su http://127.0.0.1:8787.

Per provare subito i tre pacchetti, in un altro terminale:

```bash
python3 manage.py demo        # crea Demo Start, Demo Business, Demo Completo e stampa le password
```

All'inizio il server è in **modalità demo**: risponde un modello finto a regole fisse, utile per mostrare accessi, blocchi dei pacchetti, approvazioni, lavori automatici e memoria senza spendere. Frasi che il modello finto capisce: `aggiungi lead Mario Rossi mario@rossi.it`, `elenca i lead`, `manda su telegram: testo`, `fissa appuntamento: titolo`, `fammi un riepilogo`, `leggi la posta`, `ricordati che ...`, `cerca in memoria: ...`.

## Aggiornare dalla versione 1, 2, 3 o 4

1. Ferma il server.
2. Estrai questo archivio **sopra** la cartella `alvea` esistente. Il file `.env` e la cartella `data/` non sono nell'archivio, quindi restano i tuoi.
3. Riavvia. Il database si aggiorna da solo all'avvio (tabelle e colonne nuove): aziende, utenti, conversazioni e registro restano. Le aziende esistenti tengono accesi tutti gli agenti del loro pacchetto, come prima.
4. Aggiungi al tuo `.env` le righe nuove che ti servono, copiandole da `.env.example` (registrazione, posta di servizio, archivio, Google, fuso orario).

Prima di aggiornare un'installazione con dati veri, fai una copia di `data/salesforb.db`.

Le sezioni «Novità» raccontano il lavoro fatto. I numeri dei difetti inseriti apposta, le misure dello schermo, le fotografie e i tempi presi allora vengono da script e controlli fatti durante quel lavoro e non salvati nel repository: sono misure di allora, che da qui non si possono rifare. Quello che si rifà da qui è in «Come può verificarlo una terza persona».

## Novità: correzioni dalla verifica indipendente (fase 5)

Un verificatore che non aveva visto il lavoro ha rifatto sul repository i comandi di ogni criterio, in tre giri. Quello che ha trovato da correggere è corretto qui:

- **Nessuna chiamata pagata persa con il database occupato.** Oltre la capacità del server SQLite può restare occupato più dei 15 secondi che una connessione aspetta. Prima, in quel momento, una chiamata già fatta (e pagata al fornitore) poteva restare senza la sua riga in `model_calls`, e quindi fuori dal tetto in euro: nella prova di carico del verificatore, 220 aziende su 2 core, è successo 2 volte. Ora:
  - testo, visione e trascrizione: la riga aspetta in memoria e conta subito nella spesa del mese, anche mentre il server prova a scriverla; la scrive la chiamata successiva o il giro periodico del server (ogni 20 secondi), una volta sola. Anche la spesa del mese nel pannello del gestore la conta;
  - voce: se dopo la risposta del fornitore l'audio non si può salvare, chi lo chiede riceve «riprova», ma la chiamata si conta con i suoi caratteri (una riga «ok» con la nota «non salvato»);
  - immagini e clip: il passo dopo la risposta del fornitore (salvare il lavoro, far entrare i file nell'archivio, scrivere la riga) aspetta e lo rifà il giro successivo dei lavori media, che intanto non aspetta il database una seconda volta; un file già entrato non si doppia, la riga si scrive una volta sola, insieme alla chiusura del lavoro, e per il tetto il lavoro conta una volta sola.

  Se il server si spegne mentre una riga o un passo aspettano, quella riga o quel passo si perdono. Alla ripartenza un invio a metà si chiude con un errore (con la sua riga, senza costo); un arrivo a metà si rifà, tranne quello delle immagini che il fornitore manda subito (OpenAI e compatibili), che non si può chiedere di nuovo: quel lavoro si chiude con un errore che lo dice, con la sua riga senza costo, e il file, se era entrato, resta nell'Archivio Media. Se il database si occupa proprio mentre si scrivono gli avvisi di un lavoro finito, si perdono l'avviso «pronta» e la riga del registro delle azioni; il lavoro e la riga del registro delle chiamate ci sono. Oltre 10.000 righe in attesa se ne perde una, con una riga nel log: la più vecchia tra quelle che nessuno sta scrivendo in quel momento.

  Le prove tengono il database occupato con un'altra connessione: `test_riga_del_registro_non_si_perde_con_il_database_occupato`, `test_voce_pagata_si_conta_anche_con_il_database_occupato`, `test_immagine_pagata_non_si_perde_con_il_database_occupato`, `test_immagine_subito_pronta_con_il_database_occupato_mentre_arriva`, `test_immagine_subito_pronta_interrotta_da_un_riavvio_lo_dice`, `test_lavoro_arrivato_con_il_database_occupato_si_scrive_una_volta`. Nella prova di carico con 220 aziende, rifatta più volte dopo la correzione del registro, una sola volta (in un giro del verificatore) 2 righe sono rimaste in attesa, e sono state tenute e scritte; negli altri giri nessuna.
- **La trascrizione oltre i tetti ha la sua prova**: con il tetto in token e con quello in euro si ferma prima di chiamare il fornitore (`test_tetto_in_token_e_tetto_in_euro`). Prima, togliendo quel controllo, tutte le prove restavano verdi.
- **Alias nuovi**: un alias scritto dal gestore, come `chat-standard`, oggi lo usa solo la Prova dei modelli. Il pannello, questa pagina e la GUIDA facevano credere che lo chiamassero gli agenti: ora dicono come stanno le cose.
- **Installazione**: Caddy manda le richieste alla porta su cui ascolta il server, letta dal `.env` come la legge il server (prima riga che vale, virgolette tolte, 8787 se manca o non è un numero); prima, con `--porta`, restava 8787. Se lo script si rilancia con un'altra `--porta` e il `.env` c'è già, avvisa che resta quella del `.env`. Le copie notturne restano 15 o 16 giorni (ogni notte lo script cancella quelle con più di 14 giorni interi): i messaggi di `installa.sh` e di `manage.py cancella-azienda` dicevano 14.
- **Pacchetti non firmati**: l'errore che riceve il launcher dice di firmarli dal computer che tiene la chiave, come spiega `controlla-produzione`; prima diceva di lanciare il comando sul server, dove la chiave può non esserci.
- **Prove con un cryptography rotto**: dove il pacchetto è installato ma non funziona (su questa macchina con Python 3.11 `import cryptography` riesce, poi `from cryptography.fernet import Fernet` si ferma con un errore di pyo3 che non è un'Exception), le prove che ne hanno bisogno ora si saltano come quando manca, invece di fallire; la prova dell'installazione chiede al `python3` dello script, che può essere un altro, se la cifratura funziona.
- **Strumento delle traduzioni**: tolto il modello di frase «Salva {0}», che faceva contare come tradotta qualunque scritta nuova che comincia con «Salva»; il pulsante dei gruppi delle impostazioni ora dice solo «Salva» (il nome del gruppo è già il titolo del riquadro). Lo strumento ora vede anche i messaggi d'errore scritti come costante in cima a un modulo (`LLMError(LOST_RESULT)`) e quelli restituiti dalle funzioni che spiegano perché qualcosa non si può fare (`…_block`, `…_problem`, `locked`): prima non li vedeva, e così il messaggio della prova gratuita usciva in italiano anche a chi usa l'inglese (ora è tradotto). Restano tre punti che non vede: 10 modelli di frase generici («Errore {0}», «{0} giorni», «Da %s.»…), un avviso composto con `%s` dentro un dizionario, e i messaggi che arrivano all'errore attraverso una variabile da altre strade (26 punti nel codice, contati con le regole dello strumento; molti ripetono un errore già letto altrove, come `str(e)`). Il suo «mancano 0» va letto con questo limite.

## Novità: prove in due giri (fase 4)

- **Giro veloce e giro lento.** Le prove sono le stesse, e `python3 -m unittest discover -s tests` le lancia tutte come prima (337 alla fine della fase 4; il conto di oggi è in «Come può verificarlo una terza persona»). Le 9 che lanciano FFmpeg per creare, montare o codificare video portano il segno `@lenta("motivo")` (in `tests/base.py`) e `strumenti/prove.py` le tiene da parte: `python3 strumenti/prove.py veloci` lancia le altre (328 alla fine della fase 4), che non chiedono FFmpeg né Internet (dove FFmpeg c'è, 11 lo usano se lo trovano: misurano la durata di un audio, estraggono l'audio da un video, creano una clip di prova; circa un secondo in tutto, e senza FFmpeg passano lo stesso); `lente` lancia le 9; `elenco` le mostra con il loro motivo. Sono lenti i montaggi veri, la verifica del computer e le prove che collegano un launcher vero: collegandolo, la verifica del pacchetto video codifica due secondi di video 1080×1920 se trova FFmpeg. La divisione è scritta nelle prove: non dipende da cosa è installato sulla macchina.
- **Su GitHub.** Il giro «Prove» lancia le veloci a ogni modifica (Python 3.11). Il giro nuovo «Prove lente» lancia le lente con FFmpeg installato, su Python 3.11 e 3.13: a mano, ogni lunedì e quando cambiano video, launcher e pacchetti. A mano e il lunedì lancia anche tutte le prove con Python 3.13, quello del server, che devono finire senza prove saltate e senza ResourceWarning. Nei due giri una prova saltata conta come un errore (`--senza-saltate`): lì FFmpeg, openssl e cryptography ci sono, e una prova saltata sarebbe una prova che non gira più.
- **Più svelte.** I server avviati dalle prove si spengono in 0,05 secondi invece di 0,5 (`ATTESA_SPEGNIMENTO` in `tests/base.py`; il server installato non cambia). Su una macchina a 2 core tutte le prove passano da 142 a 81 secondi, il giro veloce da 122 a 63, quello lento da 23 a 20.
- **Connessioni chiuse.** I comandi di `manage.py` chiudono la connessione al database. Prima la lasciavano aperta e, con Python 3.13, le prove davano 13 avvisi «unclosed database»; ora nessuno.
- **Senza openssl** le prove che ne hanno bisogno si saltano dicendo perché, come già facevano quelle senza FFmpeg o senza il pacchetto cryptography. Prima, senza openssl, 8 prove fallivano e una aspettava un minuto un lavoro che non poteva arrivare.

## Novità: voce, trascrizione, immagini e video (fase 2 del gateway)

Voce, trascrizione, immagini e video passano dal gateway come il testo: gli agenti chiamano un alias del registro dei modelli e il gestore decide dal pannello chi lo serve. Come si aggiunge un fornitore e come si usa il tetto in euro, in parole semplici: GUIDA, «Voce, trascrizione, immagini e video» e «Tetto di spesa in euro». Tutto è provato con fornitori finti in locale, **non con servizi veri**.

- **Quattro alias che gli agenti chiamano** (`registry.MEDIA_ROLES`): `voce` (Agente Voce, strumento `voce_genera_audio`: il copione diventa un file audio nell'Archivio Media), `trascrizione` (Agente Ascolto, `ascolto_trascrivi`: un audio o un video dell'Archivio Media diventa una bozza di trascrizione, e `ascolto_salva_verbale` porta il testo trascritto nel verbale), `immagini` e `video` (Video Editor, `video_genera`: un'immagine o una clip da una descrizione). Il registro non li crea da solo, per non inventare fornitori né prezzi: finché sono vuoti il pannello li mostra con un avviso che dice quale agente li aspetta.
- **Sei adattatori nuovi**, uno per tipo di API, in `server/mediacalls.py`, scritti sulla documentazione ufficiale: voce compatibile OpenAI (`/audio/speech`, la stessa forma di Kokoro-FastAPI), voce di ElevenLabs (`/v1/text-to-speech/{voce}`, chiave in `xi-api-key`), trascrizione compatibile OpenAI (`/audio/transcriptions`, multipart, file fino a 25 MB; da un video o da un audio più grande FFmpeg estrae prima l'audio), immagini compatibili OpenAI (`/images/generations`), Replicate (previsioni: invio, poi controllo) e fal (coda: invio, stato, risultato) per immagini e video. L'API video di OpenAI (Sora) non c'è: la sua documentazione dice che è stata spenta il 24 settembre 2026. Per la voce di OpenAI la documentazione annuncia lo spegnimento dei modelli per il 6 gennaio 2027: i motori compatibili restano usabili.
- **Immagini e clip sono lavori** (tabella `media_jobs`): l'agente li mette in coda e risponde subito; un thread del server (`mediacalls.tick`, un passo alla volta; `SFB_MEDIA_RUNNER=0` lo spegne) li manda al fornitore, li controlla con pause crescenti (5, 10, 20, 30, poi 60 secondi), scarica il risultato, lo controlla e lo salva nell'Archivio Media, poi avvisa l'azienda nelle Novità. Lo stato è nel database: dopo un riavvio un lavoro inviato riprende dal controllo successivo; uno che si stava inviando quando il server si è fermato finisce con un errore che lo spiega, e non si rimanda da solo (il fornitore potrebbe averlo già preso: si pagherebbe due volte). Un lavoro che il fornitore non finisce entro 30 minuti (immagini) o 90 (video) si dà per perso. Al massimo 3 lavori aperti per azienda.
- **Il Video Editor usa le clip generate come le altre**: sono file dell'Archivio Media, e «monta tutte le clip» le comprende.
- **Cambio di fornitore**: voce, trascrizione e immagini mai; i video sì, solo dopo un guasto del primo all'invio, con una riga nel registro delle azioni della piattaforma e in quello dell'azienda, un avviso nelle Novità dell'azienda e la chiamata in fondo al registro dei modelli. Un errore «incerto» (connessione caduta dopo l'invio, risposta senza numero di lavoro) non fa mai cambiare fornitore. Una richiesta che crea qualcosa e costa non si ripete da sola dopo un guasto: si riprova solo dopo un limite (429), che vuol dire che il fornitore non l'ha presa; i controlli dello stato si riprovano.
- **I file e gli indirizzi dei fornitori non sono fidati.** Ogni file si controlla dai primi byte (`media.provider_type`), non da quello che dice il fornitore, entro la dimensione massima dei caricamenti (`SFB_UPLOAD_MAX_MB`; per un'immagine al massimo 40 MB); con ffprobe un audio o un video deve anche avere la traccia giusta. Un file che non torna non entra. Si scarica solo da `https` verso indirizzi pubblici (il nome si risolve una volta e ci si collega a quell'indirizzo; ogni reindirizzamento si ricontrolla; tempo massimo 10 minuti), senza mai mandare la chiave. Le chiamate alle API non seguono reindirizzamenti, così la chiave non va altrove. La scappatoia delle prove `SFB_ALLOW_LOCAL_MEDIA_URLS=1` (scaricare in http e dalla macchina, dove stanno i fornitori finti) vale solo in demo, e `controlla-produzione` la segnala come da togliere.
- **Testi da fuori**: la trascrizione arriva all'agente come dato, chiusa tra `<<<INIZIO TRASCRIZIONE>>>` e `<<<FINE TRASCRIZIONE>>>` (dentro, quei segni non possono comparire); lo stesso per il messaggio d'errore scritto da un fornitore.
- **Consumi**: ogni chiamata lascia una riga in `model_calls` con la quantità nell'unità del fornitore (caratteri, secondi o minuti di audio, immagini, secondi di clip, richieste) e il costo stimato dal prezzo del registro. Prima di ogni chiamata media valgono arresto d'emergenza, scadenza, tetto in token e tetto in euro.
- **Tetto di spesa in euro per azienda** (colonna `tenants.monthly_euro_cap_micro`), facoltativo e spento di default: il gestore lo scrive nella scheda dell'azienda, accanto al tetto in token (stessa rotta `POST /api/admin/tenants/{id}`, voce `monthly_euro_cap`). Conta il costo stimato del mese di testo e media; raggiunto, chat e lavori si fermano (il modello «Locale» no); all'80% c'è un avviso. Con il tetto acceso un fornitore senza prezzo non serve quell'azienda.
- **Crediti**: con i crediti accesi una chiamata media a un fornitore senza prezzo non parte (scelta prudente, da confermare); con il prezzo parte, ma non scala crediti (la tabella dei crediti ha tariffe solo per i token di Kimi, Claude e ChatGPT); con i crediti finiti voce, trascrizione, immagini e video si fermano.
- Nessuna rotta nuova: l'elenco delle rotte e dei permessi è una decisione scritta nelle prove (`tests/test_v16.py`). Lo stato dei lavori lo danno le Novità e lo strumento `video_elenca_materiale`.
- Agenti Voce e Ascolto: nella schermata risultano «Collegato» quando il registro ha un fornitore attivo e pronto per il loro alias, altrimenti «Solo bozze» come prima.
- Ogni richiesta all'assistente centrale porta gli strumenti di tutti gli agenti: con quelli nuovi, nel conto del modello finto della demo una domanda passa da 4.538 a 4.864 token.

Provato con fornitori finti in locale (`tests/test_v26.py`, 18 prove; 28 difetti inseriti apposta, tutti scoperti), non con servizi veri.

## Novità: gateway dei modelli (fase 1)

Gli agenti non chiamano più un fornitore preciso: chiamano un **alias** (`claude`, `kimi`, `chatgpt`, `locale`; per i media `voce`, `trascrizione`, `immagini`, `video`), e il **gateway** (`server/gateway.py`) sceglie chi risponde dal **registro dei modelli** (`server/registry.py`, tabella `model_routes`). Un alias nuovo scritto dal gestore, come `chat-standard`, per ora lo usa solo la Prova dei modelli: la chat e gli agenti chiamano solo gli otto alias di sempre, quindi per servire le aziende si aggiunge un fornitore a uno di quelli. Come si usa dal pannello, in parole semplici: GUIDA, «Registro dei modelli».

- **Registro nel database, solo per il gestore**: nel pannello, sotto la Console. Per ogni fornitore: alias, nome, tipo di API (Messages di Anthropic oppure Chat Completions), tipo di lavoro (testo o visione; immagine, video, voce e trascrizione hanno già il posto ma non ancora un adattatore: dalla fase 2 ce l'hanno, vedi sopra), indirizzo, nome del modello presso il fornitore, chiave (cifrata, mai rimostrata: si vede solo «impostata»), unità di costo e prezzo per unità in euro (per i token anche un prezzo a parte per quelli in uscita), stato (attivo, in prova, in dismissione) e posizione nell'ordine di prova. Il registro viaggia con le impostazioni della piattaforma (`GET` e `POST /api/admin/settings`, voci `models` e `model_route`): nessuna rotta nuova, perché l'elenco delle rotte e dei permessi è una decisione scritta nelle prove (`tests/test_v16.py`).
- **I quattro modelli di sempre sono quattro righe del registro**, create da sole all'avvio: chiavi, indirizzi e nomi restano nel gruppo «Modelli» delle Impostazioni (e le chiavi proprie delle aziende nei Collegamenti), e in demo rispondono dal modello finto, come prima. Le richieste che mandano sono identiche a quelle di prima: dodici richieste tipiche, quella passata al launcher e cinque messaggi d'errore, confrontati con impronte prese dal codice precedente (`test_i_quattro_alias_di_sempre_mandano_le_stesse_richieste_di_prima`).
- **Un fornitore aggiunto dal pannello risponde senza toccare il codice**, anche in demo: lì arriva davvero al suo indirizzo, con la sua chiave. Nasce «in prova» (lo usa solo la Prova dei modelli) finché il gestore non lo mette «Attivo». La Prova dei modelli ora prova ogni fornitore del registro, uno per uno.
- **Cambio di fornitore automatico per testo e visione**: si passa al successivo dello stesso alias dopo un limite (429), un guasto (5xx, 529), un'attesa scaduta, una connessione caduta, una chiave rifiutata (401, 403), un pagamento richiesto (402), un modello o un indirizzo sbagliato (404, 405), una risposta illeggibile; dentro ogni fornitore restano i tre tentativi di prima. Non si passa dopo una richiesta sbagliata nostra (400, 413, 422), né a metà di un giro di strumenti: lo finisce chi l'ha cominciato (Kimi vuole indietro il suo `reasoning_content`, Claude i suoi blocchi), oppure la richiesta si ferma con il suo errore. Con le immagini si saltano i fornitori di solo testo. Per i video (fase 2) il cambio resterà scritto nel registro delle azioni della piattaforma; immagini, voce e trascrizione, per ora, non cambiano fornitore.
- **Ogni chiamata lascia una riga** in `model_calls` (con il database occupato la riga aspetta in memoria e conta già nella spesa: vedi la fase 5): azienda, alias, chi ha risposto, i tentativi falliti prima (fornitore ed errore), token, unità, quantità e costo stimato in milionesimi di euro (vuoto se il fornitore non ha un prezzo). Il gestore vede gli ultimi cambi di fornitore e gli errori in fondo al registro. Il tetto mensile in token resta quello di prima, sulla tabella `usage`. Il registro nasce senza prezzi: si scrivono a mano.
- **Fallire chiuso**: senza `SFB_SECRET_KEY`, o con `cryptography` che non si importa, il registro non salva chiavi. La scappatoia delle prove `SFB_ALLOW_PLAINTEXT_TOKENS=1` per il registro e per i segreti delle impostazioni vale solo in demo, e una chiave del registro rimasta in chiaro fuori dalla demo non si usa. I Collegamenti delle aziende, che prima senza cifratura salvavano password e chiavi in chiaro, ora le rifiutano, salvo la scappatoia delle prove. `controlla-produzione` segnala la scappatoia accesa e i segreti salvati in chiaro (da fare), e i fornitori senza prezzo (consiglio).
- Una chiave che un fornitore ripete nel suo messaggio d'errore diventa «[chiave nascosta]» prima di finire nel registro delle chiamate, nel registro delle azioni o sullo schermo di chi lavora.

Provato con fornitori finti in locale (`tests/test_v25.py`, 14 prove; 22 difetti inseriti apposta, tutti scoperti), non con servizi veri.

## Novità della versione 31: Facebook e Instagram collegati davvero

Gli agenti Facebook e Instagram non si fermano più alla bozza: preparano il post, un amministratore lo approva, e il post esce sulla pagina dell'azienda.

- **Collegamento**: l'amministratore preme «Collega Facebook» (Centro di controllo → Collegamenti), dà il consenso su Facebook e torna in Alvea. Il server scambia il codice con un accesso di lunga durata, legge le pagine su cui quella persona può pubblicare e le salva cifrate tra i collegamenti dell'azienda. Con più pagine si sceglie quella da usare.
- **Pubblicazione**: `facebook_pubblica_post` (testo, immagine facoltativa) e `instagram_pubblica_post` (immagine JPEG obbligatoria, didascalia fino a 2.200 caratteri e 30 hashtag). Sono azioni esterne: partono solo dopo l'approvazione, e solo sulla pagina che era scelta quando l'agente le ha chieste.
- **Immagini**: Facebook e Instagram scaricano l'immagine da un indirizzo firmato e a tempo dell'Archivio Media; serve il server raggiungibile da Internet in HTTPS.
- **Chi approva legge tutto**: il riassunto di un'azione da approvare ora mostra il testo intero (prima, per email, Telegram e WhatsApp, solo i primi 300 caratteri). Un testo troppo lungo per essere letto non diventa una richiesta.
- **Sicurezza**: state monouso legato al browser, accessi mai nelle risposte né negli indirizzi delle richieste (vanno nell'intestazione, con `appsecret_proof`), accesso revocato segnato «da ricollegare», scollegando si tolgono i permessi anche presso Facebook.
- Pannello del gestore: nuovo gruppo **Social** (ID e segreto dell'applicazione Meta, versione della Graph API). Console → «Prova dei servizi» controlla anche Meta.

Provato con un Meta finto in locale (`tests/test_v24.py`, 18 prove; 25 difetti inseriti apposta, tutti scoperti), non con Facebook vero.

## Novità della versione 30: interfaccia, sito, email e agenti anche in inglese

L'italiano resta la lingua di partenza. L'inglese è un dizionario (`i18n/en.json`: alla versione 30 circa 1.400 voci e 250 modelli di frase; oggi 1.621 voci e 322 modelli) applicato ai testi nostri un attimo prima che escano: dal server (pagine del sito, risposte, errori, email) e nel browser (le scritte dell'interfaccia).

- **Sito**: `/en`, `/en/privacy`, `/en/terms`, `/en/cookies`, con il pulsante IT/EN in alto e i collegamenti `hreflang` per i motori di ricerca. Le pagine legali in inglese dicono in fondo che fa fede il testo italiano.
- **Applicazione**: pulsante EN/IT nella schermata di accesso e nella barra in alto. La scelta resta nel browser e viene mandata al server con ogni richiesta (`X-Lang`).
- **Email e agenti**: l'ultima lingua usata resta scritta sull'utente (`users.lang`). In quella partono conferma dell'indirizzo, nuova password, avvisi di scadenza e di pagamento (a ogni amministratore nella sua), e gli agenti rispondono in quella lingua.
- **I dati delle persone non si traducono mai.** Nomi, titoli, note, messaggi, risposte degli agenti e i pezzi dentro una frase (l'oggetto di un'email da approvare) escono identici, anche quando per caso sono uguali a una voce del dizionario. Durante il lavoro questo era sbagliato in 18 punti (un cliente chiamato «Pronto» diventava «Ready»): ora c'è una prova che riempie un'azienda di parole del dizionario e confronta le risposte nelle due lingue.
- **Nessuna decisione dipende più dal testo di un messaggio**: il pulsante «Rimanda il collegamento» si accende da un segnale del server (`unverified`), non dalla frase italiana.
- **`python3 strumenti/traduzioni.py en`** rilegge codice, catalogo, sito e interfaccia e dice che cosa non ha ancora traduzione (deve dire 0 ovunque). Per aggiungere una lingua: un file `i18n/xx.json`, la sigla in `server/i18n.py` e gli indirizzi del sito in `server/site.py` (servono anche `web/app.js` e `web/sito.js`, che oggi conoscono solo italiano e inglese).
- Il gruppo «Ricerca» delle impostazioni ora si chiama «Ricerca web» (per non confondersi con l'Agente Ricerca). L'avviso di un lavoro automatico ora ha per titolo «Lavoro automatico «nome»: fatto».

Non tradotti, di proposito: i comandi di `manage.py`, il registro del server, il launcher, le istruzioni interne date ai modelli (resta l'italiano, con in più la riga «rispondi in inglese») e le risposte del modello finto della demo.

## Novità della versione 29: il server sotto carico, come al lancio

Due prove nuove e le correzioni di quello che hanno fatto cedere.

- **`strumenti/prova_carico.py`** (giro `Carico` su GitHub: a mano e ogni lunedì, non a ogni modifica): un server installato da zero con molte aziende che lavorano insieme (due persone e un computer collegato a testa, più visitatori e password sbagliate), poi trecento connessioni ferme, poi lo spegnimento brusco a metà lavoro e il riavvio. Alla fine controlla errori, tempi, che ogni azienda veda solo i suoi dati, il registro, l'integrità del database, i lavori appesi, memoria e fili. Misurato su una macchina a 2 core divisa con chi genera il carico: **100 aziende insieme, circa 220 richieste al secondo, nessun errore**; oltre (220 aziende) rallenta e risponde «riprova», senza rompersi.
- **`tests/test_v22.py`**: le stesse cose fatte nello stesso istante da venti richieste.

Che cosa ha ceduto, e ora non più:

- **Pagamenti**: un avviso di Stripe veniva segnato «già visto» prima di essere applicato. Se il server inciampava in mezzo, Stripe lo rimandava ma veniva scartato come doppione: un pagamento fatto poteva non spostare mai la scadenza o non dare i crediti. Ora avviso ed effetti si scrivono insieme o per niente, e sul disco prima di rispondere a Stripe.
- **Limiti del pacchetto**: venti richieste insieme creavano 5 lavori automatici dove il limite era 2, e 20 documenti dove era 5. Lo stesso valeva per lo spazio dell'archivio. Ora contare e scrivere sono una cosa sola (`db.transaction`).
- **Crediti**: venti risposte insieme scalavano tutte dai crediti inclusi nel mese invece che da quelli comprati (600 «inclusi» dove erano 100).
- **Database occupato**: con cento aziende il launcher che prendeva un lavoro dava «database is locked», perché scriveva con una lettura ancora aperta.
- **Launcher in attesa**: ogni launcher fermo scriveva nel database cinque volte al secondo. Con cento computer erano cinquecento scritture al secondo a vuoto. Ora chi aspetta dorme e viene svegliato quando arriva un lavoro; «visto adesso» si scrive ogni cinque secondi.
- **Scrittura su disco**: il database ora usa il modo consigliato da SQLite con il registro WAL (circa dieci volte più svelto a scrivere). Uno spegnimento del programma non perde niente; solo una mancanza di corrente può perdere le ultimissime scritture, tranne i pagamenti, che vanno sempre sul disco.
- **Un ufficio, un solo indirizzo**: il limite di 30 collegamenti l'ora contava anche quelli riusciti, e un'azienda con più di trenta computer si fermava. Ora contano solo i codici sbagliati.
- **Fornitore del modello sovraccarico**: un errore passeggero (429, 5xx, connessione caduta) arrivava subito a chi stava lavorando. Ora si riprova due volte con una piccola pausa.
- **Registro del server pulito**: un cliente che chiude la connessione a metà lasciava una pagina di errori; ora una riga. Un server oltre il limite risponde «riprova tra qualche secondo» (503), non «errore interno».
- **Modello locale**: ogni domanda passata dal computer del cliente lasciava nel database una copia della conversazione, per sempre. Ora viene tolta a giro finito.
- La registrazione crea azienda, amministratore e agenti insieme o per niente.

## Novità della versione 28: quello che si configura dopo, provato

- **Prova nuova** `strumenti/prova_configurazione.py` (gira anche nelle prove di ogni modifica): installa un server da zero in una cartella a parte, lo avvia **senza nessuna chiave** e scrive ogni impostazione **dal pannello, a server acceso**. Per ogni gruppo controlla com'è prima (un messaggio chiaro) e dopo (la funzione lavora con il valore del pannello), poi riavvia e ricontrolla. 93 controlli (dalla versione 31 la prova ne ha 6 in più, per Facebook e Instagram); tutti i campi del pannello sono scritti almeno una volta, e se ne aggiungi uno senza provarlo la prova fallisce. I servizi esterni sono finti e locali: la posta però passa dalla cifratura vera (STARTTLS, e porta 465 dove si può aprire).
- **Console del gestore**: «Prova dei modelli» ora fa fare a ogni modello anche il giro con uno strumento e una seconda battuta; «Prova dei servizi» (nuova) controlla posta, ricerca, Stripe con i suoi prezzi, e Google.
- **Kimi**: dal pannello si sceglie quanto ragiona (`low`, `high`, `max`) e l'attesa massima per una risposta di qualunque modello (da 10 a 900 secondi). Un modello che non risponde in tempo ora lo dice con parole chiare.
- I messaggi che dicevano «nel file .env» a chi usa gli agenti ora dicono in quale gruppo del pannello si scrive.
- In demo il modello finto sa anche usare la ricerca sul web («cerca sul web: …»).

## Novità della versione 27: la finestra del launcher provata davvero

- Launcher 1.2: la prova automatica su Windows e Mac non si limita più a fotografare la finestra. Un copione di prova (`ALVEA_FINESTRA_COPIONE`) le fa **premere i suoi pulsanti** uno dopo l'altro e scrivere in un file quello che si legge: verifica del computer, «Collega» senza codice, con un codice sbagliato e con quello giusto.
- Dalla finestra collegata passa **un lavoro vero**: l'Agente Dev elenca i file della cartella di lavoro sul computer, con il pacchetto scaricato e la firma controllata dal programma già pronto.
- L'icona di Alvea sulla finestra, nella barra di Windows, nel Dock del Mac e sul file `.exe`.
- **Difetto trovato da questa prova e corretto nel server**: un launcher che stava aspettando lavoro poteva riceverne uno anche se nel frattempo l'amministratore aveva scollegato quel computer, o se il launcher era stato chiuso (fino a 20 secondi dopo). Il lavoro restava appeso e l'agente rispondeva «il computer non ha risposto in tempo». Ora il server ricontrolla a ogni giro dell'attesa, e nello stesso istante in cui assegna il lavoro, che il computer sia ancora collegato e ancora in linea. Prove nuove in `tests/test_v20.py`.
- Nella finestra il messaggio «In ascolto» non dice più «Per uscire: Ctrl+C» (vale solo da riga di comando): l'ho visto nella fotografia del Mac.
- Sulle macchine Mac di GitHub compare l'avviso di sistema «Allow "Python" to find devices on local networks?»: viene dal Python che fa girare la prova, non dal launcher (c'è già prima che il launcher parta).

## Novità della versione 26: consigli a richiesta

- Ogni agente ha nel catalogo **tre richieste d'esempio** (`tries`), provate una per una nelle prove: mandarle dà sempre una risposta.
- Nella chat, sia nella vista compatta sia nell'Ufficio, c'è il tasto **«Consigli»**: mostra le tre richieste dell'agente con cui stai parlando (per il Centrale, quelle del tuo mestiere). Toccarne una la scrive nel campo, pronta da completare.
- **Restano nascosti finché non li chiedi**, e il dispositivo ricorda se li hai lasciati aperti o chiusi. Dai Primi passi sono spariti gli esempi sempre in vista: la voce «Scrivi il primo messaggio» apre i consigli.

## Novità della versione 25: profili per tipo di attività

- Nel catalogo (`catalog.json`, schema 8) ci sono **14 tipi di attività**: negozio, ristorante, studio professionale, artigiano, auto e moto, immobiliare, salute e benessere, turismo, agenzia, software, libero professionista, creator, uso personale, altro. Ognuno ha gli **agenti consigliati**, un **contesto** per gli agenti e **tre richieste d'esempio**.
- Alla registrazione si sceglie «Di cosa ti occupi»: si accendono gli agenti consigliati (solo quelli che il pacchetto permette) e restano modificabili. L'elenco cambia tra «Per la mia azienda» e «Solo per me».
- Gli agenti ricevono il contesto nelle loro istruzioni («Chi stai aiutando: …»): il testo viene dal catalogo, non da quello che scrive l'utente. Dove serve mette anche i paletti (per esempio niente consigli medici).
- Dal pannello, scheda Agenti → «Tipo di attività»: si cambia quando si vuole e, se lo si chiede, si accendono i consigliati (`POST /api/tenant/activity`, solo amministratori).
- I Primi passi mostrano le richieste d'esempio del proprio mestiere (dalla versione 26 stanno in «Consigli», che si apre dalla voce «Scrivi il primo messaggio»). Il sito ha la sezione «Per il tuo mestiere», costruita dal catalogo.
- Per aggiungere o cambiare un tipo di attività basta modificare `catalog.json`: all'avvio il server controlla che sia scritto bene.

## Novità della versione 24: anche per chi è da solo, e primi passi per chi arriva

- **Registrazione «Solo per me»**: chi non è un'azienda non deve più inventarne una. Lo spazio prende il suo nome (`tenants.kind = 'persona'`), e intestazione e Ufficio mostrano lui, non un nome d'azienda.
- **Primi passi** sulla prima schermata (vista compatta e Ufficio) per chi amministra: cosa fare adesso e cosa è già stato fatto davvero (modello pronto, primo messaggio, agenti, un collegamento, due passaggi, abbonamento se in prova), ogni voce porta alla scheda giusta, più tre richieste d'esempio da toccare (dalla versione 26 non più: le apre la voce «Scrivi il primo messaggio»). Si chiude e resta chiuso. I dati arrivano da `/api/summary` (`first_steps`).
- **Applicazione sulla schermata del telefono**: `manifest.webmanifest` e icone; da iPhone e Android «Aggiungi a Home» mette Alvea a schermo intero con la sua icona.

## Novità della versione 23: accesso in due passaggi

- Oltre alla password, il **codice a 6 cifre di un'app** (Google Authenticator, Microsoft Authenticator, Password dell'iPhone, 1Password…): è lo standard TOTP (RFC 6238), scritto in `server/twofactor.py` con la sola libreria standard e provato con i valori ufficiali dello standard. Niente SMS, niente servizi esterni.
- Si attiva dal proprio account (gestore: sezione Sicurezza del pannello; utenti delle aziende: scheda Sicurezza): password, chiave da mettere nell'app (collegamento da toccare sul telefono oppure chiave da scrivere), primo codice di conferma. Nascono **8 codici di riserva** usa e getta.
- Un codice vale una volta sola; i codici sbagliati contano come password sbagliate; per disattivare servono password e codice; la chiave è cifrata nel database e non esce in nessuna risposta né nell'esportazione; cambiare la password non scavalca il codice.
- Emergenza dal server: `python3 manage.py togli-due-passaggi email`. `controlla-produzione` consiglia di attivarlo finché il gestore entra con la sola password.
- Non c'è il codice QR da inquadrare: dal telefono si tocca il collegamento, dal computer si scrive la chiave.

## Novità della versione 22: il sistema attaccato come farebbe un intruso

- **Giro d'attacco** in `tests/test_v16.py`: le 73 rotte (oggi 83: il giro le chiama tutte) chiamate senza accesso, da operatore e da amministratore; la tabella di chi può fare cosa fissata nelle prove; ogni rotta che prende un numero provata con i dati di un'altra azienda; salita di grado; sessioni; forza bruta; intestazioni; richieste scritte male; richieste verso la rete interna. Permessi e separazione tra aziende hanno retto; quello che non reggeva è corretto qui sotto.
- **Accessi**: prima cinque errori su una email chiudevano fuori anche il vero proprietario (chiunque poteva tenere bloccato il gestore) e non c'era limite per indirizzo. Ora tre conti: stessa email dallo stesso indirizzo (5 in 5 minuti), un indirizzo su qualunque email (30 in 10 minuti), una email da qualunque indirizzo (50 in 15 minuti).
- **Richieste verso la rete interna**: la lettura delle pagine web si collega all'indirizzo già controllato (prima il nome veniva risolto due volte: un DNS malevolo poteva rispondere prima con un indirizzo pubblico e poi con uno interno); i server di posta scritti da un'azienda devono essere nomi pubblici.
- **Intestazioni**: HTTPS ricordato al browser (HSTS) quando l'indirizzo pubblico è in HTTPS, niente fotocamera, microfono o posizione, pagina non apribile né caricabile da altri siti.
- **Richieste scritte male**: JSON annidato, lunghezze e numeri impossibili davano un errore interno con traccia nel registro; ora un rifiuto ordinato. Niente più pagina d'errore predefinita di Python. Chi chiede solo le intestazioni (i servizi che controllano se il sito è su) riceve risposta.
- **Servizio nel recinto**: `deploy/alvea.service` toglie privilegi, dispositivi, impostazioni del sistema e chiamate non necessarie; l'installazione attiva gli aggiornamenti di sicurezza automatici.
- **Dati di un'azienda**: `manage.py esporta-azienda` e `cancella-azienda` (`server/tenantdata.py`), solo dal server.

## Novità della versione 21: installazione provata su macchine vere

- `deploy/installa.sh` viene provato da zero su cinque sistemi (Ubuntu 22.04, 24.04, 26.04; Debian 12, 13) dal giro «Installazione» di GitHub, su macchine minime con systemd, utente root, senza sudo e senza Python: servizio, HTTPS passando da Caddy, arresto brusco, copia di sicurezza, ripristino, seconda installazione, aggiornamento, riavvio della macchina. La prova è in `strumenti/prova_installazione.sh` e `.py`.
- Lo script ora: funziona da root senza `sudo`; si ferma se la cartella è in `/root` o `/home`; prende Caddy dal suo archivio ufficiale dove il sistema non lo ha (Ubuntu 22.04); apre le porte 80 e 443 se `ufw` è attivo; avvisa se il dominio non punta ancora al server; esce con errore se il collaudo non passa.
- **Copia di sicurezza ogni notte** con systemd in `/var/backups/alvea` (ognuna resta circa 15 giorni, controllo di integrità, leggibili solo da `alvea`), `deploy/ripristina.sh` per rimetterla e `deploy/aggiorna.sh` per aggiornare con un comando.

## Novità della versione 20: pagine legali e giro completo di agenti e pacchetti

- **Pagine legali** `/privacy`, `/condizioni`, `/cookie` sullo stesso sito, con i dati dell'azienda presi dal pannello (Impostazioni, gruppo «Azienda») e mostrati anche in fondo al sito. Testi in `server/legal.py`. Chi si registra accetta le condizioni e la versione accettata resta nel registro. `controlla-produzione` segnala i dati che mancano, `collaudo` controlla che le pagine ci siano.
- **Registrazione dal pannello**: prima il pannello poteva solo chiuderla (nel file si scrive «aperta», nel pannello 1) e salvare il gruppo dava errore. Ora i sì/no del pannello sono una scelta Sì / No.
- **Discesa di pacchetto**: i lavori automatici oltre il limite del nuovo pacchetto vanno in pausa (restano i più vecchi, nessuno viene cancellato) e non si riattivano oltre il limite. Prima continuavano tutti a girare.
- **Approvazioni**: una richiesta senza i campi obbligatori, un'email a qualcosa che non è un indirizzo o un WhatsApp a qualcosa che non è un numero non arrivano più davanti all'amministratore: l'agente riceve subito l'errore.
- **Giro completo** nelle prove: ogni agente in ogni pacchetto, ogni modello, ogni strumento con più di 1.500 chiamate fatte di argomenti mancanti o sbagliati, coerenza tra catalogo, motore e pannello.
- Aspetto: nel modulo di registrazione le caselle degli agenti erano larghe come caselle di testo e con le scritte da etichetta; ora sono caselle normali.

## Novità della versione 19: il cliente cambia pacchetto da solo

- Nella scheda Abbonamento l'amministratore dell'azienda sceglie un altro pacchetto e lo vede con il suo prezzo (`POST /api/billing/package`).
- Può farlo da solo solo quando il prezzo lo segue: se è abbonato con carta il prezzo su Stripe cambia insieme; se è in prova o non ha mai pagato, pagherà il pacchetto nuovo. Chi ha pagato fuori dalla piattaforma (data messa dal gestore) o sta su un'installazione senza prezzi e carta passa dal gestore.
- Se Stripe non risponde il pacchetto torna quello di prima: non resta mai un pacchetto più grande a un prezzo più piccolo.

## Novità della versione 17: launcher già pronto per Windows e macOS

- **`Alvea-Launcher.exe` e `Alvea-Launcher.dmg`** vengono costruiti e provati in automatico su macchine vere di GitHub (`.github/workflows/launcher.yml`) ogni volta che cambia il launcher o un suo pacchetto, e pubblicati nel rilascio «launcher» del repository. Dentro c'è già Python: il cliente non deve installare niente.
- **La prova** (`strumenti/prova_launcher.py`) fa quello che fa un cliente, con il programma costruito: prende dal server indirizzo e chiave, verifica il computer, lo collega con un codice usa e getta, scarica i pacchetti controllandone la firma, resta acceso, e controlla che lo stesso codice non valga due volte.
- **Finestra del launcher** (versione 1.1): aperto con doppio clic mostra logo, indirizzo del proprio Alvea, codice di collegamento, i pulsanti «Verifica questo computer» e «Collega», lo stato e l'elenco degli agenti che possono lavorare su quel computer. I comandi a riga restano tutti. La chiave che controlla i pacchetti la prende dal server a cui viene collegato, quindi lo stesso exe o dmg vale per qualunque installazione.
- **Tre programmi**: Windows, Mac con processore Apple, Mac con processore Intel. Il sito ha i pulsanti «Scarica per Windows» e «Scarica per Mac» (`/api/launcher/download?os=windows|mac|mac-intel`, che rimanda al rilascio su GitHub o all'indirizzo messo in `LAUNCHER_URL_…`). La finestra viene fotografata a ogni costruzione nei rami `foto-launcher-…`.
- **Limiti di oggi**: i programmi non sono firmati (macOS e Windows mostrano un avviso alla prima apertura; per toglierlo servono un account sviluppatore Apple e un certificato di firma per Windows); su macOS il sistema lo chiama «Python» negli avvisi e non ha un'icona propria (dalla versione 27 la finestra ha l'icona di Alvea, anche nel Dock); la finestra è stata fotografata in automatico, non usata a mano da una persona.

## Novità della versione 15: prezzi dal pannello e otto agenti in più

- **Prezzi regolabili dal pannello** (`server/pricing.py`, gruppo «Prezzi»): prezzo mensile di ogni pacchetto e prezzo in più per ogni agente acceso, in euro. Il pagamento parte con l'importo calcolato, senza creare prezzi a mano su Stripe; quando un'azienda abbonata accende o spegne un agente, o il gestore le cambia pacchetto, il prezzo dell'abbonamento viene aggiornato su Stripe. Se Stripe non risponde l'agente si accende lo stesso, l'errore resta nel registro e il prezzo si riallinea alla modifica successiva. I prezzi compaiono nella scheda Abbonamento e sul sito; con tutto a 0 non compare niente e valgono gli ID dei prezzi Stripe.
- **Otto agenti in più, 28 in tutto**: Personale e Traduzioni (da Start), Facebook, SEO e Blog, Recensioni (da Business), YouTube, TikTok, Contratti (da Completo). Preparano bozze: non pubblicano, non caricano video e non danno pareri legali, e lo dicono (dalla versione 31 Facebook pubblica, dopo l'approvazione). Start ha 9 agenti, Business 19, Completo 28.
- **Prova dei modelli** (`python3 manage.py prova-modelli`, anche dalla console del gestore): manda una domanda vera a ogni modello configurato e dice se risponde, in quanto tempo e con quanti token, oppure l'errore esatto del fornitore (chiave sbagliata, nome del modello sbagliato).
- **Sito animato**: gli elementi compaiono mentre si scorre, l'alveare si muove con la pagina e con il mouse, barra di avanzamento in alto, numeri che salgono, intestazione che si restringe, voce del menu attiva. Senza script, o con «meno movimento» chiesto dal dispositivo, la pagina resta tutta visibile e ferma.
- **Corretto nel ripasso della logica**: chi era già abbonato poteva aprire un secondo pagamento e ritrovarsi due abbonamenti (ora risponde 409); un prezzo scritto male nel pannello non può superare 20.000 € al mese; la scheda Agenti dice quanto costa accendere un agente.
- Prove in `tests/test_v14.py`.

## Novità della versione 14: crediti e pagamento prima di usare il proprio computer

- **Crediti** (`server/credits.py`, spenti finché il gestore non scrive `SFB_CREDITS=1` nel gruppo «Crediti» delle impostazioni): ogni modello ha il suo costo in crediti ogni 1.000 token (Kimi, Claude e ChatGPT costano diverso, il modello locale è gratis); ogni pacchetto include dei crediti al mese, che si ricaricano il primo del mese e non si accumulano; i crediti comprati a parte o dati dal gestore non scadono e si usano dopo quelli inclusi; chi usa una propria chiave del modello non consuma crediti. A zero la chat si ferma con un messaggio chiaro; il modello locale resta disponibile.
- **Scheda Crediti** per ogni azienda: quanti ne restano, quando si ricaricano, quanto costa ogni modello, quanti ne ha usati nel mese, e il pulsante per comprare ricariche con la carta (pagamento singolo su Stripe; i crediti arrivano solo quando Stripe conferma il pagamento, una volta sola).
- **Gestore**: decide costi, crediti inclusi e ricarica dal pannello; nella scheda di ogni azienda vede i crediti e può aggiungerne o toglierne.
- **Prima si paga, poi si usa il proprio computer**: verificare il computer con il launcher resta gratuito e senza account. Collegarlo, scaricare i pacchetti dell'azienda e ricevere lavori richiede un abbonamento pagato: non scaduto e non in prova gratuita. Vale come pagamento anche la data messa a mano dal gestore (bonifico). Un computer già collegato si ferma alla scadenza e riprende al rinnovo.
- Prove in `tests/test_v13.py`.

## Novità della versione 13: quanto regge il server e console del gestore

- **Capacità del server** (`python3 manage.py capacita`, mostrata anche a fine installazione e nel pannello del gestore): memoria, processore, disco, FFmpeg, e una stima di quante persone possono lavorare nello stesso momento, con «OK», «ATTENZIONE» o «NON REGGE» per ogni voce e le ipotesi scritte sotto. I numeri di base sono misurati: 240 chat partite insieme tutte riuscite, circa 125 al secondo su 2 core con un modello finto; la stima usa un quarto di quella velocità. Non comprende i limiti del fornitore del modello.
- **Difetto trovato misurando**: con più di qualche connessione nello stesso istante il server ne rifiutava alcune (coda d'attesa di 5). Ora la coda è di 256 e una prova ne manda 150 insieme.
- **Console del gestore**: sei comandi di manutenzione lanciabili dal pannello (capacità, collaudo, controllo di produzione, verifica del registro, elenco aziende, firma dei pacchetti; dalla versione 15 anche «Prova dei modelli» e dalla 28 «Prova dei servizi»: oggi otto). Non è un terminale libero, di proposito: chi rubasse la password del gestore avrebbe in mano il server e i dati di tutti i clienti. Per comandi liberi si usa SSH. Ogni comando finisce nel registro; uno alla volta.
- Prove in `tests/test_v12.py`.

## Novità della versione 11: sito pubblico e due agenti nuovi

- **Sito pubblico sullo stesso server**: la pagina principale `/` è il sito (presentazione, agenti, pacchetti, come funziona, launcher, sicurezza), l'applicazione sta su `/app`. La pagina è costruita dal catalogo (`server/site.py`), quindi mostra sempre gli agenti e i pacchetti veri, con quello che ogni agente fa e non fa ancora. Niente prezzi né promesse che il catalogo non contiene (dalla versione 15 compaiono i prezzi, se il gestore li scrive nel pannello). Stesse regole di sicurezza dell'applicazione: nessuno stile o script in linea, nessuna risorsa esterna. Con `SFB_SITE=0` si spegne.
- **I collegamenti già mandati continuano a funzionare**: conferma dell'email, nuova password, ritorno dal pagamento arrivano su `/` e `web/sito.js` li porta all'applicazione senza perderli.
- **Due agenti nuovi, in tutto 20**: **Assistenza** (da Start) risponde alle domande dei clienti cercando nei documenti e nella memoria dell'azienda e salva la risposta come bozza; **Amministrazione** (da Business) prepara preventivi, solleciti e riepiloghi come bozze, senza emettere fatture né muovere soldi. Start ha 7 agenti, Business 14, Completo 20.
- Prove in `tests/test_v11.py`.

## Novità della versione 10: installazione con un comando, collaudo, nuovo marchio

- **`deploy/installa.sh`**: un solo comando installa tutto sul server (programmi, `.env` con chiave di cifratura, database, gestore, firma di tutti i pacchetti, avvio automatico, HTTPS) e finisce con il collaudo. Rilanciarlo non tocca i dati che ci sono già (riscrive però le impostazioni di systemd e di Caddy) e non ricrea la chiave di firma se è stata tolta dal server: ricorda di firmare dal computer che la tiene. Con `--prova` non tocca il sistema.
- **`python3 manage.py collaudo`**: prova un server acceso — pagina e regole di sicurezza, tutti gli agenti del catalogo, pacchetti presenti, firmati e consegnati, launcher scaricabile, dati chiusi senza accesso, avvisi di pagamento senza firma rifiutati. Con le credenziali di un'azienda e `--agenti` scrive a ogni agente acceso.
- **Marchio**: nuovo logo e arancione `#FF6A00` su quasi nero `#0B0F14` in schermata, ufficio 3D e icona. Il verde resta solo dove significa «pronto» o «riuscito», gli avvisi sono gialli per non confondersi con l'arancione del marchio.
- **Nome e logo**: il prodotto si chiama «Alvea», senza «.ai». Nell'intestazione c'è il logo completo del foglio del marchio (`web/logo-alvea.png`), non una scritta rifatta con un altro carattere.
- **Rifiniture dell'aspetto**, trovate fotografando tutte le schermate su computer (1280 px) e telefono (390 px): campi dei moduli che si allungavano lasciando grandi vuoti, pulsante principale che al passaggio del mouse diventava blu, grigi con una punta di verde, elenco delle aziende più largo dello schermo (ora a schede), tabelle illeggibili su telefono (ora una scheda per riga), pulsanti troppo piccoli per il dito, barra in basso su due righe.
- Prove in `tests/test_v10.py`.

## Novità della versione 9: quello che succede dopo il primo pagamento

- **Addebito non riuscito** (`invoice.payment_failed`): avviso nella schermata, voce nelle novità ed email agli amministratori dell'azienda; sparisce al primo pagamento riuscito.
- **Giorni di tolleranza** (`SFB_GRACE_DAYS`, da 0 a 30, anche dal pannello): dopo la scadenza gli agenti lavorano ancora per quei giorni, poi vanno in pausa. Con 0 tutto resta come prima.
- **Carta, ricevute e disdetta**: un pulsante porta l'amministratore sul portale clienti di Stripe (`POST /api/billing/portal`). La disdetta arriva come `customer.subscription.updated`: la scheda mostra fino a quando resta attivo.
- **Email prima della scadenza**: una sola per scadenza, sette giorni prima, alle aziende che non si rinnovano da sole; un invio fallito viene riprovato al giro dopo (un giro all'ora).
- Prove in `tests/test_v9.py`.

## Novità della versione 8: impostazioni dal pannello e pagamenti con carta

- **Impostazioni della piattaforma** nella schermata del gestore: chiavi dei modelli, posta, ricerca, Google, registrazione e prova gratuita, Stripe. Valgono subito e hanno la precedenza sul file `.env`; un campo svuotato torna al valore del file. I segreti sono cifrati nel database (`SFB_SECRET_KEY`), non tornano mai al browser e nel registro finiscono solo i nomi delle voci cambiate. Non si possono cambiare dal pannello l'indirizzo pubblico, la chiave di cifratura e la modalità demo.
- **Email di prova** dal pannello, per sapere subito se la posta funziona.
- **Pagamenti con carta con Stripe**: scheda Abbonamento per ogni azienda, pagamento sulla pagina di Stripe (il server non vede mai la carta), avvisi di Stripe accettati solo con firma valida e recente, ogni avviso contato una volta sola, la scadenza non si accorcia mai per un avviso vecchio. File: `server/settings.py`, `server/billing.py`, prove in `tests/test_v8.py`.
- `python3 manage.py controlla-produzione` legge anche le impostazioni del pannello e dice se i pagamenti sono attivi.

## Novità della versione 7: abbonamenti con scadenza, prova gratuita, avviso di consumo

- **Abbonamento con scadenza, gestito dal gestore.** Accanto a ogni azienda c'è «Pagato fino al»: l'ultimo giorno pagato, compreso. Dopo quella data chat, lavori automatici e azioni in attesa si fermano con un messaggio chiaro; gli utenti entrano ancora e i dati restano leggibili. Negli ultimi sette giorni l'azienda vede un avviso in alto. Campo vuoto = nessuna scadenza. Serve a vendere con bonifico o fattura: quando il cliente paga, sposti la data. I giorni si contano sull'orario UTC.
- **Prova gratuita** per chi si registra da solo: `SFB_TRIAL_DAYS=14` nel `.env` fa nascere l'azienda con la scadenza a 14 giorni, e la pagina di registrazione lo dice. Con 0 non c'è scadenza finché non la metti tu.
- **Avviso all'80% del tetto di consumo**: una novità per l'azienda, una volta sola, quando attraversa la soglia.
- **Non c'è ancora il pagamento con carta**: la scadenza si sposta a mano (dalla versione 8 c'è, con Stripe).

## Novità della versione 6: recupero della password e tetto di consumo

- **Recupero della password.** Nella pagina di accesso compare «Password dimenticata?» quando il server ha la posta configurata (`SFB_SMTP_HOST`). L'utente riceve un collegamento che vale un'ora e una volta sola; scelta la nuova password, tutte le sessioni aperte con la vecchia vengono chiuse. La risposta è la stessa che l'indirizzo esista o no, così non si scopre chi è cliente; cinque richieste all'ora per indirizzo di rete. Senza posta configurata resta la strada di prima: la password la cambia un amministratore dell'azienda. Rotte `POST /api/password/forgot` e `POST /api/password/reset`.
- **Tetto mensile di consumo per azienda.** Il gestore, nella sua schermata, scrive quanti token al mese può consumare ogni azienda con i modelli a pagamento (0 = nessun tetto). Raggiunto il tetto, chat e lavori automatici si fermano con un messaggio chiaro fino al mese dopo o finché il gestore non lo alza. Il modello «Locale» non costa: non entra nel conto e resta disponibile. L'azienda vede il suo consumo del mese nella scheda Consumi.
- Il nome del progetto è **Alvea**, con logo e colori del marchio. Le variabili del file `.env` conservano il prefisso `SFB_` e il database il nome `salesforb.db`: sono nomi interni, cambiarli romperebbe gli aggiornamenti.

## Novità della versione 5: launcher, agenti sul computer del cliente, video, modello locale

Gli agenti sono 18: ai 16 di prima si aggiungono **Video Editor** (dal pacchetto Business) e **Dev** (dal pacchetto Completo). Nelle aziende già esistenti i due agenti nuovi partono spenti: li accende l'amministratore.

### Dove gira ogni agente

Ogni agente ha scritto in `catalog.json` (campo `run`) dove può girare. Il server resta l'unico posto in cui stanno le chiavi dei modelli e dei servizi, con una sola eccezione: indirizzo e password della casella dell'Agente Email in locale, che restano nel launcher (qui sotto).

| Agente | Nostri server | Computer del cliente | Motore locale | Stato del collegamento locale |
|---|---|---|---|---|
| Video Editor | sì, se il server ha FFmpeg | sì | FFmpeg | **scritto e provato** |
| Dev | no | sì (solo lì) | cartella di lavoro scelta dal cliente | **scritto e provato** |
| Email | sì | sì | IMAP e SMTP, password solo sul computer | **scritto**, provato con server di posta finti |
| Modello linguistico «Locale» | sì, con Ollama accanto al server | sì, con Ollama sul computer | Ollama o compatibile | **scritto**, provato con un modello finto |
| Ascolto | sì (bozze; trascrizione dal fornitore del registro) | solo verifica | faster-whisper | da scrivere |
| Voce | sì (bozze; audio dal fornitore del registro) | solo verifica | kokoro-onnx | da scrivere |
| Ricerca | sì, anche con SearXNG del gestore | solo verifica | SearXNG | lato server scritto; sul computer da scrivere |
| WhatsApp | sì (API di Meta) | solo verifica | WAHA | da scrivere |
| Shopify, Calendario, Contenuti, Marketing, LinkedIn, Instagram, ChatGPT, CRM, Report, Team, Telegram | sì | no | — | usano servizi in rete |

«Solo verifica» vuol dire: il launcher controlla se quel motore è presente sul computer e lo dice al cliente, ma l'agente continua a girare sui server.

### Il launcher

È il programma che il cliente scarica dal sito (pagina di registrazione, oppure Centro di controllo, scheda **Computer**). È un solo file Python, senza dipendenze.

1. **Verifica, senza account.** Controlla sistema, processore, memoria, spazio e i programmi necessari, e per ogni agente scrive `GIRA`, `NON GIRA` con il motivo, oppure `SOLO SUI NOSTRI SERVER` (per gli agenti «solo verifica» della tabella, se il computer è adatto: `COMPUTER ADATTO, COLLEGAMENTO IN ARRIVO`). Per il Video Editor fa una prova vera: monta due secondi di video e dice quanto ci vorrà per un minuto. Il cliente lo fa **prima** di scegliere o pagare.
2. **Collegamento.** L'amministratore crea un codice nella scheda Computer: vale dieci minuti e una volta sola. Il launcher lo scambia con un suo gettone, di cui il server conserva solo l'impronta.
3. **Lavoro.** Il launcher scarica i pacchetti degli agenti impostati su «Computer», ne controlla la firma, ed esegue i lavori che arrivano. Nella scheda Computer si vedono i computer accesi, il verdetto agente per agente e l'elenco dei lavori.

Sicurezza, in breve:
- **Pacchetti firmati.** Il launcher esegue codice scaricato: per questo ogni pacchetto ha una firma RSA che il launcher controlla con la chiave pubblica ricevuta insieme al launcher stesso (il programma già pronto, exe o dmg, la chiede al server la prima volta che si collega: versione 17). Senza firma valida non salva e non esegue niente.
- **Il gettone del computer apre solo le rotte del launcher**: non la chat, non i dati, non l'archivio.
- **Agente Dev**: legge e scrive solo nella cartella scelta dal cliente; il server non può mandare comandi, può solo chiedere *per nome* uno dei comandi che il cliente ha scritto nel launcher. Scrivere un file ed eseguire un comando richiedono l'approvazione di un amministratore.
- **Agente Email in locale**: indirizzo e password della casella restano nel launcher; il server non li riceve.
- **Arresto d'emergenza**: ferma anche la consegna dei lavori ai computer.

**Firma dei pacchetti.** `python3 manage.py firma-pacchetti` firma con la chiave privata (serve `openssl`); la crea in `data/firma_privata.pem` solo la prima volta, quando la chiave pubblica (`data/firma_pubblica.json`) non c'è ancora. All'avvio il server firma da solo i pacchetti cambiati, non solo in demo, ma solo se la chiave privata è sul server (o se non c'è ancora nessuna chiave). **Prima di avere clienti veri la chiave privata va tolta dal server**: si firma da un altro computer con `--chiave` e si copiano sul server solo `data/firma_pubblica.json` e `data/firme_pacchetti.json`. Se la chiave resta sul server, chi ruba il server può firmare codice per i computer dei clienti. Tolta la chiave, il server non se ne crea mai una nuova (né all'avvio, né con `deploy/installa.sh` o `deploy/aggiorna.sh`, né con `firma-pacchetti` lanciato sul server, che si ferma con un errore), perché i launcher già collegati tengono la chiave pubblica di sempre e rifiuterebbero i pacchetti firmati con un'altra; e `firma-pacchetti --chiave` con una chiave diversa da quella di sempre si ferma invece di firmare. Finché i pacchetti cambiati non sono firmati dal computer che tiene la chiave, `controlla-produzione` lo segnala come «DA FARE» con il comando da lanciare.

### Video Editor

Strumenti `video_elenca_materiale` e `video_monta`. Il montaggio prende clip e immagini dell'Archivio Media nell'ordine dato, le porta al formato scelto (verticale 1080×1920, orizzontale, quadrato; «bozza» a metà risoluzione), tiene l'audio delle clip, aggiunge una musica facoltativa a volume basso e salva un MP4 nell'Archivio Media. Parte come lavoro: sul computer del cliente oppure sui server. Nell'Ufficio 3D l'agente passa allo stato **sta montando un video** con la percentuale, e il video finito si guarda dalla sua postazione.

Cosa **non** fa: non guarda dentro le clip per scegliere i momenti migliori, non taglia a ritmo di musica, non mette titoli, sottotitoli o transizioni. Taglia per secondi, come gli viene chiesto.

### Modello «Locale» (Ollama) e ricerca privata (SearXNG)

- `OLLAMA_BASE_URL=http://127.0.0.1:11434/v1` nel `.env`: il modello «Locale» usa un Ollama accanto al server. Senza quella riga, se un computer dell'azienda ha Ollama acceso e il launcher aperto, la richiesta passa da lì. In entrambi i casi niente chiavi e niente costo a consumo. Gli strumenti funzionano solo con modelli che li supportano (per esempio `llama3.1`); il nome si imposta con `OLLAMA_MODEL` oppure, sul computer, con `launcher modello --nome`.
- `SEARXNG_URL=http://127.0.0.1:8080`: l'Agente Ricerca usa un'istanza SearXNG del gestore al posto di Brave. L'istanza deve avere `json` in `search.formats` nel suo `settings.yml`, altrimenti risponde 403.

### I repository indicati come riferimento

Non sono stati clonati né letti: da dove è stato costruito il pacchetto la rete era chiusa. Sono stati usati come **mappa dei motori locali** (quale programma per quale agente) e, per Ollama e SearXNG, è stata controllata la documentazione ufficiale. Nessuna riga di quei progetti è nel pacchetto. Prima di copiarne codice in un prodotto venduto vanno controllate le licenze una per una: diverse sono AGPL o GPL (obbligano a pubblicare il proprio codice) e n8n non è libero per uso commerciale.

## Novità della versione 4: Ufficio 3D

- **Vista «Ufficio 3D».** Una stanza esplorabile (trascina per ruotare, rotella o due dita per lo zoom, Maiusc e trascina per spostare, frecce e + − da tastiera) con **una postazione per ogni agente acceso** dall'azienda e il Centrale davanti. La stanza nasce da `GET /api/me` (chi è acceso, che postazione ha) e gli stati da `GET /api/summary?office=1`, richiesto ogni secondo e mezzo, ogni mezzo secondo mentre una richiesta è in corso.
- **Postazioni attrezzate per tipo**, campo `station` di ogni agente in `catalog.json`: `lavagna` (CRM, Marketing, Report), `posta`, `calendario`, `scrittura`, `ricerca`, `audio` (Voce, Ascolto), `negozio`, `canale` (WhatsApp, Telegram, Instagram, LinkedIn), `terminale` (ChatGPT), `squadra`, e `montaggio` (doppio monitor con timeline) già disegnata per il futuro agente video (dalla versione 5 la usa il Video Editor). Per cambiare postazione a un agente basta cambiare quella parola.
- **Stati veri, in ordine di precedenza:** *fermo* (arresto d'emergenza), *al lavoro* (sta usando uno strumento, con il nome), *sta ragionando* (aspetta il modello), *attende approvazione*, *da collegare*, *pronto*. Ogni personaggio ha un indicatore sopra la testa con colore e movimento diversi, più una posa (mano alzata quando aspetta un'approvazione, mani sulla tastiera quando lavora). Lo stato è scritto anche a parole nell'etichetta e nell'elenco: non dipende dal solo colore.
- **Clic su un agente o sulla sua postazione:** si aprono la chat diretta, le attività in tempo reale (dal registro) e gli elaborati (bozze, lead, appuntamenti), più le azioni in attesa che un amministratore approva o rifiuta lì. Rotta `GET /api/office/agents/{id}`.
- **La vista 2D resta**, con il pulsante «Modalità Compatta / Mobile». Su telefono e dove manca WebGL si parte da quella.
- **Tutto in locale.** Il motore 3D è `web/vendor/mini3d.js`, scritto per questo progetto: WebGL puro, nessuna dipendenza, nessun CDN. **Non è Three.js**: nello spazio in cui è stato costruito il pacchetto Three.js non c'era e non si poteva scaricare. La Content-Security-Policy ora elenca ogni tipo di risorsa e ammette solo lo stesso server (`script-src 'self'`, niente script in linea, niente `eval`).
- **Una conversazione per interlocutore.** Cambiare agente non mescola più i messaggi, in entrambe le viste.

Dalla versione 5 lo stato «sta montando un video» esiste e gli elaborati comprendono i video. In modalità demo il modello finto e gli strumenti aspettano 0,9 secondi (`SFB_DEMO_DELAY_MS`) per rendere visibili «sta ragionando» e «al lavoro»: con i modelli veri quella pausa non esiste e i tempi sono quelli reali.

## Novità della versione 3

- **Agenti scelti dall'azienda.** Il pacchetto non accende più gli agenti: è solo il tetto massimo. Dentro quel tetto ogni amministratore accende e spegne i singoli agenti (scheda Agenti, oppure dalla scheda di ogni agente) e può dare a ognuno istruzioni proprie. Tabella `tenant_agents`, rotte `GET` e `POST /api/tenant/agents`.
- **Registrazione autonoma.** Dalla pagina di accesso una nuova azienda si registra da sola, sceglie i suoi agenti ed entra come amministratore. Rotta pubblica `POST /api/register`.
- **Archivio Media.** Ogni azienda carica clip video, immagini e audio (scheda Archivio Media). Rotta `POST /api/files/upload` (multipart/form-data), file in `storage/{azienda}/`, tabella `media_assets`.

### Registrazione: cosa decidi tu nel `.env`

| Riga | Predefinito | Cosa fa |
|---|---|---|
| `SFB_REGISTRATION` | `aperta` | `chiusa` = le aziende le crea solo il gestore |
| `SFB_REGISTER_PACKAGE` | `completo` | Tetto di agenti e limiti di chi si registra da solo |
| `SFB_REGISTER_PLATFORM_KEYS` | `0` | `0` = chi si registra usa **le proprie** chiavi dei modelli. `1` = usa le tue, cioè spende il tuo credito |
| `SFB_REGISTER_PER_IP_HOUR` | `5` | Tentativi di registrazione all'ora per indirizzo di rete |
| `SFB_REGISTER_PER_HOUR` | `30` | Aziende nuove all'ora in tutto |
| `SFB_SMTP_HOST` e seguenti | vuoto | Se c'è un server di posta, l'account si attiva solo dopo la conferma dell'email |
| `SFB_TRUST_PROXY` | `0` | `1` dietro un proxy tuo: l'indirizzo del visitatore viene letto da `X-Forwarded-For` |

Il gestore può concedere a una singola azienda le chiavi della piattaforma dalla sua schermata. Con `SFB_REGISTER_PLATFORM_KEYS=1` e la registrazione aperta su Internet chiunque può consumare il tuo credito presso i fornitori dei modelli: non c'è ancora un tetto di spesa per azienda (dalla versione 6 c'è il tetto di consumo per azienda, che parte da 0 = nessun tetto; dalla fase 2 del gateway anche il tetto di spesa in euro, spento di default).

### Archivio: regole

- Tipi ammessi: jpg, jpeg, png, gif, webp, mp4, mov, webm, mp3, wav, m4a, ogg. Il contenuto deve corrispondere all'estensione. HTML, SVG ed eseguibili sono rifiutati.
- Massimo per file: `SFB_UPLOAD_MAX_MB` (200). Spazio per azienda: dal pacchetto (200, 2.000, 20.000 MB).
- Il nome dato dall'utente non diventa mai un percorso: sul disco il file ha un nome casuale.
- Per mostrare i file la schermata usa collegamenti firmati validi 15 minuti. Chi ha il collegamento apre quel file per quei minuti, anche senza accesso: è così che funzionano i tag video e immagine.
- Lo stesso file caricato due volte non occupa spazio due volte.
- I file non vengono analizzati né ricodificati: nessun controllo antivirus, nessuna miniatura generata.

## Novità della versione 2

- **Lavori automatici.** Un agente esegue una richiesta salvata ogni giorno a un'ora (nei giorni scelti) oppure ogni N minuti (minimo 15). Scheda Automazioni, solo amministratori.
- **Novità.** Esiti dei lavori automatici, azioni in attesa e avvisi, con il conteggio di quelle da leggere nella barra in alto.
- **Accesso Google.** Gmail (lettura e invio), Calendar (lettura e creazione eventi), Fogli (lettura), con il consenso di Google al posto delle password.
- **Memoria.** Fatti sull'azienda e documenti di testo, usati dagli agenti quando rispondono.
- **Arresto d'emergenza.** Un amministratore ferma in un colpo chat, lavori automatici ed esecuzione delle azioni approvate.
- **Centro operativo.** Sotto ogni agente c'è lo stato vero: collegato, da collegare, solo bozze.

## Passare ai modelli veri

Nel file `.env`: metti `SFB_DEMO=0` e le chiavi (`ANTHROPIC_API_KEY`, `MOONSHOT_API_KEY`, `OPENAI_API_KEY` più `OPENAI_MODEL`). Controlla i nomi dei modelli (`CLAUDE_MODEL`, `KIMI_MODEL`) sui siti dei fornitori. Riavvia. In alternativa ogni azienda può mettere le proprie chiavi nel Centro di controllo, scheda Collegamenti. Per un fornitore in più (di riserva, o un servizio compatibile) c'è il Registro dei modelli nel pannello del gestore: vedi GUIDA.

## Pacchetti

Sono in `catalog.json`, unica fonte per server e schermata. Ogni pacchetto contiene il precedente. Dalla versione 3 il pacchetto è un tetto: quali agenti sono accesi lo decide l'azienda. Per non mettere limiti basta assegnare Completo.

| Pacchetto | Tetto di agenti | Aggiunge | Lavori automatici | Documenti in memoria | Archivio |
|---|---|---|---|---|---|
| Start | 9 | Email, Calendario, Contenuti, Ricerca, Report, Telegram, Assistenza, Personale, Traduzioni | 2 | 5 | 200 MB |
| Business | 19 | Shopify, CRM Lead, Marketing, ChatGPT (terzo modello), Team (più utenti), Video Editor, Amministrazione, Facebook, SEO e Blog, Recensioni | 10 | 50 | 2.000 MB |
| Completo | 28 | WhatsApp, Instagram, LinkedIn, Voce, Ascolto, Dev, YouTube, TikTok, Contratti | 50 | 500 | 20.000 MB |

Per spostare un agente, cambiare un limite o aggiungere un quarto pacchetto si cambia solo `catalog.json`, e poi si riavvia il server. Un quarto pacchetto però nel pannello non avrà i suoi campi di prezzo e crediti (in `server/settings.py` sono scritti per tre pacchetti) e il sito dirà ancora «Tre pacchetti» (`server/site.py`). Il pacchetto di un'azienda si cambia dalla schermata del gestore oppure con `python3 manage.py pacchetto ID NOME`.

## Collegare Google

Serve una volta sola, per tutta la piattaforma. Lo fai tu come gestore nella console Google Cloud.

1. Crea un progetto e attiva tre API: Gmail API, Google Calendar API, Google Sheets API.
2. Configura la schermata di consenso OAuth e aggiungi gli ambiti: `gmail.readonly`, `gmail.send`, `calendar.events`, `spreadsheets.readonly`.
3. Crea un client OAuth di tipo «Applicazione web». Come URI di reindirizzamento autorizzato metti l'indirizzo che la schermata mostra nel pannello Google (in locale: `http://127.0.0.1:8787/api/google/callback`).
4. Metti `GOOGLE_CLIENT_ID` e `GOOGLE_CLIENT_SECRET` nel `.env`. Se il server non è su 127.0.0.1:8787, imposta anche `SFB_PUBLIC_URL`.
5. Riavvia. Ogni amministratore collega l'account della sua azienda da Centro di controllo, scheda Collegamenti.

Apri Alvea sempre allo stesso indirizzo di `SFB_PUBLIC_URL` (per esempio `http://127.0.0.1:8787`, non `http://localhost:8787`): altrimenti al ritorno da Google il browser non riconosce la sessione.

Tre limiti di Google da conoscere prima di venderlo (documentazione Google, letta il 23 novembre 2026):

- Finché l'applicazione Google è in stato «Test» la possono usare solo gli utenti di prova che aggiungi tu (massimo 100) e il permesso **scade dopo 7 giorni**: poi va ricollegato. La schermata lo segnala.
- La scadenza dei 7 giorni sparisce mettendo l'applicazione «In produzione»; per togliere il limite degli utenti e la schermata di avviso serve la verifica di Google.
- `gmail.readonly` è un ambito «con restrizioni»: per usarlo in produzione Google chiede anche una valutazione di sicurezza esterna, che ha tempi e costi. `gmail.send`, Calendar e Fogli sono ambiti «sensibili»: verifica sì, valutazione di sicurezza no. Per questo nel pannello i servizi si scelgono uno per uno: puoi partire con invio, Calendar e Fogli e lasciare la lettura della posta a IMAP.

I token di Google si salvano solo cifrati: serve `SFB_SECRET_KEY` e il pacchetto `cryptography` (`pip3 install cryptography`; la chiave la genera `python3 manage.py init` alla prima installazione). Per una prova in locale senza cifratura esiste `SFB_ALLOW_PLAINTEXT_TOKENS=1`: non usarlo con account veri di clienti (`controlla-produzione` lo segnala come da togliere; per le chiavi del registro dei modelli e i segreti delle impostazioni vale solo in demo).

## Cosa è collegato davvero

| Agente | Cosa fa oggi | Cosa manca |
|---|---|---|
| Email | Con Google: legge con Gmail, invia dopo approvazione. Senza Google: IMAP e SMTP | Outlook con accesso Microsoft; allegati |
| Calendario | Con Google: legge Google Calendar, crea eventi dopo approvazione. Senza: calendario interno | Outlook; invitati; modifica e cancellazione eventi |
| Report | Riepilogo dei numeri della piattaforma; legge i Fogli Google | Scrittura sui Fogli; dati di vendita esterni |
| Telegram | Legge i messaggi del bot, invia dopo approvazione | — |
| WhatsApp | Invia testo con la Cloud API dopo approvazione | Messaggi modello (obbligatori per il primo contatto), ricezione |
| Shopify | Legge ordini e prodotti (Admin API GraphQL) | Modifiche al negozio |
| Ricerca | Ricerca web (Brave Search API), lettura di pagine | — |
| CRM Lead | Lead salvati dentro la piattaforma | HubSpot e altri CRM esterni |
| Team | Più utenti con ruoli (operatore, amministratore) | — |
| ChatGPT | Terzo modello selezionabile | — |
| Contenuti, Marketing, LinkedIn | Scrivono e salvano bozze | Pubblicazione automatica, account pubblicitari |
| Facebook, Instagram | Dalla versione 31 pubblicano sulla pagina dell'azienda dopo l'approvazione (provato solo con un Meta finto) | Account pubblicitari |
| Voce | Prepara copioni di telefonate e li trasforma in audio con il fornitore di voce del registro (provato solo con fornitori finti) | Chiamate vere |
| Ascolto | Trascrive audio e video dell'Archivio Media con il fornitore del registro (provato solo con fornitori finti), oppure parte da una trascrizione incollata, e ne ricava verbali | Trascrizione sul computer del cliente |
| Video Editor | Monta clip, immagini e musica; crea immagini e clip con i fornitori del registro (provato solo con fornitori finti) | Pubblicazione |

Tutti gli agenti consultano la memoria dell'azienda.

Rispetto alla schermata del video dimostrativo non ci sono: il riquadro «Attività live» con il browser guidato dall'agente, il comando vocale, il tema chiaro, «Personalizza» e «Intervento manuale».

## Regole che il server applica

- **Team e pacchetti**: un agente spento o fuori dal tetto del pacchetto viene rifiutato dal server, con i suoi strumenti, il suo modello e i suoi lavori automatici; non è solo nascosto nella schermata. Un'azione già in attesa di approvazione non parte se nel frattempo il suo agente è stato spento.
- **Aziende separate**: ogni riga di dati porta l'azienda; ogni query la filtra. Vale anche per memoria, novità, lavori automatici, collegamento Google, agenti scelti e file. Il gestore non entra nei dati delle aziende. Nessuna azienda viene mai cancellata dal database, così i suoi numeri non passano a un'altra (dalla versione 22 un'azienda si può cancellare per intero, solo dal server con `manage.py cancella-azienda`: con lei si tolgono tutte le sue righe, così a un'azienda nuova non passa niente).
- **Approvazioni**: email, Telegram, WhatsApp ed eventi su Google Calendar non partono. Creano una richiesta che solo un amministratore approva; un'azione approvata parte una volta sola. Vale anche per i lavori automatici: niente esce senza una persona.
- **Lavori automatici**: dopo 3 errori di fila vanno in pausa con un avviso. Se il server resta spento, al riavvio ogni lavoro scaduto parte una volta, non una per ogni giro perso. Girano a nome di chi li ha creati.
- **Memoria**: un agente non scrive in memoria da solo. Può proporre un fatto; entra solo dopo la conferma di un amministratore. Così un testo malevolo in una email o in una pagina non può lasciare istruzioni che verrebbero rilette in ogni conversazione.
- **Accesso Google**: codice di autorizzazione con PKCE, `state` monouso valido 10 minuti e legato al browser che ha iniziato. I token non escono mai dalle API. Scollegando, viene chiesta la revoca a Google e i token vengono cancellati.
- **Arresto d'emergenza**: ferma chat, lavori automatici ed esecuzione delle azioni approvate. Alla ripartenza i giri saltati non vengono recuperati.
- **Registro**: ogni azione finisce in un registro a catena di hash. Una riga cambiata o cancellata rompe la catena.
- **Accessi**: password con PBKDF2-SHA256 (600.000 giri), sessioni di 12 ore, blocco per qualche minuto dopo 5 tentativi sbagliati sulla stessa email dallo stesso indirizzo (dalla versione 22 anche dopo 30 da un indirizzo in 10 minuti e 50 su una email in 15 minuti).
- **Credenziali dei collegamenti**: cifrate con `SFB_SECRET_KEY` e il pacchetto `cryptography`. Senza cifratura password, chiavi e accessi (Google, Facebook) non si salvano; con la chiave ma senza `cryptography` il salvataggio viene rifiutato. Fa eccezione la scappatoia delle prove `SFB_ALLOW_PLAINTEXT_TOKENS=1`, che `controlla-produzione` segnala come da togliere; per le chiavi del registro dei modelli e i segreti delle impostazioni della piattaforma vale solo in demo.
- **Testi esterni**: email, pagine, messaggi, fogli, trascrizioni e messaggi d'errore dei fornitori arrivano all'agente marcati come dati non fidati. Gli agenti aprono solo indirizzi scritti dall'utente o trovati dalla ricerca nella stessa richiesta, mai reti interne.

## Limiti da conoscere

- **La ricerca in memoria è per parole, non per significato.** «Garanzia ricambi» trova un testo che contiene quelle parole, non uno che parla di «copertura dei pezzi». Solo testo: i PDF vanno convertiti prima.
- **Il fuso orario è uno solo per tutta la piattaforma** (`SFB_TZ`, predefinito Europe/Rome).
- **I lavori automatici girano dentro il server**: se il server è spento non girano. Uno alla volta: un lavoro lento ritarda i successivi.
- **Le novità lette valgono per tutta l'azienda**, non per singolo utente.
- **Gli stati «sta ragionando» e «al lavoro» vivono nella memoria del server**: valgono per un solo processo e si azzerano al riavvio. Con più processi dietro un bilanciatore servirebbe un archivio condiviso.
- **L'Ufficio 3D interroga il server di continuo** mentre è aperto (una richiesta leggera ogni secondo e mezzo per scheda aperta). Si ferma quando la scheda del browser è nascosta.
- **Il launcher non si aggiorna da solo**: i pacchetti sì, il programma no. La scheda Computer mostra la versione di ogni launcher.
- **Un lavoro alla volta per computer, e uno alla volta sul server.** Un montaggio lungo fa aspettare i successivi.
- **Gli strumenti brevi sul computer (Dev, Email) aspettano la risposta per 30 secondi**; il modello locale per 110. Con il computer spento l'agente lo dice subito.
- I lavori automatici consumano token a ogni giro: la scheda Consumi mostra quanto. Non c'è un tetto di spesa per azienda (dalla versione 6 c'è: il tetto di consumo, accanto a ogni azienda nella schermata del gestore; dalla fase 2 del gateway anche il tetto di spesa in euro, facoltativo).
- **Immagini e clip generate sono lavori sul server, un passo alla volta**: un fornitore lento fa aspettare i controlli degli altri lavori. Il tetto in euro conta un lavoro quando finisce: i lavori già partiti (al massimo 3 per azienda) possono superarlo di poco.

## Cosa non è stato provato

- **Il gateway dei modelli** (registro, cambio di fornitore, costo stimato) è provato solo con fornitori finti locali: i codici d'errore che fanno cambiare fornitore seguono la documentazione HTTP, non sono stati visti arrivare da fornitori veri. Le immagini sono provate nei due formati (Messages e Chat Completions) solo con fornitori finti.
- **Voce, trascrizione, immagini e video** (fase 2) sono scritti sulla documentazione di OpenAI, ElevenLabs, Replicate e fal e provati solo con fornitori finti locali: non è stato provato con servizi veri né con motori in casa propria (Kokoro-FastAPI, server faster-whisper) che i loro risultati abbiano davvero le forme previste, né che i modelli di Replicate e di fal accettino una richiesta con la sola descrizione (`prompt`).
- **Nessuna chiamata a servizi veri.** Claude, Kimi, ChatGPT, Google (consenso, Gmail, Calendar, Fogli), Telegram, WhatsApp, Shopify, Brave, IMAP e SMTP sono scritti secondo la documentazione ma provati solo contro servizi finti locali (modelli, Google, Telegram, Brave, IMAP e SMTP) o non provati affatto (WhatsApp e Shopify). La prima prova con chiavi vere va fatta da te.
- **L'invio vero dell'email di conferma** e i caricamenti oltre i 24 MB. Il lettore dei caricamenti è stato provato anche con il contenuto spezzato in pezzi da 1 byte.
- **Solo Linux**, con Python 3.11 e 3.13. Per Python 3.9 è stata controllata la sintassi, non l'esecuzione. Su macOS e Windows non è stato eseguito (dalla versione 17 il server viene acceso anche su Windows e macOS di GitHub, per la prova del launcher; le prove automatiche no).
- **Il launcher è stato eseguito solo su Linux.** Su macOS e Windows è stata controllata solo la sintassi; la lettura della memoria su Windows non è stata provata. Sul computer del cliente serve Python 3.9 o successivo: **non c'è un installatore con doppio clic** (richiede firma del programma per macOS e Windows, che da qui non si può fare). Dalla versione 17 il launcher è costruito e provato in automatico anche su Windows e macOS, e c'è il programma già pronto, exe e dmg, che si apre con doppio clic ma non è firmato.
- **Ollama, SearXNG e un server di posta veri non sono stati usati**: il modello locale è stato provato con il modello finto, la ricerca con un SearXNG finto, la posta con server IMAP e SMTP finti.
- **Video grandi**: provati montaggi fino a 80 secondi in 1080×1920 (a mano, alla versione 5: nessuna prova del repository lo rifà; le prove lente montano clip di pochi secondi). Non provati file di centinaia di megabyte né il limite di caricamento su connessioni lente.
- **L'Ufficio 3D è stato provato solo in Chrome senza schermo, con il disegno fatto dal processore** (SwiftShader), a 1440×950 e a 390×844 con tocco simulato (a mano, dalla versione 5: nessuna prova del repository apre il browser). Non è stato provato su una scheda grafica vera, né su Safari, Firefox o un telefono reale: lì vanno guardati fluidità e consumo di batteria.
- **Stripe vero non è stato usato**: creazione del pagamento e avvisi sono provati con uno Stripe finto e con firme calcolate secondo la documentazione. Prima di incassare va fatto un giro con le chiavi di prova di Stripe.
- **L'inglese non è stato riletto da una persona madrelingua**, e le pagine legali in inglese sono una traduzione di cortesia: fa fede l'italiano. Con un modello vero non è stato provato che l'agente risponda davvero in inglese (con quello finto si controlla solo che l'istruzione ci sia).
- La prova di carico (`strumenti/prova_carico.py`) è stata fatta su una macchina di prova, non sul server vero. SQLite regge bene decine di aziende, non migliaia di utenti contemporanei.
- **I giri di GitHub «Prove» e «Prove lente»**, come sono dalla fase 4, sono stati controllati solo come file (YAML che si legge, percorsi e comandi che esistono, stesse azioni degli altri giri): non sono ancora stati visti girare su GitHub. Anche il giro «Installazione» non ha ancora fatto girare `deploy/installa.sh` di questo lavoro (cambiato nelle fasi 3 e 5: chiave di firma tenuta fuori dal server, porta scelta anche nel Caddyfile, giorni delle copie): lo farà al primo push. I tempi delle prove sono misurati su una macchina a 2 core, non su quelle di GitHub.

## Come può verificarlo una terza persona

```bash
python3 -m unittest discover -s tests -v     # tutte le 344 prove, senza chiavi e senza Internet (circa 90 secondi su 2 core)
python3 strumenti/prove.py veloci            # il giro di ogni modifica: 335 prove, non serve FFmpeg (circa un minuto)
python3 strumenti/prove.py lente             # il giro lento: le 9 prove che lanciano FFmpeg (circa 20 secondi)
python3 strumenti/prove.py elenco            # le prove lente, ciascuna con il suo motivo
python3 manage.py verifica-registro          # ricalcola la catena di ogni azienda
python3 strumenti/traduzioni.py en           # testi senza traduzione inglese: deve dire «mancano 0» su ogni riga
```

Se manca qualcosa, le prove che ne hanno bisogno si saltano e scrivono perché: senza FFmpeg 4 (tutte del giro lento), senza openssl 16 (e, dentro `test_v16`, la sola rotta che consegna i pacchetti firmati), senza il pacchetto cryptography, o con uno installato ma rotto, 7. Nessuna fallisce per questo.

Che con il gateway i quattro modelli di sempre mandino le stesse richieste di prima si controlla anche sul codice di prima: si copia la prova nel commit che precede il gateway (25cad45) e se ne stampano le impronte, che devono essere quelle scritte in `RICHIESTE_DI_PRIMA` dentro `tests/test_v25.py`:

```bash
git worktree add /tmp/alvea-prima 25cad45 && cp tests/test_v25.py /tmp/alvea-prima/tests/
cd /tmp/alvea-prima && python3 -c "import sys, json; sys.path[:0] = ['tests']; import test_v25; print(json.dumps(test_v25.impronte(), indent=1))"
```

Le prove hanno nomi leggibili, per esempio: `test_agente_fuori_pacchetto_rifiutato_dal_server`, `test_azione_esterna_di_un_lavoro_automatico_aspetta_approvazione`, `test_un_agente_puo_solo_proporre_e_serve_la_conferma`, `test_ritorno_falsificato_rifiutato`, `test_due_processi_non_eseguono_lo_stesso_lavoro`. Altre, della versione 3: `test_spegnere_un_agente_lo_blocca_davvero_e_solo_per_quell_azienda`, `test_file_isolati_tra_aziende_su_api_e_su_disco`, `test_la_nuova_azienda_non_vede_niente_delle_altre`, `test_il_nome_del_file_non_diventa_mai_un_percorso`. Le prove sono state a loro volta controllate inserendo difetti nel codice, uno alla volta: 15 per la versione 2 e 26 per la versione 3, tutti scoperti (uno dei 26 solo dopo aver tolto anche la seconda protezione che lo copriva). Sono misure di allora: gli script che inserivano i difetti non sono nel repository.

Per l'Ufficio 3D, a mano: apri gli strumenti del browser (F12), scheda Rete, e controlla che ogni richiesta vada allo stesso indirizzo del server; scheda Console, e controlla che resti vuota. Poi scrivi al Centrale «aggiungi lead Mario Rossi» e guarda la postazione CRM passare da *pronto* ad *al lavoro* e tornare *pronto*. Le prove `test_ragiona_e_lavora_si_vedono_solo_mentre_succede_e_solo_nella_propria_azienda` e `test_motore_3d_locale_e_nessuna_risorsa_esterna` controllano le stesse due cose senza browser.

A mano: entra con Demo Start, tocca un agente bloccato, e manda `POST /api/chat` con `"agent_id": "shopify"`: la risposta deve essere 403.

## Prima di darlo a un'azienda vera

1. **HTTPS.** Il server non cifra il traffico. Va messo dietro un proxy HTTPS (per esempio Caddy, sullo stesso server) lasciando `SFB_HOST=127.0.0.1` e con `SFB_TRUST_PROXY=1`: `controlla-produzione` lo pretende. Con HTTPS imposta `SFB_PUBLIC_URL` all'indirizzo pubblico.
2. **Copie di sicurezza** della cartella `storage/`, del file `data/salesforb.db` e del file `.env` (senza `SFB_SECRET_KEY` le credenziali cifrate e i collegamenti Google sono persi).
3. **Prova con chiavi vere** di ogni collegamento che vendi.
4. **Verifica Google** dell'applicazione, se vendi l'accesso Google (vedi sopra).
5. **Recupero password**: oggi la cambia un altro amministratore. Non c'è invio per email né secondo fattore (dalla versione 6 c'è il recupero per email, se la posta è configurata, e dalla 23 l'accesso in due passaggi). Con la registrazione aperta diventa urgente: chi si registra da solo ed è l'unico amministratore, se dimentica la password resta fuori.
   **Tetto di spesa** per azienda sui modelli: non c'è (dalla versione 6 c'è, in token; dalla fase 2 del gateway anche in euro).
   **Proxy**: i caricamenti grandi richiedono che il proxy HTTPS accetti corpi fino a `SFB_UPLOAD_MAX_MB`.
6. **Privacy**: messaggi, posta letta e documenti in memoria vanno ai fornitori dei modelli e restano in chiaro nel database. Servono informativa e accordi sul trattamento dei dati con i clienti: da far vedere a un legale.
7. **Nome**: «Alvea» è vicino a un marchio noto. Controllo sul marchio prima di venderlo.
8. **Fatturazione**: non c'è. La scheda Consumi dà i token per azienda, da moltiplicare per i listini (dalla versione 8 l'incasso con carta c'è, con Stripe; la fattura elettronica no).

## Rapporto con il SourceKit

Questo server non usa Agno, Hatchet, ToolHive né Activepieces: è scritto da zero con la libreria standard, perché si avvii con un comando e si possa provare per intero. Lavori automatici, accesso Google e memoria della versione 2 sono anch'essi scritti a mano. I sorgenti del kit restano la strada per andare oltre: Agno per memoria per significato, squadre di agenti e più modelli; OpenConnector o Activepieces per gli altri servizi con OAuth (Microsoft, HubSpot, LinkedIn; Instagram dalla versione 31 è collegato con `server/social.py`). I punti dove innestarli sono `server/agents.py` (ciclo modello-strumenti), `server/tools.py` (elenco degli strumenti), `server/memory.py` (ricerca) e `server/google.py` (modello per un altro OAuth).

## File

```
catalog.json        pacchetti, limiti e agenti
manage.py           comandi: init, demo, aziende, pacchetto, verifica-registro e gli altri (python3 manage.py --help)
server/app.py       API e permessi            server/agents.py     motore agenti e approvazioni
server/tools.py     strumenti                 server/connectors.py credenziali e servizi esterni
server/google.py    accesso Google            server/scheduler.py  lavori automatici
server/memory.py    memoria e documenti       server/news.py       novità
server/llm.py       adattatori Messages e Chat Completions   server/fake_llm.py   modello finto (demo e prove)
server/gateway.py   gateway: fornitore, cambi, chiamate       server/registry.py   registro dei modelli
server/mediacalls.py voce, trascrizione, immagini e video: adattatori, lavori, scaricamenti
server/auth.py      password e sessioni       server/audit.py      registro a catena di hash
server/db.py        database e aggiornamenti  server/ops.py        aziende, utenti, arresto
server/team.py      agenti scelti             server/registration.py registrazione e verifica email
server/media.py     archivio dei file         server/clock.py      fuso orario
server/live.py      chi sta lavorando adesso  server/office.py     dati per l'Ufficio 3D
server/local.py     computer, pacchetti firmati, lavori sul computer e sul server
packages/video      montaggio con FFmpeg      packages/dev         Agente Dev nella cartella di lavoro
packages/email      posta dal computer        packages/modello     modello locale (Ollama)
launcher/           il programma per il computer del cliente (lo stesso che il sito fa scaricare)
web/app.js          schermata                 web/office.js        stanza, postazioni, personaggi
web/vendor/mini3d.js motore 3D locale (WebGL) storage/             file delle aziende (creata al primo caricamento)
tests/              prove (base.py, test_server.py, test_nuove.py, da test_v3.py a test_v27.py)
strumenti/prove.py  giro veloce e giro lento delle prove; «elenco» mostra le lente con il motivo
```
