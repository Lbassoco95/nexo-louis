"""Archivos que Donna entrega EN EL CHAT (tarjeta con ver/descargar) en lugar de «enviarlos por Telegram»: cola por respuesta, almacén, vista previa,
conversación guardada y aviso cuando Donna afirma haber adjuntado algo que no se adjuntó."""
import json, os, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
SERVICES = os.path.join(os.path.dirname(__file__), "..", "services")
sys.path.insert(0, SERVICES)
TMP = Path(tempfile.mkdtemp())
os.environ.update(PUSH_STATE_DIR=str(TMP / "st"), OPENCLAW_GATEWAY_TOKEN="master-x", OPENCLAW_HOME=str(TMP / "oc"), OPENCLAW_SPACES=str(TMP / "sp"), MEDIA_MIN_FREE_GB="0")
import app_media, app_chats
import openclaw_gateway as g
core = g.core


def vaciar_cola():
    core.get_pending_files()


class Cola(unittest.TestCase):
    def setUp(self):
        vaciar_cola()
        core._FILE_TLS.owner = None

    def tearDown(self):
        core._FILE_TLS.owner = None
        vaciar_cola()

    def test_cada_respuesta_recoge_solo_sus_archivos(self):
        core._FILE_TLS.owner = "r1"
        core._queue_file(b"AAA", "a.pdf")
        core._FILE_TLS.owner = "r2"
        core._queue_file(b"BBB", "b.pdf")
        self.assertEqual([f[1] for f in core.get_pending_files(owner="r1")], ["a.pdf"])
        self.assertEqual([f[1] for f in core.get_pending_files(owner="r1")], [])                 # ya se entregó
        self.assertEqual([f[1] for f in core.get_pending_files(owner="r2")], ["b.pdf"])          # el de la otra respuesta seguía ahí

    def test_pedir_otra_vez_el_mismo_archivo_si_se_entrega(self):
        core._FILE_TLS.owner = "r1"
        core._queue_file(b"AAA", "a.pdf")
        core._queue_file(b"AAA", "a.pdf")                                                         # duplicado en la misma entrega: una sola vez
        self.assertEqual(len(core.get_pending_files(owner="r1")), 1)
        core._FILE_TLS.owner = "r3"
        core._queue_file(b"AAA", "a.pdf")                                                         # días después lo vuelve a pedir: sí se entrega
        self.assertEqual(len(core.get_pending_files(owner="r3")), 1)

    def test_telegram_sigue_recogiendo_todo(self):
        core._queue_file(b"X1", "x.pdf")
        core._FILE_TLS.owner = "r1"
        core._queue_file(b"X2", "y.pdf")
        self.assertEqual(sorted(f[1] for f in core.get_pending_files()), ["x.pdf", "y.pdf"])

    def test_ninguna_herramienta_ni_instruccion_dice_que_manda_por_telegram(self):
        src = open(os.path.join(SERVICES, "louis_core.py")).read()
        for frase in ("SE LO MANDA a Polo por Telegram", "se lo MANDA a Polo por Telegram", "se lo manda a Polo por Telegram", "enviándolo por Telegram"):
            self.assertNotIn(frase, src)


class Almacen(unittest.TestCase):
    def test_registrar_y_leer_un_archivo_entregado(self):
        m = app_media.register_bytes(b"%PDF-1.4 hola", "Contrato.pdf", user="polo")
        self.assertEqual((m["nombre"], m["mime"], m["estado"], m["tamano"]), ("Contrato.pdf", "application/pdf", "listo", 13))
        fp, meta = app_media.file_path(m["id"])
        self.assertEqual(fp.read_bytes(), b"%PDF-1.4 hola")
        with self.assertRaises(ValueError):
            app_media.register_bytes(b"", "vacio.txt")

    def test_la_conversacion_guarda_y_limpia_los_archivos(self):
        m = app_media.register_bytes(b"hola", "nota.txt", user="polo")
        f = {"id": m["id"], "nombre": "nota.txt", "tamano": 4, "tipo": "documento", "mime": "text/plain"}
        app_chats.guardar("polo", "c0123456789", [{"r": "u", "t": "mándame la nota"}, {"r": "a", "t": "Aquí está", "f": [f, {"id": "../../etc/passwd", "nombre": "x"}, "basura"]}])
        d = app_chats.obtener("polo", "c0123456789")
        self.assertEqual([x["id"] for x in d["msgs"][1]["f"]], [m["id"]])                          # un id inventado o raro se descarta
        app_chats.agregar_respuesta("polo", "c0123456789", "Otra respuesta", "sonnet", [f])
        self.assertEqual(app_chats.obtener("polo", "c0123456789")["msgs"][-1]["f"][0]["nombre"], "nota.txt")


