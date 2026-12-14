# Gestió i autenticació d'usuaris

Documentació detallada del subsistema d'usuaris i autenticació del backend d'Arena Cat:
model de dades, criptografia, fluxos d'autenticació, autorització, endpoints, exportació i baixa.

> Codi de referència: [`backend/app/models.py`](../backend/app/models.py),
> [`backend/app/security.py`](../backend/app/security.py),
> [`backend/app/services/auth_service.py`](../backend/app/services/auth_service.py),
> [`backend/app/routes/auth.py`](../backend/app/routes/auth.py).

## Visió general

Arena Cat recull vots humans que comparen respostes de models d'IA. Per garantir la
qualitat de les dades, només poden votar **usuaris registrats i qualificats**.
La verificació del correu s'exigeix si `require_email_verification` està activat;
si està desactivat, els comptes nous es marquen com a verificats al registre.
El sistema d'autenticació és responsable de:

- Registrar avaluadors amb correu, contrasenya i **consentiment explícit**.
- Verificar la propietat del correu mitjançant un token signat.
- Recuperar l'accés quan s'oblida la contrasenya, per correu i amb un enllaç d'un sol ús.
- Autenticar l'usuari i mantenir una **sessió** basada en cookie.
- Exigir la qualificació per obtenir tasques, consultar el progrés, ometre tasques i votar.
- Permetre l'exportació de dades i la baixa del compte.

El disseny minimitza les dades personals emmagatzemades i prioritza les garanties
criptogràfiques i a nivell de base de dades per sobre de la validació a l'aplicació.

## Model de dades

L'autenticació s'articula sobre dues taules: `users` i `sessions`. El diagrama complet
és a [docs/db_schema.md](db_schema.md).

### Taula `users`

L’[esquema de dades](db_schema.md) descriu les columnes, els tipus i les
restriccions. Els camps principals per al flux d’autenticació són:

- `email` i `password_hash`: credencials del compte actiu; es buiden en donar-se de baixa.
- `email_hash`: HMAC del correu normalitzat, es buida en donar-se de baixa.
- `email_verified_at` i `qualified_at`: acrediten la verificació del correu i la superació de la prova lingüística.
- `is_admin`: dona accés a `/api/admin/*`. No es pot canviar des de cap endpoint; s'assigna amb l'ordre [`app.cli.admin`](../backend/app/cli/admin.py), que exigeix un compte existent amb el correu verificat i no bloquejat. Una restricció `CHECK` impedeix que un compte donat de baixa sigui administrador.
- `blocked_at`: data del bloqueig. Un usuari bloquejat no pot iniciar sessió i `resolve_session_user` rebutja les sessions que li quedin.
- `verification_sent_at` i `password_reset_sent_at`: limiten la freqüència d’enviament de correus.
- `consent_version` i `consent_at`: registren el consentiment acceptat.
- `deleted_at`: marca la baixa; la fila es conserva.

La restricció `ck_users_active_have_credentials` exigeix correu, hash del
correu, hash de contrasenya i data de consentiment per als comptes actius.

### Taula `sessions`

Cada sessió referencia un usuari i desa el hash del token, la data de creació,
la caducitat i una possible revocació. Es considera **activa** quan
`revoked_at IS NULL` i `expires_at` és al futur. La durada es configura amb
`session_ttl_hours`.

El client rep el token en una cookie; a la base de dades només se’n guarda el
hash. Aquest hash no es pot utilitzar directament com a cookie per autenticar-se.

### Relació amb els vots

La taula `votes` referencia `users.id` amb `ON DELETE SET NULL`. La baixa buida
les credencials però conserva la fila de l'usuari: **els vots mantenen `user_id`**
i continuen comptant al rànquing si corresponen a versions actives dels prompts.
`SET NULL` només s'aplicaria en esborrar físicament la fila de l'usuari.

## Criptografia i secrets

Tota la lògica criptogràfica viu a [`backend/app/security.py`](../backend/app/security.py).

### Contrasenyes — Argon2id

Les contrasenyes es desen com a hashes **Argon2id** (via `argon2-cffi`):

- `hash_password(password)` genera el hash que es desa a `users.password_hash`.
- `verify_password(password, password_hash)` el comprova; captura `VerifyMismatchError`
  i retorna `False` en cas d'error, sense filtrar detalls.

