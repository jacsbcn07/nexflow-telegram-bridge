# NexFlow Telegram Bridge · sidecar Hetzner

Drop-in replacement del bridge Mac (`trading/condescending-haslett-396559/trading/scripts/telegram_bridge/`) que dependía de Cloudflare tunnel + Mac encendido 24/7. Ahora corre como container Docker en el server Hetzner CPX31, dentro de la misma red interna que n8n.

**Beneficios**:
- 0 dependencia Mac
- 0 dependencia Cloudflare tunnel
- 0 puertos expuestos al exterior (solo accesible desde otros containers via `nexflow_net`)
- Latencia baja (live, no cron)
- `.session` MTProto en volumen Docker persistente

## Estructura

```
hetzner_deploy/telegram-bridge/
├── bridge.py                 # FastAPI server (drop-in del bridge Mac, idéntico)
├── Dockerfile                # python:3.12-slim + telethon + fastapi
├── requirements.txt          # versiones pinned
├── .env.example              # documenta vars a añadir al .env del server
├── docker-compose.snippet.yml # bloque service+volumen a INSERTAR en compose existente
└── README.md                 # este archivo
```

## API expuesta (idéntica al bridge Mac)

| Endpoint | Método | Descripción |
|---|---|---|
| `/health` | GET | Status + telethon connected check |
| `/fetch?channels=X,Y&limit=15` | GET | Mensajes recientes de canales públicos. Header: `Authorization: Bearer <BEARER_TOKEN>` |
| `/send` | POST | Envía mensaje Telegram (alertas WF3). Body: `{"message": "...", "chat_id": "me"}` |

## Plan deploy completo

### Pre-requisitos
- Server Hetzner OK con docker-compose stack corriendo
- Bridge Mac actual (`trading/condescending-haslett-396559/.../telegram_bridge/`) tiene `nexflow.session` válido — lo copiamos al server para evitar SMS

### Paso 1 · Push código a GitHub (Mac → GitHub)

Opción A1 — Repo público nuevo dedicado (más simple):
```bash
# En tu Mac
cd "Carpeta Madre NEXFLO_TRADING_FUENTE_VERDAD /hetzner_deploy/telegram-bridge"
gh repo create nexflow-telegram-bridge --public --source=. --description "Telegram MTProto bridge sidecar para NexFlow Trading Hetzner"
git init && git add . && git commit -m "initial: bridge sidecar drop-in del Mac bridge"
git branch -M main
git push -u origin main
# Server hace: git clone https://github.com/jacsbcn07/nexflow-telegram-bridge.git
```

Opción A2 — Usar repo privado existente `jacsbcn07/nexflowstore-y-claude` (mantener org):
```bash
# Necesita SSH deploy key en server (read-only, scope limitado)
# 1) En server: ssh-keygen -t ed25519 -f /opt/nexflow/.ssh/deploy_key -N ""
# 2) Copiar /opt/nexflow/.ssh/deploy_key.pub a GitHub → Settings → Deploy keys
# 3) Server hace: git clone git@github.com:jacsbcn07/nexflowstore-y-claude.git
#    + path del bridge: nexflowstore-y-claude/Carpeta Madre.../hetzner_deploy/telegram-bridge/
```

### Paso 2 · Server: clone repo + integrar al compose

```bash
ssh nexflow-trading
cd /opt/nexflow

# Si opción A1 (público nuevo):
git clone https://github.com/jacsbcn07/nexflow-telegram-bridge.git telegram-bridge

# Si opción A2 (privado existente con deploy key):
git clone git@github.com:jacsbcn07/nexflowstore-y-claude.git _full_repo
ln -s "_full_repo/Carpeta Madre NEXFLO_TRADING_FUENTE_VERDAD /hetzner_deploy/telegram-bridge" telegram-bridge

# Verificar
ls -la telegram-bridge/   # debe ver Dockerfile, bridge.py, requirements.txt
```

### Paso 3 · Server: añadir vars al .env

```bash
nano /opt/nexflow/.env
```

Añade al final:
```
# === Telegram Bridge (sidecar) ===
TELEGRAM_API_ID=12345           # del bridge Mac .env
TELEGRAM_API_HASH=xxxxxxxx       # del bridge Mac .env
BEARER_TOKEN=xxxxxxxxxxxxxxx     # del bridge Mac .env (reutilizar)
ALLOWED_CHANNELS=cointelegraph,whale_alert_io,WatcherGuru,TreeNewsFeed,CryptoPanic_com
TELEGRAM_ALERT_CHAT_ID=me
```

### Paso 4 · Server: integrar bloque al docker-compose.yml

```bash
nano /opt/nexflow/docker-compose.yml
```

Inserta el contenido de `telegram-bridge/docker-compose.snippet.yml`:
- el bloque `telegram-bridge:` dentro de la sección `services:`
- el bloque `telegram_session:` dentro de la sección `volumes:`

