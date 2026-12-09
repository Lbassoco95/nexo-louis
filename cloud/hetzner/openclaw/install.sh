#!/usr/bin/env bash
# install.sh — Prepara data dir + env file + spaces + config para Louis, e intenta
# instalar OpenClaw nativo. Si OpenClaw no instala, el resto del stack
# (telegram-bridge, kawiil-agents, Ollama) sigue funcionando.
#
# Idempotente: re-ejecutable.

set -euo pipefail

log()  { printf "  \033[1;36m·\033[0m %s\n" "$*"; }
warn() { printf "  \033[1;33m!\033[0m %s\n" "$*"; }

SYSTEM_USER="${SYSTEM_USER:?SYSTEM_USER no definido en .env}"
OPENCLAW_PORT="${OPENCLAW_PORT:-3000}"
OPENCLAW_VERSION="${OPENCLAW_VERSION:-latest}"
OPENCLAW_HOME="/opt/openclaw"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── 1) Data dir ────────────────────────────────────────────
log "Preparando $OPENCLAW_HOME"
mkdir -p "$OPENCLAW_HOME"/{spaces,credentials,logs,backups,scripts}
chown -R "$SYSTEM_USER":"$SYSTEM_USER" "$OPENCLAW_HOME"

# ── 2) Symlink al home del usuario ─────────────────────────
USER_HOME=$(eval echo "~$SYSTEM_USER")
if [[ ! -e "$USER_HOME/.openclaw" ]]; then
  sudo -u "$SYSTEM_USER" ln -s "$OPENCLAW_HOME" "$USER_HOME/.openclaw"
  log "Symlink $USER_HOME/.openclaw → $OPENCLAW_HOME"
fi

# ── 3) Spaces ──────────────────────────────────────────────
for SPACE in general legal ikan quick; do
  mkdir -p "$OPENCLAW_HOME/spaces/$SPACE"
  [[ -f "$OPENCLAW_HOME/spaces/$SPACE/AGENDA.md" ]] || echo "# AGENDA — $SPACE" > "$OPENCLAW_HOME/spaces/$SPACE/AGENDA.md"
done
chown -R "$SYSTEM_USER":"$SYSTEM_USER" "$OPENCLAW_HOME/spaces"

# ── 4) Config (independiente del binario) ──────────────────
CONFIG="$OPENCLAW_HOME/openclaw.json"
if [[ ! -f "$CONFIG" ]]; then
  log "Creando openclaw.json con routing híbrido (Ollama local + Claude)"
  cat > "$CONFIG" <<EOF
{
  "version": "1",
  "host": "127.0.0.1",
  "port": ${OPENCLAW_PORT},
  "dataDir": "${OPENCLAW_HOME}",
  "spaces": {
    "general": {
      "model": "anthropic:claude-sonnet-4-6",
      "fallbackModel": "ollama:gpt-oss:20b",
      "systemPromptFile": "spaces/general/system-prompt.md",
      "comment": "Razonamiento ejecutivo (Polo en Kawiil HQ). Claude Sonnet por calidad; fallback local."
    },
    "legal": {
      "model": "ollama:gpt-oss:20b",
      "fallbackModel": "anthropic:claude-sonnet-4-6",
      "systemPromptFile": "spaces/legal/system-prompt.md",
      "comment": "Datos sensibles legales/contratos. Modelo local primero."
    },
    "ikan": {
      "model": "ollama:gpt-oss:20b",
      "fallbackModel": "anthropic:claude-sonnet-4-6",
      "systemPromptFile": "spaces/ikan/system-prompt.md",
      "comment": "Cumplimiento PLD Ikán. Modelo local prioridad."
    },
    "quick": {
      "model": "anthropic:claude-haiku-4-5",
      "fallbackModel": "ollama:gpt-oss:20b",
      "systemPromptFile": "spaces/quick/system-prompt.md",
      "comment": "Recordatorios cortos, clasificación. Haiku 4x más barato que Sonnet."
    }
  },
  "providers": {
    "anthropic": {
      "apiKeyEnv": "ANTHROPIC_API_KEY",
      "baseUrl": "https://api.anthropic.com"
    },
    "ollama": {
      "baseUrl": "http://127.0.0.1:11434",
      "keepAliveMin": 30
    }
  },
  "routing": {
    "defaultSpace": "general",
    "rules": [
      { "if": { "channel": "telegram", "intent": "recordatorio" }, "then": { "space": "quick" } },
      { "if": { "channel": "telegram", "intent": "clasificacion" }, "then": { "space": "quick" } },
      { "if": { "contentSensitive": true }, "then": { "space": "legal" } }
    ]
  }
}
EOF
  chown "$SYSTEM_USER":"$SYSTEM_USER" "$CONFIG"
