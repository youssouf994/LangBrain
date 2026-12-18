# Changelog

## Unreleased

- **`ACTION` con il valore scelto dal modello** (issue #19): il contratto della risposta del `DynamicAgent` ha la riga facoltativa `VALORE:` / `VALUE:` (target singolo e a blocchi). Prima veniva inviato sempre `valore_attivo`, quindi un agente poteva accendere un dispositivo a due stati ma non spegnerlo. Senza la riga il comportamento è quello di prima; un valore non ammesso non comanda nulla e sale al padre; i messaggi di esito riportano il valore. Test: `tests_windows/test_win_dynamic_action_value.py`.
- **Provider Anthropic di nuovo utilizzabile**: `_chiedi_modello` non passa più `temperature` a `messages.create`, parametro assente dalla firma dell'SDK 1.15 e causa di `TypeError` a ogni chiamata. Un test confronta i parametri inviati con la firma dell'SDK installato (`tests/test_provider_fallback.py`).

### Company sign-in (OIDC) and self-service sign-up (2026-12-12)

- **Sign-in for the people of the tenants** (`app/core/accesso.py`, `docs/ACCESSO.md`). Authorization Code + PKCE against an
  OIDC provider (ZITADEL: the variables of the provisioning kit, `ZITADEL_ISSUER`/`_CLIENT_ID`/`_CLIENT_SECRET`, or
  `LANGBRAIN_OIDC_*`). Login state and session live in encrypted cookies (Fernet, `LANGBRAIN_SESSION_SECRET`, required: the
  server does not start without it), so several processes work; absolute expiry `LANGBRAIN_SESSION_HOURS` (8). No new
  dependency (`httpx`, `cryptography`).
- **Tenant from the token**: the user's organisation (`urn:zitadel:iam:user:resourceowner:id`) is the tenant; every request with
  a session runs inside `con_tenant(...)` with the actor `user:<email>`. Roles count only in the user's own organisation:
  `admin`/`user`/`viewer` → primario/medico_di_guardia/tirocinante.
- **Company routes only**: a signed-in person can call only `accesso.ROTTE_AZIENDA` (core: `GET /llm/quota`, always of their own
  company, and `GET /agents/hierarchy`) plus what nodes declare in the new `Estensione.rotte_azienda`; everything else stays with
  the installation's API keys, even for a company admin. Same-origin check on state-changing requests. A company page opened
  without a session redirects to the login. `X-API-Key` always wins over the session.
- **Routes** (plain Starlette, outside the key dependency): `GET /auth/login`, `/auth/callback`, `/auth/logout`, `/auth/me`;
  404 while the login is off. The page bar shows «Sign in» / «Sign out · <company>».
- **Self-service sign-up** (`app/core/registrazione.py`, page `/signup`, `POST /auth/signup`, `LANGBRAIN_SIGNUP=1` with
  `ZITADEL_SERVICE_TOKEN` and `ZITADEL_PROJECT_ID`): organisation, project grant, user without password, `admin` role,
  ORG_OWNER, invitation email (the link confirms the address). A failed step deletes the new organisation. Honeypot field,
  per-IP and per-day limits.
- `GET /llm/quota`: `tenant` is now optional in the schema (still required with an API key, 422 without it).

### Per-tenant model quotas in tokens: free trial, then the tenant's own key (2026-12-12)

- **Real tokens.** The MAO reads `usage` from the provider's answer (OpenAI-compatible `prompt_tokens`/`completion_tokens`,
  Anthropic `input_tokens`/`output_tokens`), regenerations of a truncated answer included; the 4-characters estimate is only the
  fallback. The per-provider budget `[llm.budget]` now counts these real tokens too.
- **Usage per tenant and month** (`app/core/quote_llm.py`, table `llm_usage`, migration 0005): written after every successful
  call made inside `con_tenant`; nothing is written without a tenant.
- **Plans** (table `tenant_plans`): `trial` (`[llm.prova]` / `[llm.trial]`: `jobs` free jobs on the platform's key, `max_tokens`
  cap) or `own_key` (`[llm.chiave_propria] token_mese` / `[llm.own_key] tokens_per_month`, overridable per tenant). With
  `[llm.prova] attiva = 0` (default) a new tenant starts with its own key and no limit: single-company installs are unchanged.
