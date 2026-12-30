"""Optional multimodal AI assistant for metadata extraction & error diagnosis.

Disabled by default; requires user-configured API endpoint & key stored in
``<data_dir>/config/settings.json``. Uses Python standard library only.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping

MAX_AI_PDF_BYTES = 18 * 1024 * 1024
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
_VALID_STEPS = {"C", "D", "E", "F", "G", "A", "B"}
_VALID_ACTIONS = {"update_note", "delete_note", "set_fingering"}


class AiAssistError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_ai_settings(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    src = dict(raw or {})
    provider = str(src.get("provider") or "gemini").strip().lower()
    if provider not in ("gemini", "openai_compat"):
        provider = "gemini"
    default_model = DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_OPENAI_MODEL
    return {
        "enabled": bool(src.get("enabled", False)),
        "provider": provider,
        "baseUrl": str(src.get("baseUrl") or src.get("base_url") or "").strip(),
        "model": str(src.get("model") or default_model).strip() or default_model,
        "apiKey": str(src.get("apiKey") or src.get("api_key") or "").strip(),
    }


def public_ai_settings(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a redacted view safe for HTTP responses (never leaks API key)."""
    cfg = normalize_ai_settings((settings or {}).get("ai_assist"))
    key = cfg["apiKey"]
    masked = f"****{key[-4:]}" if len(key) >= 4 else ("****" if key else "")
    return {
        "enabled": cfg["enabled"],
        "provider": cfg["provider"],
        "baseUrl": cfg["baseUrl"],
        "model": cfg["model"],
        "hasApiKey": bool(key),
        "apiKeyMask": masked,
    }


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise AiAssistError("AI_BAD_RESPONSE", "AI 未返回有效 JSON 对象")
    try:
        parsed = json.loads(raw[start : end + 1])
    except ValueError as exc:
        raise AiAssistError("AI_BAD_RESPONSE", f"无法解析 AI 返回的 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise AiAssistError("AI_BAD_RESPONSE", "AI 返回结果不是 JSON 对象")
    return parsed


def _call_gemini(cfg: dict[str, Any], prompt: str, pdf_bytes: bytes | None) -> str:
    base = (cfg["baseUrl"] or "https://generativelanguage.googleapis.com").rstrip("/")
    url = f"{base}/v1beta/models/{cfg['model']}:generateContent?key={cfg['apiKey']}"
    parts: list[dict[str, Any]] = []
    if pdf_bytes is not None:
        parts.append(
            {
                "inline_data": {
                    "mime_type": "application/pdf",
                    "data": base64.b64encode(pdf_bytes).decode("ascii"),
                }
            }
        )
    parts.append({"text": prompt})
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        raise AiAssistError("AI_REQUEST_FAILED", f"Gemini 请求失败 (HTTP {exc.code}): {detail}") from exc
    except Exception as exc:
        raise AiAssistError("AI_REQUEST_FAILED", f"Gemini 请求失败：{exc}") from exc
    try:
        return str(payload["candidates"][0]["content"]["parts"][0]["text"])
    except (KeyError, IndexError, TypeError) as exc:
        raise AiAssistError("AI_BAD_RESPONSE", "Gemini 返回结构缺少文本内容") from exc


def _call_openai_compat(cfg: dict[str, Any], prompt: str) -> str:
    base = (cfg["baseUrl"] or DEFAULT_OPENAI_BASE_URL).rstrip("/")
    url = f"{base}/chat/completions"
    body = {
        "model": cfg["model"],
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": "You are a sheet music QA assistant. Reply with strict JSON only."},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['apiKey']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        raise AiAssistError("AI_REQUEST_FAILED", f"AI 接口请求失败 (HTTP {exc.code}): {detail}") from exc
    except Exception as exc:
        raise AiAssistError("AI_REQUEST_FAILED", f"AI 接口请求失败：{exc}") from exc
    try:
        return str(payload["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError) as exc:
        raise AiAssistError("AI_BAD_RESPONSE", "AI 接口返回结构缺少消息内容") from exc


def _sanitize_metadata_suggestion(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "title": None,
        "tempoBpm": None,
        "keyFifths": None,
        "timeBeats": None,
        "timeBeatType": None,
        "notes": str(data.get("notes") or "")[:400],
    }
    if isinstance(data.get("title"), str) and data["title"].strip():
        out["title"] = data["title"].strip()[:120]
    tempo = data.get("tempoBpm")
    if isinstance(tempo, (int, float)) and 20 <= int(tempo) <= 320:
        out["tempoBpm"] = int(round(tempo))
    fifths = data.get("keyFifths")
    if isinstance(fifths, (int, float)) and -7 <= int(fifths) <= 7:
        out["keyFifths"] = int(fifths)
    beats = data.get("timeBeats")
    bt = data.get("timeBeatType")
    if (
        isinstance(beats, (int, float))
        and 1 <= int(beats) <= 32
        and isinstance(bt, (int, float))
        and int(bt) in (1, 2, 4, 8, 16, 32)
    ):
        out["timeBeats"] = int(beats)
        out["timeBeatType"] = int(bt)
    return out


def _sanitize_diagnose_suggestions(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw_list = data.get("suggestions")
    if not isinstance(raw_list, list):
        return []
    clean: list[dict[str, Any]] = []
    for item in raw_list[:24]:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip()
        note_id = str(item.get("noteId") or "").strip()
        if action not in _VALID_ACTIONS or not note_id:
            continue
        patch_in = item.get("patch") if isinstance(item.get("patch"), dict) else {}
        patch: dict[str, Any] = {}
        if action in ("update_note", "set_fingering"):
            fing = str(patch_in.get("fingering") or "").strip()
            if fing in ("1", "2", "3", "4", "5"):
                patch["fingering"] = fing
        if action == "update_note":
            step = str(patch_in.get("step") or "").strip().upper()
            if step in _VALID_STEPS:
                patch["step"] = step
            oct_val = patch_in.get("octave")
            if isinstance(oct_val, (int, float)) and 0 <= int(oct_val) <= 9:
                patch["octave"] = int(oct_val)
            alt_val = patch_in.get("alter")
            if isinstance(alt_val, (int, float)) and abs(float(alt_val)) <= 2:
                patch["alter"] = float(alt_val)
            if patch_in.get("clearTies"):
                patch["clearTies"] = True
        clean.append(
            {
                "measure": int(item.get("measure") or 1),
                "noteId": note_id,
                "action": action,
                "reason": str(item.get("reason") or "")[:200],
                "patch": patch,
            }
        )
    return clean


def run_ai_assist(
    mode: str,
    score_model: dict[str, Any],
    *,
    pdf_path: Path | None = None,
    ai_config: Mapping[str, Any] | None = None,
    measures: list[int] | None = None,
) -> dict[str, Any]:
    """Run metadata extraction or flagged-measure error diagnosis via VLM."""
    cfg = normalize_ai_settings(ai_config)
    if not cfg["enabled"] or not cfg["apiKey"]:
        raise AiAssistError(
            "AI_NOT_CONFIGURED",
            "尚未启用或配置 AI 辅助接口。请在页脚“AI 辅助设置”中填写 API Key 并启用。",
        )

    pdf_bytes: bytes | None = None
    if cfg["provider"] == "gemini" and pdf_path is not None and pdf_path.is_file():
        if pdf_path.stat().st_size <= MAX_AI_PDF_BYTES:
            pdf_bytes = pdf_path.read_bytes()

    if mode == "metadata":
        prompt = (
            "Inspect the piano sheet music (PDF if attached) and current parsed summary below. "
            "Extract the title, tempo BPM, key signature fifths (-7..7), and time signature.\n"
            f"Current meta: {json.dumps(score_model.get('meta', {}), ensure_ascii=False)}\n"
            'Return strict JSON: {"title": string|null, "tempoBpm": int|null, '
            '"keyFifths": int|null, "timeBeats": int|null, "timeBeatType": int|null, "notes": string}'
        )
        raw_text = (
            _call_gemini(cfg, prompt, pdf_bytes)
            if cfg["provider"] == "gemini"
            else _call_openai_compat(cfg, prompt)
        )
        parsed = _extract_json_object(raw_text)
        return {"mode": "metadata", "metadata": _sanitize_metadata_suggestion(parsed)}

    if mode == "diagnose":
        target_nums: list[int] = []
        if measures:
            target_nums = [int(m) for m in measures if int(m) >= 1][:8]
        else:
            flagged = sorted(
                {int(d["measure"]) for d in (score_model.get("diagnostics") or []) if d.get("measure")}
            )
            target_nums = flagged[:8] if flagged else [1]
        subset = [
            {
                "measure": m["index"] + 1,
                "issues": m["issues"],
                "notes": [
                    {
                        "id": n["id"],
                        "staff": n["staff"],
                        "step": n["step"],
                        "alter": n["alter"],
                        "octave": n["octave"],
                        "type": n["type"],
                        "fingering": n["fingering"],
                        "ties": n["ties"],
                        "warnings": n["warnings"],
                    }
                    for n in m["notes"]
                    if not n["isRest"]
                ][:40],
            }
            for m in (score_model.get("measures") or [])
            if (m["index"] + 1) in target_nums
        ]
        prompt = (
            "Review these flagged piano MusicXML measures and propose minimal safe fixes "
            "(only update_note, delete_note, or set_fingering using exact noteId).\n"
            f"Measures JSON: {json.dumps(subset, ensure_ascii=False)}\n"
            'Return strict JSON: {"suggestions": [{"measure": int, "noteId": string, '
            '"action": "update_note"|"delete_note"|"set_fingering", "reason": string, '
            '"patch": {"step": "C".."B", "alter": -1..1, "octave": 0..9, '
            '"fingering": "1".."5", "clearTies": bool}}]}'
        )
        raw_text = (
            _call_gemini(cfg, prompt, pdf_bytes)
            if cfg["provider"] == "gemini"
            else _call_openai_compat(cfg, prompt)
        )
        parsed = _extract_json_object(raw_text)
        return {
            "mode": "diagnose",
            "targetMeasures": target_nums,
            "suggestions": _sanitize_diagnose_suggestions(parsed),
        }

    raise AiAssistError("INVALID_AI_MODE", f"不支持的 AI 辅助模式：{mode}")
