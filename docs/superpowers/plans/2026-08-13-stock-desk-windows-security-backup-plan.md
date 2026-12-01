# Stock Desk Windows Security, Backup, and Operations Implementation Plan

> **For implementation workers:** use the regular `executing-plans`, `test-driven-development`, and `security-and-hardening` skills. Do not invoke any `superpowers:*` skill, spawn subagents, alter the existing authentication flow, or commit unless the user explicitly requests or approves it.

**Goal:** Finish V1 as a safe personal Windows application: loopback-only by default, secrets in Windows Credential Manager, encrypted verified backups, non-destructive restore drills, operational health, and controlled start/stop workflows.

**Architecture:** Add a `personal_local` deployment guard around the existing FastAPI/Electron process, route allowlisted secret references through a `SecretStore`, and keep credentials out of SQLite, `.env`, responses, logs, prompts, notifications, and backups. Back up a consistent SQLite snapshot plus a non-secret manifest into an AES-256-GCM package. Restore always follows preview → confirmation → staged validation → reversible swap. Reuse the current scheduler, admin session, health API, settings UI, and desktop launcher.

**Dependencies:** The ledger/import, monitoring/consensus/alerts, and paper-workbench plans must be green. This plan does not enable live trading or change the existing optional-admin-auth design.

**Primary stack:** FastAPI/Starlette, SQLAlchemy/SQLite online backup API, `keyring` on Windows, `cryptography` AES-GCM/Scrypt, React/Vitest, Electron/Node, PowerShell.

## Fixed Security Boundaries

- Deployment profile defaults to `personal_local`; it binds only to `127.0.0.1` and rejects wildcard/public hosts, wildcard CORS, and non-loopback browser origins.
- Existing authentication behavior is retained. New credential-write, backup-configuration, restore, and safety-sensitive endpoints require `ADMIN_AUTH_ENABLED=true` plus a valid existing admin session; otherwise they return 403. Changing the auth flow/default requires separate user approval.
- The credential service namespace is `DailyStockAnalysis.StockDesk`. Only allowlisted model/data/WeCom secret keys may be read, written, or deleted.
- `.env` stores `credential://KEY_NAME` references and non-secret configuration only in `personal_local` mode. Raw `.env` export/import is disabled in that profile even when authenticated.
- Backups never contain credentials, the backup passphrase, logs, caches, session cookies, or raw `.env` values. The encrypted database already contains ledger events, broker-import bytes, evidence, consensus, alerts, and paper audit.
- Automated backup uses a user-supplied passphrase of at least 16 characters stored in Windows Credential Manager. Restore on another machine requires the same passphrase and re-entry of model/WeCom credentials.
- Backup plaintext is capped at 512 MiB in V1. Oversized data fails with a visible error rather than exhausting memory.
- Retention is 30 daily non-monthly backups plus 12 monthly backups. Only cataloged files created by this application and still inside the configured backup directory may be removed.
- Restore never overwrites active data during preview. Confirmed restore creates a pre-restore backup and preserves the previous database for seven days.
- PowerShell task installation is generated but never executed automatically. It runs as the current user without elevation.
- LLM output, imported CSV content, news, quote payloads, webhook responses, backup paths, and restore packages are all untrusted input.
- Every task that changes SQLAlchemy metadata advances `CURRENT_SCHEMA_VERSION` and tests fresh creation plus existing-database reopen.

---

## Task 1: Record the Threat Model and Abuse Tests

**Files:**

- Create: `docs/stock-desk-threat-model.md`
- Create: `tests/test_stock_desk_security_boundaries.py`

### Step 1: Write the compact STRIDE model

Document these assets:

- holdings/trades and raw CITIC exports;
- model/data API credentials and WeCom webhook;
- backup passphrase and encrypted backup files;
- immutable evidence/consensus/audit history;
- paper-trading safety state and kill switch.

Map these trust boundaries:

1. browser/Electron → loopback API;
2. CITIC file/path → parser/database;
3. market/news providers → evidence pack;
4. evidence → external models → validated opinion;
5. alert outbox → WeCom HTTPS endpoint;
6. application → Windows Credential Manager;
7. database/config → encrypted backup → restore staging;
8. PowerShell/Electron → child processes and Task Scheduler.

For each boundary, list spoofing, tampering, repudiation, disclosure, denial-of-service, and elevation cases only where applicable, with the exact control and test file that closes it. Explicitly retain these residual risks: malicious software already running as the same Windows user, external webhook duplicate delivery after a crash, and plaintext remnants from a pre-migration `.env` that cannot be reliably secure-erased on SSDs.

