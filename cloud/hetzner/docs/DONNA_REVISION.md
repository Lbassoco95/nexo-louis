# Revisión de Donna — arquitectura y experiencia

- Commit: `f8b429dc85baa26053c803404cdba420507fb668` (working tree limpio al momento de la revisión)
- Alcance: código en `cloud/hetzner/` + smoke HTTP a `https://donna.kawiil.mx`
- Deployment en vivo: app `/app` responde 200; `/v1/app/ping` exige auth (401 esperado)
- No es Agent SDK (`@grok/agent-sdk`): es el stack propio Louis/Donna (gateway + `louis_core` + bridges)

## Summary

Donna ya es un asistente ejecutivo potente (≈122 tools, app PWA, push, M365, Patio, Cerebro, legal, memoria, scheduler), pero **la experiencia aún no se siente como Jarvis**. La causa más clara del fallo de idioma ES→ZH es que **la transcripción está fijada a español en tres capas** (mic de la app, Whisper de Telegram/Slack y el system prompt). No hay preferencia de idioma, ni salida por voz (TTS), ni escucha continua. El monolito `louis_core.py` (~10 400 líneas) concentra demasiado juicio y superficie, lo que dificulta iterar hacia una presencia “siempre útil”.

## Hallazgo crítico: idioma / transcripción

| Capa | Dónde | Comportamiento actual | Efecto |
| --- | --- | --- | --- |
| Mic app (Web Speech) | `services/app/index.html` ~368 | `rec.lang = 'es-MX'` fijo; `continuous = false` | Hablar chino se fuerza a reconocedor español → basura o español forzado |
| Whisper Telegram | `services/telegram-bridge.py` ~319-320 | `whisper-cli … -l es` | Audio chino se interpreta como español |
| Whisper Slack | `services/slack-bridge.py` ~146 | `"-l","es"` | Igual |
| Prompt del modelo | `services/louis_core.py` ~615 | «Español mexicano profesional» | Aun con buena transcripción, Donna responde en español salvo instrucción puntual |
| Preferencia persistente | — | No existe | No hay “modo chino” ni idioma de sesión |

Conclusión: **no es un fallo aleatorio de Whisper**; el pipeline está diseñado solo para español. Un cambio de idioma pedido en chat no llega a STT.

### Fix recomendado (cuando se autorice código)

1. Preferencia `idioma_stt` / `idioma_respuesta` en estado de usuario (app + `ctx`/archivo en `/opt/openclaw/state/`).
2. App: selector o comando «habla chino» → `rec.lang = 'zh-CN'` (o auto-detect del teclado).
3. Bridges: pasar `-l zh` / `auto` a Whisper (o detectar idioma del audio).
4. Prompt: regla «responde en el idioma activo de la conversación; default ES-MX».
5. Eval/smoke: audio corto ES y ZH + asserts de idioma en transcript y respuesta.

## Brecha vs “Jarvis para todo”

| Capacidad Jarvis-like | Hoy en Donna | Brecha |
| --- | --- | --- |
| Entrada por voz | Sí (app mic + notas Telegram/Slack) | Idioma fijo ES; sin hands-free continuo |
| Salida por voz | No (solo texto + push) | Sin TTS; no “te habla” |
| Proactividad | Scheduler: briefing, steward 07:00, Slack, intradía | Existe, pero canal/experiencia aún híbrida Telegram↔app |
| Orquestación multi-app | M365, Slack, Dropbox, browser, vaults, Patio, Central | Fuerte en tools; falta ritmo conversacional corto y confirmaciones UX |
| Memoria viva | AGENDA + archivos + destilación 23:00 | Buena base; riesgo de inventario vs acción |
| Presencia siempre-on | Hetzner 24/7 + PWA | No wake word / no escucha ambiental |
| Confianza / veracidad | Guards Kawiil Central, artefactos con pie de evidencia | Bien encaminado |
| Extensibilidad | 122 tools + sub-agentes + self-edit | Demasiada superficie en un solo archivo |

## Findings