- **The dispatcher skips a tenant over quota**: its jobs stay `pending` with the reason in the new `work_queue.waiting_reason`
  column; a running job finishes; in trial no more jobs start than the free ones left. A finished job counts for the quota.
- **API**: `GET /llm/quota?tenant=` (tirocinante), `PUT /llm/quota/{tenant}` (primario).

### Several tenants on one engine: queue, dispatcher, per-tenant keys (2026-12-11)

- **Tenant context** (`app/core/tenant.py`). `con_tenant(...)` puts the tenant in a `ContextVar`; every connection the archive
  takes inside it carries `app.tenant_id` for Postgres Row Level Security (only written when it changes: no cost without a
  tenant). `thread_id_di(tenant, id)` = `"<tenant>:<id>"`; `nodo_set_tenant` is the first node of a multi-tenant graph.
- **Job queue** (`app/core/coda_lavori.py`, table `work_queue`, migration 0004). `SELECT ... FOR UPDATE SKIP LOCKED`, retries
  with a growing wait, recovery of jobs left `running` by a crashed process, `dedup_key` unique while the job is open. A job's file
  is encrypted with its tenant's key and deleted when the job is done. `[coda] paralleli` / `tentativi` (`[queue] parallel` / `attempts`).
- **Dispatcher** (`app/core/smistatore.py`). Round-robin across tenants, at most `paralleli` jobs at once, each run inside its
  tenant's context. Nodes declare handlers in `Estensione.lavori`; the API starts it (leader only) when there is at least one.
- **Per-tenant keys** (`app/core/custode_chiavi.py`, table `tenant_keys`). Envelope encryption: a data key per tenant, wrapped by
  the master key `LANGBRAIN_CHIAVE_PRINCIPALE` (or `LANGBRAIN_MASTER_KEY`); `distruggi` = crypto-shredding; rotation with
  several master keys and `ricifra_chiavi()`. `CustodeChiavi` is the interface a customer-held key will implement later.
- **Dependencies.** New: `cryptography==50.0.2` (+ `cffi`, `pycparser`). `orjson` is gone: `langgraph-checkpoint-postgres`
  3.3.0, `langsmith` 0.16.12 and `langgraph-sdk` 0.4.16 use `meteorjson`, the fork of orjson with the security fixes
  maintained by Trail of Bits. The four temporary pip-audit exceptions for orjson are removed (`pip-audit` is clean without them).

### HITL deadlines scoped per graph; parallel checkpoint writes (2026-12-11)