### Step 2: Add red boundary tests

Create failing tests that prove the intended baseline:

- `personal_local` rejects `0.0.0.0`, `::`, `*`, `CORS_ALLOW_ALL=true`, and remote origins;
- sensitive operations reject unauthenticated/disabled-auth requests;
- credential status and backup catalog response schemas cannot contain fields named `value`, `secret`, `api_key`, `webhook_url`, or `passphrase`; restore preview may return only its dedicated short-lived `confirmation_token`;
- model output cannot be passed to SQL, shell execution, a file path, or raw React HTML by Stock Desk services;
- CSV import exceeds 20 MiB or 100,000 rows is rejected before persistence;
- backup/restore rejects filesystem roots, app/data directories, reparse points, traversal, and files over 512 MiB;
- WeCom personal profile accepts only HTTPS host `qyapi.weixin.qq.com` and path `/cgi-bin/webhook/send`, with redirects disabled.

The tests should fail against the current code where controls are not yet present; run them individually during the next tasks rather than weakening assertions.

### Step 3: Review checkpoint

Run `git diff --check`, show the threat model and failing-test list, and after explicit approval only:

```powershell
git add docs/stock-desk-threat-model.md tests/test_stock_desk_security_boundaries.py
git commit -m "docs: add Stock Desk threat model"
```

---

## Task 2: Enforce the Personal-Local Network Profile

**Files:**

- Create: `src/security/__init__.py`
- Create: `src/security/local_profile.py`
- Modify: `src/config.py`
- Modify: `api/app.py`
- Modify: `apps/dsa-desktop/main.js`
- Modify: `.env.example`
- Create: `tests/test_personal_local_profile.py`
- Modify: `tests/test_api_app_cors.py`
- Modify: `apps/dsa-desktop/tests/main.test.js`
- Modify: `tests/test_stock_desk_security_boundaries.py`

### Step 1: Write focused failing tests

In addition to Task 1 abuse cases, assert:

- default profile and host are `personal_local` and `127.0.0.1`;
- the Python server and Electron child-process arguments independently refuse public bind hosts;
- only exact loopback development/served-app origins are admitted and credentials remain enabled;
- response headers include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a restrictive `Permissions-Policy`, and a tested Content Security Policy;
- HSTS is not emitted on plain loopback HTTP because it is not an HTTPS origin;
- generic errors reveal no stack trace or local path.

### Step 2: Implement one profile validator

Add:

```dotenv
STOCK_DESK_DEPLOYMENT_PROFILE=personal_local
WEBUI_HOST=127.0.0.1
CORS_ALLOW_ALL=false
```

`validate_personal_local_profile` runs before FastAPI/Electron starts. In this profile it fails startup for public/wildcard host or CORS configuration instead of silently rewriting user input. Keep upstream non-Stock-Desk deployment behavior available only under an explicit non-personal profile.

### Step 3: Add security headers without breaking the UI

Create a small ASGI middleware in `local_profile.py`. Start with same-origin scripts/connect, self/data/blob images as required by the built UI, and the minimum style allowance proven necessary by the existing build. Add a regression test that loads the built root page and core assets under the policy. Never add `unsafe-eval`.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_personal_local_profile.py tests/test_api_app_cors.py tests/test_stock_desk_security_boundaries.py -q
Push-Location apps\dsa-desktop
npm test
Pop-Location
git diff --check
```

Expected: bind, CORS, headers, desktop arguments, and generic-error tests pass. After explicit approval only:

```powershell
git add src/security src/config.py api/app.py apps/dsa-desktop/main.js .env.example tests/test_personal_local_profile.py tests/test_api_app_cors.py apps/dsa-desktop/tests/main.test.js tests/test_stock_desk_security_boundaries.py
git commit -m "security: enforce personal local deployment"
```

---

## Task 3: Add Windows Credential Manager Secret Storage

**Files:**

- Modify: `requirements.txt`
- Create: `src/security/secret_store.py`
- Create: `src/security/windows_credential_store.py`
- Create: `src/security/secret_resolver.py`
- Create: `src/security/secret_redaction.py`
- Modify: `src/config.py`
- Create: `tests/test_secret_store.py`
- Create: `tests/test_secret_resolver.py`
- Create: `tests/test_secret_redaction.py`

### Step 1: Add dependencies and failing tests

Add direct runtime dependencies following the repository's current requirement style:

```text
keyring>=25.6.0
cryptography>=44.0.0
```

Tests inject an in-memory keyring backend so normal unit tests do not touch the user's vault. Add one Windows-only integration test marker that stores, reads, and deletes a random test alias under `DailyStockAnalysis.StockDesk`, cleaning it in `finally`.

Test missing/wrong backend, allowlist violations, maximum 16 KiB value size, empty values, masked serialization, exceptions, and redaction of a secret embedded in URLs/query strings/tracebacks.

### Step 2: Implement the fixed interface

```python
class SecretStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...
    def delete(self, key: str) -> None: ...
