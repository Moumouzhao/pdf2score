"""Structured MusicXML score model, measure diagnostics, in-place editor & diff.

Never prints or returns raw XML text. All editing operations update the parsed
XML tree directly and re-serialize atomically back to .mxl / .musicxml.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from . import catalog, paths
from .mxl import pack_mxl, read_musicxml_bytes, write_musicxml
from .paths import copy_to_target
from .postprocess import (
    PostprocessOptions,
    _cleanup_empty_notations,
    _midi_number,
    _note_to_rest,
    _pitch_parts,
    _positive_int,
    _set_or_create_child,
    _strip_namespaces,
    apply_score_metadata,
    postprocess_element,
    serialize_partwise_bytes,
)
from .verify import verify_element

_VALID_STEPS = ("C", "D", "E", "F", "G", "A", "B")
_VALID_FINGERINGS = {"1", "2", "3", "4", "5"}
_PIANO_LOW_MIDI = 21
_PIANO_HIGH_MIDI = 108
_DURATION_TYPE_BEATS = {
    "whole": 4.0,
    "half": 2.0,
    "quarter": 1.0,
    "eighth": 0.5,
    "16th": 0.25,
    "32nd": 0.125,
}


def _load_root(path: Path | str) -> ET.Element:
    raw = read_musicxml_bytes(path)
    root = ET.fromstring(raw)
    _strip_namespaces(root)
    return root


def _build_note_index(root: ET.Element) -> dict[str, tuple[int, int, ET.Element, ET.Element]]:
    """Map stable note IDs (p{part}-m{measure}-n{idx}) to their XML elements."""
    index: dict[str, tuple[int, int, ET.Element, ET.Element]] = {}
    for p_idx, part in enumerate(root.findall("part")):
        for m_idx, measure in enumerate(part.findall("measure")):
            for n_idx, note in enumerate(measure.findall("note")):
                nid = f"p{p_idx}-m{m_idx}-n{n_idx}"
                index[nid] = (p_idx, m_idx, measure, note)
    return index


def _extract_fingering(note: ET.Element) -> str | None:
    el = note.find("./notations/technical/fingering")
    if el is None or el.text is None:
        return None
    return el.text.strip()


def _set_note_fingering(note: ET.Element, value: str | None) -> None:
    clean = (value or "").strip()
    if not clean:
        notations = note.find("notations")
        if notations is not None:
            technical = notations.find("technical")
            if technical is not None:
                for f in list(technical.findall("fingering")):
                    technical.remove(f)
            _cleanup_empty_notations(note)
        return
    if clean not in _VALID_FINGERINGS:
        raise ValueError(f"fingering must be 1..5 or empty, got {value!r}")
    notations = note.find("notations")
    if notations is None:
        notations = ET.SubElement(note, "notations")
    technical = notations.find("technical")
    if technical is None:
        technical = ET.SubElement(notations, "technical")
    fing = technical.find("fingering")
    if fing is None:
        fing = ET.SubElement(technical, "fingering")
    fing.text = clean


def _set_note_pitch(
    note: ET.Element,
    *,
    step: str | None = None,
    alter: float | None = None,
    octave: int | None = None,
) -> None:
    for r in list(note.findall("rest")):
        note.remove(r)
    pitch = note.find("pitch")
    if pitch is None:
        pitch = ET.Element("pitch")
        note.insert(0, pitch)
        _set_or_create_child(pitch, "step", "C")
        _set_or_create_child(pitch, "octave", "4")
    if step is not None:
        clean_step = str(step).strip().upper()
        if clean_step not in _VALID_STEPS:
            raise ValueError(f"invalid pitch step: {step!r}")
        _set_or_create_child(pitch, "step", clean_step)
    if octave is not None:
        oct_val = int(octave)
        if not 0 <= oct_val <= 9:
            raise ValueError(f"octave out of range (0..9): {oct_val}")
        _set_or_create_child(pitch, "octave", str(oct_val))
    if alter is not None:
        alt_val = float(alter)
        if abs(alt_val) < 1e-6:
            existing = pitch.find("alter")
            if existing is not None:
                pitch.remove(existing)
        else:
            rendered = str(int(alt_val)) if float(int(alt_val)) == alt_val else str(alt_val)
            _set_or_create_child(pitch, "alter", rendered)


def _clear_note_ties(note: ET.Element) -> None:
    for tie in list(note.findall("tie")):
        note.remove(tie)
    notations = note.find("notations")
    if notations is not None:
        for tied in list(notations.findall("tied")):
            notations.remove(tied)
        _cleanup_empty_notations(note)


def _extract_meta(root: ET.Element, summary: dict[str, Any]) -> dict[str, Any]:
    title = (root.findtext("./work/work-title") or "").strip()
    tempo: float | None = None
    for sound in root.iter("sound"):
        raw = sound.get("tempo")
        if raw is None:
            continue
        try:
            val = float(raw)
            if val > 0:
                tempo = round(val, 1)
                break
        except ValueError:
            continue
    key_fifths: int | None = None
    key_el = root.find("./part/measure/attributes/key/fifths")
    if key_el is not None and (key_el.text or "").strip().lstrip("-").isdigit():
        key_fifths = int((key_el.text or "").strip())
    beats: int | None = None
    beat_type: int | None = None
    time_el = root.find("./part/measure/attributes/time")
    if time_el is not None:
        b_raw = (time_el.findtext("beats") or "").strip()
        bt_raw = (time_el.findtext("beat-type") or "").strip()
        if b_raw.isdigit() and bt_raw.isdigit():
            beats = int(b_raw)
            beat_type = int(bt_raw)
    return {
        "title": title,
        "format": summary["format"],
        "partCount": summary["partCount"],
        "staffCount": summary["staffCount"],
        "measureCount": summary["measureCount"],
        "tempo": tempo,
        "keyFifths": key_fifths,
        "timeBeats": beats,
        "timeBeatType": beat_type,
    }


def build_score_model_from_root(root: ET.Element) -> dict[str, Any]:
    """Build the JSON-serializable score editing model and measure diagnostics."""
    _strip_namespaces(root)
    summary = verify_element(root)
    meta = _extract_meta(root, summary)
    parts = root.findall("part")
    max_measures = max((len(p.findall("measure")) for p in parts), default=0)

    measures_out: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    if meta["tempo"] is None:
        diagnostics.append(
            {
                "measure": 1,
                "severity": "warn",
                "code": "missing_tempo",
                "message": "缺少速度标记 (<sound tempo>)，可在上方填入 BPM。",
            }
        )
    if meta["keyFifths"] is None:
        diagnostics.append(
            {
                "measure": 1,
                "severity": "warn",
                "code": "missing_key",
                "message": "缺少调号 (<key>)，可在上方选择调号。",
            }
        )
    if summary["partCount"] == 2 and summary["staffCount"] == 2:
        diagnostics.append(
            {
                "measure": 1,
                "severity": "info",
                "code": "split_piano_parts",
                "message": "当前为双 <part> 结构；点击“一键自动修复”可合并为单 <part> 双谱表。",
            }
        )

    # Track open ties globally to pinpoint exact note IDs & measures.
    open_ties: dict[tuple[Any, ...], list[tuple[int, str]]] = defaultdict(list)
    part_state = [
        {"divisions": 1, "beats": 4, "beatType": 4, "staffOffset": idx if len(parts) > 1 else 0}
        for idx in range(len(parts))
    ]
    part_measures = [p.findall("measure") for p in parts]

    for m_idx in range(max_measures):
        m_notes: list[dict[str, Any]] = []
        m_issues: list[dict[str, Any]] = []
        measure_number = str(m_idx + 1)
        m_divisions = 1
        m_beats = 4
        m_beat_type = 4
        staff_max_beats: dict[int, float] = defaultdict(float)

        for p_idx, p_meas in enumerate(part_measures):
            if m_idx >= len(p_meas):
                continue
            measure = p_meas[m_idx]
            if p_idx == 0 and measure.get("number"):
                measure_number = str(measure.get("number"))
            st = part_state[p_idx]
            attrs = measure.find("attributes")
            if attrs is not None:
                d_el = attrs.find("divisions")
                if d_el is not None:
                    st["divisions"] = _positive_int(d_el.text, st["divisions"])
                t_el = attrs.find("time")
                if t_el is not None:
                    b_raw = (t_el.findtext("beats") or "").strip()
                    bt_raw = (t_el.findtext("beat-type") or "").strip()
                    if b_raw.isdigit() and bt_raw.isdigit():
                        st["beats"] = int(b_raw)
                        st["beatType"] = int(bt_raw)
            div = st["divisions"]
            if p_idx == 0:
                m_divisions = div
                m_beats = st["beats"]
                m_beat_type = st["beatType"]

            cursor = 0
            last_start = 0
            n_counter = 0
            for child in measure:
                if child.tag == "backup":
                    cursor = max(0, cursor - _positive_int(child.findtext("duration"), 0))
                    continue
                if child.tag == "forward":
                    last_start = cursor
                    cursor += _positive_int(child.findtext("duration"), 0)
                    continue
                if child.tag != "note":
                    continue

                nid = f"p{p_idx}-m{m_idx}-n{n_counter}"
                n_counter += 1
                is_chord = child.find("chord") is not None
                dur = _positive_int(child.findtext("duration"), 0)
                start_tick = last_start if is_chord else cursor
                if not is_chord:
                    last_start = cursor
                    cursor += dur
                start_beats = round(start_tick / max(1, div), 4)
                dur_beats = round(dur / max(1, div), 4)

                staff_raw = (child.findtext("staff") or "1").strip()
                raw_staff = int(staff_raw) if staff_raw.isdigit() else 1
                display_staff = raw_staff + st["staffOffset"]
                if display_staff > 2:
                    display_staff = 2
                voice = (child.findtext("voice") or "1").strip()
                note_type = (child.findtext("type") or "quarter").strip()
                is_rest = child.find("pitch") is None
                pitch = _pitch_parts(child)
                warnings: list[str] = []
                midi: float | None = None
                ties = [
                    (t.get("type") or "").strip().lower()
                    for t in child.findall("tie")
                    if (t.get("type") or "").strip()
                ]
                fing = _extract_fingering(child)
                if fing is not None and fing not in _VALID_FINGERINGS:
                    warnings.append("invalid_fingering")
                    m_issues.append(
                        {
                            "code": "invalid_fingering",
                            "noteId": nid,
                            "message": f"异常指法 {fing!r}",
                        }
                    )
                if not is_rest and pitch is not None:
                    midi = round(_midi_number(pitch), 2)
                    if midi < _PIANO_LOW_MIDI or midi > _PIANO_HIGH_MIDI:
                        warnings.append("out_of_range")
                        m_issues.append(
                            {
                                "code": "out_of_range",
                                "noteId": nid,
                                "message": f"超出钢琴音域 (MIDI {int(midi)})",
                            }
                        )
                    key = (p_idx, staff_raw, voice, pitch[0], round(pitch[1], 6), pitch[2])
                    for t_type in ties:
                        if t_type == "start":
                            open_ties[key].append((m_idx + 1, nid))
                        elif t_type == "stop":
                            if open_ties[key]:
                                open_ties[key].pop()
                            else:
                                warnings.append("unmatched_tie")
                                m_issues.append(
                                    {
                                        "code": "unmatched_tie",
                                        "noteId": nid,
                                        "message": "多余的连线终点 (tie stop)",
                                    }
                                )
                    end_beats = start_beats + dur_beats
                    if end_beats > staff_max_beats[display_staff]:
                        staff_max_beats[display_staff] = end_beats
                else:
                    end_beats = start_beats + dur_beats
                    if end_beats > staff_max_beats[display_staff]:
                        staff_max_beats[display_staff] = end_beats

                m_notes.append(
                    {
                        "id": nid,
                        "partIndex": p_idx,
                        "staff": display_staff,
                        "rawStaff": raw_staff,
                        "voice": voice,
                        "isRest": is_rest,
                        "isChord": is_chord,
                        "step": pitch[0] if pitch else None,
                        "alter": pitch[1] if pitch else 0.0,
                        "octave": pitch[2] if pitch else None,
                        "midi": midi,
                        "duration": dur,
                        "durationBeats": dur_beats,
                        "startBeat": start_beats,
                        "type": note_type,
                        "fingering": fing or "",
                        "ties": ties,
                        "warnings": warnings,
                    }
                )

        expected_beats = round(m_beats * (4.0 / max(1, m_beat_type)), 4)
        for st_num, actual in staff_max_beats.items():
            if actual > 0 and abs(actual - expected_beats) > 0.08:
                m_issues.append(
                    {
                        "code": "duration_mismatch",
                        "staff": st_num,
                        "message": f"第 {st_num} 谱表时值 {actual:.2f} 拍 ≠ 预期 {expected_beats:.2f} 拍",
                    }
                )

        measures_out.append(
            {
                "index": m_idx,
                "number": measure_number,
                "divisions": m_divisions,
                "beats": m_beats,
                "beatType": m_beat_type,
                "expectedBeats": expected_beats,
                "issues": m_issues,
                "notes": m_notes,
            }
        )

    # Attribute unclosed tie starts back to their exact measure & note
    for entries in open_ties.values():
        for m_num, nid in entries:
            idx = m_num - 1
            if 0 <= idx < len(measures_out):
                measures_out[idx]["issues"].append(
                    {
                        "code": "unmatched_tie",
                        "noteId": nid,
                        "message": "未闭合的连线起点 (tie start)",
                    }
                )
                for n in measures_out[idx]["notes"]:
                    if n["id"] == nid and "unmatched_tie" not in n["warnings"]:
                        n["warnings"].append("unmatched_tie")

    for m in measures_out:
        if m["issues"]:
            for iss in m["issues"]:
                diagnostics.append(
                    {
                        "measure": m["index"] + 1,
                        "severity": "warn",
                        "code": iss["code"],
                        "noteId": iss.get("noteId"),
                        "message": iss["message"],
                    }
                )

    return {
        "meta": meta,
        "summary": summary,
        "diagnostics": diagnostics,
        "measures": measures_out,
    }


def load_score_model(path: Path | str) -> dict[str, Any]:
    return build_score_model_from_root(_load_root(path))


def _save_root_to_artifact(root: ET.Element, target: Path) -> bytes:
    raw = serialize_partwise_bytes(root)
    if target.suffix.lower() == ".mxl":
        pack_mxl(raw, target, already_normalized=True)
    else:
        write_musicxml(raw, target, already_normalized=True)
    return raw


def _ensure_backup(root_dir: Path, rel: str, target: Path) -> Path:
    backup = paths.backup_mxl_path(root_dir, rel)
    if not backup.is_file():
        copy_to_target(target, backup)
    return backup


def apply_score_edits(
    root_dir: Path | str,
    output_file: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Apply note/metadata/autoFix edits atomically to an output artifact."""
    base_root = Path(root_dir).resolve()
    output_dir = base_root / "output"
    rel = catalog.normalize_rel_path(output_file)
    target = catalog.resolve_artifact(output_dir, rel)
    backup_path = _ensure_backup(base_root, rel, target)

    root = _load_root(target)
    note_index = _build_note_index(root)
    applied: list[str] = []

    # 1. Note updates
    for item in payload.get("noteUpdates") or []:
        nid = str(item.get("id") or item.get("noteId") or "")
        entry = note_index.get(nid)
        if entry is None:
            continue
        _, _, _, note = entry
        if any(k in item for k in ("step", "alter", "octave")):
            _set_note_pitch(
                note,
                step=item.get("step"),
                alter=item.get("alter"),
                octave=item.get("octave"),
            )
        if "staff" in item and item["staff"] in (1, 2, "1", "2"):
            staff_el = note.find("staff")
            if staff_el is None:
                staff_el = ET.SubElement(note, "staff")
            staff_el.text = str(int(item["staff"]))
        if "fingering" in item:
            _set_note_fingering(note, item.get("fingering"))
        if item.get("clearTies"):
            _clear_note_ties(note)
        applied.append(f"updated {nid}")

    # 2. Deletions (process in reverse measure order so indices remain valid)
    delete_ids = {str(x) for x in (payload.get("deleteNotes") or []) if x}
    if delete_ids:
        for nid in sorted(delete_ids, reverse=True):
            entry = note_index.get(nid)
            if entry is None:
                continue
            _, _, measure, note = entry
            children = list(measure.findall("note"))
            if note not in children:
                continue
            idx = children.index(note)
            is_chord = note.find("chord") is not None
            next_is_chord = (
                idx + 1 < len(children) and children[idx + 1].find("chord") is not None
            )
            if is_chord:
                measure.remove(note)
            elif next_is_chord:
                chord_el = children[idx + 1].find("chord")
                if chord_el is not None:
                    children[idx + 1].remove(chord_el)
                measure.remove(note)
            else:
                _note_to_rest(note)
            applied.append(f"deleted {nid}")

    # 3. Added notes
    parts = root.findall("part")
    for item in payload.get("addNotes") or []:
        p_idx = int(item.get("partIndex", 0))
        m_idx = int(item.get("measureIndex", 0))
        if not (0 <= p_idx < len(parts)):
            continue
        measures = parts[p_idx].findall("measure")
        if not (0 <= m_idx < len(measures)):
            continue
        measure = measures[m_idx]
        div_el = measure.find("./attributes/divisions")
        div = _positive_int(div_el.text if div_el is not None else None, 1)
        note_type = str(item.get("type") or "quarter")
        beats = float(item.get("durationBeats") or _DURATION_TYPE_BEATS.get(note_type, 1.0))
        duration = max(1, int(round(beats * div)))
        note_el = ET.SubElement(measure, "note")
        if item.get("asChord"):
            ET.SubElement(note_el, "chord")
        _set_note_pitch(
            note_el,
            step=item.get("step") or "C",
            alter=item.get("alter", 0.0),
            octave=item.get("octave", 4),
        )
        _set_or_create_child(note_el, "duration", str(duration))
        _set_or_create_child(note_el, "voice", str(int(item.get("voice") or item.get("staff") or 1)))
        _set_or_create_child(note_el, "type", note_type)
        _set_or_create_child(note_el, "staff", str(int(item.get("staff") or 1)))
        if item.get("fingering"):
            _set_note_fingering(note_el, str(item["fingering"]))
        applied.append(f"added note in p{p_idx}-m{m_idx}")

    # 4. Metadata edits
    meta = payload.get("meta")
    if isinstance(meta, dict):
        meta_res = apply_score_metadata(
            root,
            title=meta.get("title"),
            tempo=meta.get("tempo"),
            only_if_missing_tempo=False,
            key_fifths=meta.get("keyFifths"),
            time_beats=meta.get("timeBeats"),
            time_beat_type=meta.get("timeBeatType"),
        )
        if any(v is not None for v in meta_res.values()):
            applied.append("updated metadata")

    # 5. Optional auto-fix pass
    pp_report = None
    if payload.get("autoFix"):
        pp_report = postprocess_element(
            root,
            PostprocessOptions(
                merge_piano_parts=bool(payload.get("mergePianoParts", True)),
                fix_unmatched_ties=True,
                clean_fingerings=True,
                fix_out_of_range=bool(payload.get("fixOutOfRange", False)),
            ),
        )
        applied.extend(pp_report.get("actions") or [])

    _save_root_to_artifact(root, target)
    model = build_score_model_from_root(root)
    catalog.refresh_entry_summary(output_dir, rel, model["summary"])
    return {
        "ok": True,
        "outputFile": rel,
        "hasBackup": backup_path.is_file(),
        "report": {"actions": applied, "postprocess": pp_report},
        "model": model,
    }


