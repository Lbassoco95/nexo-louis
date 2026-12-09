# Pendientes de Donna

Desde la PWA, Telegram o un DM de Slack de un usuario en `SLACK_ALLOWED_USERS` (si está vacío, no hay acceso al registro desde Slack):

- `Pendiente: revisar contratos | proyecto: Vizum | vence: 2027-01-15`
- `Seguimiento: confirmar respuesta con Fernando | revisar: 2027-01-12`
- `Mis pendientes`, `¿qué vence esta semana?`, `¿de dónde salió #12?`
- `Actualiza #12: estado: bloqueado | revisar: 2027-01-13`, `cierra #12` o `reabre #12`.
- `Delega #12 a nombre-del-agente`: encola ese registro en Kawiil. En Slack, usa un DM desde una cuenta incluida en `SLACK_ALLOWED_USERS`. `Estado #12` muestra el trabajo asociado y su último estado conocido. Donna avisa cuando termina, falla o se cancela; el resultado no cierra por sí solo el pendiente. Un envío incierto no se reintenta: contrástalo primero con el tablero de Kawiil.
- `Anota esta funcionalidad: exportar el tablero` y `backlog`: registrar una idea no abre un issue ni ejecuta trabajo.

El registro local cita el origen y distingue alta, actualización y última confirmación registrada. Un checkbox importado sin fecha se muestra sin fecha de origen; el texto del journal no se considera una tarea vigente. El scheduler avisa al alcanzar la fecha de revisión/vencimiento o tras siete días sin cambios. No envía el mismo aviso dos veces durante la operación normal; el aviso no sustituye la revisión. No reactiva el briefing matutino.

En `/opt/louis/.env`, `DONNA_NOTIFY_CHANNELS=telegram,app` (predeterminado) mantiene Telegram con copia a la app; también puedes elegir `app` o `telegram`. Si existe `/opt/openclaw/state/telegram_off` (o `telegram_off` en `PUSH_STATE_DIR`), **los avisos de pendientes y resultados de Kawiil solo van a la app**, incluso sin teléfonos suscritos: se guardan en la bandeja antes de intentar Web Push. La bandera no requiere reiniciar el scheduler y este ajuste no cambia los recordatorios ni los avisos de los timers legales.

## Actualizar Hetzner

1. Respalda `/opt/openclaw/spaces/general/AGENDA.md` y `/opt/openclaw/state/donna-tasks.sqlite3` si ya existe. Trata ambos como datos privados. Mantén la lista de usuarios autorizados de Slack restringida al personal que puede consultar la agenda.
2. En `/opt/louis/.env`, configura `KAWIIL_API_TOKEN` (secreto nuevo de al menos 32 caracteres, igual en Donna y el servidor de agentes), `KAWIIL_DISPATCH_TOKEN` (secreto separado) y `KAWIIL_ORCHESTRATOR_USER_ID` (UUID del usuario autorizado en Kawiil). La URL predeterminada es `http://127.0.0.1:8000`. Si Claude devuelve 401, rota `ANTHROPIC_API_KEY`; actualiza cualquier copia que la sobrescriba en `/opt/openclaw/.env` además de la configuración que genera `openclaw.env`. No pegues claves en el chat.
3. Despliega la versión desde `/opt/louis` con `sudo bash deploy.sh --skip-bootstrap`. El despliegue actualiza el contenedor y los servicios; no vuelve a sembrar el briefing ni vuelve a habilitar el bridge de Telegram si ya estaba deshabilitado en una instalación existente.
4. Importa una vez desde la agenda original, **como el usuario systemd** (sustituye `polo` si el servicio usa otro usuario). No renombres el archivo antes de importar, para conservar las referencias `AGENDA.md:<línea>`:

   ```sh
   sudo -u polo /usr/bin/python3 /opt/openclaw/scripts/donna_tasks.py \
     --db /opt/openclaw/state/donna-tasks.sqlite3 \
     --import-agenda /opt/openclaw/spaces/general/AGENDA.md
   ```

   La importación no escribe en Markdown. Repetirla con la misma agenda no duplica filas; no es una sincronización bidireccional. Usa el registro para nuevas tareas. Los checkboxes previos quedan en la agenda y la PWA puede seguir cerrándolos.
5. Confirma `Mis pendientes` y el origen de un ID importado. Comprueba el acceso de lectura a Kawiil antes de probar un despacho con un agente autorizado.