```

`WindowsCredentialStore` validates the active keyring backend is Windows Credential Manager in `personal_local` mode. It accepts only the existing secret registry keys plus `LLM_<CHANNEL>_API_KEY(S)`, data-provider tokens, `WECHAT_WEBHOOK_URL`, WeCom callback secrets, `LLM_USAGE_HMAC_SECRET`, and the internal backup-passphrase alias. It never enumerates or modifies unrelated credentials.

### Step 3: Resolve non-secret references

`SecretResolver.resolve("credential://OPENAI_API_KEY")` reads the allowlisted vault entry. Plain secret values in `.env` remain temporarily readable only for migration; after migration, personal-local validation reports them as insecure configuration. Non-Windows/non-personal profiles retain existing environment resolution.

Install a logging filter using the resolver's currently loaded secret values and existing sanitizers. Never log the submitted value, credential reference with query data, keyring exception details containing values, or backup passphrase.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_secret_store.py tests/test_secret_resolver.py tests/test_secret_redaction.py tests/test_config_validate_structured.py -q
git diff --check
```

Expected: injected backend tests and Windows integration pass; no secret value appears in captured logs. After explicit approval only:

```powershell
git add requirements.txt src/security/secret_store.py src/security/windows_credential_store.py src/security/secret_resolver.py src/security/secret_redaction.py src/config.py tests/test_secret_store.py tests/test_secret_resolver.py tests/test_secret_redaction.py
git commit -m "security: store secrets in Windows credentials"
```

---

## Task 4: Migrate System Configuration Without Revealing Secrets

**Files:**

- Modify: `src/services/system_config_service.py`
- Modify: `api/v1/schemas/system_config.py`
- Modify: `api/v1/endpoints/system_config.py`
- Modify: `src/notification_sender/wechat_sender.py`
- Modify: `src/utils/sanitize.py`
- Create: `tests/test_secret_migration.py`
- Modify: `tests/test_system_config_service.py`
- Modify: `tests/test_system_config_api.py`
- Modify: `tests/test_notification_sender.py`
- Modify: `tests/test_stock_desk_security_boundaries.py`

### Step 1: Write failing migration and access tests

Assert:

- sensitive endpoints return 403 when admin auth is disabled or session invalid;
- migration writes a credential, verifies it, atomically replaces the plaintext `.env` value with `credential://KEY`, and creates no plaintext `.env.bak`;
- a failed vault write leaves `.env` untouched;
- a failed atomic `.env` replacement leaves the original plaintext usable and reports failure without echoing it;
- set/delete/test responses return key name, configured flag, and timestamp only;
- personal-local raw `.env` export/import always returns 403;
- a WeCom URL is resolved at send time, scrubbed from diagnostics, restricted to the official HTTPS host/path, and sent with redirects disabled;
- arbitrary custom URL, loopback/private IP, embedded credentials, or HTTP is rejected in personal profile.

### Step 2: Add migration and metadata operations

Add authenticated endpoints under `/api/v1/system/secrets`:

- `GET /status` for allowlisted configured/not-configured metadata;
- `POST /migrate-env` with explicit `confirm=true`;
- `PUT /{key}` to set a submitted value;
- `DELETE /{key}` with explicit confirmation;
- `POST /{key}/test` using the existing provider/notification diagnostic path.

Request values are Pydantic `SecretStr`; response models contain no secret-shaped fields. Existing session verification is reused exactly; do not invent a second login, token, role, or cookie.

### Step 3: Update configuration writes

In personal-local mode, an update to an allowlisted secret writes the vault and persists only its reference. Masked placeholders preserve the existing credential. Non-secret settings continue through the existing atomic `.env` service.