Argon2id és una funció de derivació de clau resistent a atacs per GPU i inclou la sal a la
pròpia sortida, de manera que no cal gestionar-la per separat.

#### Política de les contrasenyes noves

Una contrasenya nova (alta i restabliment) ha de tenir entre 8 i 128 caràcters, almenys
**una majúscula i un número** (`NewPassword` a
[`schemas.py`](../backend/app/schemas.py); compten les lletres majúscules i els dígits de
qualsevol alfabet, com `À` o `Ç`). No hi ha llista de contrasenyes habituals ni més regles
de composició. L'**entrada no l'aplica**: un compte antic ha de poder entrar amb la
contrasenya que va triar. Els formularis del frontend hi avisen abans d'enviar-los
(`frontend/src/password.ts`), però qui decideix és el backend, que respon HTTP 422.

### Hash del correu — HMAC-SHA256 amb pepper

`compute_email_hash(email)` normalitza el correu (`strip().lower()`) i en calcula un
HMAC-SHA256 amb el secret `email_hash_pepper`. El *pepper* és un secret global (no
emmagatzemat amb les dades) que evita que un atacant amb accés a la base de dades pugui
comprovar per força bruta si un correu concret hi és present. Aquest hash és la clau que
permet detectar comptes duplicats.

### Tokens signats — HMAC-SHA256 + expiració

Els tokens de verificació de correu, restabliment de contrasenya i tasca són **payloads JSON signats**
(no xifrats) amb el format `base64url(payload).base64url(signatura)`:

- `_sign_payload(payload, secret)` serialitza el payload i hi afegeix una signatura
  HMAC-SHA256 amb `hmac_secret_key`.
- `_verify_signed_payload(token, secret)` recalcula la signatura i la compara amb
  `hmac.compare_digest` (comparació en temps constant, resistent a *timing attacks*), i
  rebutja el token si el camp `exp` ja ha passat.

Tokens derivats:

- `create_email_verification_token(user_id, email)` / `verify_email_verification_token(token)`
  — TTL de **24 h**, amb `purpose="email_verify"` que es valida explícitament.
- `create_password_reset_token(user_id, password_hash)` / `verify_password_reset_token(token)`
  — TTL d'**1 h**, amb `purpose="password_reset"` i una empremta de la contrasenya actual.
- `create_task_token(...)` / `verify_task_token(token)` — TTL d'**1 h**, per lligar una
  tasca de votació a un usuari (fora de l'abast d'aquest document; vegeu el flux de vots).

### Tokens de sessió — token opac + hash

- `new_session_token()` genera un token opac aleatori amb `secrets.token_urlsafe(32)`.
  Aquest és el valor que rep el client dins la cookie.
- `hash_session_token(token)` en calcula l'HMAC-SHA256 amb el secret `session_secret`;
  aquest hash és el que es desa a `sessions.token_hash` i el que es fa servir per buscar
  la sessió. Així, el valor sensible mai toca la base de dades.

### Secrets de configuració