(No es 2 archivos compose separados — es UN compose con el nuevo servicio añadido.)

### Paso 5 · Copiar .session MTProto del Mac al server (evita SMS)

Desde tu Mac:
```bash
# Crea el volumen Docker primero (en el server)
ssh nexflow-trading "docker volume create nexflow_telegram_session"

# Encuentra el path del volumen en el server
ssh nexflow-trading "docker volume inspect nexflow_telegram_session --format '{{.Mountpoint}}'"
# Output esperado: /var/lib/docker/volumes/nexflow_telegram_session/_data

# Copia el .session del Mac al volumen del server
scp "/Users/juanantoniocruzsoler/Desktop/NEXFLOWSTORE-Y-CLAUDE/trading/condescending-haslett-396559/trading/scripts/telegram_bridge/nexflow.session" \
    nexflow-trading:/var/lib/docker/volumes/nexflow_telegram_session/_data/nexflow.session

# Verifica
ssh nexflow-trading "ls -la /var/lib/docker/volumes/nexflow_telegram_session/_data/"
# Esperado: nexflow.session (29K aprox)
```

### Paso 6 · Build + Up

```bash
ssh nexflow-trading
cd /opt/nexflow
docker compose build telegram-bridge   # ~1-2 min primera vez
docker compose up -d telegram-bridge
docker compose ps telegram-bridge      # debe ver Up (healthy) tras ~20s
docker compose logs telegram-bridge --tail 30
# Esperado: "Telethon connected as user_id=XXX username=YYY"
# Si dice "session has been revoked" o pide phone code → ir a paso 7 (fresh login)
```

### Paso 7 · ALTERNATIVA: fresh login interactivo (solo si .session Mac no funciona)

```bash
ssh nexflow-trading
docker compose exec telegram-bridge python -c "
import os, asyncio
from telethon import TelegramClient
async def main():
    client = TelegramClient(os.environ['SESSION_NAME'], int(os.environ['TELEGRAM_API_ID']), os.environ['TELEGRAM_API_HASH'])
    await client.start()  # pedirá phone + SMS code interactivamente
    me = await client.get_me()
    print(f'Logged as {me.id} {me.username}')
    await client.disconnect()
asyncio.run(main())
"
# Pegas tu número con prefijo (+1809...), te llega SMS, lo metes
# Después restart: docker compose restart telegram-bridge
```

### Paso 8 · Smoke test desde n8n container

```bash
ssh nexflow-trading
docker compose exec n8n wget -qO- --header "Authorization: Bearer <BEARER_TOKEN>" "http://telegram-bridge:8080/fetch?channels=cointelegraph&limit=3"
# Esperado: JSON con messages[]
```

### Paso 9 · Crear credencial n8n "Telegram Bridge Bearer"

En UI `https://trading.nexflowstore.com` → Credentials → New → `Header Auth` o `HTTP Bearer Auth`:
- Name: `Telegram Bridge Bearer`
- Token: el MISMO valor que `BEARER_TOKEN` del `.env` server (paso 3)

### Paso 10 · Actualizar URL en WF1 JSON antes de import (lo hace Code-CLI)

En `workflows_json/WF1_motor_ordenes_multiasset.json`:
- Buscar: `https://public-culture-puts-bizarre.trycloudflare.com/fetch`
- Reemplazar: `http://telegram-bridge:8080/fetch`

(Code-CLI lo hace en FASE D.6 junto con el resto de sustituciones cred IDs.)

## Updates futuros

Cualquier cambio al bridge:
1. Tu Mac: edita `bridge.py` o `Dockerfile` → `git push`
2. Server: `cd /opt/nexflow/telegram-bridge && git pull && docker compose up -d --build telegram-bridge`

Tiempo total update: ~30 seg.

## Troubleshooting

| Síntoma | Causa probable | Fix |
|---|---|---|
| `Restarting` loop | API_ID o API_HASH vacíos | Revisar `/opt/nexflow/.env` |
| `session has been revoked` | Telegram cerró la session (ej. login en otro dispositivo) | Paso 7 fresh login |
| `Channel not found` en /fetch | Canal no es público o handle mal escrito | Verificar en Telegram app |
| `flood_wait:Xs` | Demasiados queries seguidos | Backoff ya manejado, esperar X seg |
| n8n no llega al bridge | DNS interno docker | Verificar que ambos containers están en `nexflow_net` |
| `401 Invalid authorization` | BEARER_TOKEN n8n cred ≠ .env server | Comparar y alinear |

## Coste

0 €. El sidecar consume ~50-100 MB RAM y ~1% CPU del CPX31. Cabe holgado con el stack actual (postgres 1.5 GB + n8n 3 GB + caddy 256 MB + bridge 256 MB = 5 GB total · CPX31 tiene 8 GB).