class Respuesta(unittest.TestCase):
    """_chat_worker con un modelo simulado: lo que las herramientas encolan llega a la respuesta; lo que el modelo afirma sin haberlo entregado se avisa."""
    def setUp(self):
        vaciar_cola()
        self._orig = (core.call_llm, core.load_anthropic_key, core.load_system_prompt, getattr(core, "_dropbox_download_bytes", None))
        core.load_anthropic_key = lambda: "k"
        core.load_system_prompt = lambda channel="api": ""
        core._dropbox_download_bytes = lambda path: (b"contenido del contrato", None)

    def tearDown(self):
        core.call_llm, core.load_anthropic_key, core.load_system_prompt, core._dropbox_download_bytes = self._orig
        vaciar_cola()

    def correr(self, rid, llm):
        core.call_llm = llm
        g._CHAT_SLOTS.acquire()
        g._RESULTS[rid] = {"rid": rid, "t0": 0, "done": False, "client_gone": False}
        g._chat_worker(rid, "mándame el contrato", [], registrar=False, user="polo")
        return g._RESULTS.pop(rid)

    def test_el_archivo_de_dropbox_llega_como_tarjeta(self):
        def llm(*a, **k):
            return core._dropbox_enviar("/Contratos/CPS-VIZUM-LIMPIO.docx") + " Listo.", "sonnet"
        r = self.correr("rid-ok-0001", llm)
        self.assertIsNone(r["error"])
        self.assertEqual([a["nombre"] for a in r["archivos"]], ["CPS-VIZUM-LIMPIO.docx"])
        self.assertNotIn("Telegram", r["text"])
        self.assertNotIn("NO se adjuntó", r["text"])
        fp, _m = app_media.file_path(r["archivos"][0]["id"])
        self.assertEqual(fp.read_bytes(), b"contenido del contrato")                              # el archivo real, descargable

    def test_decir_adjunto_sin_adjuntar_se_avisa(self):
        r = self.correr("rid-mal-0001", lambda *a, **k: ("✅ Contrato enviado. 📎 Contrato_3sep2026_FINAL.pdf — revísalo.", "haiku"))
        self.assertEqual(r["archivos"], [])
        self.assertIn("NO se adjuntó ningún archivo", r["text"])
        r2 = self.correr("rid-mal-0002", lambda *a, **k: ("Enviado por Telegram — CPS.docx", "haiku"))
        self.assertIn("NO se adjuntó ningún archivo", r2["text"])

    def test_una_respuesta_normal_no_se_toca(self):
        r = self.correr("rid-nor-0001", lambda *a, **k: ("La versión más reciente es del 3 de septiembre.", "sonnet"))
        self.assertEqual((r["text"], r["archivos"]), ("La versión más reciente es del 3 de septiembre.", []))

    def test_los_archivos_de_otra_respuesta_no_se_mezclan(self):
        core._FILE_TLS.owner = "otra-resp"
        core._queue_file(b"de otra conversacion", "otra.pdf")
        core._FILE_TLS.owner = None
        r = self.correr("rid-mix-0001", lambda *a, **k: ("Hecho", "sonnet"))
        self.assertEqual(r["archivos"], [])
        self.assertEqual([f[1] for f in core.get_pending_files(owner="otra-resp")], ["otra.pdf"])

    def test_si_falla_no_queda_nada_en_memoria(self):
        def llm(*a, **k):
            core._dropbox_enviar("/x/y.docx")
            raise RuntimeError("se cayó el modelo")
        r = self.correr("rid-err-0001", llm)
        self.assertTrue(r["error"])
        self.assertEqual(core.get_pending_files(owner="rid-err-0001"), [])


