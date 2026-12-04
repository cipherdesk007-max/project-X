# Guida semplice: installare Alvea sul server e collegarlo al sito

Questa guida è per un server Linux (Ubuntu o Debian) con un indirizzo tipo `app.tuodominio.it`.
Per i dettagli di ogni funzione c'è `LEGGIMI.md`. Per provarlo sul tuo computer senza server: fondo pagina.

## 1. Cosa serve

- Un server Linux (VPS) raggiungibile da Internet, con **Ubuntu 22.04, 24.04 o 26.04** oppure **Debian 12 o 13**: sono i cinque sistemi su cui l'installazione viene provata da zero ogni volta che cambia e una volta alla settimana, nel giro di GitHub «Installazione» (le modifiche di questo ramo ci passeranno al primo push). Bastano 2 GB di memoria per cominciare; lo script alla fine dice quante persone regge.
- Un nome (`app.tuodominio.it`) che punta all'indirizzo del server: nel pannello di chi ti ha venduto il dominio crea un record **A** con l'indirizzo IP della VPS. Se non l'hai ancora fatto l'installazione va avanti lo stesso e te lo ricorda: l'HTTPS parte da solo appena il nome risponde (non provato con servizi veri: nelle prove il certificato è finto).
- Le porte 80 e 443 aperte verso il server (se il fornitore della VPS ha un suo firewall nel pannello, aprile lì).
- Almeno una chiave di un modello (Claude, Kimi o ChatGPT), oppure Ollama sul server.

## 2. Installare con un solo comando

```sh
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/cipherdesk007-max/project-X /opt/alvea
cd /opt/alvea
sudo bash deploy/installa.sh --dominio app.tuodominio.it --email tu@tuodominio.it
```

Se sulla VPS entri già come `root` (succede spesso), scrivi gli stessi comandi **senza** `sudo`. Scarica sempre in `/opt/alvea`: se la cartella sta in `/root` o in `/home` lo script si ferma e ti dice come spostarla, perché il servizio per sicurezza non può entrare nelle cartelle personali.

Lo script fa tutto in ordine e ti dice a che punto è: installa i programmi che servono (Python, la cifratura, FFmpeg, Caddy: non devi installare niente prima), crea il file `.env` con la chiave di cifratura, crea il database e il tuo utente **gestore** (la password te la chiede lui), **firma tutti i pacchetti per i computer dei clienti**, accende l'avvio automatico, programma **una copia di sicurezza ogni notte**, apre le porte 80 e 443 se sul server è attivo il firewall `ufw`, configura l'HTTPS e alla fine fa il collaudo. Si può rilanciare quante volte vuoi: non cancella niente e non cambia `.env`, database, file dei clienti e gestore. Riscrive solo le impostazioni di avvio automatico e di Caddy: se avevi cambiato a mano `/etc/caddy/Caddyfile`, rifai la modifica. Se hai portato fuori dal server la chiave che firma i pacchetti, leggi l'attenzione al punto 4. Se il collaudo finale non passa lo dice chiaramente e ti indica dove guardare.

Quando ha finito apri `https://app.tuodominio.it`, entra come gestore e scrivi le chiavi dei modelli in **Impostazioni della piattaforma**. I punti 3, 4 e 5 qui sotto servono solo se preferisci fare i passi a mano o vuoi capire cosa ha fatto lo script.

Alla fine lo script dice anche **quanto regge il server**: memoria, processore, disco e circa quante persone possono lavorarci insieme. Lo rivedi quando vuoi con `python3 manage.py capacita` oppure nel pannello del gestore, sezione Server, dove c'è anche la **Console** con i comandi di manutenzione pronti.

Se vuoi vederlo con i tuoi occhi sulla tua VPS, **prima di aprire ai clienti**, c'è la prova di carico: `python3 strumenti/prova_carico.py 60 40` fa lavorare insieme 60 aziende finte per 40 secondi su una copia a parte (non tocca i tuoi dati), poi spegne quel server di colpo e lo riavvia, e ti dice tempi, errori e se ogni azienda ha visto solo i suoi dati. Su una macchina a 2 core ha retto 100 aziende che lavorano fitto, circa 220 richieste al secondo. Se un giorno il server è oltre il limite non si rompe: chi lavora legge «Il server è molto carico in questo momento. Riprova tra qualche secondo.», e nel registro (`journalctl -u alvea`) trovi la riga «server sovraccarico». È il segnale per passare a una VPS più grande.

Dopo aver scritto la chiave di un modello nelle impostazioni, provala subito: nel pannello, Console → **Prova dei modelli** (oppure `python3 manage.py prova-modelli`). Ti dice se il modello risponde o l'errore esatto, per esempio una chiave sbagliata o un nome di modello che il fornitore non conosce (non provata con servizi veri).

Per rifare il collaudo in qualsiasi momento:

```sh
sudo -u alvea python3 manage.py collaudo
```

Controlla che il server risponda, che ci siano tutti i 28 agenti, che i quattro pacchetti siano presenti, firmati e consegnati ai launcher, che il launcher si scarichi. Con `--email` e `--password` di un'azienda e l'opzione `--agenti` scrive anche a ogni agente acceso (con i modelli veri consuma qualche token).