Disable `export_env`, `export_desktop_env`, and corresponding import operations only for personal-local mode. Keep their existing authenticated behavior for explicit non-personal profiles to avoid unrelated upstream regression.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_secret_migration.py tests/test_system_config_service.py tests/test_system_config_api.py tests/test_notification_sender.py tests/test_stock_desk_security_boundaries.py -q
git diff --check
```

Expected: migration rollback, access control, metadata-only responses, WeCom URL policy, and redaction pass. After explicit approval only:

```powershell
git add src/services/system_config_service.py api/v1/schemas/system_config.py api/v1/endpoints/system_config.py src/notification_sender/wechat_sender.py src/utils/sanitize.py tests/test_secret_migration.py tests/test_system_config_service.py tests/test_system_config_api.py tests/test_notification_sender.py tests/test_stock_desk_security_boundaries.py
git commit -m "security: migrate local secrets out of env"
```

---

## Task 5: Implement Authenticated Encryption and Backup Packaging

**Files:**

- Modify: `src/storage.py`
- Create: `src/services/backup_crypto.py`
- Create: `src/services/backup_service.py`
- Create: `tests/test_backup_crypto.py`
- Create: `tests/test_backup_service.py`

### Step 1: Write failing cryptographic and package tests

Use deterministic injected random bytes only in tests. Assert:

- Scrypt derives a 32-byte key from passphrase plus a fresh 16-byte salt using `n=32768`, `r=8`, `p=1`;
- AES-256-GCM uses a fresh 12-byte nonce and authenticates the clear version header as associated data;
- identical plaintext produces different packages;
- wrong passphrase, changed header, changed ciphertext, or truncated tag fails without returning plaintext;
- passphrases shorter than 16 characters are rejected;
- manifest SHA-256 detects internal tampering after decryption;
- archive members with absolute paths, drive prefixes, `..`, symlinks/reparse markers, duplicate names, or expansion beyond 512 MiB are rejected;
- database backup remains consistent while a concurrent writer commits.

### Step 2: Define the package format

Use extension `.sdbak` and this deterministic envelope:

1. ASCII magic `STOCKDESK-BACKUP\n`;
2. 4-byte big-endian JSON-header length;
3. UTF-8 canonical JSON header containing format version, KDF parameters, base64 salt/nonce, and backup ID—no filenames, holdings, or user identity;
4. AES-GCM ciphertext and tag over an in-memory ZIP payload.

The encrypted ZIP contains `manifest.json`, `stock_analysis.db`, and `settings.json`. `settings.json` is generated from a non-secret allowlist and may contain credential aliases/configured flags, never values. Logs, `.env`, caches, sessions, temp files, and credential data are excluded.

### Step 3: Add backup catalog records

Add `BackupCatalogRecord` with backup ID, kind (`daily`, `monthly`, `pre_import`, `pre_restore`, `manual`), resolved path, encrypted file SHA-256, size, database schema version, status, created/completed timestamps, and sanitized error code. Never store the passphrase or derived key.

### Step 4: Implement consistent atomic backup

`BackupService.create(kind)`:

1. validates the configured existing writable directory is absolute, non-root, outside app/data directories, and not a reparse point;
2. reads the passphrase through `SecretStore`;
3. uses `sqlite3.Connection.backup` into a task-specific temporary directory;
4. runs `PRAGMA integrity_check` on the snapshot;
5. builds manifest hashes and a non-secret settings allowlist;
6. encrypts into a temporary file in the target directory;
7. flushes, closes, then atomically renames to `stockdesk-YYYYMMDD-HHMMSS-{kind}.sdbak`;
8. hashes/catalogs the encrypted file and removes the temporary plaintext directory in `finally`.

Plaintext temp deletion is best effort and not claimed as secure erase on SSDs; the threat model records that limitation.

### Step 5: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_backup_crypto.py tests/test_backup_service.py -q
git diff --check
```

Expected: crypto tamper, archive abuse, concurrency, atomic rename, and exclusion tests pass. After explicit approval only:

```powershell
git add src/storage.py src/services/backup_crypto.py src/services/backup_service.py tests/test_backup_crypto.py tests/test_backup_service.py
git commit -m "feat: add encrypted Stock Desk backups"
```

---

## Task 6: Add Retention, Restore Preview, and Reversible Restore

**Files:**

- Create: `src/services/restore_service.py`
- Modify: `src/services/backup_service.py`
- Modify: `src/storage.py`
- Create: `tests/test_backup_retention.py`
- Create: `tests/test_restore_service.py`

### Step 1: Write failing retention and restore tests

Assert:

- retention keeps 30 newest daily non-monthly and 12 newest monthly packages;
- it ignores unregistered files, catalog paths outside the configured directory, reparse points, hash-mismatched files, and already missing files;
- preview performs no write to the active database;
- wrong key, malformed archive, manifest mismatch, failed SQLite integrity, unsupported future schema, or excessive size blocks restore;
- preview returns counts and totals for accounts/events/imports/evidence/consensus/alerts/orders/fills plus a confirmation token bound to backup hash and expiring after 10 minutes;
- confirm with changed file, expired/wrong token, active jobs, or failed pre-restore backup is rejected;
- successful restore validates a staged database, pauses scheduler/outbox, atomically swaps files, reopens services, and retains the old database for seven days;
- an injected failure after swap rolls back to the old database;
- restore drill uses an isolated temporary directory and never swaps active data.

### Step 2: Add restore audit records

Add `BackupRestoreRecord` with backup ID/path hash, action (`preview`, `restore`, `drill`), actor, confirmation hash/expiry, state, before/after count summaries, sanitized error code, and timestamps. Store only a hash of the short-lived confirmation token.

### Step 3: Implement safe retention

Select deletion candidates from `BackupCatalogRecord`, resolve and compare paths with the configured directory, verify filename pattern and encrypted-file hash, then delete only those exact files. Monthly-tagged files are exempt from daily pruning. Missing files mark catalog state but do not broaden search.

### Step 4: Implement staged restore

`RestoreService.preview(path, passphrase)` validates/decrypts into a new temp directory, checks manifest and database integrity, opens the database through a compatibility validator, and returns a token plus comparison. It never calls the active `DatabaseManager` with the staged path.

`RestoreService.confirm(token)` acquires a global maintenance lock, creates a `pre_restore` backup, stops scheduler/outbox workers, revalidates file hash/token, copies the staged database next to the active database, atomically renames active to `.pre-restore-{timestamp}`, promotes staged, reopens and runs integrity/count checks, then resumes workers. On failure it restores the previous file before resuming.

### Step 5: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_backup_retention.py tests/test_restore_service.py tests/test_backup_service.py tests/test_runtime_scheduler_service.py tests/test_notification_outbox_worker.py -q
git diff --check
```

Expected: retention target proof, preview purity, confirmation binding, rollback, and isolated drill pass. After explicit approval only:

```powershell
git add src/services/restore_service.py src/services/backup_service.py src/storage.py tests/test_backup_retention.py tests/test_restore_service.py
git commit -m "feat: add verified reversible restore"
```

---

## Task 7: Schedule Backups and Guard High-Risk Writes

**Files:**

- Modify: `src/services/runtime_scheduler.py`
- Modify: `src/services/portfolio_import_service.py`
- Create: `src/services/backup_policy_service.py`
- Create: `src/services/pre_migration_backup.py`
- Modify: `api/app.py`
- Create: `tests/test_backup_scheduler.py`
- Create: `tests/test_backup_policy_service.py`
- Create: `tests/test_pre_migration_backup.py`
- Modify: `tests/test_portfolio_import_batches.py`

### Step 1: Write failing policy tests

Assert:

- one daily backup becomes due at the first scheduler tick after 02:00 local and catches up once after sleep/restart;
- the first successful daily backup of each calendar month is also tagged monthly;
- monthly restore drill runs once on the first eligible startup/tick of the month;
- scheduler overlap cannot run backup and restore/import mutation together;
- CITIC batch commit creates a successful `pre_import` backup before opening its event transaction;
- failed/missing backup configuration blocks import commit with `backup_required` after this plan is enabled;
- backup failure leaves the import batch staged and adds zero ledger events;
- additive database upgrade startup is preceded by a backup through the Windows start script when an existing database is detected.
- an existing database that requires a schema upgrade cannot start when its encrypted pre-migration backup fails or is unavailable.

### Step 2: Implement one maintenance lock and policy

`BackupPolicyService` owns a process lock plus a database lease so restart/concurrent processes fail closed. Backup, restore, import commit, and paper fill projection mutation acquire compatible/exclusive modes as documented. Do not use a filesystem path supplied by the request as a lock name.

Wire daily backup and monthly restore drill into the existing `RuntimeSchedulerService`; do not add another long-running scheduler.

`PreMigrationBackup` runs before `DatabaseManager` creates or alters metadata. It reads the existing SQLite file read-only, compares its latest `DatabaseSchemaMigration` with the target version, creates an offline encrypted `pre_migration` package through the same crypto/manifest code, and only then allows initialization. A new database or an already-current schema does not need this backup.

### Step 3: Integrate import without breaking atomicity

`PortfolioImportService.commit_batch` first requests `pre_import` backup outside the ledger transaction. Only after backup success does it open the single atomic portfolio transaction from the ledger plan. Record backup ID on the batch audit metadata.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_backup_scheduler.py tests/test_backup_policy_service.py tests/test_pre_migration_backup.py tests/test_portfolio_import_batches.py tests/test_runtime_scheduler_service.py tests/test_backup_service.py -q
git diff --check
```