class PorHttp(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), g.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()

    def get(self, path):
        return urllib.request.urlopen(urllib.request.Request(self.base + path, headers={"Authorization": "Bearer master-x"}))

    def test_ver_y_descargar(self):
        pdf = app_media.register_bytes(b"%PDF-1.4 hola", "c.pdf", user="polo")
        txt = app_media.register_bytes("línea uno\nlínea dos".encode(), "n.txt", user="polo")
        html = app_media.register_bytes(b"<h1>DOF</h1><script>alert(1)</script>", "d.html", user="polo")
        self.assertEqual(json.loads(self.get("/v1/app/media/%s/preview" % pdf["id"]).read())["modo"], "pdf")
        p = json.loads(self.get("/v1/app/media/%s/preview" % txt["id"]).read())
        self.assertEqual((p["modo"], p["texto"]), ("texto", "línea uno\nlínea dos"))
        h = json.loads(self.get("/v1/app/media/%s/preview" % html["id"]).read())
        self.assertEqual(h["modo"], "html")                                                       # la pantalla lo muestra en un marco SIN scripts (sandbox)
        r = self.get("/v1/app/media/%s/file" % pdf["id"])
        self.assertEqual((r.read(), r.headers["Content-Type"]), (b"%PDF-1.4 hola", "application/pdf"))
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/v1/app/media/m0000000000/preview")
        self.assertEqual(e.exception.code, 404)


class VisoresDeDocumentos(unittest.TestCase):
    """Word, Excel y PowerPoint se dibujan en la pantalla con librerías que viajan dentro de la app (sin internet ni instalar nada en el servidor)."""
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), g.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()

    def get(self, path, auth=True):
        h = {"Authorization": "Bearer master-x"} if auth else {}
        return urllib.request.urlopen(urllib.request.Request(self.base + path, headers=h))

    def test_cada_tipo_tiene_su_visor(self):
        esperado = {"c.docx": "docx", "h.xlsx": "xlsx", "m.xlsm": "xlsx", "p.pptx": "pptx", "d.csv": "csv", "n.md": "md", "v.pdf": "pdf", "f.png": "imagen"}
        for nombre, modo in esperado.items():
            m = app_media.register_bytes(b"x" * 20, nombre, user="polo")
            self.assertEqual(json.loads(self.get("/v1/app/media/%s/preview" % m["id"]).read())["modo"], modo, nombre)

    def test_las_librerias_de_los_visores_se_sirven_desde_la_app_sin_sesion(self):
        html = open(os.path.join(SERVICES, "app", "index.html")).read()
        nombres = set(re.findall(r"'(vendor-[A-Za-z0-9.\-]+\.js)'", html))
        self.assertGreaterEqual(len(nombres), 4)                                                   # jszip, docx-preview, xlsx, pptx-preview
        for n in nombres:
            self.assertTrue(os.path.exists(os.path.join(SERVICES, "app", n)), n + " no está en la carpeta de la app")
            r = self.get("/app/" + n, auth=False)                                                  # es código público: no lleva datos
            self.assertIn("javascript", r.headers["Content-Type"])
            self.assertIn("immutable", r.headers["Cache-Control"])
            self.assertGreater(len(r.read()), 50000)
        for malo in ("/app/vendor-.js/../../etc/passwd", "/app/vendor-x.html", "/app/vendor-no-existe.js"):
            with self.assertRaises(urllib.error.HTTPError):
                self.get(malo, auth=False)


import re