## 3. (A mano) Impostare il file `.env`

Apri `/opt/alvea/.env` e cambia solo queste righe:

```
SFB_DEMO=0
SFB_PUBLIC_URL=https://app.tuodominio.it
SFB_HOST=127.0.0.1
SFB_TRUST_PROXY=1
ANTHROPIC_API_KEY=...        # oppure MOONSHOT_API_KEY, OPENAI_API_KEY, OLLAMA_BASE_URL
```

## 4. (A mano, e dopo ogni aggiornamento) Firmare i pacchetti per i computer dei clienti

```sh
sudo python3 manage.py firma-pacchetti
```

Va rifatto ogni volta che aggiorni il codice. **Prima di avere clienti veri** sposta `data/firma_privata.pem` su un altro computer e firma da lì con `--chiave`, poi copia sul server `data/firma_pubblica.json` e `data/firme_pacchetti.json`: se la chiave resta sul server, chi entra nel server può mandare codice ai computer dei clienti.

**Attenzione:** una volta tolta la chiave dal server, il server non se ne crea mai una nuova: né all'avvio, né rilanciando `installa.sh` o `aggiorna.sh`, né con `firma-pacchetti` lanciato sul server (che si ferma con un errore). È voluto: i launcher già collegati tengono la chiave pubblica di sempre e rifiuterebbero i pacchetti firmati con un'altra. Quando un aggiornamento cambia i pacchetti, finché non li firmi dal tuo computer i launcher non ricevono le versioni nuove: `controlla-produzione` lo segnala come «DA FARE» e ti scrive il comando. Dal tuo computer, con la stessa versione del codice: `python3 manage.py firma-pacchetti --chiave /percorso/firma_privata.pem`, poi copia sul server `data/firma_pubblica.json` e `data/firme_pacchetti.json` (non serve riavviare). Se indichi una chiave diversa da quella di sempre, `firma-pacchetti` si ferma invece di firmare.

## 5. (A mano) HTTPS e avvio automatico

```sh
sudo useradd --system --home /opt/alvea --shell /usr/sbin/nologin alvea   # l'utente del servizio, se non c'è ancora
sudo chown -R alvea: /opt/alvea/data /opt/alvea/.env
sudo mkdir -p /opt/alvea/storage && sudo chown alvea: /opt/alvea/storage
sudo cp deploy/alvea.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now alvea
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile     # serve Caddy installato; poi cambia app.tuodominio.it dentro il file
sudo systemctl reload caddy
```

Caddy prende da solo il certificato HTTPS (non provato con servizi veri). Apri `https://app.tuodominio.it`: deve comparire il sito di Alvea; la pagina di accesso è su `/app`.

## 6. Controllo finale

```sh
sudo -u alvea python3 manage.py controlla-produzione
```

Scrive `OK`, `DA FARE` o `CONSIGLIO` per ogni punto. Finché c'è un `DA FARE` non aprire ai clienti.

## 7. Il sito

Il sito pubblico è già dentro: sta sullo stesso server, all'indirizzo principale. Non c'è niente da collegare.

- `https://app.tuodominio.it/` → il **sito**: presentazione, tutti gli agenti, i tre pacchetti, il launcher da scaricare.
- `https://app.tuodominio.it/app` → l'**applicazione**: accesso, registrazione, ufficio, Centro di controllo.

Agenti e pacchetti del sito vengono dal catalogo (`catalog.json`): se cambi il catalogo, il sito cambia da solo dopo un riavvio (`sudo systemctl restart alvea`). Se la registrazione è chiusa, i pulsanti «Prova Alvea» diventano «Accedi». Se c'è la prova gratuita, il sito dice quanti giorni dura. Chi apre un collegamento ricevuto per email (conferma, nuova password, ritorno dal pagamento) viene portato da solo all'applicazione.

**In inglese.** Il sito c'è anche in inglese: `/en` (e `/en/privacy`, `/en/terms`, `/en/cookies`), con il pulsante IT/EN in alto. L'applicazione ha lo stesso pulsante nella schermata di accesso e nella barra in alto; la scelta resta, e da lì in poi email e agenti parlano a quella persona nella sua lingua (per gli agenti non provato con servizi veri). Non c'è niente da impostare. I testi inglesi stanno in `i18n/en.json`; dopo aver cambiato un testo italiano, `python3 strumenti/traduzioni.py en` dice che cosa è rimasto senza traduzione. Quello che scrivono i clienti e gli agenti non viene mai tradotto.

Il sito mostra i prezzi solo se li hai scritti nel pannello (Impostazioni, gruppo «Prezzi»). Testi e sezioni stanno in `server/site.py`, l'aspetto in `web/sito.css`.

**Pagine legali e dati dell'azienda.** Il sito ha tre pagine: `/privacy`, `/condizioni` e `/cookie`, collegate in fondo a ogni pagina. I tuoi dati (ragione sociale, partita IVA, sede, email, PEC, REA, fornitore del server) li scrivi nel pannello del gestore, Impostazioni, gruppo «Azienda»: compaiono subito nelle pagine e in fondo al sito. Quello che manca si legge come «[da compilare: …]» e `controlla-produzione` lo segnala come «DA FARE». Chi si registra deve spuntare l'accettazione: nel registro dell'azienda resta scritto quale versione ha accettato. I testi stanno in `server/legal.py`, una sezione per riga: sono una base scritta su come funziona la piattaforma, **da far rivedere a un legale prima di vendere**; quando li cambi, cambia anche la data `VERSION` in cima al file.