- **Timer scope (migration 0003).** `hitl_scadenze` has a new `ambito` column, and the primary key becomes (`ambito`, `thread_id`).
  `GestoreTimerHitl(..., ambito=...)` (default `langbrain`) reads, resumes, lists and deletes only its own rows. Before, a timer
  deleted every expired deadline whose interrupt it could not find in its own graph, including those of other graphs on the same
  table. Existing rows go to `langbrain`. A table created outside Alembic (a node's own schema) is brought to the new key by
  `assicura_tabella`. `POST /system/reset` deletes only the core graph's deadlines.
- **Checkpoint writes no longer queue.** `AsyncPostgresSaver` takes one `asyncio.Lock` per instance on every operation. With a
  connection pool each operation already has its own connection, so the lock only serialised every checkpoint write of the
  process. `checkpointer.senza_lock_globale(saver)` replaces it with a no-op when the saver uses a pool, but only if
  `lock_usato_solo_per_la_connessione()` confirms, from the library source, that the lock guards nothing else. Otherwise the lock
  stays and a warning is logged. A test fails if a LangGraph update changes this.

### Every command goes through `comanda_tool` (2026-12-09)

- **No more bypasses.** `execute_tool_safely` and `force_execute_tool` (`app/tools/motor_control.py`), `POST /events/seed-conflict` and
  `POST /events/unblock` used to call `set_tool_value` directly, skipping the circuit breaker, metrics, timeout and physical
  state. They now use `comanda_tool`; a device error comes back as an outcome (the two endpoints answer 502 with the
  `comanda_tool` result) instead of an exception.
- **`command_id` born in one place.** `comanda_tool(..., command_id=None)` sets it (a new UUID when missing) in a context
  variable for the duration of the command (`contesto.command_id_corrente()`). The HTTP adapter uses it for `Idempotency-Key`
  and the body `command_id`, so the id of a decision in `comandi.py` is the one the gateway receives.
- **No hard-coded command in the macro check.** `check_body_status` no longer sets `ac_living_room` to `24°C` when the LLM
  answers `MACRO_ADJUSTMENT_REQUIRED`: the result stays in the messages, and the domain decides what to command.

### SQLite removed: Postgres only (2026-12-09)

**Breaking.** The database is always Postgres, given by `LANGBRAIN_DB_URL`. Reason: the upcoming device adapters need features
(connections held by one process, shared state, continuous reconciliation) that are written and tested once, for one backend.

- **Code.** `app/core/archivio.py` has no SQLite branch; `LANGBRAIN_DB_BACKEND` is gone. A file path, `sqlite://`,
  `LANGBRAIN_DB_BACKEND=sqlite` or a file `DB_PATH` left in `.env` stop the start-up with a message that names the variable.
  The LangGraph checkpointer is `AsyncPostgresSaver` only. `aiosqlite`, `langgraph-checkpoint-sqlite` and `sqlite-vec` left the dependencies.
- **Demos and scenarios.** They use a dedicated schema instead of a separate file (`archivio.url_con_schema`, `?lb_schema=`):
  `examples/avvia_demo.py --schema`, `examples/crea_scenario.py --schema | --db URL`. The scenario script no longer copies the
  database file: back up with `pg_dump`.
- **Docker.** `docker-compose.yml` starts a `postgres` service (volume `langbrain_pg`, port only on `127.0.0.1:55432` for
  development) and requires `LANGBRAIN_PG_PASSWORD`. The app inside the compose uses `LANGBRAIN_DOCKER_DB_URL` when set.
- **Tests.** The whole suite needs `TEST_PG_URL` (every temporary database is a schema); the tests that opened the SQLite file now
  use `tests/db_diretto.py`. CI: the SQLite job is gone, the Postgres job runs on Python 3.12 and 3.14 with the migration check.
- **Migrating an existing SQLite database**: there is no automatic copy. Start Postgres, run `alembic upgrade head`, then move the
  rows you need (for example with `pgloader`). `docs/ROLLBACK.md` is removed.

### Production blockers (2026-11-16)

Four known blockers addressed. Not yet proven on real hardware: the HTTP adapter is tested against a simulated transport only.

- **Real devices.** `adapter = "http"` in `[effectors.<name>]` (`app/tools/adattatori.py`, `docs/DISPOSITIVI_REALI.md`): a `Reflex` that reads and
  commands a device through an HTTP gateway, with a Bearer token from `.env`, `Idempotency-Key`, `X-Correlation-Id` and `traceparent`, a safe retry
  (commands only when the request never left) and a circuit breaker per device. `DELETE /system/reset` no longer commands real devices.
- **Physical state.** Table `device_state`: every successful command saves the last known state. At start-up and at intervals (`[physical_state]`)
  simulated devices get their last value back and real ones are read and compared with the last command; a difference is the event
  `RECONCILED_DRIFT` (never an automatic command). `POST /effectors/reconcile`.
- **Metrics and tracing.** `GET /metrics` (Prometheus text, summed across processes), W3C `traceparent` in and out, alert rules in
  `docs/monitoraggio/allarmi.yml`, guide in `docs/OSSERVABILITA.md`. No OpenTelemetry exporter.
- **Model protection.** Circuit breaker per model (`CIRCUITO_APERTO`), budget per provider (`BUDGET_ESAURITO`: requests per hour, estimated tokens per day) and
  timeout per model: `[llm.protection]`, `[llm.budget]`, `[llm.timeout_seconds]`. Still no silent fallback.
- **Migrations.** Alembic (`migrations/`, `alembic.ini`, `docs/MIGRAZIONI.md`) replaces the automatic column adding. Baseline `0001` also adopts databases
  created before Alembic; `0002` adds `device_state`. `LANGBRAIN_MIGRAZIONI=manual` migrates as a deploy step instead of at start-up. `azzera_database`
  now also drops `alembic_version`.
- **API for the above.** `GET /effectors/{device_id}/state` and `GET /system/device-state` (stored physical state), `GET /llm/protection`
  (circuits and budget) and `POST /llm/protection/reset` (close open circuits, operator role), `GET /system/migrations` (database revision against
  the code's), all with Pydantic response models.

The framework is renamed after the human body so that the same core fits any domain, and a use case no longer touches the
core: it plugs into the API as an extension. The old names keep working as aliases.

### Vocabulary of the body (migration table)

| Old | New |
|---|---|
| `BaseTool` (`app/tools/baseTool.py`) | `Reflex` (`app/tools/reflex.py`); `Receptor` is a `Reflex` that turns a stimulus into a signal |
| `IoTDeviceTool`, `get_default_iot_tools` (`app/tools/sensor_tools.py`) | `SimulatedEffector`, `default_effectors` (`app/tools/effectors.py`) |
| `EventLog` (`app/tools/event_log.py`) | `NervousSystem` (`app/tools/nervous_system.py`) |
| `execute_tool_safely`, `force_execute_tool` (`app/tools/tool_wrapper.py`) | the same functions in `app/tools/motor_control.py` |
| readings, `SensorReading`, `sensor_readings` in `POST /graph/run`, table `readings` | signals, `signals` in `POST /graph/run`, table `signals` (the state key `readings` is unchanged) |
| `GET/POST /tools`, `/tools/{id}`, `/tools/{id}/fault` | `/effectors`, `/effectors/{id}`, `/effectors/{id}/fault` |
| `[devices.*]` / `[dispositivi.*]`, `unlisted_devices` | `[effectors.*]`, `unlisted_effectors` |
| levels Brain → Organ → Component → … | Brain → Organ → Tissue → Cell (`nome_livello`) |
| `app/agents/agent_climate.py`, `medical_agents.py`, `app/tools/medical_tools.py` | `examples/smart_home/`, `examples/medical_homeostasis/`: domain examples live outside the core |

The old Python modules are shims that re-export the new ones with a `DeprecationWarning`; the old configuration names, API
routes and the old table are accepted as aliases. `tests/` still imports the old names and passes.

### Extensions
- A module in `app/nodes/` that exposes `ESTENSIONE` (`app/core/estensioni.py`) plugs a use case into the API without the
  core knowing it: routes and pages, the minimum role of each route, entries of the top bar, background tasks and their
  shutdown, prompts, page texts (merged with the core's) and the files and fields it adds to the settings page. With
  nothing in `app/nodes/` the API runs as the plain framework. See section 10 of `docs/HOW_TO_CUSTOMIZE.en.md`.

### Settings page and restart
- `/config` edits `.env`, `configurazione.toml` / `config.toml` (and the files of installed nodes) with a form, over the
  same files: comments, order and Italian or English names are kept, the previous version of each file is saved as `.bak`
  (`POST /config/api/restore`), nothing is written unless the real loaders accept it, secrets are write-only.
- **Restart app** button for the administrator: `POST /config/api/restart` stops the process like Ctrl+C and starts the
  same command again (Docker: the process exits and the restart policy brings it back). `GET /config/api/fields` says
  `can_restart` for the key that asks.

### Postgres (or SQLite) behind one layer
- `LANGBRAIN_DB_BACKEND=sqlite|postgres` (default `sqlite`) chooses the database. With `postgres`, `LANGBRAIN_DB_URL=postgresql://...`
  (Scaleway, Supabase, RDS...) is required: without it the start is refused with a clear message. `sslmode=` in the URL is
  understood. SQLite stays the default, in the file `DB_PATH`. How to go back: `docs/ROLLBACK.md`.
- Everything goes through `app/core/archivio.py` (SQLAlchemy Core, schema in `app/db/schema.py`): values are always bound
  parameters, never pasted into SQL, and upserts/types are translated by the dialect. This covers events, signals, node
  runs, the agent registry, per-agent models, HITL timers, the shared state and leases of the workers, the scenarios and
  `DELETE /system/reset`. A node asks the archivio for the engine and never writes a connection string.
- Migrations are additive and idempotent on both: missing columns and indexes are added, nothing is removed or renamed. A
  SQLite file migrated by this code opens fine with the previous code.
- Concurrent `CREATE TABLE` from several workers no longer fails (advisory lock on Postgres, retry on SQLite).
- The LangGraph checkpointer uses `AsyncPostgresSaver` on a connection pool when the backend is Postgres.
- Database errors are now `sqlalchemy.exc.SQLAlchemyError` (no longer `aiosqlite.Error`).
- Tests: the whole suite also runs on Postgres with `TEST_PG_URL` (each temporary database becomes a schema, see
  `tests/pg_isolamento.py`; `docker compose -f docker-compose.test.yml up -d` gives a throw-away Postgres on port 55433);
  `tests/test_postgres.py` runs with `TEST_DATABASE_URL`.
- `requirements.txt` / `requirements.lock`: SQLAlchemy, Alembic, asyncpg, psycopg, `langgraph-checkpoint-postgres`.

### Alignment with contract 1.0.4 (core side)
- **Correlation id and actor** (`app/core/contesto.py`): an ASGI middleware reads `X-Correlation-Id` (used as it comes, a UUID4
  is generated if missing) and `X-Actor` (email -> `user:<email>`, `system:<name>` -> `system`; internal actors stay
  `rule:<id>`, `organ:<name>`, `brain`, `assistant`) and returns the id in the response. Internal facts (HITL timer expiry)
  get their own id.
- **Decision log**: `events` gets `correlation_id`, `outcome` (`applied`, `rejected`, `pending_approval`, `failed`,
  `informational`), `command_id`, `approval_id`; `log_event` returns the `decision_id`. Timestamps are generated by the
  application to the millisecond and exposed as `ts` (ISO 8601 UTC); the old `timestamp` field keeps its format; order is
  guaranteed by `event_id`.
- **`tenta_comando`** (`app/core/comandi.py`): runs a command from outside the graph with the same checks as the agents
  (allowed devices and values, higher-priority blocks, registered rules) and returns an `EsitoComando` that maps one to one
  to the contract's failure reasons. It never raises; a block is a `rejected` decision, not an error.
- **JSON logs** (`LANGBRAIN_LOG_FORMAT=json`): one line per event with `ts, level, apartment_id, correlation_id, actor, msg`;
  secrets (API keys, tokens, the database password) are masked. Default format unchanged.
- **`LANGBRAIN_REQUIRE_API_KEY=1`**: the server refuses to start without an API key (default `0`).
- **Data retention** (`app/core/conservazione.py`): `LANGBRAIN_RETENTION_EVENTI_GIORNI` and
  `LANGBRAIN_RETENTION_COMANDI_GIORNI` (0 = off, the default; commands are cleaned by whoever holds them through
  `registra_pulizia_comandi`).
- **Approvals** (`app/core/approvazioni.py`): a pending HITL interrupt as an object with a stable `approval_id` (the
  LangGraph interrupt id), `description` and `reason` in Italian, expiry and the action at expiry. `decidi` accepts
  `approve`/`reject` only (no OVERRIDE), returns `already_closed` for a second decision instead of raising, serializes
  concurrent decisions, and records the decision with `approval_id` and the requester as actor.
- **Event bus** (`app/core/bus_eventi.py`, table `stream_events`): `pubblica`, `leggi_da(Last-Event-ID)`, `flusso` (SSE with
  `: ping`). The id is monotonic, persisted and never reused (not even after a restart or a buffer cleanup); the buffer keeps
  at least one hour (`LANGBRAIN_STREAM_BUFFER_ORE`, default 24); only the contract's seven event types are accepted and
  nothing from the graph is published unless a caller does it explicitly.
- **Idempotency** (`app/core/idempotenza.py`, table `idempotenza`): `esegui_una_volta(ambito, chiave, funzione, ttl_secondi)`
  runs an operation once per (scope, key) and gives later calls the stored result, also when they arrive while the first is
  still running and across processes (an atomic insert reserves the key; an abandoned run expires by itself; nothing is stored
  if the function raises). `ttl_secondi=None` keeps the result forever (bookings by `event_id`); 60 is the contract's window
  for commands. `tenta_comando(..., idempotenza_secondi=60)` uses it: a repeated call with the same correlation id on the same
  device does not act and does not write a second decision (same `decision_id`, `riutilizzato=True`). Expired rows are cleaned
  with the retention cycle.
- **Checked against the real contract file** (1.0.4): `Decision` mapping and `GET /decisions` search with an opaque cursor
  (`app/core/decisioni.py`); the stream envelope `id` is a numeric string; the `Approval` shape (`come_contratto`,
  `leggi_chiusa`) and an `APPROVAL_EXPIRED` event so a late decision is `already_closed`; device description with limits,
  `online`, `last_seen` (`app/core/dispositivi.py`); health pieces (`app/core/salute.py`); missing `old_value`/`new_value` are
  stored as NULL.
- **Model keys and invalid model names** (taken from the energy branch): a key saved from the settings page is used at the next model
  call (the MAO rebuilds its clients), also when the `.env` did not exist at start; a 400 `invalid_model` is classified as
  `MODELLO_NON_TROVATO` with a suggestion that points to `/config`.
- **`notify-nodes.yml` removed**: the core does not notify anyone; a node syncs on its own schedule (`scripts/core_sync.py`).
- **Tests on Windows**: `with sqlite3.connect(...)` in the tests is replaced by `connetti` (`tests/sqlite_chiusura.py`), which closes the
  connection on exit: the 11 known `WinError 32` failures are gone. Nothing changes on Linux.
- **`DATABASE_URL`** is no longer read; if it is set and `LANGBRAIN_DB_URL` is not, the start logs a clear warning saying which
  variables to use (no silent fallback: the database stays SQLite).
- **CI on GitHub**: SQLite on Python 3.12 and 3.14, the whole suite on Postgres 16, Docker image build with startup, gitleaks
  and pip-audit; the `conformita` job is disabled (it lives in HQ's fork).

### Several people at once
- `python -m app.serve` starts the API with several worker processes (`--workers N` or `LANGBRAIN_WORKERS`, default `auto`:
  one per CPU, at most 4; the Docker image uses it). `app/core/multiprocesso.py` shares what lived in the memory of one
  process: the runtime HITL configuration, the value of the simulated effectors and the compiled graph (recompiled when
  another process changed the agents). Background tasks (the HITL timer, the tasks of installed nodes) run in one process at
  a time (a lease on SQLite, with takeover if it dies), HITL operations on one thread exclude each other across processes,
  SQLite runs in WAL mode with a 30 s wait and the startup migrations run one process at a time. **Restart app** works with
  workers. With one process (`python -m uvicorn`) nothing changes and the database is not touched.
- The uvicorn access log no longer writes a line for every successful request (the pages poll the API): errors and
  refusals are still written; `LANGBRAIN_ACCESS_LOG=1` brings back the full log.

### Statistics for charts (generic parameters, any domain)
- `GET /graph/stats` and `GET /graph/runs`: every execution of a graph node is recorded (`node_runs`: duration, outcome
  `ok`, `escalated`, `waiting`, `error`); the API returns runs, outcomes and median/p90 per node, transitions, waits for a
  person and the compiled topology. A run is `config.run_id`, assigned by `POST /graph/run` and kept across a resume.
- `GET /signals` and `GET /signals/stats`: numeric signals per receptor (count, min, max, mean, last value, series over
  time; empty intervals stay empty), with `window_hours`, `receptor_id`, `agent_owner` and `bucket_minutes`.
- `[signals] window_hours` (`[segnali] finestra_ore`, default 4): how many hours of signals the graph keeps in the state of a
  run; numeric signals are also stored in the nervous system.

### Earlier changes of the core
- `DynamicAgent` manages every target of `managed_targets` with one model call per cycle (one `TARGET:` block per target);
  the Brain decides all the escalations of a cycle with one call (numbered `ESCALATION:` blocks) after collecting the
  operator's decisions, so a resume after a pause no longer repeats calls or commands.
- Event log: database errors of `mark_resolved`, `unblock_target` and the TTL expiry are raised; `POST /events/unblock`
  and `DELETE /events/reset-conflicts/{target}` answer 503 and change nothing.
- Prompts of the Brain, troubleshooting, override and routine check configurable in `[prompt]` / `PROMPT_*`; the answer
  format stays a contract of the code; a template with unknown placeholders is refused.
- External organs (`[organismo.attori_esterni]`): actors that write events without being graph nodes get a level and a priority.
- Italian and English: `[general] language`, configuration names in either language (`config.example.toml`), API roles
  with English names (`API_KEY_VIEWER`, `API_KEY_OPERATOR`, `API_KEY_ADMIN`), model answers and operator decisions read in
  both languages, pages in both languages with one strings file per language (`app/static/i18n/`).
- `GET /tools` lists the tools of the process registry too, and `POST /tools` uses a registered tool.
- `tests_windows/`: the tests of `tests/` rerun with Windows-friendly paths, plus the tests written on Windows. The
  known Windows-only failures are SQLite files still open at clean-up (`PermissionError WinError 32`).