def docx_bytes(*parrafos) -> bytes:
    """Un .docx mínimo pero real (zip con word/document.xml) para probar la lectura de texto sin depender de python-docx."""
    import io, zipfile
    cuerpo = "".join("<w:p><w:r><w:t>%s</w:t></w:r></w:p>" % p for p in parrafos)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml", '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s</w:body></w:document>' % cuerpo)
    return b.getvalue()


CONTRATO = docx_bytes("CLÁUSULA TERCERA. La comisión será un monto fijo mensual.", "CLÁUSULA QUINTA. La comisión se pacta por cada transacción.")


class Orquestacion(unittest.TestCase):
    """Donna es el canal y el seguimiento: lee el documento, se lo entrega COMPLETO a un agente especializado (sin copiarlo ella) y puede crear agentes."""
    def setUp(self):
        self._dl = core._dropbox_download_bytes
        core._dropbox_download_bytes = lambda path: (CONTRATO, None) if "LIMPIO" in path else (None, "ERROR descargando '%s': not_found" % path)

    def tearDown(self):
        core._dropbox_download_bytes = self._dl

    def test_donna_puede_leer_un_word_de_dropbox(self):
        t = core.execute_tool("dropbox_leer", {"path": "/Contratos/CPS-LIMPIO.docx"})
        self.assertIn("monto fijo mensual", t)
        self.assertIn("por cada transacción", t)
        self.assertIn("CPS-LIMPIO.docx", t)
        t2 = core.execute_tool("dropbox_leer", {"path": "/Contratos/CPS-LIMPIO.docx", "desde": 60, "limite": 1000})
        self.assertIn("mostrando 60", t2)
        self.assertTrue(core.execute_tool("dropbox_leer", {"path": "/no/existe.docx"}).startswith("ERROR"))

    def test_el_servidor_entrega_el_texto_completo_al_agente(self):
        visto = {}
        orig = (core._invocar_agente, core._entregable_registrar, core._encolar_notificacion)
        core._invocar_agente = lambda nombre, tarea, contexto="", *a, **k: visto.update(nombre=nombre, tarea=tarea, contexto=contexto) or "[%s respondió]\nRevisión lista" % nombre
        core._entregable_registrar = lambda *a, **k: "OK"
        core._encolar_notificacion = lambda *a, **k: None
        try:
            core.execute_tool("encargar_a_agente", {"agente": "kawiil-amatl", "tarea": "Homologa la comisión por transacción", "cliente": "",
                                                     "contexto": "Polo pidió homologar la comisión.", "documentos": ["/Contratos/CPS-LIMPIO.docx"]})
            self.assertIn("=== DOCUMENTO: CPS-LIMPIO.docx", visto["contexto"])
            self.assertIn("monto fijo mensual", visto["contexto"])                                  # el texto viaja entero: el modelo no tuvo que copiarlo
            self.assertIn("Polo pidió homologar", visto["contexto"])
            visto.clear()
            core.execute_tool("invocar_agente", {"nombre": "kawiil-amatl", "tarea": "Revisa", "documentos": ["/Contratos/CPS-LIMPIO.docx", "/no/existe.docx"]})
            self.assertIn("por cada transacción", visto["contexto"])
            self.assertIn("no pude descargarlo", visto["contexto"])                                 # un documento que falla se avisa al agente, no se calla
        finally:
            core._invocar_agente, core._entregable_registrar, core._encolar_notificacion = orig

    def test_un_adjunto_de_la_app_tambien_se_puede_dar_a_un_agente(self):
        m = app_media.register_bytes(CONTRATO, "Contrato.docx", user="polo")
        self.assertGreater(app_media.indexar_texto(m["id"]), 50)
        self.assertIn("monto fijo mensual", core._texto_documentos([m["id"]]))
        self.assertEqual(core._texto_documentos([]), "")

    def test_lo_que_se_entrega_al_chat_queda_leible(self):
        core._FILE_TLS.owner = "rid-lee-0001"
        try:
            core._queue_file(CONTRATO, "CPS.docx")
        finally:
            core._FILE_TLS.owner = None
        a = g._entregar_archivos("rid-lee-0001", "polo")[0]
        self.assertIn("por cada transacción", app_media.leer_texto(a["id"], 0, 5000))             # adjuntos_leer funciona sobre lo que ella entregó

    def test_crear_un_agente_queda_registrado_con_quien_cuando_y_para_que(self):
        dest = TMP / "agentes-prueba"
        viejo = core.AGENTS_DIR
        core.AGENTS_DIR = dest / "agents"
        try:
            r = core.execute_tool("crear_agente", {"nombre": "revisor-contratos", "especialidad": "Revisa contratos", "prompt": "Eres revisor de contratos.", "motivo": "Polo pidió revisar el contrato CPS"})
            self.assertTrue(r.startswith("OK"))
            self.assertIn("DILE a Polo", r)
            linea = json.loads(open(dest / "agentes-creados.jsonl").read().splitlines()[0])
            self.assertEqual((linea["agente"], linea["creado_por"], linea["motivo"]), ("revisor-contratos", "donna", "Polo pidió revisar el contrato CPS"))
            self.assertTrue((dest / "agents" / "revisor-contratos.md").exists())
        finally:
            core.AGENTS_DIR = viejo

    def test_las_instrucciones_de_donna_dicen_que_delegue(self):
        src = open(os.path.join(SERVICES, "louis_core.py")).read()
        for frase in ("LOS AGENTES HACEN EL TRABAJO ESPECIALIZADO", "`documentos`", "kawiil_central_clientes", "dropbox_leer"):
            self.assertIn(frase, src)
        nombres = {t["name"] for t in core.TOOLS} if hasattr(core, "TOOLS") else set()
        if nombres:
            self.assertIn("dropbox_leer", nombres)

    def test_la_respuesta_del_agente_tiene_espacio_para_un_documento_largo(self):
        src = open(os.path.join(SERVICES, "louis_core.py")).read()
        self.assertIn('"max_tokens": 6000 if len(user_msg) > 8000 else 2048', src)


