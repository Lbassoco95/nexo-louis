import datetime as dt
import importlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))

import donna_tasks as d
import louis_core as core


NOW = datetime(2026, 12, 8, 18, tzinfo=timezone.utc)
ASK = "Que onda, qué sabes de los pendientes que traemos o contexto tienes de lo que tenemos"
EXECUTE_TOOL = core.execute_tool
BUILD_APP_HOY = core.build_app_hoy


@pytest.fixture
def tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "SPACE", tmp_path)
    monkeypatch.setattr(core, "STATE_DIR", tmp_path)
    monkeypatch.setattr(core, "_mark_last_route", lambda _route: None)
    registry = d.Registry(tmp_path / "donna-tasks.sqlite3", clock=lambda: NOW)
    monkeypatch.setattr(core, "_donna_registry", lambda: registry)
    return registry


def test_import_preserves_original_and_does_not_promote_journal(tasks, tmp_path):
    agenda = tmp_path / "AGENDA.md"
    original = ("# Agenda\n- [ ] Revisar contrato · [capturado 2026-11-03]\n"
                "- [ ] Revisar expediente · [visto 2026-12-08]\n- [x] Enviar carta\n"
                "- Nota sin checkbox\n")
    agenda.write_text(original)
    (tmp_path / "JOURNAL.md").write_text("- [ ] Hallazgo histórico")
    assert tasks.import_agenda(agenda) == 3
    assert tasks.import_agenda(agenda) == 0
    dated, undated, closed = tasks.list(include_closed=True)
    assert dated["source"] == "AGENDA.md:2 (al importar)"
    assert dated["source_date"] == "2026-11-03"
    assert undated["source_date"] is None
    assert dated["status"] == "por verificar" and dated["verified_at"] is None
    assert closed["status"] == "hecho"
    assert agenda.read_text() == original


