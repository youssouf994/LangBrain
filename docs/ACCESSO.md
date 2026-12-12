# Accesso delle aziende: login OIDC e registrazione self-service

LangBrain ha due modi di entrare:

| Chi | Come | Cosa può fare |
|---|---|---|
| Chi **gestisce l'installazione** e i servizi | header `X-API-Key` (`app/core/ruoli.py`) | tutto, secondo il ruolo della chiave |
| Le **persone delle aziende** (tenant) | login OIDC nel browser (`app/core/accesso.py`) | solo le rotte «per azienda», solo nella propria azienda |

Il login è spento finché non lo si configura: un'installazione per una sola azienda resta com'era.

## Come funziona

- **Flusso:** Authorization Code + PKCE (S256). `GET /auth/login?next=/pagina` manda al provider, `GET /auth/callback` crea la
  sessione, `GET /auth/logout` chiude quella dell'app e quella del provider, `GET /auth/me` dice chi è entrato.
- **Sessione:** in un cookie cifrato e autenticato (Fernet, chiave derivata da `LANGBRAIN_SESSION_SECRET`), `HttpOnly`,
  `SameSite=Lax`, `Secure` con un indirizzo `https`. Scade dopo `LANGBRAIN_SESSION_HOURS` ore dal login (8). Niente nella
  memoria del processo: funziona con più processi e più istanze, purché abbiano lo stesso segreto. Cambiare il segreto chiude
  tutte le sessioni.
- **Azienda:** il tenant è l'id dell'organizzazione dell'utente (claim `urn:zitadel:iam:user:resourceowner:id`). Ogni richiesta
  con una sessione gira dentro `con_tenant(<azienda>)`: Row Level Security e dati dei nodi seguono da soli. Nel registro delle
  decisioni l'attore è `user:<email>`.
- **Ruoli:** claim `urn:zitadel:iam:org:project:roles`, contando solo i ruoli assegnati nella **propria** organizzazione.
  `admin` → primario, `user` → medico_di_guardia, `viewer` → tirocinante (valgono anche i nomi del core). Senza ruolo: 403.
- **Rotte per azienda:** una persona di un'azienda può chiamare solo le rotte in `accesso.ROTTE_AZIENDA` (nel core:
  `GET /llm/quota`, sempre della propria azienda, e `GET /agents/hierarchy`) e quelle che i nodi dichiarano in
  `Estensione.rotte_azienda`. Tutto il resto (impostazioni dei file, riavvio, reset, agenti, simulazioni, `PUT /llm/quota`)
  resta dell'installazione, **anche per l'amministratore di un'azienda**. Una pagina dell'azienda aperta senza sessione rimanda
  al login.
- **CSRF:** una richiesta che cambia qualcosa con il cookie deve venire dalla stessa origine (`Origin` / `Sec-Fetch-Site`).
- Una richiesta con `X-API-Key` ignora la sessione.

## Registrazione self-service (`/signup`)

Con `LANGBRAIN_SIGNUP=1` chi prova l'app crea da solo la propria azienda (`app/core/registrazione.py`). Con le API v2 di
ZITADEL e il PAT di un service user: organizzazione → concessione del progetto → utente (email come username, senza
password) → ruolo `admin` → ORG_OWNER (invita da solo i colleghi dalla console di ZITADEL) → email di invito. Il link
dell'invito fa scegliere password o passkey e conferma l'indirizzo: senza, non si entra. Se un passo fallisce
l'organizzazione appena creata viene cancellata.

Freni: un campo nascosto che solo i robot compilano, `LANGBRAIN_SIGNUP_PER_HOUR` registrazioni l'ora per indirizzo IP (5) e
`LANGBRAIN_SIGNUP_PER_DAY` al giorno in tutto (100), contati per processo. La quota dei modelli dei tenant nuovi è quella di
`[llm.prova]` (`app/core/quote_llm.py`).

## Configurazione con il kit ZITADEL

1. **Applicazione web** nel progetto dell'app (YAML del provisioning, `type: web`): redirect URI `<url-app>/auth/callback`,
   post logout URI `<url-app>/`. Le credenziali in `provisioning/secrets/<app>.env` vanno nel `.env` così come sono
   (`ZITADEL_ISSUER`, `ZITADEL_CLIENT_ID`, `ZITADEL_CLIENT_SECRET`; valgono anche i nomi `LANGBRAIN_OIDC_*`).
2. Nel progetto: *Assert roles on authentication*, *Check authorization*, *Check for project* accesi (come nel kit); ruoli
   `admin`, `user`, `viewer`.
3. `LANGBRAIN_SESSION_SECRET` (almeno 32 caratteri: senza, il server non parte) e, in produzione, `LANGBRAIN_PUBLIC_URL` con
   l'indirizzo `https` pubblico: dietro un proxy l'indirizzo della richiesta può essere sbagliato.
4. Per la registrazione: `LANGBRAIN_SIGNUP=1`, `ZITADEL_SERVICE_TOKEN` (PAT del service user `provisioner` del kit, o di uno
   con i permessi di creare organizzazioni, utenti, concessioni e autorizzazioni), `ZITADEL_PROJECT_ID` (id del progetto
   dell'app), facoltativi `LANGBRAIN_SIGNUP_APP_NAME` (nell'email) e `LANGBRAIN_SIGNUP_ROLES` (`admin,user,viewer`).
   In ZITADEL serve l'**SMTP** configurato (in sviluppo Mailpit), altrimenti l'invito non parte. La registrazione libera di
   ZITADEL resta **spenta**: le aziende nuove passano da qui, che crea anche organizzazione e concessione.
5. Le **chiavi API** restano per chi gestisce l'installazione: senza, con il login acceso, le funzioni dell'installazione non
   sono raggiungibili (avviso all'avvio).

Il login legge i claim nel formato di ZITADEL; un altro provider OIDC funziona se fornisce gli stessi claim di azienda e ruoli.

## Per i nodi

```python
ESTENSIONE = Estensione(
    nome="mio_nodo",
    permessi={("GET", "/mio/api/lista"): Ruolo.TIROCINANTE, ("POST", "/mio/api/azione"): Ruolo.MEDICO_DI_GUARDIA},
    rotte_azienda=frozenset({("GET", "/mio"), ("GET", "/mio/api/lista"), ("POST", "/mio/api/azione")}),
)
```

Dentro una rotta per azienda `tenant_corrente()` è l'azienda della persona: il nodo deve leggere e scrivere solo i dati di
quel tenant (con la Row Level Security, l'utente del database **non** deve essere un superutente né avere `BYPASSRLS`).