MENSAJE_CON_ADJUNTOS = (
    "de Mati a Dazon ya se envió a Peter, la envió Carmen el lunes, se mandaron estos tres documentos, ayúdame a guardarlos y crear el prospecto en Patio\n"
    "📎 Presentacion_Yoltik_Dazon_ES-ZH_2026-11-03_2.pdf\n📎 Contrato_Marco_Yoltik_JUOSHUI_2026-11-03_FINAL.docx"
    "\n\n[ADJUNTO m0123456789 «Contrato_Marco_Yoltik_JUOSHUI_2026-11-03_FINAL.docx» (documento)]\nCONTRATO MARCO ... se revisó la última versión de la propuesta"
    "\n\n[ADJUNTO m9876543210 «Presentacion_Yoltik_Dazon_ES-ZH_2026-11-03_2.pdf» (documento)]\ntexto de la presentación")


class DetectoresAutomaticos(unittest.TestCase):
    """Los atajos automáticos (revisión de entregable, agente, memoria…) solo miran lo que Polo ESCRIBIÓ, no el texto que la app pega de sus adjuntos."""
    def test_el_nombre_de_un_adjunto_ya_no_dispara_la_revision_de_un_entregable(self):
        self.assertTrue(core._REV_TITULO.search(MENSAJE_CON_ADJUNTOS))                              # la causa del fallo: el «nombre.docx» del adjunto parecía el título de un entregable
        solo = core._texto_de_polo(MENSAJE_CON_ADJUNTOS)
        self.assertNotIn("[ADJUNTO", solo)
        self.assertIn("se mandaron estos tres documentos", solo)                                    # lo que Polo escribió se conserva (incluidas las líneas 📎 de la app)
        self.assertIn("📎 Presentacion_Yoltik_Dazon", solo)
        self.assertIsNone(core._REV_TITULO.search(solo))
        self.assertIsNone(core.try_deterministic_revision(solo))

    def test_tambien_se_quita_el_contexto_de_un_tablero(self):
        t = "¿cómo vamos?\n\n---\nCONTEXTO: Polo tiene abierto el TABLERO «Estado Yoltik» (id a0123456789)\n..."
        self.assertEqual(core._texto_de_polo(t), "¿cómo vamos?")

    def test_el_enrutador_recibe_solo_el_texto_de_polo(self):
        visto = []
        orig = {n: getattr(core, n) for n in ("try_deterministic_reminder", "try_deterministic_memory_write", "try_deterministic_agenda_query", "try_deterministic_evidencia",
                                               "try_deterministic_revision", "try_deterministic_agente", "is_first_conversation_today")}
        nada = lambda m, *a, **k: visto.append(m) or None
        try:
            core.is_first_conversation_today = lambda *a, **k: False
            for n in ("try_deterministic_reminder", "try_deterministic_memory_write", "try_deterministic_agenda_query", "try_deterministic_evidencia", "try_deterministic_agente"):
                setattr(core, n, nada)
            core.try_deterministic_revision = lambda m, *a, **k: visto.append(m) or "REVISION"      # corta el flujo aquí: ya vimos lo que recibieron los anteriores
            r = core._call_llm_impl("k", "", [], MENSAJE_CON_ADJUNTOS)
        finally:
            for n, f in orig.items():
                setattr(core, n, f)
        self.assertEqual(r[1], "revision-directa")
        self.assertGreaterEqual(len(visto), 5)
        self.assertTrue(all("[ADJUNTO" not in v for v in visto), visto)