else
  log "openclaw.json ya existe (skip)"
fi

# ── 5) Env file (SIEMPRE — telegram-bridge.service lo necesita) ──────
ENV_OUT="$OPENCLAW_HOME/openclaw.env"
# Variables de ACCESO del gateway/app: antes se perdían en cada deploy porque este archivo se
# reescribe completo (el gateway arrancaba sin token y rechazaba todo, app incluida).
# Prioridad: valor del .env → valor que ya tenía openclaw.env → (solo el token) uno nuevo aleatorio.
KEEP_VARS=(OPENCLAW_GATEWAY_TOKEN DOC_CHAT_TOKEN TABLERO_USER TABLERO_PASSWORD VAPID_SUBJECT AGENT_NAME LOUIS_DOMAIN CHAT_ENDPOINT)
declare -A KEEP
for k in "${KEEP_VARS[@]}"; do
  v="${!k:-}"
  if [[ -z "$v" && -f "$ENV_OUT" ]]; then
    v="$(grep -m1 "^${k}=" "$ENV_OUT" 2>/dev/null | cut -d= -f2- || true)"
  fi
  KEEP[$k]="$v"
done
if [[ -z "${KEEP[OPENCLAW_GATEWAY_TOKEN]}" ]]; then
  KEEP[OPENCLAW_GATEWAY_TOKEN]="$(openssl rand -hex 32)"
  GEN_GATEWAY_TOKEN=1
fi
# Este archivo se regenera, pero OTROS scripts le inyectan variables (Kawiil Central, 1Password, Bitwarden,
# Playwright…). Antes cada deploy las borraba y las herramientas dejaban de funcionar sin avisar.
# Ahora: copia fechada del anterior (5 más recientes) y, tras generar, se conserva todo lo que no regeneramos.
# shellcheck source=envmerge.sh
source "$SCRIPT_DIR/envmerge.sh"
OLD_ENV="$(mktemp)"
[[ -f "$ENV_OUT" ]] && cp "$ENV_OUT" "$OLD_ENV"
envmerge_backup "$ENV_OUT"
log "Generando $ENV_OUT (consumido por openclaw.service Y telegram-bridge.service)"
{
  echo "ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}"
  echo "OPENCLAW_PORT=${OPENCLAW_PORT}"
  echo "OPENCLAW_HOST=127.0.0.1"
  echo "OPENCLAW_DATA_DIR=${OPENCLAW_HOME}"
  echo "NODE_ENV=production"
  [[ -n "${TELEGRAM_BOT_TOKEN:-}" ]]      && echo "TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN}"
  [[ -n "${TELEGRAM_ALLOWED_CHAT_ID:-}" ]] && echo "TELEGRAM_ALLOWED_CHAT_ID=${TELEGRAM_ALLOWED_CHAT_ID}"
  [[ -n "${SLACK_BOT_TOKEN:-}" ]]         && echo "SLACK_BOT_TOKEN=${SLACK_BOT_TOKEN}"
  [[ -n "${SLACK_APP_TOKEN:-}" ]]         && echo "SLACK_APP_TOKEN=${SLACK_APP_TOKEN}"
  [[ -n "${SLACK_SIGNING_SECRET:-}" ]]    && echo "SLACK_SIGNING_SECRET=${SLACK_SIGNING_SECRET}"
  [[ -n "${M365_KAWIIL_TENANT_ID:-}" ]]    && echo "M365_KAWIIL_TENANT_ID=${M365_KAWIIL_TENANT_ID}"
  [[ -n "${M365_KAWIIL_CLIENT_ID:-}" ]]    && echo "M365_KAWIIL_CLIENT_ID=${M365_KAWIIL_CLIENT_ID}"
  [[ -n "${M365_KAWIIL_REDIRECT_URI:-}" ]] && echo "M365_KAWIIL_REDIRECT_URI=${M365_KAWIIL_REDIRECT_URI}"
  [[ -n "${M365_YOLTIK_TENANT_ID:-}" ]]    && echo "M365_YOLTIK_TENANT_ID=${M365_YOLTIK_TENANT_ID}"
  [[ -n "${M365_YOLTIK_CLIENT_ID:-}" ]]    && echo "M365_YOLTIK_CLIENT_ID=${M365_YOLTIK_CLIENT_ID}"
  [[ -n "${M365_YOLTIK_REDIRECT_URI:-}" ]] && echo "M365_YOLTIK_REDIRECT_URI=${M365_YOLTIK_REDIRECT_URI}"
  echo "OLLAMA_HOST=http://127.0.0.1:11434"
  echo "OLLAMA_FAST_MODEL=${OLLAMA_FAST_MODEL:-llama3.1:8b}"
  echo "OLLAMA_QUALITY_MODEL=${OLLAMA_QUALITY_MODEL:-gpt-oss:20b}"
  # OLLAMA_DEFAULT_MODEL se mantiene por compat; apunta al rápido (chat del día a día).
  echo "OLLAMA_DEFAULT_MODEL=${OLLAMA_FAST_MODEL:-llama3.1:8b}"
  echo "KAWIIL_AGENTS_URL=${KAWIIL_AGENTS_URL:-http://127.0.0.1:8000}"
  [[ -n "${KAWIIL_DISPATCH_TOKEN:-}" ]]   && echo "KAWIIL_DISPATCH_TOKEN=${KAWIIL_DISPATCH_TOKEN}"
  [[ -n "${KAWIIL_API_TOKEN:-}" ]]        && echo "KAWIIL_API_TOKEN=${KAWIIL_API_TOKEN}"
  [[ -n "${KAWIIL_ORCHESTRATOR_USER_ID:-}" ]] && echo "KAWIIL_ORCHESTRATOR_USER_ID=${KAWIIL_ORCHESTRATOR_USER_ID}"
  [[ -n "${DONNA_NOTIFY_CHANNELS:-}" ]]   && echo "DONNA_NOTIFY_CHANNELS=${DONNA_NOTIFY_CHANNELS}"
  [[ -n "${DEEPSEEK_API_KEY:-}" ]]        && echo "DEEPSEEK_API_KEY=${DEEPSEEK_API_KEY}"
  for k in "${KEEP_VARS[@]}"; do
    [[ -n "${KEEP[$k]}" ]] && echo "${k}=${KEEP[$k]}"
  done
} > "$ENV_OUT"
KEPT="$(envmerge_keep "$OLD_ENV" "$ENV_OUT" | tr '\n' ' ')"
rm -f -- "$OLD_ENV"
chmod 600 "$ENV_OUT"
chown "$SYSTEM_USER":"$SYSTEM_USER" "$ENV_OUT"
[[ -n "${KEPT// /}" ]] && log "Conservé de la versión anterior (inyectadas por otros scripts): ${KEPT}"
log "openclaw.env generado ($(wc -l < "$ENV_OUT") variables)"
if [[ "${GEN_GATEWAY_TOKEN:-}" == "1" ]]; then
  warn "No había OPENCLAW_GATEWAY_TOKEN: generé uno nuevo. Léelo con: sudo grep ^OPENCLAW_GATEWAY_TOKEN= $ENV_OUT"