Expected: due/catch-up, lease, pre-import blocking, and no-partial-write tests pass. After explicit approval only:

```powershell
git add src/services/runtime_scheduler.py src/services/portfolio_import_service.py src/services/backup_policy_service.py src/services/pre_migration_backup.py api/app.py tests/test_backup_scheduler.py tests/test_backup_policy_service.py tests/test_pre_migration_backup.py tests/test_portfolio_import_batches.py
git commit -m "feat: schedule and enforce safe backups"
```

---

## Task 8: Expose Operations and Health APIs Safely

**Files:**

- Create: `src/services/operations_health_service.py`
- Create: `api/v1/schemas/operations.py`
- Create: `api/v1/endpoints/operations.py`
- Modify: `api/v1/router.py`
- Modify: `api/v1/endpoints/health.py`
- Create: `tests/test_operations_health_service.py`
- Create: `tests/test_operations_api.py`
- Modify: `tests/test_stock_desk_security_boundaries.py`

### Step 1: Write failing API tests

Public/basic health may return only overall state and version. Authenticated operations health may return sanitized status for:

- database integrity/schema;
- credential aliases configured/missing;
- quote/news providers and data age;
- model providers and last sanitized error code;
- monitor cursor/last success;
- alert outbox backlog/dead letters;
- backup directory, last success, retention, and restore drill;
- paper safety state and reconciliation.

Assert no local absolute file path, secret value/reference query, raw provider response, prompt, webhook URL, broker content, or stack trace appears.

Sensitive mutation endpoints require valid admin session and reject requests when auth is disabled. Rate-limit restore preview/confirm and credential mutations to five attempts per 15 minutes per existing trusted client-IP logic.

### Step 2: Add operations endpoints

Add:

- `GET /api/v1/operations/health`;
- `GET/PUT /api/v1/operations/backup-settings`;
- `POST /api/v1/operations/backups` and `GET /backups`;
- `POST /api/v1/operations/restores/preview`;
- `POST /api/v1/operations/restores/confirm`;
- `POST /api/v1/operations/restores/drill`.

Backup/restore requests accept a validated local path, not an uploaded archive or arbitrary filename. Directory configuration requires an existing writable directory; backup filenames are server-generated.

### Step 3: Implement health aggregation

Each dependency check has a strict timeout and returns `healthy`, `degraded`, `blocked`, or `not_configured`. Overall is the worst required component state. A provider test is opt-in and budget-aware; ordinary health does not create paid LLM/data calls.

