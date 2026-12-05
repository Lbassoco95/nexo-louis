"""Transcripción Whisper compartida (Telegram / Slack / tests).

Español es el idioma principal de conversación con Polo. Para notas de voz o
audio de terceros en otro idioma usamos `-l auto` y devolvemos el idioma
detectado para que el modelo traduzca/resume al español.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Sequence, Tuple

log = logging.getLogger("whisper_stt")

# Códigos ISO que Whisper suele devolver; el resto se pasa tal cual.
_LANG_NAMES = {
    "es": "español",
    "en": "inglés",
    "zh": "chino",
    "yue": "cantonés",
    "ja": "japonés",
    "ko": "coreano",
    "pt": "portugués",
    "fr": "francés",
    "de": "alemán",
    "it": "italiano",
}

_DETECT_RE = re.compile(
    r"auto-detected language:\s*([a-z]{2,3})(?:\s*\(p\s*=\s*([0-9.]+)\))?",
    re.I,
)


def find_binary(candidates: Sequence[str]) -> Optional[str]:
    for c in candidates:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return None


def parse_detected_language(stderr: str = "", json_path: Optional[Path] = None) -> Optional[str]:
    """Extrae el código de idioma de JSON de whisper-cli o de su stderr."""
    if json_path and json_path.exists():
        try:
            data = json.loads(json_path.read_text())
            lang = (
                (data.get("result") or {}).get("language")
                or data.get("language")
                or (data.get("params") or {}).get("language")
            )
            if isinstance(lang, str) and lang and lang.lower() not in ("auto",):
                return lang.lower().strip()
        except (json.JSONDecodeError, OSError, TypeError):
            pass
    if stderr:
        m = _DETECT_RE.search(stderr)
        if m:
            return m.group(1).lower()
    return None


def lang_label(code: Optional[str]) -> str:
    if not code:
        return "desconocido"
    return _LANG_NAMES.get(code.lower(), code)


def is_spanish(code: Optional[str]) -> bool:
    return (code or "").lower() in ("", "es", "spanish", "castilian")


def format_for_llm(texto: str, lang: Optional[str]) -> str:
    """Empaqueta la transcripción para el modelo.

    Si el audio no es español, deja claro el idioma detectado y pide
    traducción/resumen al español (idioma principal con Polo).
    """
    texto = (texto or "").strip()
    if not texto:
        return texto
    if is_spanish(lang):
        return texto
    nombre = lang_label(lang)
    code = (lang or "?").lower()
    return (
        f"[Audio en idioma detectado: {nombre} ({code})]\n"
        f"Transcripción fiel:\n{texto}\n\n"
        "(Polo habla contigo en español. Conserva términos propios; "
        "traduce o resume al español lo que pidió revisar, y ofrece el "
        "original si aporta.)"
    )


def format_for_user(texto: str, lang: Optional[str]) -> str:
    """Texto corto para mostrar a Polo («Te escuché»)."""
    texto = (texto or "").strip()
    if not texto:
        return texto
    if is_spanish(lang):
        return texto
    return f"(idioma detectado: {lang_label(lang)})\n{texto}"


def transcribe_file(
    audio_path: Path,
    *,
    whisper_bin: str,
    ffmpeg_bin: str,
    whisper_dir: Path,
    language: str = "auto",
) -> Tuple[str, Optional[str]]:
    """Transcribe un audio. Devuelve (texto_crudo, codigo_idioma|None).

    `language` default `auto` para detectar chino/inglés/etc. en revisiones.
    Pasa `es` solo si quieres forzar español (p. ej. prueba de humo).
    """
    modelos = [
        (n, whisper_dir / f"ggml-{n}.bin", tout)
        for n, tout in (("medium", 240), ("small", 150), ("base", 90))
        if (whisper_dir / f"ggml-{n}.bin").exists()
    ]
    if not modelos:
        return (f"(error: no encontré ningún modelo whisper en {whisper_dir})", None)

    threads = str(max(4, os.cpu_count() or 4))
    lang_flag = (language or "auto").strip() or "auto"

    with tempfile.TemporaryDirectory() as td:
        wav_path = Path(td) / "audio.wav"
        r = subprocess.run(
            [ffmpeg_bin, "-y", "-i", str(audio_path), "-ar", "16000", "-ac", "1", str(wav_path)],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            log.error("ffmpeg falló: %s", (r.stderr or "")[:300])
            return ("(error convirtiendo audio)", None)

        ultimo = ""
        for nombre, modelo, tout in modelos:
            of = Path(td) / f"transcript_{nombre}"
            try:
                # -oj: JSON con idioma detectado; -otxt: texto plano de respaldo.
                # Sin --no-prints cuando language=auto para poder leer el detect del stderr.
                cmd = [
                    whisper_bin,
                    "-m",
                    str(modelo),
                    "-f",
                    str(wav_path),
                    "-l",
                    lang_flag,
                    "-t",
                    threads,
                    "-otxt",
                    "-oj",
                    "-of",
                    str(of),
                ]
                if lang_flag != "auto":
                    cmd.append("--no-prints")
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=tout)
            except subprocess.TimeoutExpired:
                log.warning("whisper '%s' excedió %ss; pruebo un modelo más ligero", nombre, tout)
                ultimo = f"timeout {tout}s ({nombre})"
                continue
            if r.returncode != 0:
                log.error("whisper '%s' falló: %s", nombre, (r.stderr or "")[:300])
                ultimo = (r.stderr or "")[:200]
                continue

            txt_path = of.with_suffix(".txt")
            json_path = of.with_suffix(".json")
            texto = txt_path.read_text().strip() if txt_path.exists() else ""
            if not texto and json_path.exists():
                try:
                    data = json.loads(json_path.read_text())
                    segs = data.get("transcription") or data.get("segments") or []
                    texto = "".join(
                        (s.get("text") or "") if isinstance(s, dict) else str(s) for s in segs
                    ).strip()
                except (json.JSONDecodeError, OSError, TypeError):
                    texto = ""
            if not texto:
                texto = (r.stdout or "").strip()

            lang = parse_detected_language(r.stderr or "", json_path if json_path.exists() else None)
            if lang_flag != "auto" and not lang:
                lang = lang_flag.lower()

            if texto:
                if nombre != modelos[0][0]:
                    log.info("Transcrito con modelo de respaldo '%s' (lang=%s)", nombre, lang)
                else:
                    log.info("Transcrito con '%s' (lang=%s)", nombre, lang)
                return (texto, lang)
            ultimo = "transcripción vacía"

        log.error("todos los modelos whisper fallaron: %s", ultimo)
        return (
            "(no pude transcribir el audio — está muy largo o el servidor está "
            "saturado; intenta de nuevo o mándalo más corto)",
            None,
        )