def restore_original(root_dir: Path | str, output_file: str) -> dict[str, Any]:
    """Restore an edited artifact from its pre-edit backup."""
    base_root = Path(root_dir).resolve()
    output_dir = base_root / "output"
    rel = catalog.normalize_rel_path(output_file)
    target = catalog.resolve_artifact(output_dir, rel)
    backup = paths.backup_mxl_path(base_root, rel)
    if not backup.is_file():
        raise FileNotFoundError(f"no backup found for: {rel}")
    copy_to_target(backup, target)
    model = load_score_model(target)
    catalog.refresh_entry_summary(output_dir, rel, model["summary"])
    return {
        "ok": True,
        "outputFile": rel,
        "hasBackup": True,
        "model": model,
    }


def _measure_signature(measure: dict[str, Any]) -> dict[str, Any]:
    pitched = [n for n in measure["notes"] if not n["isRest"]]
    midis = sorted(int(round(n["midi"])) for n in pitched if n["midi"] is not None)
    fings = sum(1 for n in pitched if n.get("fingering"))
    return {"noteCount": len(pitched), "midis": midis, "fingeringCount": fings}


def compare_scores(path_a: Path | str, path_b: Path | str) -> dict[str, Any]:
    """Compare two MusicXML/.mxl files measure-by-measure (compact JSON diff)."""
    ma = load_score_model(path_a)
    mb = load_score_model(path_b)
    count = max(len(ma["measures"]), len(mb["measures"]))
    diffs: list[dict[str, Any]] = []
    for idx in range(count):
        sa = (
            _measure_signature(ma["measures"][idx])
            if idx < len(ma["measures"])
            else {"noteCount": 0, "midis": [], "fingeringCount": 0}
        )
        sb = (
            _measure_signature(mb["measures"][idx])
            if idx < len(mb["measures"])
            else {"noteCount": 0, "midis": [], "fingeringCount": 0}
        )
        if sa != sb:
            diffs.append(
                {
                    "measure": idx + 1,
                    "currentNotes": sa["noteCount"],
                    "otherNotes": sb["noteCount"],
                    "currentFingerings": sa["fingeringCount"],
                    "otherFingerings": sb["fingeringCount"],
                    "pitchDelta": len(set(sa["midis"]).symmetric_difference(set(sb["midis"]))),
                }
            )
    return {
        "currentSummary": ma["summary"],
        "otherSummary": mb["summary"],
        "totalMeasures": count,
        "diffMeasureCount": len(diffs),
        "diffs": diffs[:60],
    }