class CorregirMemoria(unittest.TestCase):
    """Cuando Polo corrige un dato, se REEMPLAZA lo equivocado (con respaldo y registro); no se apila otra línea que contradiga la vieja."""
    def setUp(self):
        self.viejo = core.SPACE
        core.SPACE = TMP / "memoria-prueba"
        core.SPACE.mkdir(exist_ok=True)
        (core.SPACE / "PROJECTS.md").write_text("# Proyectos\n- Constitución cooperativa: la lleva Kuali A.C., firma de bases pendiente.\n- Ikán reforma XII: 20 %.\n")

    def tearDown(self):
        core.SPACE = self.viejo

    def test_reemplaza_lo_equivocado_y_no_deja_la_contradiccion(self):
        r = core.execute_tool("memoria_corregir", {"filename": "PROJECTS.md", "buscar": "la lleva Kuali A.C.", "reemplazar": "la lleva Kawiil", "motivo": "Polo: la lleva Kawiil, no Kuali"})
        self.assertTrue(r.startswith("OK corregido"))
        self.assertIn("Antes: la lleva Kuali A.C.", r)
        self.assertIn("Ahora: la lleva Kawiil", r)
        txt = (core.SPACE / "PROJECTS.md").read_text()
        self.assertIn("la lleva Kawiil, firma de bases pendiente", txt)
        self.assertNotIn("Kuali", txt)                                                              # no queda la versión vieja contradiciendo a la nueva
        respaldo = next(core.SPACE.glob("PROJECTS.md.bak-*"))
        self.assertIn("Kuali A.C.", respaldo.read_text())                                           # el original se puede recuperar
        reg = json.loads((core.SPACE / "correcciones-memoria.jsonl").read_text().splitlines()[0])
        self.assertEqual((reg["archivo"], reg["antes"], reg["despues"]), ("PROJECTS.md", "la lleva Kuali A.C.", "la lleva Kawiil"))

    def test_no_adivina_si_el_texto_no_es_exacto_o_no_es_unico(self):
        (core.SPACE / "PROJECTS.md").write_text("- uno: la lleva Kuali\n- dos: la lleva Kuali\n")
        self.assertIn("2 veces", core.execute_tool("memoria_corregir", {"filename": "PROJECTS.md", "buscar": "la lleva Kuali", "reemplazar": "la lleva Kawiil"}))
        self.assertIn("No encontré", core.execute_tool("memoria_corregir", {"filename": "PROJECTS.md", "buscar": "texto que no está en el archivo", "reemplazar": "x"}))
        self.assertTrue(core.execute_tool("memoria_corregir", {"filename": "PROJECTS.md", "buscar": "ab", "reemplazar": "x"}).startswith("ERROR"))
        self.assertEqual((core.SPACE / "PROJECTS.md").read_text(), "- uno: la lleva Kuali\n- dos: la lleva Kuali\n")  # nada cambió

    def test_no_sale_de_la_carpeta_de_memoria(self):
        (TMP / "secreto.txt").write_text("no tocar")
        self.assertTrue(core.execute_tool("memoria_corregir", {"filename": "../secreto.txt", "buscar": "no tocar", "reemplazar": "x"}).startswith("ERROR"))
        self.assertEqual((TMP / "secreto.txt").read_text(), "no tocar")

    def test_se_puede_borrar_una_linea_equivocada(self):
        r = core.execute_tool("memoria_corregir", {"filename": "PROJECTS.md", "buscar": "- Ikán reforma XII: 20 %.\n", "reemplazar": ""})
        self.assertIn("(borrado)", r)
        self.assertNotIn("Ikán", (core.SPACE / "PROJECTS.md").read_text())

    def test_las_instrucciones_piden_corregir_con_fidelidad_y_no_prometer_lo_imposible(self):
        src = open(os.path.join(SERVICES, "louis_core.py")).read()
        for frase in ("CUANDO POLO TE CORRIGE UN DATO", "si dijo «la lleva Kawiil», pon Kawiil", "LO QUE NO PUEDES HACER", "NO puedes enviar mensajes de Slack", "NO puedes crear prospectos"):
            self.assertIn(frase, src)