fi
[[ -n "${KEEP[TABLERO_PASSWORD]}" ]] || warn "Sin TABLERO_PASSWORD: el tablero/dashboard (Basic) seguirá rechazando hasta que lo agregues a .env"

# ── 5b) Credenciales por-canal (las que leen los bridges) ───
# telegram-bridge.py y scheduler.py NO leen openclaw.env: leen
# credentials/telegram.env y esperan TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID.
# Sin este archivo el bridge sale con exit(1) y systemd lo reinicia en bucle.
# Lo generamos desde .env (TELEGRAM_ALLOWED_CHAT_ID → TELEGRAM_CHAT_ID).
CREDS_DIR="$OPENCLAW_HOME/credentials"
mkdir -p "$CREDS_DIR"
TG_CHAT_ID="${TELEGRAM_CHAT_ID:-${TELEGRAM_ALLOWED_CHAT_ID:-}}"
if [[ -n "${TELEGRAM_BOT_TOKEN:-}" && -n "$TG_CHAT_ID" ]]; then
  CREDS_TG="$CREDS_DIR/telegram.env"
  if [[ -f "$CREDS_TG" ]] && grep -q '^TELEGRAM_CHAT_ID=' "$CREDS_TG" 2>/dev/null; then
    log "credentials/telegram.env ya existe (skip — no piso credenciales puestas a mano)"
  else
    {
      echo "TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN}"
      echo "TELEGRAM_CHAT_ID=${TG_CHAT_ID}"
    } > "$CREDS_TG"
    chmod 600 "$CREDS_TG"
    chown "$SYSTEM_USER":"$SYSTEM_USER" "$CREDS_TG"
    log "credentials/telegram.env generado"
  fi
else
  warn "Falta TELEGRAM_BOT_TOKEN o TELEGRAM_(ALLOWED_)CHAT_ID en .env — telegram-bridge no arrancará"
fi

