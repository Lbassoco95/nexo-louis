"""Registro local de pendientes de Donna."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import uuid


STATUSES = ("por verificar", "abierto", "en curso", "bloqueado", "hecho", "cancelado")
KINDS = ("pendiente", "seguimiento", "funcionalidad")
FINAL = ("hecho", "cancelado")
REMOTE_FINAL = ("completed", "error", "cancelled")
CHECKBOX = re.compile(r"^\s*-\s*\[(\s*|[xX])\]\s+(.+?)\s*$")
CAPTURE_DATE = re.compile(r"\s+·\s*\[capturado (\d{4}-\d{2}-\d{2})\]")
LEGACY_TAG = re.compile(r"\s+·\s*\[(?:capturado|visto|archivado|auto) \d{4}-\d{2}-\d{2}\]")


def utc_now():
    return datetime.now(timezone.utc)


def stamp(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_day(value):
    return date.fromisoformat(value).isoformat() if value else None


def legacy_title(line):
    return LEGACY_TAG.sub("", line).strip()


class Registry:
    def __init__(self, path, *, clock=utc_now):
        self.path = Path(path)
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                    project TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                    source TEXT NOT NULL, source_date TEXT, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, verified_at TEXT,
                    due TEXT, review TEXT, legacy_key TEXT UNIQUE,
                    dispatch_state TEXT, remote_id TEXT, remote_status TEXT, remote_result TEXT,
                    polled_at TEXT
                );
                CREATE TABLE IF NOT EXISTS notices (
                    task_id INTEGER NOT NULL, event TEXT NOT NULL, sent_at TEXT NOT NULL,
                    PRIMARY KEY (task_id, event)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, title, kind, source, *, project="", due=None, review=None):
        title = " ".join(title.split())
        if not title or len(title) > 500 or kind not in KINDS:
            raise ValueError("Indica un título de hasta 500 caracteres y un tipo válido.")
        due, review = parse_day(due), parse_day(review)
        now = stamp(self.clock())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT id FROM tasks WHERE title = ? COLLATE NOCASE AND kind = ? "
                "AND project = ? COLLATE NOCASE AND status NOT IN (?, ?)",
                (title, kind, project, *FINAL),
            ).fetchone()
            if existing:
                return existing["id"], False
            task_id = db.execute(
                "INSERT INTO tasks (title, kind, source, project, due, review, status, source_date,"
                " created_at, updated_at, verified_at) VALUES (?, ?, ?, ?, ?, ?, 'abierto', ?, ?, ?, ?)",
                (title, kind, source, project, due, review, now, now, now, now),
            ).lastrowid
        return task_id, True

    def import_agenda(self, path):
        """Solo checkboxes de la agenda, nunca notas de Journal/IMPORTANT."""
        path = Path(path)
        lines = path.read_text(encoding="utf-8").splitlines()
        now = stamp(self.clock())
        seen = {}
        imported = 0
        with self.connect() as db:
            for number, line in enumerate(lines, 1):
                match = CHECKBOX.match(line)
                if not match:
                    continue
                mark, body = match.groups()
                title = legacy_title(body)
                if not title:
                    continue
                normalized = " ".join(title.casefold().split())
                seen[normalized] = seen.get(normalized, 0) + 1
                key = hashlib.sha256(f"{seen[normalized]}:{normalized}".encode()).hexdigest()
                captured = CAPTURE_DATE.search(body)
                try:
                    source_date = parse_day(captured.group(1)) if captured else None
                except ValueError:
                    source_date = None
                status = "hecho" if mark.lower() == "x" else "por verificar"
                imported += db.execute(
                    "INSERT OR IGNORE INTO tasks (title, kind, status, source, source_date,"
                    " created_at, updated_at, legacy_key) VALUES (?, 'pendiente', ?, ?, ?, ?, ?, ?)",
                    (title, status, f"{path.name}:{number} (al importar)", source_date, now, now, key),
                ).rowcount
        return imported

    def get(self, task_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list(self, *, features=False, include_closed=False):
        op = "=" if features else "<>"
        closed = "" if include_closed else " AND status NOT IN ('hecho', 'cancelado')"
        with self.connect() as db:
            rows = db.execute(
                f"SELECT * FROM tasks WHERE kind {op} ?{closed} "
                "ORDER BY COALESCE(due, review, '9999-12-31'), id", ("funcionalidad",),
            ).fetchall()
        return [dict(row) for row in rows]

    def update(self, task_id, *, status=None, title=None, project=None, due=None, review=None):
        fields = {}
        if status is not None:
            if status not in STATUSES:
                raise ValueError("Estado válido: " + ", ".join(STATUSES))
            fields["status"] = status
        if title is not None:
            title = " ".join(title.split())
            if not title or len(title) > 500:
                raise ValueError("Indica un título de hasta 500 caracteres.")
            fields["title"] = title
        for name, value in (("due", due), ("review", review), ("project", project)):
            if value is not None:
                fields[name] = value if name == "project" else parse_day(value)
        if not fields:
            return self.get(task_id)
        fields["updated_at"] = stamp(self.clock())
        fields["verified_at"] = fields["updated_at"]
        with self.connect() as db:
            db.execute("UPDATE tasks SET " + ", ".join(f"{name} = ?" for name in fields) + " WHERE id = ?",
                       (*fields.values(), task_id))
        return self.get(task_id)

    def match_title(self, text):
        text = legacy_title(text).casefold()
        tasks = self.list()
        exact = [task for task in tasks if task["title"].casefold() == text]
        if exact:
            return exact
        keys = [key for key in re.findall(r"\w+", text) if len(key) > 3]
        return [task for task in tasks
                if sum(key in task["title"].casefold() for key in keys) >= max(2, (len(keys) + 1) // 2)]

    def begin_dispatch(self, task_id):
        with self.connect() as db:
            return bool(db.execute(
                "UPDATE tasks SET dispatch_state = 'envío iniciado', updated_at = ?"
                " WHERE id = ? AND dispatch_state IS NULL AND status NOT IN (?, ?)",
                (stamp(self.clock()), task_id, *FINAL),
            ).rowcount)

    def dispatched(self, task_id, remote_id):
        with self.connect() as db:
            db.execute(
                "UPDATE tasks SET dispatch_state = 'enviado', remote_id = ?, remote_status = 'dispatched',"
                " updated_at = ?, status = CASE WHEN status IN ('abierto', 'por verificar')"
                " THEN 'en curso' ELSE status END WHERE id = ?",
                (remote_id, stamp(self.clock()), task_id),
            )

    def dispatch_failed(self, task_id, *, rejected):
        state = None if rejected else "resultado de envío incierto"
        with self.connect() as db:
            db.execute("UPDATE tasks SET dispatch_state = ?, updated_at = ? WHERE id = ?",
                       (state, stamp(self.clock()), task_id))

    def awaiting_poll(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM tasks WHERE remote_id IS NOT NULL AND remote_status NOT IN (?, ?, ?)"
                " ORDER BY polled_at, id LIMIT 5", REMOTE_FINAL,
            )]

    def record_poll(self, task_id, *, state=None, result=None):
        now = stamp(self.clock())
        with self.connect() as db:
            db.execute("UPDATE tasks SET polled_at = ? WHERE id = ?", (now, task_id))
            if state:
                db.execute(
                    "UPDATE tasks SET remote_status = ?, remote_result = ?, updated_at = ?"
                    " WHERE id = ? AND (remote_status <> ? OR remote_result IS NOT ?)",
                    (state, result, now, task_id, state, result),
                )

    def notifications(self, today):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM tasks ORDER BY id").fetchall()
            sent = {(row["task_id"], row["event"]) for row in db.execute("SELECT task_id, event FROM notices")}
        stale_before = (today - timedelta(days=7)).isoformat()
        for task in rows:
            number = task["id"]
            messages = {}
            if task["remote_status"] in REMOTE_FINAL:
                messages[f"kawiil:{task['remote_id']}:{task['remote_status']}"] = {
                    "completed": "Terminó el trabajo del agente", "error": "El agente no pudo completar el trabajo",
                    "cancelled": "Se canceló el trabajo del agente",
                }[task["remote_status"]]
            if task["kind"] != "funcionalidad" and task["status"] not in FINAL:
                if task["due"] and task["due"] <= today.isoformat():
                    messages[f"vence:{task['due']}"] = f"Vencimiento {task['due']}"
                if task["review"] and task["review"] <= today.isoformat():
                    messages[f"revisar:{task['review']}"] = f"Seguimiento previsto para {task['review']}"
                if not messages and task["updated_at"][:10] <= stale_before:
                    messages[f"estancado:{task['updated_at']}"] = "Sin cambios en el registro hace 7 días o más"
            for event, label in messages.items():
                if (number, event) not in sent:
                    yield number, event, f"📋 {label}\n{describe(task)}"

    def mark_notified(self, task_id, event):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO notices VALUES (?, ?, ?)", (task_id, event, stamp(self.clock())))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Kawiil:
    def __init__(self, url, api_token, dispatch_token, user_id):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise ValueError("KAWIIL_AGENTS_URL no es válida.")
        self.url = url.rstrip("/")
        self.api_token = api_token
        self.dispatch_token = dispatch_token
        self.user_id = user_id
        self.opener = urllib.request.build_opener(_NoRedirect())

    def _request(self, path, body=None):
        if body is None:
            if not self.api_token:
                raise ValueError("Configura KAWIIL_API_TOKEN para leer los trabajos de Kawiil.")
            request = urllib.request.Request(self.url + path, headers={"Authorization": f"Bearer {self.api_token}"})
        else:
            request = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), headers={
                "Content-Type": "application/json", "X-Kawiil-Dispatch-Token": self.dispatch_token,
            })
        with self.opener.open(request, timeout=4) as response:
            return json.load(response)

    def dispatch(self, registry, task_id, agent_name):
        if not (self.api_token and self.dispatch_token and self.user_id):
            return "Kawiil no está configurado para despachar y consultar trabajos."
        try:
            user_id = str(uuid.UUID(self.user_id))
        except ValueError:
            return "KAWIIL_ORCHESTRATOR_USER_ID debe ser un UUID de Kawiil."
        task = registry.get(task_id)
        if not task or task["status"] in FINAL or task["kind"] == "funcionalidad":
            return "Solo se puede delegar un pendiente o seguimiento abierto."
        if task["dispatch_state"]:
            return f"El registro #{task_id} ya tiene un envío o un intento incierto; no lo reenvié."
        try:
            agents = self._request("/api/agents")["agents"]
            if not isinstance(agents, list) or any(not isinstance(agent, dict) for agent in agents):
                raise ValueError("Lista de agentes inválida")
            matches = [a for a in agents if a.get("status") != "archived"
                       and agent_name.casefold() in {str(a.get(k, "")).casefold() for k in ("id", "name", "display_name")}]
            if len(matches) != 1:
                return "No encontré un agente activo único con ese nombre o ID; no envié nada."
            agent_id = str(uuid.UUID(matches[0]["id"]))
        except (OSError, ValueError, KeyError, TypeError):
            return "No pude consultar los agentes de Kawiil; no envié nada."
        if not registry.begin_dispatch(task_id):
            return f"El registro #{task_id} ya tiene un envío o está cerrado; no lo reenvié."
        try:
            received = self._request("/api/tasks/dispatch", {
                "title": task["title"], "agent_id": agent_id, "user_id": user_id,
                "description": task["title"], "task_type": "manual",
                "input_context": {"donna_task_id": task_id, "project": task["project"]},
            })
            remote_id = str(uuid.UUID(received["task_id"]))
        except urllib.error.HTTPError as exc:
            rejected = exc.code in (400, 401, 403, 404, 422)
            registry.dispatch_failed(task_id, rejected=rejected)
            if rejected:
                return "Kawiil rechazó el despacho. Revisa configuración y agente antes de volver a intentarlo."
            return f"No pude confirmar el envío de #{task_id}. No lo reenviaré automáticamente."
        except (OSError, ValueError, KeyError, TypeError):
            registry.dispatch_failed(task_id, rejected=False)
            return f"No pude confirmar el envío de #{task_id}. No lo reenviaré automáticamente."
        registry.dispatched(task_id, remote_id)
        return f"Delegué #{task_id} a {agent_name}. Trabajo Kawiil: {remote_id}."

    def poll(self, registry):
        if not self.api_token:
            return
        for task in registry.awaiting_poll():
            try:
                received = self._request("/api/tasks/" + urllib.parse.quote(task["remote_id"], safe=""))
                if not isinstance(received, dict) or received.get("id") != task["remote_id"]:
                    raise ValueError("Respuesta de tarea inválida")
                status = received["status"]
                if status not in ("pending", "in_progress", "waiting_approval", *REMOTE_FINAL):
                    raise ValueError("Estado de agente desconocido")
                summary = received.get("result_summary")
                result = " ".join(summary.split())[:500] if status == "completed" and isinstance(summary, str) else None
            except (OSError, ValueError, KeyError, TypeError):
                registry.record_poll(task["id"])
                continue
            registry.record_poll(task["id"], state=status, result=result)


def _provenance_fields(task):
    source_date = task["source_date"] or "sin fecha de origen conocida"
    verified = task["verified_at"] or "sin verificación registrada"
    labels = []
    if task["project"]:
        labels.append(f"proyecto: {task['project']}")
    if task["due"]:
        labels.append(f"vence: {task['due']}")
    if task["review"]:
        labels.append(f"revisar: {task['review']}")
    labels.extend((f"origen: {task['source']} ({source_date})",
                   f"alta: {task['created_at']}", f"último cambio: {task['updated_at']}",
                   f"verificación: {verified}"))
    if task["remote_id"]:
        labels.append(f"Kawiil {task['remote_id']}: {task['remote_status']}")
    elif task["dispatch_state"]:
        labels.append(f"despacho: {task['dispatch_state']}")
    if task["remote_result"]:
        labels.append(task["remote_result"])
    return labels


def describe(task):
    identity = f"#{task['id']} · {task['title']} — {task['status']}"
    return " · ".join([identity, *_provenance_fields(task)])


def provenance_report(tasks):
    sections = []
    for task in tasks:
        fields = [f"título: {task['title']}", f"estado: {task['status']}", *_provenance_fields(task)]
        sections.append("\n".join([f"## Registro #{task['id']}", *(f"- {' '.join(field.split())}" for field in fields)]))
    return "\n\n".join(sections)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--import-agenda", type=Path, required=True)
    args = parser.parse_args()
    print(f"Registros importados: {Registry(args.db).import_agenda(args.import_agenda)}")


if __name__ == "__main__":
    main()