### Step 4: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_operations_health_service.py tests/test_operations_api.py tests/test_stock_desk_security_boundaries.py tests/test_auth_api.py -q
git diff --check
```

Expected: access, rate-limit, redaction, timeout, path, and safe-health tests pass. After explicit approval only:

```powershell
git add src/services/operations_health_service.py api/v1/schemas/operations.py api/v1/endpoints/operations.py api/v1/router.py api/v1/endpoints/health.py tests/test_operations_health_service.py tests/test_operations_api.py tests/test_stock_desk_security_boundaries.py
git commit -m "feat: add secure Stock Desk operations API"
```

---

## Task 9: Add Credentials, Backup, and Health Settings UI

**Files:**

- Create: `apps/dsa-web/src/api/operations.ts`
- Create: `apps/dsa-web/src/types/operations.ts`
- Create: `apps/dsa-web/src/components/settings/CredentialManagerCard.tsx`
- Create: `apps/dsa-web/src/components/settings/BackupRestoreCard.tsx`
- Create: `apps/dsa-web/src/components/settings/OperationsHealthPanel.tsx`
- Modify: `apps/dsa-web/src/pages/SettingsPage.tsx`
- Create: `apps/dsa-web/src/components/settings/__tests__/CredentialManagerCard.test.tsx`
- Create: `apps/dsa-web/src/components/settings/__tests__/BackupRestoreCard.test.tsx`
- Create: `apps/dsa-web/src/components/settings/__tests__/OperationsHealthPanel.test.tsx`
- Modify: `apps/dsa-web/src/pages/__tests__/SettingsPage.test.tsx`
- Modify: `apps/dsa-desktop/main.js`
- Modify: `apps/dsa-desktop/preload.js`
- Modify: `apps/dsa-desktop/tests/main.test.js`
- Modify: `apps/dsa-desktop/tests/preload.test.js`

### Step 1: Write failing UI tests

Assert:

- credential fields are password inputs and values never reappear in DOM, state snapshots, toast messages, URL, or API response mocks;
- configured/missing/test status is visible per DeepSeek, OpenAI, xAI/Grok, Anthropic/Claude, data provider, and WeCom alias;
- environment migration requires an explicit warning checkbox;
- backup setup requires existing directory, passphrase and confirmation; the passphrase is not persisted in browser storage;
- restore always shows preview counts/hash/time before enabling confirmation;
- the confirm action requires typing `RESTORE` and uses the short-lived token;
- health states and dead letters are readable without color alone;
- disabled admin auth explains why sensitive controls are unavailable rather than attempting calls;
- raw `.env` export/import controls are hidden in personal-local mode.

### Step 2: Implement focused settings cards

Reuse existing settings sections, API error components, confirm dialog, and auth context. Do not create a new settings route or store secrets in React context/localStorage. Clear submitted secret/passphrase input immediately after request completion.

For Web-only usage, the user types an absolute existing path. Electron folder/file selection may pass a selected path through a narrow preload IPC method, but the backend still performs all validation. No renderer receives file contents.

### Step 3: Verify frontend and desktop IPC

Run:

```powershell
Push-Location apps\dsa-web
npm run test -- src/components/settings/__tests__/CredentialManagerCard.test.tsx src/components/settings/__tests__/BackupRestoreCard.test.tsx src/components/settings/__tests__/OperationsHealthPanel.test.tsx src/pages/__tests__/SettingsPage.test.tsx
npm run lint
npm run build
npm audit --omit=dev --audit-level=high
Pop-Location
Push-Location apps\dsa-desktop
npm test
npm audit --omit=dev --audit-level=high
Pop-Location
git diff --check
```

Expected: tests/lint/build pass and neither npm audit reports a reachable high/critical production vulnerability. Do not run automatic audit fixes; review dependency changes separately.

### Step 4: Review checkpoint

After showing results and receiving explicit approval only:

```powershell
git add apps/dsa-web/src/api/operations.ts apps/dsa-web/src/types/operations.ts apps/dsa-web/src/components/settings/CredentialManagerCard.tsx apps/dsa-web/src/components/settings/BackupRestoreCard.tsx apps/dsa-web/src/components/settings/OperationsHealthPanel.tsx apps/dsa-web/src/pages/SettingsPage.tsx apps/dsa-web/src/components/settings/__tests__/CredentialManagerCard.test.tsx apps/dsa-web/src/components/settings/__tests__/BackupRestoreCard.test.tsx apps/dsa-web/src/components/settings/__tests__/OperationsHealthPanel.test.tsx apps/dsa-web/src/pages/__tests__/SettingsPage.test.tsx apps/dsa-desktop/main.js apps/dsa-desktop/preload.js apps/dsa-desktop/tests
git commit -m "feat: add secure local operations settings"
```

---

## Task 10: Add Safe Windows Start, Stop, Status, and Task Scripts

**Files:**

- Create: `scripts/stock-desk-start.ps1`
- Create: `scripts/stock-desk-stop.ps1`
- Create: `scripts/stock-desk-status.ps1`
- Create: `scripts/install-stock-desk-task.ps1`
- Create: `scripts/uninstall-stock-desk-task.ps1`
- Create: `tests/test_windows_operations_scripts.py`

### Step 1: Write static and mocked process tests

Assert the scripts:

- resolve all paths before process operations and reject filesystem roots;
- start background processes with `-WindowStyle Hidden`;
- write a PID record containing resolved executable path, process ID, start time, and random instance ID under the app data directory;
- stop only after CIM reports the same PID, executable path, and start time; stale or mismatched PID files fail without killing anything;
- status calls only the loopback health URL with a timeout and never prints secrets;
- task installation requires explicit `-ConfirmInstall`, a resolved existing executable path, current-user logon trigger, least privilege, and a fixed task name;
- task uninstall removes only that exact task after explicit `-ConfirmUninstall`;
- no script downloads software, changes firewall rules, requests elevation, or executes automatically during installation.

### Step 2: Implement the scripts

`stock-desk-start.ps1` invokes the pre-migration check before launching the packaged desktop executable supplied by `-ExecutablePath`. If an existing database needs an upgrade and encrypted backup credentials/directory are unavailable or backup fails, startup exits without opening the new application version. For development, an explicit `-Development` switch may invoke the existing `scripts/run-desktop.ps1`; production default never runs npm install.

`stock-desk-stop.ps1` first requests normal Electron shutdown through the app's narrow local control mechanism; after a bounded wait it may call `Stop-Process` only after identity revalidation. It never stops by process name or wildcard.

### Step 3: Verify and review

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/test_windows_operations_scripts.py -q
& powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stock-desk-status.ps1 -ValidateOnly
& powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-stock-desk-task.ps1 -ValidateOnly -ExecutablePath (Join-Path $PSHOME 'powershell.exe')
git diff --check
```