# slack.env (opcional) — solo si hay tokens; el bridge exige xoxb + xapp.
if [[ -n "${SLACK_BOT_TOKEN:-}" && -n "${SLACK_APP_TOKEN:-}" ]]; then
  CREDS_SLACK="$CREDS_DIR/slack.env"
  if [[ ! -f "$CREDS_SLACK" ]]; then
    {
      echo "SLACK_BOT_TOKEN=${SLACK_BOT_TOKEN}"
      echo "SLACK_APP_TOKEN=${SLACK_APP_TOKEN}"
      [[ -n "${SLACK_SIGNING_SECRET:-}" ]] && echo "SLACK_SIGNING_SECRET=${SLACK_SIGNING_SECRET}"
      [[ -n "${SLACK_DEFAULT_DM_USER:-}" ]] && echo "SLACK_DEFAULT_DM_USER=${SLACK_DEFAULT_DM_USER}"
    } > "$CREDS_SLACK"
    chmod 600 "$CREDS_SLACK"
    chown "$SYSTEM_USER":"$SYSTEM_USER" "$CREDS_SLACK"
    log "credentials/slack.env generado"
  fi
fi
chown -R "$SYSTEM_USER":"$SYSTEM_USER" "$CREDS_DIR"

# ── 6) Instalación del binario OpenClaw (opcional) ──────────
OPENCLAW_BIN=""
if command -v openclaw >/dev/null 2>&1; then
  OPENCLAW_BIN=$(command -v openclaw)
  log "OpenClaw ya instalado: $OPENCLAW_BIN"
elif command -v openclaw-gateway >/dev/null 2>&1; then
  OPENCLAW_BIN=$(command -v openclaw-gateway)
  log "OpenClaw-gateway ya instalado: $OPENCLAW_BIN"
else
  log "Instalando OpenClaw vía instalador oficial (openclaw.ai)"
  if curl -fsSL https://openclaw.ai/install.sh | bash 2>&1; then
    log "Instalador oficial corrió OK"
    # Detectar binario después del install
    for cand in openclaw openclaw-gateway /usr/local/bin/openclaw /root/.openclaw/bin/openclaw "$OPENCLAW_HOME/bin/openclaw"; do
      if [[ -x "$cand" ]] || command -v "$cand" >/dev/null 2>&1; then
        OPENCLAW_BIN=$(command -v "$cand" 2>/dev/null || echo "$cand")
        log "Binario detectado: $OPENCLAW_BIN"
        break
      fi
    done
  else
    warn "Instalador oficial falló (openclaw.ai inalcanzable o cambió formato)"
  fi
fi

if [[ -z "$OPENCLAW_BIN" ]]; then
  warn "OpenClaw native NO instalado — el resto del stack sigue (Ollama, Telegram, agents)."
  warn "Reintentar más tarde con: curl -fsSL https://openclaw.ai/install.sh | bash"
  echo "  ✓ install.sh terminó SIN OpenClaw native (env file generado para telegram-bridge)"
  exit 0
fi

# ── 7) systemd unit ────────────────────────────────────────
log "Instalando systemd unit"
EXISTING_OPENCLAW_UNIT=false
[[ ! -f /etc/systemd/system/openclaw.service ]] || EXISTING_OPENCLAW_UNIT=true
sed \
  -e "s|@@SYSTEM_USER@@|${SYSTEM_USER}|g" \
  -e "s|@@OPENCLAW_BIN@@|${OPENCLAW_BIN}|g" \
  -e "s|@@OPENCLAW_HOME@@|${OPENCLAW_HOME}|g" \
  -e "s|@@ENV_FILE@@|${ENV_OUT}|g" \
  "$SCRIPT_DIR/openclaw.service" > /etc/systemd/system/openclaw.service

systemctl daemon-reload
if ! "$EXISTING_OPENCLAW_UNIT"; then
  systemctl enable openclaw
elif ! systemctl is-enabled --quiet openclaw; then
  log "openclaw no habilitado — se conserva su estado"
  exit 0
fi
systemctl restart openclaw

# ── 8) Verificación ────────────────────────────────────────
sleep 3
if systemctl is-active --quiet openclaw; then
  log "openclaw.service activo"
else
  warn "openclaw.service NO activo — journalctl -u openclaw -n 50"
  systemctl status openclaw --no-pager 2>/dev/null || true
  exit 0   # no fatal — el resto del deploy sigue
fi

for i in 1 2 3 4 5; do
  if curl -fsS "http://127.0.0.1:${OPENCLAW_PORT}/healthz" >/dev/null 2>&1 \
     || curl -fsS "http://127.0.0.1:${OPENCLAW_PORT}/" >/dev/null 2>&1; then
    log "OpenClaw responde en :${OPENCLAW_PORT}"
    exit 0
  fi
  sleep 2
done
warn "OpenClaw no respondió HTTP en 10s — verifica manualmente"
exit 0