| # | Severity | Area | Where | Finding | Fix |
| --- | --- | --- | --- | --- | --- |
| 1 | High | Idioma / STT | `app/index.html:368` | Mic forzado a `es-MX` | Preferencia + `zh-CN` / auto |
| 2 | High | Idioma / STT | `telegram-bridge.py:320`, `slack-bridge.py:146` | Whisper `-l es` fijo | `-l` configurable o `auto` |
| 3 | High | Idioma / LLM | `louis_core.py:615` | Prompt fuerza español mexicano | Idioma de sesión dinámico |
| 4 | Medium | Jarvis UX | app + bridges | Sin TTS de respuesta | Web Speech Synthesis o API TTS en app |
| 5 | Medium | Jarvis UX | `app/index.html:368` | `continuous=false` | Modo manos libres opcional |
| 6 | Medium | Arquitectura | `louis_core.py` (~10399 líneas) | Monolito: tools+prompt+routing | Extraer tools/prompts; tests por dominio |
| 7 | Medium | Evals | `tests/` | No hay eval de idioma ni de “modo Jarvis” de voz | Casos ES/ZH + smoke voz |
| 8 | Low | Naming | docs/README | Mezcla Louis/Donna/dominios | Unificar docs hacia Donna |
| 9 | Low | Live | `cerebro.kawiil-central.mx` | Root 404 en smoke (puede ser esperado) | Verificar connector Cowork pendiente del reporte jun-2026 |

## Qué sí funciona (no romper)

- App en `donna.kawiil.mx/app` viva (200).
- Auth por sesión, push, Hoy, entregables, artefactos.
- Integraciones profundas (M365, Patio, legal SJF/DOF, Cerebro tools, Kawiil Central con guards de veracidad).
- Proactividad vía `scheduler.py` (briefing, steward, digest Slack, recordatorios).
- Script `verificar-donna.sh` + batería de unit tests en varios módulos.

## Roadmap sugerido (prioridad de experiencia)

### P0 — Idioma multilingüe (desbloquea el dolor reportado)
Preferencia de idioma + STT app + Whisper bridges + prompt dinámico + smoke ES/ZH.

### P1 — Capa “Jarvis de bolsillo” en la app
- TTS de respuestas (al menos en chat).
- Modo escucha continua con botón hold-to-talk mejorado.
- Confirmaciones cortas (“listo / lo agendo / lo mando”) sin paredes de texto.
- Unificar que push + chat sean el canal canónico (Telegram como fallback).

### P2 — Orquestación perceptible
- Flujos “hazlo” end-to-end con barra de progreso (ya hay SSE; usarlo para tools).
- Menos tools visibles al modelo por turno (routing por intención) para bajar latencia y errores.
- Evals de los 5 flujos diarios de Polo (agenda, correo, Patio, Slack, dictado).

### P3 — Presencia
- Wake / shortcut iOS / widget más rico.
- Perfiles de contexto (oficina / viaje / chino con proveedores).

## Checks run

| Check | Resultado |
| --- | --- |
| Inventario `cloud/hetzner/services` | Gateway, core, bridges, scheduler, app, legal timers |
| Conteo tools en `TOOLS_DEFINITION` | 122 nombres |
| `curl https://donna.kawiil.mx/app/` | 200 HTML app |
| `curl https://donna.kawiil.mx/v1/app/ping` | 401 unauthorized (esperado sin sesión) |
| `curl https://louis.kawiil.mx/` | sin respuesta / ERR en este entorno |
| `curl https://cerebro.kawiil-central.mx/` | 404 |
| Ejecución live de Whisper / cambio idioma en dispositivo | **No corrido** (sin audio de Polo ni SSH al VPS en esta sesión) |
| `agent-sdk validate/info` | N/A — no es proyecto Agent SDK |

## Después de este informe

P0 parcial implementado (rama `cursor/donna-stt-multilang-fb80`):
- Whisper Telegram/Slack con `-l auto` + etiqueta de idioma
- Prompt: español principal + traducir/resumir contenido extranjero
- App: mic default `es-MX` + selector en Ajustes para revisión multilingüe

Siguiente: TTS/hands-free (P1) y deploy en Hetzner.