def test_chat_lists_only_registry_and_explains_provenance_without_models(tasks, tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Se llamó al modelo para una consulta determinística")

    monkeypatch.setattr(core, "call_deepseek", unexpected)
    monkeypatch.setattr(core, "call_claude", unexpected)
    (tmp_path / "JOURNAL.md").write_text("Reporte de hallazgos — Gonzalo")

    def say(message, history=None):
        return core.call_llm("", "", history or [], message, tmp_path / "app-history.jsonl")[0]

    assert "#1" in say("Pendiente: revisar contratos | proyecto: Vizum | vence: 2026-12-10")
    assert "#1" in say("Pendiente: revisar contratos | proyecto: Vizum")
    assert "#2" in say("Seguimiento: confirmar con Fernando | revisar: 2026-12-09")
    assert "#3" in say("Anota esta funcionalidad: exportar tablero")
    listing = say(ASK)
    assert "revisar contratos" in listing and "confirmar con Fernando" in listing
    assert "Gonzalo" not in listing and "exportar tablero" not in listing
    assert "exportar tablero" in say("backlog") and "revisar contratos" not in say("backlog")
    assert "no hay registros" in say("¿Qué tengo hoy?")
    assert "revisar contratos" in say("¿Qué vence esta semana?")
    origin = say("¿De dónde salió #1?")
    assert "origen: chat de Donna (app)" in origin and "2026-12-08" in origin
    assert "último cambio:" in origin and "verificación:" in origin
    clarification = say("No entiendo de dónde traes la información ni si está actualizada", [
        {"role": "user", "content": ASK},
        {"role": "assistant", "content": "Reporte de hallazgos — Gonzalo"},
    ])
    assert "No puedo atribuir" in clarification and "Gonzalo" not in clarification
    assert "bloqueado" in say("Actualiza #1: estado: bloqueado")
    assert "hecho" in say("cierra #1")
    assert "revisar contratos" not in say("mis pendientes")
    assert "abierto" in say("reabre #1")


def test_pwa_legacy_close_hook_updates_record_and_checkbox(tasks, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "execute_tool", EXECUTE_TOOL)
    agenda = tmp_path / "AGENDA.md"
    agenda.write_text("- [ ] Revisar contratos\n- [ ] Validar expediente manual\n")
    tasks.import_agenda(agenda)
    assert core.execute_tool("completar_pendiente", {"texto": "Revisar contratos"}).startswith("OK")
    assert tasks.get(1)["status"] == "hecho"
    assert agenda.read_text().startswith("- [x] Revisar contratos")
    task_id, _ = tasks.add("Verificar respuesta", "seguimiento", "chat")
    assert core.execute_tool("completar_pendiente", {"texto": f"#{task_id}"}).startswith("OK")
    assert tasks.get(task_id)["status"] == "hecho"


def test_pwa_checkbox_uses_exact_visible_text_without_fuzzy_registry_match(tasks, tmp_path):
    agenda = tmp_path / "AGENDA.md"
    agenda.write_text("- [ ] **Urgente** cerrar cliente norte\n")
    tasks.import_agenda(agenda)
    with agenda.open("a") as file:
        file.write("- [ ] **Urgente** cerrar cliente sur\n")
    label = BUILD_APP_HOY()["urgentes"][1]["texto"]
    assert core.close_app_agenda_item(label) == "OK cerré: Urgente cerrar cliente sur"
    assert agenda.read_text().splitlines() == [
        "- [ ] **Urgente** cerrar cliente norte", "- [x] **Urgente** cerrar cliente sur",
    ]
    assert tasks.get(1)["status"] == "por verificar"
    assert core.close_app_agenda_item("Urgente cerrar cliente norte")
    assert tasks.get(1)["status"] == "hecho"


def test_pwa_can_close_open_checkbox_with_multiple_spaces(tasks, tmp_path):
    agenda = tmp_path / "AGENDA.md"
    agenda.write_text("- [  ] Urgente revisar oficio\n")
    assert tasks.import_agenda(agenda) == 1
    label = BUILD_APP_HOY()["urgentes"][0]["texto"]
    assert core.close_app_agenda_item(label) == "OK cerré: Urgente revisar oficio"
    assert agenda.read_text() == "- [x] Urgente revisar oficio\n"
    assert tasks.get(1)["status"] == "hecho"


@pytest.mark.parametrize("second_date", ["2026-12-01", "2026-12-02"])
def test_steward_archives_only_selected_checkbox_with_duplicate_title(tasks, tmp_path, monkeypatch, second_date):
    agenda = tmp_path / "AGENDA.md"
    first = "- [ ] Confirmar oficio · [capturado 2026-12-01]"
    second = f"- [ ] Confirmar oficio · [capturado {second_date}]"
    agenda.write_text(f"{first}\n{second}\n")
    tasks.import_agenda(agenda)
    _generate_steward_proposal(monkeypatch)
    assert "Archivé 1" in core.aplicar_cierres_steward("2")
    assert agenda.read_text() == f"{first}\n"
    assert tasks.get(1)["status"] == "por verificar"
    assert tasks.get(2)["status"] == "hecho"
    assert "Archivé 1" in core.aplicar_cierres_steward("1")
    assert tasks.get(1)["status"] == "hecho"


@pytest.mark.parametrize("mark", [" ", "  "])
def test_steward_duplicate_keeps_its_proposal_number_after_first_closes_by_id(tasks, tmp_path, monkeypatch, mark):
    agenda = tmp_path / "AGENDA.md"
    line = f"- [{mark}] Confirmar oficio · [capturado 2026-12-01]"
    agenda.write_text(f"{line}\n{line}\n")
    tasks.import_agenda(agenda)
    _generate_steward_proposal(monkeypatch)
    core.call_llm("", "", [], "cierra #1")
    assert "ya no están" in core.aplicar_cierres_steward("1")
    assert tasks.get(2)["status"] == "por verificar"
    assert "Archivé 1" in core.aplicar_cierres_steward("2")
    assert agenda.read_text() == "- [x] Confirmar oficio · [capturado 2026-12-01]\n"
    assert tasks.get(2)["status"] == "hecho"


def test_steward_occurrences_include_duplicates_closed_before_proposal(tasks, tmp_path, monkeypatch):
    agenda = tmp_path / "AGENDA.md"
    agenda.write_text("- [x] Confirmar oficio\n- [ ] Confirmar oficio\n")
    tasks.import_agenda(agenda)
    _generate_steward_proposal(monkeypatch)
    assert "Archivé 1" in core.aplicar_cierres_steward("1")
    assert agenda.read_text() == "- [x] Confirmar oficio\n"
    assert tasks.get(2)["status"] == "hecho"


def _generate_steward_proposal(monkeypatch):
    monkeypatch.setattr(core, "call_haiku", lambda *_args, **_kwargs: "{}")
    state = {}
    monkeypatch.setattr(core, "_steward_load_state", lambda: state)
    monkeypatch.setattr(core, "_steward_save_state", lambda value: state.update(value))
    core.run_agenda_steward(force=True)


def test_steward_refuses_ambiguous_duplicate_after_closed_line_is_renamed(tasks, tmp_path, monkeypatch):
    agenda = tmp_path / "AGENDA.md"
    agenda.write_text("- [ ] Confirmar informe · [capturado 2026-12-01]\n" * 3)
    tasks.import_agenda(agenda)
    _generate_steward_proposal(monkeypatch)
    core.call_llm("", "", [], "cierra #1")
    core.call_llm("", "", [], "actualiza #1: título: Informe renombrado")
    before = agenda.read_text()
    assert "vuelve a generar" in core.aplicar_cierres_steward("2")
    assert agenda.read_text() == before
    assert [tasks.get(i)["status"] for i in (2, 3)] == ["por verificar", "por verificar"]


@pytest.mark.parametrize("text,title", [
    ("Pendiente: generar PDF", "generar PDF"),
    ("Seguimiento: preparar informe", "preparar informe"),
])
def test_telegram_task_command_beats_document_flow(tasks, tmp_path, monkeypatch, text, title):
    bridge = importlib.import_module("telegram-bridge")
    monkeypatch.setattr(bridge, "HISTORY_FILE", tmp_path / "telegram-history.jsonl")
    monkeypatch.setattr(bridge, "telegram_send_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(bridge, "_promete_documento", lambda _response: True)
    monkeypatch.setattr(core, "generar_documento_directo",
                        lambda *_args: pytest.fail("un título no es una solicitud de documento"))
    assert core.needs_doc_sonnet(text)
    bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert tasks.get(1)["title"] == title


def test_telegram_pdf_is_not_inferred_as_provenance_after_list(tasks, tmp_path, monkeypatch):
    bridge = importlib.import_module("telegram-bridge")
    history_file = tmp_path / "telegram-history.jsonl"
    monkeypatch.setattr(bridge, "HISTORY_FILE", history_file)
    monkeypatch.setattr(bridge, "telegram_send_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    core.append_history(history_file, "user", "Mis pendientes")
    core.append_history(history_file, "assistant", "Todo en orden.")
    documents = []
    monkeypatch.setattr(core, "generar_documento_directo",
                        lambda _key, _prompt, _history, msg: (documents.append(msg) or "Listo", "doc"))
    text = "Genera un PDF de dónde viene el agua"
    bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert documents == [text]


@pytest.mark.parametrize("verb", ["salió", "viene"])
def test_telegram_provenance_wins_over_document_keywords(tasks, tmp_path, monkeypatch, verb):
    bridge = importlib.import_module("telegram-bridge")
    history_file = tmp_path / "telegram-history.jsonl"
    monkeypatch.setattr(bridge, "HISTORY_FILE", history_file)
    replies = []
    monkeypatch.setattr(bridge, "telegram_send_message", lambda _token, _chat, text, **_: replies.append(text))
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(core, "generar_documento_directo", lambda *_: pytest.fail("era una consulta de origen"))
    tasks.add("Preparar el informe", "pendiente", "chat de prueba")
    core.append_history(history_file, "user", "Mis pendientes")
    text = f"¿De dónde {verb} lo de preparar el informe?"
    assert core.needs_doc_sonnet(text)
    bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert "chat de prueba" in replies[-1]


@pytest.mark.parametrize("cited_item", [
    '"hazme un PDF del contrato"',
    "lo de hazme un PDF del contrato",
    '"Contrato. Hazme un PDF"',
    "«Contrato? Hazme un PDF»",
    "“Contrato? Hazme un PDF”",
])
def test_telegram_provenance_does_not_execute_cited_document_instruction(tasks, tmp_path, monkeypatch, cited_item):
    bridge = importlib.import_module("telegram-bridge")
    monkeypatch.setattr(bridge, "HISTORY_FILE", tmp_path / "telegram-history.jsonl")
    replies = []
    monkeypatch.setattr(bridge, "telegram_send_message", lambda _token, _chat, text, **_: replies.append(text))
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(core, "generar_documento_directo", lambda *_: pytest.fail("la orden era parte del título"))
    tasks.add(cited_item.removeprefix("lo de ").strip('"«»“”'), "pendiente", "chat de prueba")
    text = f"¿De dónde salió {cited_item}?"
    bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert len(replies) == 1
    assert "chat de prueba" in replies[0]


def test_split_document_request_after_question_with_quoted_punctuation():
    question = '¿De dónde salió "Contrato? Hazme un PDF"?'
    assert core.split_donna_provenance_document(f"{question} Y prepara el informe") == (question, "prepara el informe")


def test_split_document_request_on_new_line_without_question_mark():
    question = "¿De dónde salió #1"
    assert core.split_donna_provenance_document(f"{question}\nHazme un PDF") == (question, "Hazme un PDF")


@pytest.mark.parametrize("cited_item", ["O'Reilly", "'Contrato de O'Reilly? Hazme un PDF'"])
def test_split_document_request_preserves_apostrophe_in_title(cited_item):
    question = f"¿De dónde salió {cited_item}?"
    assert core.split_donna_provenance_document(f"{question} Genera un documento") == (question, "Genera un documento")


@pytest.mark.parametrize("request_text", ["Hazme un PDF", "Genera un documento", "Prepara el informe"])
@pytest.mark.parametrize("by_id", [True, False])
def test_telegram_answers_provenance_and_generates_explicit_document(tasks, tmp_path, monkeypatch, request_text, by_id):
    bridge = importlib.import_module("telegram-bridge")
    history_file = tmp_path / "telegram-history.jsonl"
    monkeypatch.setattr(bridge, "HISTORY_FILE", history_file)
    replies = []
    monkeypatch.setattr(bridge, "telegram_send_message", lambda _token, _chat, text, **_: replies.append(text))
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    task_id, _ = tasks.add("Preparar el informe", "pendiente", "chat de prueba")
    core.append_history(history_file, "user", "Mis pendientes")
    question = f"¿De dónde salió #{task_id}?" if by_id else "¿De dónde salió lo de preparar el informe?"

    def generate(_key, _prompt, history, msg, *, provenance_report):
        assert msg == request_text
        assert history[-2]["content"] == question
        assert "chat de prueba" in history[-1]["content"]
        assert "chat de prueba" in provenance_report
        return "Documento listo", "doc"

    monkeypatch.setattr(core, "generar_documento_directo", generate)
    text = f"{question} {request_text}"
    bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert len(replies) == 2
    assert "chat de prueba" in replies[0]
    assert replies[1] == "Documento listo"


def test_provenance_matches_registry_title_and_not_an_older_listing(tasks):
    task_id, _ = tasks.add("Revisar el contrato", "pendiente", "chat de prueba")
    tasks.add("Preparar el informe", "pendiente", "otro chat")
    answer, route = core.call_llm("", "", [], '¿De dónde salió lo de "REVISAR EL CONTRATO"?')
    assert route == "pendientes"
    assert f"#{task_id}" in answer and "chat de prueba" in answer
    assert "Preparar el informe" not in answer
    listing = {"role": "user", "content": "Mis pendientes"}
    assert core.is_donna_task_command("¿De dónde salió eso?", [listing])
    assert not core.is_donna_task_command("¿De dónde salió eso?", [listing, {"role": "user", "content": "Otra cosa"}])


@pytest.mark.parametrize("reference,index", [
    ("el primero", 0), ("el segundo", 1), ("el tercero", 2), ("el último", 3), ("el 2", 1), ("número 3", 2),
])
def test_provenance_resolves_ordinal_to_displayed_listing(tasks, reference, index):
    last, _ = tasks.add("Entregar informe", "pendiente", "origen final")
    first, _ = tasks.add("Llamar a Paula", "pendiente", "origen uno", due="2026-12-09")
    second, _ = tasks.add("Revisar contrato", "pendiente", "origen dos", due="2026-12-10")
    third, _ = tasks.add("Confirmar reunión", "pendiente", "origen tres", due="2026-12-11")
    listing, _ = core.call_llm("", "", [], "Mis pendientes")
    history = [{"role": "user", "content": "Mis pendientes"}, {"role": "assistant", "content": listing}]
    tasks.update(first, status="hecho")
    answer, route = core.call_llm("", "", history, f"¿De dónde salió {reference}?")
    assert route == "pendientes"
    assert answer.startswith(f"#{[first, second, third, last][index]} · ")
    assert "origen:" in answer


def test_provenance_asks_for_id_when_ordinal_cannot_be_resolved(tasks):
    tasks.add("Revisar contrato", "pendiente", "chat de prueba")
    listing, _ = core.call_llm("", "", [], "Mis pendientes")
    history = [{"role": "user", "content": "Mis pendientes"}, {"role": "assistant", "content": listing}]
    answer, route = core.call_llm("", "", history, "¿De dónde salió número 3?")
    assert route == "pendientes"
    assert "Dime su #ID" in answer
    assert not core.is_donna_task_command("¿De dónde salió el primero?", [])
    assert not core.is_donna_task_command("¿De dónde salió el último?", history[:1])


def test_ordinal_uses_listing_refreshed_by_provenance_clarification(tasks):
    old, _ = tasks.add("Pendiente original", "pendiente", "origen anterior")
    new, _ = tasks.add("Siguiente pendiente", "pendiente", "origen nuevo")
    listing, _ = core.call_llm("", "", [], "Mis pendientes")
    history = [{"role": "user", "content": "Mis pendientes"}, {"role": "assistant", "content": listing}]
    tasks.update(old, status="hecho")
    question = "¿De dónde salió eso?"
    clarification, _ = core.call_llm("", "", history, question)
    history += [{"role": "user", "content": question}, {"role": "assistant", "content": clarification}]
    answer, route = core.call_llm("", "", history, "¿De dónde salió el primero?")
    assert route == "pendientes"
    assert answer.startswith(f"#{new} · ")
    assert "origen nuevo" in answer


def test_telegram_ordinal_after_agents_listing_does_not_use_older_tasks(tasks, tmp_path, monkeypatch):
    bridge = importlib.import_module("telegram-bridge")
    history_file = tmp_path / "telegram-history.jsonl"
    monkeypatch.setattr(bridge, "HISTORY_FILE", history_file)
    monkeypatch.setattr(core, "AGENTS_DIR", tmp_path)
    (tmp_path / "legal-prueba.md").touch()
    tasks.add("Revisar contrato", "pendiente", "registro privado")
    replies = []
    monkeypatch.setattr(bridge, "telegram_send_message", lambda _token, _chat, text, **_kw: replies.append(text))
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(core, "call_deepseek", lambda *_args: "Respuesta por el flujo normal.")
    monkeypatch.setattr(core, "call_claude", lambda *_args, **_kw: "Respuesta por el flujo normal.")
    for text in ("Mis pendientes", "lista agentes", "¿De dónde viene el primero?"):
        bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert "Revisar contrato" in replies[0]
    assert "*Agentes OpenClaw*" in replies[1]
    assert replies[2] == "Respuesta por el flujo normal."


def test_telegram_unrelated_provenance_with_pdf_uses_document_flow(tasks, tmp_path, monkeypatch):
    bridge = importlib.import_module("telegram-bridge")
    history_file = tmp_path / "telegram-history.jsonl"
    monkeypatch.setattr(bridge, "HISTORY_FILE", history_file)
    core.append_history(history_file, "user", "Mis pendientes")
    tasks.add("Revisar el contrato", "pendiente", "chat privado")
    monkeypatch.setattr(bridge, "telegram_send_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(core, "call_llm", lambda *_args, **_kwargs: pytest.fail("no era una consulta del registro"))
    documents = []
    question = "¿De dónde salió esta cifra en Excel?"
    request = "Envíame un PDF con la explicación"

    def generate(_key, _prompt, history, msg, *, provenance_question):
        assert history[-1] == {"role": "user", "content": question}
        assert provenance_question == question
        documents.append((msg, core._doc_tipo_de_mensaje(msg)))
        return "Listo", "doc"

    monkeypatch.setattr(core, "generar_documento_directo", generate)
    text = f"{question} {request}"
    assert not core.is_donna_task_command(text, [])
    bridge.process_update({"message": {"chat": {"id": 1}, "text": text}}, "mock-token", "1", "", "")
    assert documents == [(request, "pdf")]


@pytest.mark.parametrize("reference", ["title", "id", "ordinal", "unresolved"])
def test_telegram_legal_topic_generates_provenance_only_for_resolved_tasks(tasks, tmp_path, monkeypatch, reference):
    bridge = importlib.import_module("telegram-bridge")
    history_file = tmp_path / "telegram-history.jsonl"
    monkeypatch.setattr(bridge, "HISTORY_FILE", history_file)
    replies = []
    monkeypatch.setattr(bridge, "telegram_send_message", lambda _token, _chat, text, **_kw: replies.append(text))
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(core, "http_post_json", lambda *_a, **_kw: pytest.fail("no debe llamar a Claude"))
    title = "el pendiente del amparo"
    task_id, _ = tasks.add(title, "pendiente", "acta de prueba")
    listing, _ = core.call_llm("", "", [], "Mis pendientes")
    core.append_history(history_file, "user", "Mis pendientes")
    core.append_history(history_file, "assistant", listing)
    cited = {
        "title": title,
        "id": f"#{task_id} (amparo en Excel)",
        "ordinal": "el primero",
        "unresolved": "el análisis del amparo en Excel",
    }[reference]
    question = f"¿De dónde salió {cited}?"
    request = "Hazme un PDF"
    documents = []
    legal_calls = []

    def legal(**kwargs):
        legal_calls.append(kwargs)
        assert question in kwargs["pregunta"]
        assert request in kwargs["pregunta"]
        return "# Amparo\n" + "Análisis legal. " * 30

    def render(kind, heading, body, *_args):
        documents.append((kind, heading, body))
        return "OK"

    monkeypatch.setattr(core, "_consejo_experto_legal", legal)
    monkeypatch.setattr(core, "_generar_documento_tool", render)
    message = {"chat": {"id": 1}, "text": f"{question} {request}"}
    bridge.process_update({"message": message}, "mock-token", "1", "", "")
    [(kind, heading, body)] = documents
    assert kind == "pdf"
    if reference == "unresolved":
        assert len(legal_calls) == 1
        assert heading == "Amparo"
    else:
        assert not legal_calls
        assert heading == "Procedencia de pendientes"
        assert f"## Registro #{task_id}" in body
        assert f"- título: {title}" in body
        assert f"origen: acta de prueba ({tasks.get(task_id)['source_date']})" in body
        assert "acta de prueba" in replies[0]


def test_provenance_reports_generated_in_same_minute_do_not_overwrite(tmp_path, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(dt, "datetime", FixedDatetime)
    monkeypatch.setattr(core, "GENERATED_DIR", tmp_path)
    monkeypatch.setattr(core, "_generar_pdf", lambda _title, body, _agent: body.encode())
    queued = []
    monkeypatch.setattr(core, "_queue_file", lambda data, name, _cap: queued.append((name, data)))

    for report in ("#1 · Primer pendiente", "#2 · Segundo pendiente", "#1 · Primer pendiente"):
        _, route = core.generar_documento_directo("", "", [], "Hazme un PDF", provenance_report=report)
        assert route == "doc-pdf"

    assert len({name for name, _ in queued}) == 3
    assert {path.name: path.read_bytes() for path in tmp_path.glob("*/*.pdf")} == dict(queued)


def test_telegram_provenance_powerpoint_uses_one_bullet_per_field(tasks, tmp_path, monkeypatch):
    bridge = importlib.import_module("telegram-bridge")
    monkeypatch.setattr(bridge, "HISTORY_FILE", tmp_path / "telegram-history.jsonl")
    monkeypatch.setattr(bridge, "telegram_send_message", lambda *_args, **_kw: None)
    monkeypatch.setattr(core, "get_pending_files", lambda: [])
    monkeypatch.setattr(core, "GENERATED_DIR", tmp_path)
    presentations = []

    def render(_title, body):
        presentations.append(body)
        return b"pptx"

    monkeypatch.setattr(core, "_generar_pptx", render)
    monkeypatch.setattr(core, "_queue_file", lambda *_args: None)
    title = "Revisar el expediente del amparo y confirmar el plazo de entrega con el área jurídica"
    task_id, _ = tasks.add(title, "pendiente", "acta de la reunión", project="Amparo",
                           due="2026-12-21", review="2026-12-14")
    assert len(d.describe(tasks.get(task_id))) > 180
    message = {"chat": {"id": 1}, "text": f"¿De dónde salió #{task_id}? Hazme un documento en PowerPoint"}
    bridge.process_update({"message": message}, "mock-token", "1", "", "")

    [body] = presentations
    stamp = tasks.get(task_id)["source_date"]
    assert body.splitlines() == [
        f"## Registro #{task_id}", f"- título: {title}", "- estado: abierto",
        "- proyecto: Amparo", "- vence: 2026-12-21", "- revisar: 2026-12-14",
        f"- origen: acta de la reunión ({stamp})", f"- alta: {stamp}",
        f"- último cambio: {stamp}", f"- verificación: {stamp}",
    ]


@pytest.mark.parametrize("message", [
    "/haiku dime cómo organizarme",
    "Dame un reporte de avance",
    "/haiku ¿De dónde salió esta cifra?",
])
def test_anthropic_401_falls_back_without_raw_error(tasks, monkeypatch, message):
    def rejected(*args, **kwargs):
        error = HTTPError(core.ANTHROPIC_API_BASE, 401, "Unauthorized", {}, None)
        error.body = '{"message":"invalid x-api-key","request_id":"private"}'
        raise error

    def fallback(prompt, history, _message):
        assert "No tienes herramientas" in prompt
        assert not history
        return "Puedo darte orientación general."

    monkeypatch.setattr(core, "http_post_json", rejected)
    monkeypatch.setattr(core, "call_deepseek", fallback)
    text, route = core.call_llm("fake-key", "private memory", [], message)
    assert route == "deepseek-auth-fallback"
    assert text.startswith(core.ANTHROPIC_AUTH_NOTICE)
    assert "orientación general" in text
    assert "invalid x-api-key" not in text and "private" not in text


def test_anthropic_401_uses_registry_instead_of_guessing_sources(tasks, monkeypatch):
    tasks.add("Revisar contratos", "pendiente", "chat")
    monkeypatch.setattr(core, "http_post_json", lambda *_a, **_kw: pytest.fail("sin clave no se llama a Claude"))
    text, route = core.call_llm("", "", [], "/haiku ¿De dónde salió el reporte de la agenda?")
    assert route == "pendientes-fallback"
    assert text.startswith(core.ANTHROPIC_AUTH_NOTICE)
    assert "Revisar contratos" in text and "origen: chat" in text


def test_scheduler_nudges_dedupe_and_retry_delivery(tasks, monkeypatch):
    import louis_push
    import scheduler

    monkeypatch.delenv("DONNA_NOTIFY_CHANNELS", raising=False)
    monkeypatch.setattr(louis_push, "TELEGRAM_OFF_FLAG", tasks.path.parent / "telegram_off")
    stale, _ = tasks.add("Revisar expediente anterior", "pendiente", "chat")
    tasks.clock = lambda: NOW + timedelta(days=8)
    fresh, _ = tasks.add("Pedir respuesta", "seguimiento", "chat", review="2026-12-16", due="2026-12-16")
    tasks.add("Idea no ejecutable", "funcionalidad", "chat", due="2026-12-16")
    monkeypatch.setattr(core, "_donna_kawiil", lambda: d.Kawiil("http://example.invalid", "", "", ""))
    sent = []
    monkeypatch.setattr(scheduler, "send_telegram", lambda text, **_: sent.append(text) or len(sent) != 1)
    scheduler.tick_donna(tasks.clock())
    assert len(sent) == 1
    scheduler.tick_donna(tasks.clock())
    assert len(sent) == 4 and sent[0] == sent[1]
    assert any("Sin cambios" in text and f"#{stale}" in text for text in sent)
    assert {text.splitlines()[0] for text in sent if f"#{fresh}" in text} == {
        "📋 Seguimiento previsto para 2026-12-16", "📋 Vencimiento 2026-12-16",
    }
    registry_reopened = d.Registry(tasks.path, clock=tasks.clock)
    monkeypatch.setattr(core, "_donna_registry", lambda: registry_reopened)
    scheduler.tick_donna(tasks.clock())
    assert len(sent) == 4 and tasks.get(stale)["status"] == "abierto"


@pytest.mark.parametrize("configured,muted,telegram,app", [
    (None, False, True, True),
    ("app", False, False, True),
    ("telegram", False, True, False),
    ("telegram", True, False, True),
    ("telegram,app", True, False, True),
    ("invalid", False, False, True),
])
def test_scheduler_donna_channels_store_notices_without_push_subscriptions(
        tasks, tmp_path, monkeypatch, configured, muted, telegram, app):
    import louis_push
    import scheduler

    if configured is None:
        monkeypatch.delenv("DONNA_NOTIFY_CHANNELS", raising=False)
    else:
        monkeypatch.setenv("DONNA_NOTIFY_CHANNELS", configured)
    monkeypatch.setattr(louis_push, "STATE_DIR", tmp_path)
    for key, name in {
        "INBOX_FILE": "notifs.json", "INBOX_LOCK_FILE": "notifs.lock",
        "SUBS_FILE": "push_subs.json", "TELEGRAM_OFF_FLAG": "telegram_off",
    }.items():
        monkeypatch.setattr(louis_push, key, tmp_path / name)
    if muted:
        louis_push.TELEGRAM_OFF_FLAG.touch()
        assert not louis_push.telegram_muted()
    monkeypatch.setattr(louis_push, "notify_async", louis_push.notify)
    monkeypatch.setattr(louis_push, "_send_one", lambda *_a, **_kw: pytest.fail("no hay suscriptores"))
    monkeypatch.setattr(core, "_donna_kawiil", lambda: d.Kawiil("http://example.invalid", "", "", ""))
    monkeypatch.setattr(core, "load_env_file", lambda _: {"TELEGRAM_BOT_TOKEN": "mock", "TELEGRAM_CHAT_ID": "mock"})
    sent = []
    monkeypatch.setattr(core, "http_post_json", lambda _url, *, body, **_kw: sent.append(body["text"]))
    tasks.add("Revisar expediente", "pendiente", "chat", due=NOW.date().isoformat())
    done, _ = tasks.add("Trabajo delegado", "pendiente", "chat")
    tasks.dispatched(done, str(uuid4()))
    tasks.record_poll(done, state="completed", result="Archivo listo")

    scheduler.tick_donna(NOW)
    scheduler.tick_donna(NOW)

    assert len(sent) == (2 if telegram else 0)
    inbox = louis_push.inbox_list()
    assert len(inbox) == (2 if app else 0)
    if app:
        assert {notice["title"] for notice in inbox} == {
            "📋 Vencimiento 2026-12-08", "📋 Terminó el trabajo del agente",
        }
        assert any("Archivo listo" in notice["body"] for notice in inbox)


class MockResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def test_dispatch_and_poll_use_separate_tokens_and_keep_local_open(tasks, monkeypatch):
    user, agent, job = (str(uuid4()) for _ in range(3))
    client = d.Kawiil("http://example.invalid", "read", "send", user)
    monkeypatch.setattr(core, "_donna_kawiil", lambda: client)
    task_id, _ = tasks.add("Revisar contrato", "pendiente", "chat", project="Vizum")
    calls = []

    def open_request(request, timeout):
        path = request.selector
        headers = dict(request.header_items())
        calls.append((request.get_method(), path))
        if request.get_method() == "GET":
            assert headers["Authorization"] == "Bearer read"
            assert "X-kawiil-dispatch-token" not in headers
            if path == "/api/agents":
                return MockResponse({"agents": [{"id": agent, "name": "amatl", "status": "idle"}]})
            assert path == f"/api/tasks/{job}"
            return MockResponse({"id": job, "status": "completed", "result_summary": "Contrato revisado"})
        assert path == "/api/tasks/dispatch"
        assert headers["X-kawiil-dispatch-token"] == "send" and "Authorization" not in headers
        body = json.loads(request.data)
        assert body["user_id"] == user and body["agent_id"] == agent
        assert body["input_context"] == {"donna_task_id": task_id, "project": "Vizum"}
        return MockResponse({"task_id": job})

    monkeypatch.setattr(client.opener, "open", open_request)
    blocked, _ = core.call_llm("", "", [], f"Delega #{task_id} a amatl", donna_allowed=False)
    assert "cuenta autorizada" in blocked and not calls
    answer, _ = core.call_llm("", "", [], f"Delega #{task_id} a amatl")
    assert job in answer
    assert "no lo reenvié" in core.call_llm("", "", [], f"Delega #{task_id} a amatl")[0]
    client.poll(tasks)
    client.poll(tasks)
    assert calls == [("GET", "/api/agents"), ("POST", "/api/tasks/dispatch"), ("GET", f"/api/tasks/{job}")]
    detail = core.call_llm("", "", [], f"Estado #{task_id}")[0]
    assert "Contrato revisado" in detail and job in detail
    assert tasks.get(task_id)["status"] == "en curso"
    [(number, event, message)] = list(tasks.notifications(NOW.date()))
    assert number == task_id and "Terminó" in message
    tasks.mark_notified(number, event)
    assert not list(tasks.notifications(NOW.date()))


@pytest.mark.parametrize("message", ["mis pendientes", "Pendiente: cerrar cliente norte", "Estado #1",
                                    "Actualiza #1: estado: hecho", "cierra todos los sugeridos",
                                    "Resumen de mis pendientes\n\nTranscripción del audio: hola"])
def test_untrusted_slack_cannot_access_registry(tasks, monkeypatch, message):
    def forbidden():
        pytest.fail("el turno no autorizado llegó al registro")

    monkeypatch.setattr(core, "_donna_registry", forbidden)
    answer, _ = core.call_llm("", "", [], message, donna_allowed=False)
    assert answer == core._DONNA_PRIVATE_NOTICE


def test_slack_registry_requires_allowlisted_dm_on_text_and_audio(tasks, tmp_path, monkeypatch):
    events = {}
    app = SimpleNamespace(client=SimpleNamespace(auth_test=lambda: {"user_id": "BOT"}))

    def event(name):
        def register(handler):
            events[name] = handler
            return handler
        return register

    app.event = event
    monkeypatch.setitem(sys.modules, "slack_bolt", SimpleNamespace(App=lambda **_: app))
    monkeypatch.setitem(sys.modules, "slack_bolt.adapter.socket_mode",
                        SimpleNamespace(SocketModeHandler=lambda *_: SimpleNamespace(start=lambda: None)))
    monkeypatch.setattr(core, "log", core.log)
    bridge = importlib.import_module("slack-bridge")
    monkeypatch.setattr(bridge, "PUBLIC_HISTORY", tmp_path / "public.jsonl")
    monkeypatch.setattr(bridge, "PRIVATE_HISTORY", tmp_path / "private.jsonl")
    (tmp_path / "private.jsonl").write_text("private transcript")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "mock-bot")
    monkeypatch.setenv("SLACK_APP_TOKEN", "mock-app")
    monkeypatch.setattr(bridge, "CREDS_SLACK", tmp_path / "no-credentials")
    monkeypatch.setattr(core, "load_chat_anthropic_key", lambda: "")
    monkeypatch.setattr(core, "load_system_prompt", lambda **_: "")
    monkeypatch.setattr(bridge.urllib.request, "urlopen",
                        lambda *_: pytest.fail("Slack transport should not run"))
    tasks.add("Contrato privado", "pendiente", "chat de prueba")
    responses = []

    def send(event_name, user, text="Mis pendientes", **extra):
        events[event_name]({"channel": "C1", "user": user, "text": text,
                            **extra}, lambda **reply: responses.append(reply["text"]), None)

    monkeypatch.delenv("SLACK_ALLOWED_USERS", raising=False)
    bridge.main()
    send("message", "U1", channel_type="im")
    assert responses.pop() == core._DONNA_PRIVATE_NOTICE
    monkeypatch.setenv("SLACK_ALLOWED_USERS", "U1")
    bridge.main()
    send("message", "U2", channel_type="im")
    assert not responses
    send("app_mention", "U1")
    assert responses.pop() == core._DONNA_PRIVATE_NOTICE
    send("message", "U1", channel_type="im", thread_ts="100.0")
    assert "Contrato privado" in responses.pop()

    original = core._call_llm_impl

    def read_history_file(*_args, **_kwargs):
        return EXECUTE_TOOL("read_memory", {"filename": "private.jsonl"}), "mock"

    monkeypatch.setattr(core, "_call_llm_impl", read_history_file)
    send("app_mention", "U1")
    assert responses.pop() == core._DONNA_PRIVATE_NOTICE
    monkeypatch.setattr(core, "_call_llm_impl", original)

    whisper = tmp_path / "whisper-models"
    whisper.mkdir()
    (whisper / "ggml-medium.bin").touch()
    monkeypatch.setattr(bridge, "HOME_OC", tmp_path)
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: str(path) == "/usr/local/bin/whisper-cli" or exists(path))
    monkeypatch.setattr(bridge.urllib.request, "urlopen", lambda *_, **_kwargs: (tmp_path / "audio.ogg").open("rb"))
    (tmp_path / "audio.ogg").touch()

    def run(command, **_):
        if "-of" in command:
            Path(command[command.index("-of") + 1] + ".txt").write_text("Hola")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bridge.subprocess, "run", run)
    files = [{"url_private": "https://example.test/audio", "mimetype": "audio/ogg"}]
    send("app_mention", "U1", text="Resumen de mis pendientes", files=files)
    assert "Contrato privado" not in responses[-1]
    assert core._DONNA_PRIVATE_NOTICE in responses.pop()
    send("message", "U1", text="Resumen de mis pendientes", channel_type="im", files=files)
    assert "Contrato privado" in responses.pop()


def test_deploy_restarts_installed_donna_services(tmp_path):
    deploy = (Path(__file__).resolve().parents[1] / "deploy.sh").read_text()
    helper = deploy[deploy.index("deploy_service()"):deploy.index("require_root()")]
    start = deploy.index("systemctl daemon-reload\n")
    stop = deploy.index("\nfi", deploy.index("# Scheduler —", start)) + len("\nfi")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for unit in ("telegram-bridge", "slack-bridge", "openclaw_gateway", "scheduler"):
        (scripts / (unit + ".py")).touch()
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    (credentials / "slack.env").write_text("SLACK_BOT_TOKEN=xoxb-mock\n")
    shell = (
        'set -eu\nENV_OUT=/dev/null\nEXISTING_OPENCLAW_ENV=true\n'
        'systemctl() { printf "%s\\n" "$*"; }\n'
        'ok() { :; }\nwarn() { :; }\n'
        + helper + deploy[start:stop].replace("/opt/openclaw", str(tmp_path))
    )
    result = subprocess.run(["bash", "-c", shell], text=True, capture_output=True, check=True)
    calls = result.stdout.splitlines()
    for unit in ("telegram-bridge", "slack-bridge", "openclaw-gateway", "scheduler"):
        assert calls.index("daemon-reload") < calls.index(f"is-enabled --quiet {unit}") < calls.index(f"restart {unit}")
        assert f"enable {unit}" not in calls


def test_uncertain_dispatch_never_resends(tasks, monkeypatch):
    client = d.Kawiil("http://example.invalid", "read", "send", str(uuid4()))
    number, _ = tasks.add("Revisar contrato", "pendiente", "chat")
    calls = []

    def api(path, body=None):
        calls.append(path)
        if not body:
            return {"agents": [{"name": "amatl", "id": str(uuid4())}]}
        raise URLError("timeout después de enviar")

    monkeypatch.setattr(client, "_request", api)
    assert "No pude confirmar" in client.dispatch(tasks, number, "amatl")
    assert "no lo reenvié" in client.dispatch(tasks, number, "amatl")
    assert calls == ["/api/agents", "/api/tasks/dispatch"]