Definits a [`backend/app/config.py`](../backend/app/config.py) i llegits de l'entorn o del
fitxer `.env` (mai s'ha de versionar):

| Paràmetre | Ús |
| --- | --- |
| `hmac_secret_key` | Signatura dels tokens de verificació de correu, restabliment de contrasenya i tasca. |
| `session_secret` | Hash dels tokens de sessió. |
| `email_hash_pepper` | Derivació de `email_hash`. |
| `consent_version` | Versió de consentiment que es registra a l'alta (per defecte `v1`). |
| `session_ttl_hours` | Durada de la sessió i de la cookie associada. |
| `cookie_name` | Nom de la cookie de sessió. |
| `cookie_secure` | Si la cookie només viatja per HTTPS (`true` a producció). |
| `cookie_samesite` | Política `SameSite` de la cookie (`lax`, `strict` o `none`). |
| `require_email_verification` | Exigeix correu verificat per iniciar sessió i votar (`false` per defecte). |
| `verification_resend_cooldown_seconds` | Espera mínima entre dos correus de verificació al mateix compte (60 per defecte). |
| `password_reset_cooldown_seconds` | Espera mínima entre dos correus de restabliment al mateix compte (60 per defecte). |
| `smtp_host`, `smtp_port`, `smtp_security` | Servidor SMTP i xifratge (`starttls`, `ssl` o `none`). Amb `smtp_host` buit no s'envia res: el missatge queda al log. |
| `smtp_user`, `smtp_password` | Credencials SMTP. La contrasenya és un secret (`SecretStr`): no apareix als logs. Si el servidor no anuncia AUTH (p. ex. des de la xarxa interna), s'envia sense autenticar i es deixa un avís al log. |
| `email_from_address`, `email_from_name` | Remitent dels correus. El servidor SMTP pot exigir una adreça concreta. |
| `frontend_base_url` | URL pública del frontend, base de l'enllaç `…/verify?token=…` del correu. |

## Flux d'autenticació

### 1. Registre (`register_user`)

1. Es rebutja el registre si `consent` no és cert (HTTP 400).
2. Es normalitza el correu i se'n calcula l'`email_hash`.
3. Es busca un usuari existent amb el mateix `email_hash`:
   - Si existeix i està donat de baixa → HTTP 409 («Aquest correu ja s'havia registrat»).
   - Si existeix i està actiu → HTTP 409 («Aquest correu ja està registrat»).
4. Es calcula el hash de la contrasenya amb Argon2id i es crea l'usuari amb `consent_version` i
   `consent_at`.
5. Si cal verificar el correu, es genera un **token de verificació** (24 h) i s'envia a
   l'adreça en un correu amb l'enllaç `<frontend_base_url>/verify?token=…`. L'enviament
   es fa **en segon pla**, després de respondre (`email_service.send_verification_email`):
   si el servidor SMTP falla, l'alta no es desfà i la persona pot demanar un reenviament.
   Sense `smtp_host` configurat, el missatge es deixa al *log*.
6. Es retorna l'estat `pending_verification` (o `verified` si la verificació no és obligatòria).

### 2. Verificació de correu (`verify_email`)

1. Es valida el token signat (signatura, expiració i `purpose="email_verify"`); si no és
   vàlid → HTTP 400.
2. Es carrega l'usuari; si no existeix o està donat de baixa → HTTP 404.
3. Es comprova que el correu del token coincideix amb el de l'usuari → HTTP 400 si no.
4. Si encara no estava verificat, s'estableix `email_verified_at`. L'operació és
   **idempotent**: reverificar no dona error.
5. Es retorna l'estat `verified`.

### 3. Reenviament del correu (`request_verification_resend`)

`POST /auth/resend-verification` permet demanar un altre correu si el primer no ha arribat.

1. Un únic `UPDATE` condicional reserva el reenviament: el compte ha d'existir, no estar
   donat de baixa, no estar verificat i no haver rebut un correu en els darrers
   `verification_resend_cooldown_seconds`. Això evita que dues peticions simultànies
   saltin l'espera.
2. Si es compleix, s'actualitza `verification_sent_at` i s'envia un correu nou (en segon pla).
3. **La resposta és sempre la mateixa** (`200 { status: "requested", resend_cooldown_seconds: … }`), tant si l'adreça
   existeix com si no, si ja està verificada o si l'espera encara no ha acabat. Així no
   serveix per esbrinar quins correus són al sistema. Els tokens anteriors segueixen
   sent vàlids fins que caduquen.

### 4. Login (`login_user`)

1. Es busca l'usuari pel correu normalitzat; si no existeix o està de baixa → HTTP 401
   (missatge genèric «Correu electrònic o contrasenya incorrectes.» per no revelar l'existència del
   compte).
2. Es verifica la contrasenya amb Argon2id; si falla → HTTP 401 (mateix missatge genèric).
3. Si la verificació és obligatòria i el correu no està verificat → HTTP 403. Es comprova **després** de la contrasenya:
   així només el propietari del compte pot veure que li cal verificar-lo, i un desconegut
   no pot distingir un compte no verificat d'un que no existeix.
4. Es crea una sessió: token opac, hash a `token_hash` i caducitat segons `session_ttl_hours`.
5. La ruta estableix la cookie configurada a `cookie_name` (`session_token` a
   `.env.example`; vegeu [Seguretat de cookies](#seguretat-de-cookies)).

### 5. Sessió i logout (`logout_user`)

- Cada petició autenticada envia la cookie de sessió; el backend en calcula el hash
  i busca una sessió **activa**.
- El logout calcula el hash del token i, si troba la sessió, hi estableix `revoked_at`.
  Sempre s'esborra la cookie del client, hi hagi sessió o no.

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Backend
    participant DB as PostgreSQL
    participant M as Servidor SMTP

    C->>API: POST /auth/register (email, password, consent)
    API->>DB: crea user (email_hash, Argon2 hash)
    API-->>C: pending_verification
    API-)M: correu amb l'enllaç de verificació (en segon pla)
    C->>API: POST /auth/verify (token de l'enllaç)
    API->>DB: email_verified_at = now()
    API-->>C: verified
    C->>API: POST /auth/login (email, password)
    API->>DB: crea session (token_hash, expires_at)
    API-->>C: Set-Cookie session_token
    C->>API: POST /auth/logout (cookie)
    API->>DB: revoked_at = now()
    API-->>C: esborra cookie
```

### 6. Recuperació de contrasenya (`request_password_reset` i `reset_password`)

Dos endpoints, tots dos públics: qui ha perdut la contrasenya no té sessió.

**Demanar l'enllaç — `POST /auth/forgot-password`**

1. Un únic `UPDATE` condicional reserva l'enviament: el compte ha d'existir, no estar donat
   de baixa i no haver rebut un correu de restabliment en els darrers
   `password_reset_cooldown_seconds`. Els comptes sense verificar també hi tenen dret:
   qui no ha arribat a verificar el correu i ha oblidat la contrasenya no té cap altra
   sortida.
2. Si es compleix, s'envia en segon pla un correu amb l'enllaç
   `<frontend_base_url>/reset-password?token=…`, vàlid **1 hora**.
3. **La resposta és sempre la mateixa** (`200 { status: "requested", resend_cooldown_seconds: … }`), existeixi o no el
   compte, com al reenviament de la verificació.

**Triar la contrasenya nova — `POST /auth/reset-password`**

1. Es valida el token (signatura, caducitat i `purpose="password_reset"`) → HTTP 400 si
   no és vàlid. Un token de verificació de correu no serveix aquí, ni al revés.
2. El token duu l'**empremta** (HMAC) del hash de contrasenya que substitueix; si ja no
   coincideix amb la contrasenya de l'usuari, o l'usuari està donat de baixa → HTTP 400.
3. La contrasenya es canvia amb un `UPDATE` condicional al hash antic. Per això **l'enllaç
   només serveix un cop**, fins i tot si arriben dues peticions alhora, i sense cap taula
   de tokens. En el mateix `UPDATE`, si el correu no estava verificat es marca com a
   verificat: l'enllaç només arriba a qui controla la bústia, així que fer-lo servir ho
   demostra. La data d'un correu que ja ho estava no es toca.
4. Es **revoquen totes les sessions** de l'usuari: qui tingués una sessió oberta amb la
   contrasenya antiga en queda fora. Això inclou una entrada que s'estigui fent alhora:
   després de validar la contrasenya, l'entrada reserva la fila de l'usuari
   (`SELECT … FOR UPDATE`) i comprova que el hash no hagi canviat abans d'inserir la sessió.
   Així el restabliment o bé ja ha acabat (i l'entrada falla amb 401) o bé espera i, en
   revocar, ja veu la sessió nova.
5. No s'inicia sessió automàticament: la persona ha d'entrar amb la contrasenya nova.

```mermaid
sequenceDiagram
    participant C as Client
    participant API as Backend
    participant DB as PostgreSQL
    participant M as Servidor SMTP

    C->>API: POST /auth/forgot-password (email)
    API->>DB: UPDATE password_reset_sent_at (si toca)
    API-->>C: requested (sempre)
    API-)M: correu amb l'enllaç de restabliment (en segon pla)
    C->>API: POST /auth/reset-password (token, new_password)
    API->>DB: UPDATE password_hash WHERE password_hash = antic
    API->>DB: revoca les sessions de l'usuari
    API-->>C: password_reset
```

## Autorització

La funció [`resolve_session_user`](../backend/app/services/auth_service.py) resol l'usuari
a partir de la cookie de sessió i protegeix els endpoints que requereixen un usuari
autenticat i, segons la configuració, verificat (per exemple, obtenir tasques a
[`routes/task.py`](../backend/app/routes/task.py) i votar a
[`routes/vote.py`](../backend/app/routes/vote.py)). Amb `require_verified=True` comprova,
en aquest ordre:

1. Que hi hagi la cookie configurada a `cookie_name` (si no → HTTP 401).
2. Que existeixi una sessió activa (`revoked_at IS NULL` i `expires_at` al futur) → HTTP 401.
3. Que l'usuari existeixi i no estigui donat de baixa → HTTP 401.
4. Si `require_email_verification` està activat, que el correu estigui verificat
   (`email_verified_at` no nul) → HTTP 403.

Si totes les comprovacions passen, retorna l'objecte `User` per injectar-lo a l'endpoint.
Els endpoints d'exportació i baixa reutilitzen la mateixa funció sense exigir verificació.

`CurrentAdmin` exigeix usuari verificat i `is_admin` → HTTP 403 altrament. El rol és
independent de `qualified_at`: un administrador ha de superar la prova per avaluar, com la resta.

La prova de competència (`GET` i `POST /api/qualification`) exigeix una sessió
i la verificació segons la configuració anterior. Per obtenir tasques, consultar-ne el progrés, ometre-les o votar,
`CurrentQualifiedUser` exigeix també `qualified_at` informat; si és nul, retorna
HTTP 403. En superar la prova, es desa la data a `users`; no cal repetir-la en
sessions posteriors. `GET /api/auth/session` exposa aquest estat amb `qualified`.
Els intents suspesos es registren sense respostes ni puntuacions per als
[recomptes d'activitat diària](sistema.md#activitat-diària), juntament amb els
enviaments de correu acceptats per SMTP.

## Referència d'endpoints

Les rutes de la taula són les definides a
[`backend/app/routes/auth.py`](../backend/app/routes/auth.py); cal anteposar-hi
`/api` (per exemple, `/api/auth/login`). Els diagrames també ometen aquest prefix.

| Mètode | Ruta | Cos de petició | Resposta | Errors |
| --- | --- | --- | --- | --- |
| `POST` | `/auth/register` | `{ email, password, consent }` | `{ status: "pending_verification", resend_cooldown_seconds }` o `{ status: "verified" }` | 400 (sense consentiment), 409 (correu ja registrat), 422 (dades invàlides) |
| `POST` | `/auth/verify` | `{ token }` | `{ status: "verified" }` | 400 (token invàlid), 404 (usuari no trobat) |
| `POST` | `/auth/resend-verification` | `{ email }` | `{ status: "requested", resend_cooldown_seconds }` (sempre) | 422 (correu mal format) |
| `POST` | `/auth/forgot-password` | `{ email }` | `{ status: "requested", resend_cooldown_seconds }` (sempre) | 422 (correu mal format) |
| `POST` | `/auth/reset-password` | `{ token, new_password }` | `{ status: "password_reset" }` | 400 (enllaç invàlid, caducat o ja utilitzat), 422 (contrasenya que no compleix la política) |
| `POST` | `/auth/login` | `{ email, password }` | `{ status: "logged_in" }` + cookie | 401 (credencials), 403 (correu no verificat, amb contrasenya correcta) |
| `GET` | `/auth/session` | *(cookie opcional)* | `{ authenticated, email, email_verified, qualified }` | — |
| `POST` | `/auth/logout` | *(cookie)* | `{ status: "logged_out" }` | — |
| `POST` | `/auth/delete-account` | `{ current_password }` + cookie | `{ status: "deleted" }` | 401 (sessió/contrasenya) |
| `GET` | `/auth/export` | *(cookie)* | `{ user, votes, skips }` | 401 (sessió) |

Els esquemes de petició i resposta són a [`backend/app/schemas.py`](../backend/app/schemas.py).

## Exportació i baixa

### Exportació de dades (`export_user_data`)

L'endpoint `GET /auth/export` requereix una sessió activa i retorna:

- Les dades del compte (`ExportUserResponse`): `id`, `email`, `email_verified_at`, `qualified_at`,
  `consent_version`, `consent_at`, `created_at`, `deleted_at`.
- Tots els vots de l'usuari (`ExportVoteResponse`), ordenats cronològicament.
- Totes les tasques que ha omès (`ExportSkipResponse`), també per ordre cronològic.

L'exportació inclou també els vots de versions antigues dels prompts. La resposta porta la
capçalera `Cache-Control: no-store` perquè no es desi en memòria cau.

El menú del compte de la interfície l'ofereix com a «Descarrega les meves dades»,
que baixa la resposta com a fitxer JSON.

### Baixa i anonimització (`delete_account`)

La interfície ofereix l'opció «Dona de baixa el compte» al menú del compte, a la capçalera.
Obre un diàleg que demana la contrasenya actual i informa que els vots i les
omissions es conservaran. Després de confirmar la baixa, es mostra la portada.

L'endpoint `POST /auth/delete-account` fa les operacions següents:

1. Exigeix una sessió activa i la **contrasenya actual** (reautenticació) → HTTP 401 si
   falla qualsevol de les dues.
2. Anonimitza l'usuari amb `anonymize_user_rgpd`: buida `email`, `email_hash`, `password_hash`,
   `email_verified_at`, `qualified_at`, `is_admin` i `consent_at`, i estableix `deleted_at`. Es conserva `id`, però es pot
   tornar a registrar el mateix correu.
3. Revoca **totes** les sessions actives de l'usuari.
4. S'esborra la cookie del client.

Els vots continuen vinculats al mateix identificador intern. La baixa elimina
el correu, el seu hash i la contrasenya; conserva l'historial de vots.

## Configuració i seguretat

### Seguretat de cookies

La cookie de sessió que estableix el login té els atributs següents:

- `HttpOnly` — inaccessible des de JavaScript, mitiga l'exfiltració via XSS.
- `Path` — configurable amb `cookie_path` (`/` per defecte). Si l'API es publica sota un
  prefix en un domini compartit, cal posar-hi aquest prefix (per exemple `/arena_cat/v1/api`)
  perquè el navegador no enviï la cookie a la resta de serveis. L'inici i el tancament de sessió
  i la baixa caduquen també la cookie antiga amb `Path=/`. El `Path` no aïlla les pàgines
  servides des del mateix domini; per a això cal un domini propi per a l'API.
- `SameSite` — configurable amb `cookie_samesite` (`lax` per defecte).
- `max_age` — `session_ttl_hours × 3600`; a `.env.example` són 168 h (7 dies).
- `Secure` — depèn de `cookie_secure`; a `.env.example` és `false` per a HTTP local.

> ⚠️ **Producció:** cal establir `cookie_secure=true` perquè la cookie només viatgi per HTTPS.

### Orígens permesos (CORS) i peticions d'escriptura

`SameSite=Lax` no aïlla els subdominis d'un mateix lloc (`softcatala.org`): una altra pàgina
del domini podria fer que el navegador d'una persona autenticada cridés l'API. Per això
[`app/main.py`](../backend/app/main.py) aplica dues proteccions, configurades amb
`cors_allowed_origins` (`CORS_ALLOWED_ORIGINS`, orígens separats per comes):

- **CORS:** només els orígens configurats poden llegir respostes amb credencials. Sense cap
  origen configurat, cap pàgina d'un altre origen no hi té accés.
- **Comprovació de l'`Origin`:** les peticions que modifiquen dades (`POST`, `PUT`, `PATCH` i
  `DELETE`) amb un `Origin` que no és un dels configurats ni el mateix origen de l'API es
  refusen amb `403`. Cal, perquè CORS només impedeix llegir la resposta: la petició
  s'executa igualment. Les peticions sense `Origin` (`curl`, scripts) no s'hi veuen afectades.

En producció cal posar-hi l'origen del frontend (per exemple `https://arena.softcatala.org`).
En desenvolupament no cal configurar-ho si es fa servir el proxy de Vite, que fa que el
navegador i l'API comparteixin origen.

### Limitacions de la v1 i notes de producció

- **Correu:** l'enviament és per SMTP i les credencials es configuren per entorn (mai al
  repositori). Perquè els correus no acabin a la carpeta de brossa, el domini del remitent
  ha de tenir SPF, DKIM i DMARC. Els correus es generen amb plantilles Jinja2
  (`backend/app/email_templates/`, en text pla i en HTML, amb l'aspecte dels del servei de
  transcripció de Softcatalà) i s'envien com a `multipart/alternative`. No hi ha gestió de rebots.
- **Sense límit per IP:** hi ha una espera per compte als reenviaments de verificació i a les sol·licituds de restabliment. Limitar les
  altes massives per adreça IP cal fer-ho al *reverse proxy*.
- **Cookie:** reviseu `cookie_secure` segons l'entorn; vegeu la nota anterior.
- **Neteja de sessions:** les sessions caducades es filtren en consulta, però no hi ha una
  tasca que elimini físicament les files expirades o revocades.
- **Secrets:** `hmac_secret_key`, `session_secret` i `email_hash_pepper` han de ser valors
  forts i secrets; canviar-los invalida, respectivament, els tokens signats, les sessions
  actives i la correspondència d'`email_hash`.

## Recordatoris voluntaris

Els recordatoris estan desactivats per defecte, també als comptes existents.
La casella de **Recordatoris** (`/reminders`) permet activar-los o desactivar-los
amb **Desa**. Als múltiples de deu vots històrics es mostra una invitació, com a màxim cada
trenta dies, només si els recordatoris no estan activats. La data es desa al
compte per compartir el límit entre dispositius i recàrregues. El botó **Ara no**
amaga la invitació sense activar els correus.
Activar-los registra el consentiment i renova el token de baixa; el consentiment
del registre no subscriu als correus de participació.

Només s'envia a comptes actius, verificats i acreditats, amb almenys un vot i
comparacions actives pendents. Cal que hagin passat set dies, en hora local,
des del més recent entre l'últim vot, el consentiment i l'últim recordatori.
Després de trenta correus sense vots nous, es pausen fins que l'usuari torna a votar.

Cada correu inclou el total històric de vots i enllaços a l'avaluació, les
preferències i la baixa. La baixa funciona sense sessió, amb un token aleatori
i un botó de confirmació que evita baixes provocades pels escàners de correu.
L'exportació personal inclou l'activació, el consentiment, l'últim enviament i
el comptador i la data de l’última invitació. Donar de baixa el compte elimina aquestes dades i el token.

- `GET /api/auth/reminders`: amb sessió, retorna `{"enabled":false}` o `{"enabled":true}`.
- `PUT /api/auth/reminders`: amb sessió, desa el mateix format.
- `POST /api/auth/reminders/invitation`: amb sessió, reserva la invitació i retorna `{"show":true}` o `{"show":false}`.
- `POST /api/auth/reminders/unsubscribe`: sense sessió, rep `{"token":"…"}` i
  retorna `{"status":"unsubscribed"}`, també per a tokens desconeguts.

### Enviament setmanal amb Docker Compose

El servei `reminders` reutilitza la imatge i la configuració PostgreSQL i SMTP
del backend. S'inicia amb `docker compose up` i envia cada dilluns a les 10 h,
en el fus `Europe/Madrid`. No cal un cron al servidor. El procés espera entre
enviaments i s'atura amb SIGTERM; els logs es consulten amb `docker compose logs reminders`.
En producció, el Compose ha d'incloure aquest servei amb la mateixa imatge del
backend i la comanda `uv run python -u -m app.services.reminder_service --schedule`.
Per a un enviament manual, executeu `docker compose exec -T reminders uv run python -m app.services.reminder_service`.

Si el contenidor estava aturat a l'hora programada, espera la setmana següent.
Sense SMTP configurat, omet l'enviament i deixa un avís. Els errors SMTP no
consumeixen recordatoris. Els bloquejos de fila eviten enviaments simultanis,
però una caiguda entre l'acceptació SMTP i el commit pot provocar un duplicat.
Cada intent d'enviament registra a nivell INFO el correu destinatari i el resultat
SMTP (`acceptat` o `fallit`). L'acceptació SMTP no acredita el lliurament a la bústia. La pàgina Activitat compta els comptes amb `reminder_sent_at` dins del dia
seleccionat, sense historial separat dels enviaments anteriors.