Se hai già un sito altrove e qui vuoi solo l'applicazione, scrivi `SFB_SITE=0` nel file `.env`: la pagina principale torna a essere l'accesso. Con il sito spento spariscono anche le pagine legali e la spunta per accettarle alla registrazione. Sul tuo sito metti tre collegamenti: Accedi → `/app`, Registrati → `/app#registrati`, Launcher → `/api/launcher/download`.

## 8. Primo cliente

Chi si registra sceglie «Per la mia azienda» oppure «Solo per me» (professionisti e privati: non devono inventarsi un'azienda). Appena entrato trova i **Primi passi**: cosa fare per cominciare, con le voci già fatte spuntate. Dal telefono può mettere Alvea sulla schermata iniziale: su iPhone, Safari → Condividi → «Aggiungi a Home»; su Android, Chrome → menu → «Aggiungi a schermata Home».

1. Entra come gestore: vedi le aziende e i loro pacchetti.
2. Il cliente si registra da `#registrati`, sceglie gli agenti e inserisce le sue chiavi dei modelli (chi si registra da solo non usa le tue, a meno che tu non glielo conceda).
3. Se vuole agenti sul suo computer (Video Editor, Email, Dev, modello locale): scarica il launcher, lo apre, e scrive il codice che crea in **Centro di controllo › Computer**. Sul suo computer serve Python 3.9 o successivo, a meno che usi il launcher già pronto (exe o dmg, più sotto).

### Impostazioni dal pannello (senza toccare il file)

Entra come gestore: sotto l'elenco delle aziende c'è **Impostazioni della piattaforma**. Lì scrivi, un gruppo alla volta, quello che serve per far girare tutto:

- **Modelli**: le chiavi di Claude, Kimi e ChatGPT, oppure l'indirizzo di Ollama.
- **Posta**: server, porta, utente e password della casella che manda le email di conferma e di recupero password. Il pulsante **Manda un'email di prova** la spedisce al tuo indirizzo: se non arriva, leggi l'errore lì sotto (non provato con servizi veri).
- **Ricerca web**, **Google**, **Social** (Facebook e Instagram, qui sotto), **Registrazione** (aperta o chiusa, giorni di prova gratuita).
- **Pagamenti**: le chiavi di Stripe (qui sotto).

**Come sapere che funziona, dopo aver scritto una chiave.** Sempre da gestore, nella **Console** ci sono due pulsanti fatti per questo (non provati con servizi veri):

- **Prova dei modelli**: manda una domanda vera a ogni fornitore del Registro dei modelli che ha una chiave (anche a quelli «in prova», qui sotto) e poi gli fa usare uno strumento, come fanno gli agenti quando mandano un'email o scrivono un lead. Costa pochi token. Se la chiave o il nome del modello sono sbagliati lo leggi lì, con la risposta del fornitore.
- **Prova dei servizi**: controlla posta (fa l'accesso, non spedisce niente), ricerca, Stripe (la chiave e ogni prezzo `price_…` che hai scritto) e Google (per Google guarda solo che l'ID sia scritto giusto), con chiamate che non costano. Per Stripe ti ripete l'indirizzo del webhook e gli eventi da accendere.

Due cose su **Kimi**: il modello di partenza (`kimi-k3`) ragiona sempre prima di rispondere e, se non gli dici niente, al massimo: risposte migliori ma più lente e più care (non provato con servizi veri). Nel gruppo Modelli puoi scrivere `low` nel campo «Kimi: quanto ragiona» per i lavori d'ufficio, e alzare i **secondi di attesa** se un modello ti risponde spesso «non ha risposto entro 120 secondi».

Quello che salvi vale subito, senza riavviare, e vale più del file `.env`. Chiavi e password non vengono mai rimostrate: vedi solo «impostata». Nel file `.env` restano obbligatorie solo le prime quattro righe del punto 3 e `SFB_SECRET_KEY` (la scrive lo script): senza `SFB_SECRET_KEY` il pannello rifiuta di salvare chiavi e password.

### Registro dei modelli: aggiungere un modello dal pannello

Gli agenti non chiamano mai un fornitore preciso: chiamano un **alias**, cioè il nome di un ruolo. I quattro modelli che le aziende scelgono nella chat sono alias: `claude`, `kimi`, `chatgpt` e `locale`. Nel pannello del gestore, sotto la Console, c'è il **Registro dei modelli**: lì decidi quali fornitori servono ogni alias e in che ordine. Se il primo non risponde, il server passa da solo al successivo (non provato con servizi veri: solo con fornitori finti).

Per aggiungere un fornitore, nel riquadro **Aggiungi un fornitore**:

1. **Alias**: `claude` (o `kimi`, `chatgpt`) per dare a quel modello un fornitore in più, per esempio di riserva; un nome nuovo, come `chat-standard`, per ora lo usa solo la Prova dei modelli: la chat e gli agenti chiamano solo `claude`, `kimi`, `chatgpt`, `locale` e, per i media, `voce`, `trascrizione`, `immagini`, `video`. All'alias `locale` non si aggiungono fornitori: è il modello sul computer dell'azienda o accanto al server, e non entra nel tetto di consumo.
2. **Tipo di API**: «Messages di Anthropic» per i servizi di Anthropic; «Chat Completions» per Kimi, ChatGPT, Ollama e i servizi compatibili. Per voce, trascrizione, immagini e video ci sono i tipi del paragrafo «Voce, trascrizione, immagini e video», qui sotto.
3. **Nome del fornitore**: un nome che vedi solo tu, per riconoscerlo nel registro.
4. **Tipo**: «Testo», oppure «Testo e immagini (visione)» se il modello legge anche le immagini. Per voce, trascrizione, immagini e video, vedi il paragrafo qui sotto.
5. **Indirizzo**, **nome del modello** (come lo chiama il fornitore, copiato dal suo sito) e **chiave**. L'indirizzo deve iniziare con `https://`; `http://` va bene solo per un servizio nella tua rete, come Ollama. La chiave si salva cifrata e non viene più mostrata: vedi solo «impostata». Senza la chiave di cifratura del server il registro non la salva (fa eccezione la demo con la scappatoia delle prove, e quella chiave fuori dalla demo non vale).
6. **Prezzo per unità**, in euro: per i testi l'unità è un milione di token, e i token in uscita possono avere un prezzo a parte. Se non lo sai lascialo vuoto: il registro nasce senza prezzi, e finché manca il costo stimato delle chiamate resta vuoto e il pannello scrive «prezzo mancante».
7. Un fornitore nuovo nasce **«in prova»**: le aziende non lo usano. Nella Console premi **Prova dei modelli**: se risponde bene, torna al registro, premi **Modifica**, mettilo **«Attivo»** e scegli la **posizione** (1 = il primo che si prova; chi c'era scala di un posto).

Quando un fornitore non risponde si passa al successivo dello stesso alias solo se il guasto è suo: troppe richieste, server in errore, attesa scaduta, connessione caduta, chiave rifiutata, modello o indirizzo sbagliato. Se è sbagliata la richiesta (errore 400) no: lo stesso errore arriverebbe da tutti. E non si cambia fornitore a metà di un lavoro con gli strumenti: lo finisce chi l'ha cominciato, o la richiesta si ferma con il suo errore. Ogni cambio resta scritto in fondo al registro, in **Ultimi cambi di fornitore ed errori**.

I quattro fornitori di sempre restano legati al gruppo «Modelli» delle Impostazioni: chiave, indirizzo e nome del modello si cambiano lì, come prima. Dal registro ne cambi nome, tipo, unità, prezzi, stato e posizione; non si tolgono. «In dismissione» vuol dire che un fornitore risponde solo se quelli attivi non rispondono.

Attenzione alla demo: con `SFB_DEMO=1` i quattro di sempre rispondono con il modello finto, ma un fornitore aggiunto dal registro risponde davvero, dal suo indirizzo e con la sua chiave. In demo non mettere chiavi vere.

### Voce, trascrizione, immagini e video

Tre agenti usano un fornitore media, sempre attraverso un alias del registro. Tutto questo è provato solo con fornitori finti, non con servizi veri.

| Alias | Tipo | Lo chiama | Per fare |
|---|---|---|---|
| `voce` | Voce | Agente Voce | trasformare un copione in audio, che va nell'Archivio Media |
| `trascrizione` | Trascrizione | Agente Ascolto | trascrivere un audio o un video dell'Archivio Media; il testo va nel verbale |
| `immagini` | Immagini | Video Editor | creare un'immagine da una descrizione |
| `video` | Video | Video Editor | creare una clip da una descrizione |

Finché un alias non ha un fornitore, il registro lo mostra vuoto, con un avviso che dice chi lo aspetta, e l'agente risponde che manca. Per aggiungerne uno usa il riquadro **Aggiungi un fornitore**, come per i testi: scrivi l'alias della tabella, scegli il **Tipo** e uno di questi **Tipi di API**:

- **Voce compatibile OpenAI**: OpenAI (indirizzo `https://api.openai.com/v1`) oppure un motore di voce sul tuo server che parla la stessa lingua, come Kokoro-FastAPI (indirizzo `http://127.0.0.1:8880/v1`, senza chiave). Nel nome del modello scrivi anche la voce, dopo una @: per esempio `tts-1@alloy` oppure `kokoro@af_bella`. Attenzione: OpenAI ha annunciato lo spegnimento dei suoi modelli di voce per il 6 gennaio 2027.
- **Voce di ElevenLabs**: indirizzo `https://api.elevenlabs.io`; nel nome del modello scrivi il modello e, dopo una @, l'ID della voce (lo copi dalla pagina della voce su ElevenLabs): per esempio `eleven_multilingual_v2@` seguito dall'ID.
- **Trascrizione compatibile OpenAI**: OpenAI (indirizzo `https://api.openai.com/v1`, modello `whisper-1` oppure `gpt-4o-transcribe`) oppure un server faster-whisper compatibile con OpenAI sul tuo server. Un audio fino a 25 MB parte così com'è; da un video, o da un audio più grande, FFmpeg estrae prima l'audio.
- **Immagini compatibili OpenAI**: indirizzo `https://api.openai.com/v1` e il modello (per esempio `gpt-image-1.5`).
- **Replicate**, per immagini o video: indirizzo `https://api.replicate.com/v1`; il nome del modello è `proprietario/nome`, per esempio `black-forest-labs/flux-schnell`.
- **fal**, per immagini o video: indirizzo `https://queue.fal.run`; il nome del modello è il suo percorso, per esempio `fal-ai/flux/schnell` per le immagini o `fal-ai/kling-video/v2.6/pro/text-to-video` per i video.

**Unità e prezzo.** Per la voce l'unità è «1.000 caratteri» (oppure «secondo» di audio prodotto), per la trascrizione «minuto» di audio, per le immagini «immagine», per i video «secondo» di clip prodotta; per tutti va bene anche «richiesta». Il prezzo lo copi dal listino del fornitore, in euro: il registro nasce senza prezzi, e senza prezzo il costo stimato resta vuoto.

**Come provarlo.** La Prova dei modelli della Console prova solo testo e visione. Un fornitore media lo provi mettendolo «Attivo» ed entrando con un'azienda di prova (per esempio una di quelle create da `python3 manage.py demo`): chiedi all'Agente Voce di leggere un copione, all'Agente Ascolto di trascrivere un file dell'Archivio Media, al Video Editor di creare un'immagine. Immagini e clip non arrivano subito: sono lavori che il server segue da solo, e quando il file è nell'Archivio Media l'azienda trova un avviso nelle **Novità**; lo stesso se il lavoro non riesce.

**Se un fornitore non risponde.** Voce, trascrizione e immagini non passano al fornitore successivo: la richiesta si ferma con il suo errore. I video sì, ma solo se il primo rifiuta il lavoro per un guasto suo: l'azienda lo legge nelle Novità e tu lo vedi in fondo al registro, in **Ultimi cambi di fornitore ed errori**. Se non si sa se il fornitore abbia preso il lavoro (la connessione è caduta a metà), non si cambia e non si rimanda: si rischierebbe di pagarlo due volte.

**Cosa entra nell'archivio.** Ogni file che arriva da un fornitore si controlla dai primi byte: un'immagine deve essere davvero un'immagine, un video un video, un audio un audio, entro la dimensione massima dei caricamenti; se non torna, non entra. I file si scaricano solo da indirizzi `https` pubblici, mai dalla rete interna, e la chiave del fornitore non va mai a quegli indirizzi.

### Tetto di spesa in euro

Nella scheda di ogni azienda, accanto al **Tetto mensile di token**, c'è il **Tetto mensile di spesa in euro**. È spento finché lo lasci vuoto. Se scrivi un importo (per esempio `50` oppure `12,50`) e premi **Salva tetto in euro**, il server somma il costo stimato di tutte le chiamate del mese di quell'azienda, testo, voce, trascrizioni, immagini e video, e quando arriva al tetto gli agenti si fermano fino al mese successivo (il modello «Locale» resta disponibile, perché non costa). All'80% l'azienda trova un avviso nelle Novità. Sotto il campo vedi la spesa stimata del mese.

Il costo stimato viene dai prezzi del Registro dei modelli: per questo, con il tetto acceso, un fornitore **senza prezzo** non serve quell'azienda (la sua spesa non si potrebbe contare). Prima di accendere il tetto scrivi i prezzi di tutti i fornitori che quell'azienda usa, anche dei quattro di sempre: il pannello elenca, sopra le schede delle aziende, i fornitori senza prezzo. Il tetto in euro conta i costi a lavoro finito: ogni chiamata si controlla prima di partire e si conta quando finisce, quindi il tetto si può superare dell'ultima chiamata (anche una voce, una trascrizione o una chat), e di qualche immagine o clip se ne partono più insieme.

### Facebook e Instagram

Gli agenti Facebook e Instagram possono pubblicare sulla pagina dell'azienda, ma **solo dopo che un amministratore ha approvato il post** (provato solo con un Meta finto, non con servizi veri). Senza questa configurazione restano alle bozze.

1. Su [developers.facebook.com](https://developers.facebook.com) crea un'applicazione di tipo «Business» e aggiungi l'accesso con Facebook.
2. Come indirizzo di ritorno registra quello che il pannello ti mostra nel gruppo **Social** (è `https://<il tuo dominio>/api/social/meta/callback`).
3. Nel pannello, gruppo **Social**: scrivi ID e segreto dell'applicazione. La versione della Graph API puoi lasciarla vuota (vale `v26.0`).
4. Console → **Prova dei servizi**: deve dire che Meta riconosce l'applicazione.

Finché Meta non ha approvato i permessi (`pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish`), possono collegarsi solo le persone che hanno un ruolo nell'applicazione: per i clienti serve la revisione dell'app da parte di Meta. L'azienda collega la sua pagina da **Centro di controllo → Collegamenti → Facebook e Instagram**; per Instagram serve un profilo professionale legato a quella pagina e un'immagine JPEG dell'Archivio Media.

### Come farti pagare con la carta (Stripe)

1. Apri un conto su stripe.com e crea **tre prodotti con prezzo mensile ricorrente**, uno per pacchetto. Di ognuno copia il codice del prezzo (comincia con `price_`).
2. In Stripe, in Sviluppatori → Chiavi API, copia la **chiave segreta** (`sk_live_...`).
3. In Stripe, in Sviluppatori → Webhook, aggiungi una destinazione con l'indirizzo che leggi nel pannello sotto Pagamenti (`https://app.tuodominio.it/api/billing/webhook`) e gli eventi `checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, `customer.subscription.updated`, `customer.subscription.deleted`. Copia il **segreto della firma** (`whsec_...`).
4. Nel pannello, gruppo **Pagamenti**, incolla chiave, segreto e i tre prezzi. Salva.
5. In Stripe attiva il **portale clienti** (Impostazioni → Fatturazione → Portale clienti) e lascia accese «aggiorna metodo di pagamento», «storico fatture» e «annulla abbonamento» alla fine del periodo. Senza questo passo il pulsante «Carta, ricevute e disdetta» dà errore.

Da quel momento ogni azienda vede la scheda **Abbonamento** con il pulsante **Paga con carta**: il numero della carta si scrive sulla pagina di Stripe, mai sul tuo server. A ogni addebito riuscito Stripe avvisa il server e la data «Pagato fino al» si sposta da sola. Se il cliente disdice, resta attivo fino all'ultimo giorno pagato e poi gli agenti vanno in pausa. Tutto questo è provato solo con uno Stripe finto, non con servizi veri.

Cosa succede da solo, dopo:

- **Carta, ricevute e disdetta**: il cliente le gestisce da sé con un pulsante nella scheda Abbonamento, che lo porta sulla pagina di Stripe.
- **Addebito non riuscito**: il cliente vede un avviso e riceve un'email; Stripe riprova nei giorni seguenti secondo le regole che scegli in Stripe.
- **Giorni di tolleranza** (gruppo Pagamenti, da 0 a 30): per quanti giorni dopo la scadenza gli agenti lavorano ancora. Consiglio 3–5, così un addebito riprovato non ferma nessuno. Vale anche per chi paga con bonifico.
- **Email prima della scadenza**: sette giorni prima parte un'email agli amministratori delle aziende che non si rinnovano da sole (bonifico, prova gratuita, disdetta). Serve la posta configurata.

Prima di usare le chiavi vere fai un giro con quelle di prova (`sk_test_...`) e la carta di prova 4242 4242 4242 4242: è una delle verifiche che qui non ho potuto fare (vedi «Cosa non è ancora fatto»).

### Prezzi

Nel pannello, gruppo **Prezzi**, scrivi in euro al mese:

- il prezzo di **Start**, **Business** e **Completo**;
- quanto costa **in più ogni agente acceso** (0 se vuoi che conti solo il pacchetto).

Il cliente paga il pacchetto più gli agenti che tiene accesi: se ne accende o ne spegne uno, il prezzo dell'abbonamento cambia da solo su Stripe e la differenza finisce nella fattura successiva (non provato con servizi veri). I prezzi compaiono anche sul sito. Con i prezzi scritti qui **non serve creare prodotti e prezzi su Stripe** (i passi 1 e 4 qui sopra, per la parte dei prezzi, si saltano): bastano la chiave segreta e il webhook. Se lasci tutto a 0 valgono, come prima, gli ID dei prezzi creati a mano su Stripe.

### Crediti

Nel pannello, gruppo **Crediti**, decidi tutto tu:

1. **Crediti attivi**: 1. Finché è 0 non cambia niente per nessuno.
2. **Costo di ogni modello** in crediti ogni 1.000 token. Metti di più dove a te costa di più: per esempio Kimi 1, ChatGPT 4, Claude 5. Guarda i listini dei fornitori e aggiungi il tuo margine. Il modello locale non costa mai.
3. **Crediti inclusi ogni mese** in Start, Business e Completo. Si ricaricano il primo del mese; quelli non usati non si sommano.
4. **Ricarica**: quanti crediti contiene e l'ID del suo prezzo su Stripe (un prezzo a **pagamento singolo**, non ricorrente). Se lasci 0 le ricariche non si vendono.

Il cliente vede tutto nella scheda **Crediti**: quanti ne ha, quando si ricaricano, quanto costa ogni modello, e compra le ricariche con la carta (non provato con servizi veri). Tu, nella scheda di ogni azienda, vedi i suoi crediti e puoi aggiungerne o toglierne. Chi usa una propria chiave del modello non consuma crediti.

### Launcher già pronto (exe e dmg)

Oltre alla versione che chiede Python, c'è il launcher già pronto: `Alvea-Launcher.exe` per Windows e `Alvea-Launcher.dmg` per i Mac con processore Apple. Si scaricano da `https://github.com/cipherdesk007-max/project-X/releases/tag/launcher` e vengono ricostruiti e riprovati da soli a ogni modifica del launcher.

Per usarli basta aprirli e scrivere nella finestra l'indirizzo del tuo Alvea (per esempio `app.tuodominio.it`): la chiave che controlla i pacchetti la prendono dal tuo server. Se accanto al programma metti il file `server.json` del pacchetto scaricato dal tuo server (pulsante «Scarica il launcher»), l'indirizzo è già scritto.

Non sono firmati, per scelta: funzionano lo stesso, ma alla prima apertura il cliente deve dare una conferma. Il sito lo spiega sotto i pulsanti di download.

- **Windows**: compare «PC protetto». Si preme «Ulteriori informazioni» e poi «Esegui comunque».
- **Mac**: il sistema dice che non può verificare il programma. Si apre Impostazioni di Sistema → Privacy e sicurezza e si preme «Apri comunque» (sui Mac meno recenti basta clic destro → Apri).
- **Per controllare che il file sia quello vero**: accanto a ogni programma, nel rilascio, c'è un file `.sha256` con la sua impronta. Su Windows `certutil -hashfile Alvea-Launcher.exe SHA256`, su Mac `shasum -a 256 Alvea-Launcher.dmg`: il risultato deve essere uguale.

Due cose che senza firma possono succedere e che non dipendono da noi: qualche antivirus segnala per errore i programmi fatti così, e i computer aziendali con regole strette possono bloccarli del tutto. In quei casi resta la versione con Python, oppure l'agente lavora sui nostri server. Se un giorno vorrai togliere gli avvisi, servono l'iscrizione al programma sviluppatori Apple e un certificato di firma del codice per Windows.

### Agenti sul computer del cliente: prima si paga

Il launcher verifica il computer gratis e senza account. Per collegarlo e far lavorare gli agenti lì serve l'abbonamento pagato: chi è in prova gratuita o è scaduto vede il motivo nella scheda Computer e intanto usa gli agenti sui tuoi server.

Chi paga con bonifico continua come prima: scrivi a mano **«Pagato fino al»** accanto alla sua azienda.

### Due impostazioni da gestore

- **Tetto di consumo**: nella tua schermata di gestore, accanto a ogni azienda, scrivi quanti token al mese può consumare con i modelli a pagamento (0 = nessun tetto). Serve a non trovarti una spesa che non ti aspetti.
- **Recupero della password**: funziona solo se hai impostato la posta (gruppo Posta delle impostazioni, oppure `SFB_SMTP_HOST` nel file `.env`). Senza posta, la password di un utente la cambia un amministratore della sua azienda.

## 9. Copie di sicurezza

L'installazione le programma da sola: **ogni notte verso le 3:30** una copia di database, file dei clienti e impostazioni va in `/var/backups/alvea`, e ognuna resta circa 15 giorni. Se a quell'ora il server era spento, parte alla prima accensione.

```sh
systemctl list-timers alvea-backup.timer      # quando parte la prossima
sudo systemctl start alvea-backup             # farne una subito
sudo ls -l /var/backups/alvea                 # vedere quelle che ci sono
```

**Rimettere una copia** (ferma Alvea, mette da parte i dati di adesso, rimette la copia, riavvia e fa il collaudo):

```sh
cd /opt/alvea
sudo bash deploy/ripristina.sh                                              # l'ultima copia
sudo bash deploy/ripristina.sh /var/backups/alvea/alvea-20261124-033000.db    # una copia precisa
```

Una copia che resta sullo stesso server non ti salva se si rompe il server: una volta alla settimana **portala anche altrove** (un altro server, il tuo computer, uno spazio cloud). Contiene dati dei clienti e chiavi: tienila cifrata. Per metterla in un'altra cartella: `sudo -u alvea deploy/backup.sh /percorso/delle/copie`.

### Dati di un'azienda: esportare e cancellare

Quando un cliente chiede una copia dei suoi dati, o chiude il contratto e vuole che vengano cancellati (lo promettono le pagine legali):

```sh
cd /opt/alvea
sudo -u alvea python3 manage.py aziende                                          # l'elenco, con i numeri
sudo -u alvea python3 manage.py esporta-azienda "Nome Azienda" /tmp/nome-azienda.zip
sudo -u alvea python3 manage.py cancella-azienda "Nome Azienda" --conferma "Nome Azienda" --copia /tmp/nome-azienda.zip
```

L'archivio contiene un file per tabella e i file caricati, senza password né chiavi dei collegamenti. La cancellazione toglie tutto: righe in ogni tabella, accessi aperti, file. Chiede il nome esatto, si rifiuta se c'è ancora un abbonamento con carta attivo (va disdetto prima su Stripe) e alla fine controlla che non sia rimasto niente. Le copie di sicurezza delle ultime notti contengono ancora quei dati: spariscono da sole entro 16 giorni. Questi due comandi esistono solo sul server, di proposito: nel pannello non c'è un pulsante per portare via o distruggere un'azienda.

## 10. Sicurezza del server

Quello che l'installazione fa da sola:

- Alvea gira come utente senza privilegi (`alvea`), chiuso da systemd in un recinto: non vede le cartelle personali, non scrive fuori da `data/` e `storage/`, non ha accesso a dispositivi e impostazioni del sistema. `systemd-analyze security alvea` ne dà il punteggio.
- Il programma ascolta solo in locale: da Internet si entra soltanto da Caddy, in HTTPS, e il browser viene istruito a non usare mai HTTP.
- Gli aggiornamenti di sicurezza del sistema si installano da soli ogni giorno.
- Chiavi e password scritte dal pannello sono cifrate nel database; il file `.env` e le copie di sicurezza li legge solo `alvea`.
- Troppi tentativi di accesso sbagliati fermano per qualche minuto chi li fa. Il vero proprietario resta fuori solo se qualcuno, da più indirizzi, sbaglia la sua password 50 volte in 15 minuti.

Quello che devi fare tu, perché lo script non può deciderlo al posto tuo:

- **Attiva subito l'accesso in due passaggi per il gestore.** Entra, vai alla sezione «Sicurezza: accesso in due passaggi», scrivi la password, aggiungi l'account alla tua app (Google Authenticator, Microsoft Authenticator, le Password dell'iPhone: dal telefono basta toccare «Apri nell'app di questo telefono», altrimenti si scrive la chiave a mano), conferma con il primo codice e **segna gli 8 codici di riserva**. Da quel momento chi scopre la password non entra senza il tuo telefono. `controlla-produzione` te lo ricorda finché non lo fai. Ogni utente delle aziende può attivarlo per sé dalla scheda Sicurezza.
- Se perdi telefono e codici di riserva, dal server: `sudo -u alvea python3 manage.py togli-due-passaggi tua@email.it` (vale per qualunque utente; resta scritto nel registro).

- **Entra sulla VPS con una chiave SSH e spegni l'accesso con password** (`PasswordAuthentication no` in `/etc/ssh/sshd_config`, poi `systemctl restart ssh`). Prima controlla di riuscire a entrare con la chiave, altrimenti resti chiuso fuori. È la porta da cui entrano più spesso.
- Nel pannello del fornitore della VPS apri solo le porte 22, 80 e 443.
- Usa per il gestore una password lunga che non usi altrove: chi entra come gestore vede le impostazioni di tutta la piattaforma.
- Sposta la chiave che firma i pacchetti fuori dal server (`controlla-produzione` te lo ricorda).
- Porta le copie di sicurezza anche fuori dal server.

Le prove automatiche attaccano il sistema a ogni modifica (`tests/test_v16.py`, nel giro «Prove» che GitHub lancia a ogni modifica): ogni rotta con ogni grado di utente, i dati di un'azienda chiesti da un'altra, la salita di grado, le sessioni, la forza bruta, le richieste scritte male, le richieste verso la rete interna.

## 11. Aggiornare

```sh
cd /opt/alvea && sudo bash deploy/aggiorna.sh
```

Fa una copia di sicurezza, scarica l'ultima versione da GitHub, firma i pacchetti (se la chiave è su questo server; altrimenti ti ricorda di firmarli dal computer che la tiene: leggi però l'attenzione al punto 4), riavvia e fa il collaudo. Se il collaudo non passa ti scrive il comando per tornare alla versione di prima.

Il database si aggiorna da solo all'avvio. `.env`, `data/` e `storage/` non sono nel repository e non vengono toccati.

## Provarlo sul proprio computer, senza server

```sh
git clone https://github.com/cipherdesk007-max/project-X && cd project-X
cp .env.example .env
python3 manage.py demo        # crea tre aziende di prova e stampa le password
python3 -m server             # poi apri http://127.0.0.1:8787
```

Le prove automatiche, senza chiavi e senza Internet: `python3 strumenti/prove.py veloci` lancia quelle che GitHub ripete a ogni modifica (circa un minuto), `python3 -m unittest discover -s tests` le lancia tutte, comprese le 9 lente che usano FFmpeg (vedi LEGGIMI, «Novità: prove in due giri»).

## Cosa non è ancora fatto

- Launcher senza firma a pagamento: alla prima apertura Windows e macOS chiedono una conferma (vedi «Launcher già pronto»).
- Pagine legali: i testi ci sono, ma vanno riveduti da un legale e completati con i tuoi dati.
- Collegamento locale per Ascolto, Voce, WhatsApp e Ricerca sul computer del cliente: il launcher li verifica soltanto.
- Inglese da far rileggere a una persona madrelingua; le pagine legali in inglese sono una traduzione di cortesia (fa fede l'italiano).
- Fatture: Stripe incassa e manda la ricevuta, ma la fattura elettronica italiana (SDI) la fai ancora tu o il commercialista.
- Prove con servizi veri: fin qui modelli, voce, trascrizione, immagini, video, Google, posta, Telegram, Stripe, Facebook e Instagram sono stati provati solo con servizi finti; WhatsApp e Shopify nemmeno con quelli (per WhatsApp è provata solo la richiesta di approvazione).
- Registro dei modelli: i prezzi si scrivono a mano, in euro. La Prova dei modelli della Console non prova voce, trascrizione, immagini e video (per i loro fornitori scrive un errore che lo spiega): si provano dagli agenti. Con i crediti accesi, voce, trascrizione, immagini e video non scalano crediti (vedi LEGGIMI, «Novità: voce, trascrizione, immagini e video»).
- LinkedIn: l'agente prepara le bozze, non pubblica.