class AdjuntosEnElChat(unittest.TestCase):
    """Una foto recién subida tarda unos segundos en leerse: el servidor espera. Y el aviso de «no se adjuntó nada» no sale por mencionar Telegram."""
    def test_se_espera_a_que_termine_de_leerse_la_foto(self):
        m = app_media.register_bytes(b"\x89PNG fake", "IMG_3791.png", user="polo")
        app_media._update(m["id"], estado="procesando")
        def termina():
            time.sleep(1.5)
            app_media._update(m["id"], estado="listo", texto_chars=20)
            (app_media._dir(m["id"]) / "text.txt").write_text("Captura de Telegram: recordatorio de SJF y tesis, 7:00 am")
        threading.Thread(target=termina, daemon=True).start()
        t0 = time.time()
        app_media.esperar_listos([m["id"]], timeout=10, paso=0.2)
        self.assertLess(time.time() - t0, 6)                                                        # esperó lo que tardó, no los 10 s completos
        ctx = app_media.contexto_para_chat([m["id"]])
        self.assertIn("recordatorio de SJF y tesis", ctx)                                           # Donna recibe lo que dice la imagen, no «todavía se procesa»
        self.assertNotIn("todavía se está procesando", ctx)

    def test_si_tarda_demasiado_no_se_queda_colgado(self):
        m = app_media.register_bytes(b"x" * 20, "audio.m4a", user="polo")
        app_media._update(m["id"], estado="procesando")
        t0 = time.time()
        app_media.esperar_listos([m["id"]], timeout=1.0, paso=0.2)
        self.assertLess(time.time() - t0, 3)
        self.assertIn("todavía se está procesando", app_media.contexto_para_chat([m["id"]]))        # entonces sí se le dice a Donna que aún no está lista

    def test_mencionar_telegram_no_dispara_el_aviso_de_archivo_no_adjuntado(self):
        for t in ("✅ Briefing matutino cancelado. A partir de mañana no llega nada automático por Telegram.",
                  "El mensaje que te llegó por Telegram venía del scheduler del briefing."):
            self.assertIsNone(g._AFIRMA_ENVIO.search(t), t)
        for t in ("Enviado por Telegram — CPS.docx", "📎 Contrato_FINAL.pdf", "Ya te lo mandé por Telegram"):
            self.assertTrue(g._AFIRMA_ENVIO.search(t), t)


if __name__ == "__main__":
    unittest.main()