Expected: tests and validation-only modes pass; no process/task/firewall state changes occur. After explicit approval only:

```powershell
git add scripts/stock-desk-start.ps1 scripts/stock-desk-stop.ps1 scripts/stock-desk-status.ps1 scripts/install-stock-desk-task.ps1 scripts/uninstall-stock-desk-task.ps1 tests/test_windows_operations_scripts.py
git commit -m "feat: add safe Windows operations scripts"
```

Do not execute task installation unless the user separately asks to install it.

---

## Task 11: Document, Audit Dependencies, and Close V1

**Files:**

- Create: `docs/windows-personal-operations.md`
- Create: `docs/backup-and-restore.md`
- Create: `docs/credential-migration.md`
- Modify: `docs/CHANGELOG.md`
- Modify: `README.md` only for a short top-level link to the new operator guide
- Create: `apps/dsa-web/e2e/stock-desk-v1.spec.ts`

### Step 1: Write the operator guides

Document:

- enabling existing admin authentication before sensitive API/UI operations;
- migrating model/data/WeCom secrets and verifying `.env` contains references only;
- choosing an external backup directory and a recoverable passphrase;
- daily/monthly/pre-import behavior and retention;
- restore preview, confirmation, rollback, and monthly drill;
- start/stop/status scripts and optional non-elevated Task Scheduler installation;
- recovery on a new Windows machine, including re-entering credentials;
- residual risks and the absence of real trading.

### Step 2: Run full security and functional gates

Run:

```powershell
& .\.venv\Scripts\python.exe -m pytest -m "not network" -q
& .\.venv\Scripts\python.exe -m pip install pip-audit
& .\.venv\Scripts\python.exe -m pip_audit -r requirements.txt
Push-Location apps\dsa-web
npm ci
npm run lint
npm run test
npm run build
npm run test:smoke -- e2e/stock-desk-v1.spec.ts
npm audit --omit=dev --audit-level=high
Pop-Location
Push-Location apps\dsa-desktop
npm ci
npm test
npm audit --omit=dev --audit-level=high
Pop-Location
git diff --check
```

Expected: offline tests, builds, and audits have no reachable high/critical production vulnerability. If an audit cannot be fixed safely, stop release and record the package, advisory, reachability evidence, mitigation, owner, and review date in the threat model; do not silently waive it.

### Step 3: Run secret and live-execution source audits

Run:

```powershell
git grep -n -I -E "(sk-[A-Za-z0-9_-]{16,}|api[_-]?key\s*[=:]\s*['\"][^'\"]+|webhook/send\?key=[A-Za-z0-9_-]+)" -- . ":(exclude)tests/fixtures/**"
git grep -n -E "class .*\(.*ExecutionBroker.*\)|/live|submit_live|place_order|xtquant|qmt" -- src api apps requirements.txt
git status --short
```

Expected: first command finds no credential value; second finds only protocol/negative-test/documentation references and no executable live path.

### Step 4: Perform a local release drill

With synthetic data and fake provider/WeCom backends:

1. start on loopback;
2. create/import/reverse/reconcile a paper-only portfolio;
3. create complete, incomplete, and stale-blocked consensus runs;
4. trigger/recover an alert and restart the outbox;
5. reject all paper hard-limit violations;
6. create an encrypted backup;
7. restore it into an isolated directory and compare table counts/totals;
8. activate kill switch and verify submissions stop;
9. confirm no real broker surface exists.

Expected: every master-plan release gate passes without a network or real broker account.

### Step 5: Final review checkpoint

Show all results, the dependency-audit summary, `git status --short`, and `git diff --stat`. After explicit approval only:

```powershell
git add docs/windows-personal-operations.md docs/backup-and-restore.md docs/credential-migration.md docs/stock-desk-threat-model.md docs/CHANGELOG.md README.md apps/dsa-web/e2e/stock-desk-v1.spec.ts
git commit -m "docs: complete Stock Desk Windows operations guide"
```

V1 is complete only after the release drill and encrypted restore drill both pass. Passing paper validation does not authorize live trading.
