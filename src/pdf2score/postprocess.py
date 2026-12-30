"""Cadence v1.2 MusicXML postprocessor and safe auto-fixer.

Never prints or returns raw XML text. All public helpers operate on parsed
``xml.etree.ElementTree`` roots and emit compact JSON reports.
"""

from __future__ import annotations

import copy
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET

_STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_PIANO_LOW_MIDI = 21   # A0
_PIANO_HIGH_MIDI = 108  # C8
_VALID_FINGERINGS = {"1", "2", "3", "4", "5"}
_FINGERING_OCR_MAP = {
    "l": "1",
    "I": "1",
    "|": "1",
    "i": "1",
    "S": "5",
    "s": "5",
}


@dataclass(slots=True)
class PostprocessOptions:
    merge_piano_parts: bool = True
    fix_unmatched_ties: bool = True
    clean_fingerings: bool = True
    fix_out_of_range: bool = False
    default_tempo: int | None = None
    force_tempo: int | None = None
    key_fifths: int | None = None
    time_beats: int | None = None
    time_beat_type: int | None = None
    title: str | None = None


def _local_name(tag: Any) -> str:
    text = str(tag)
    return text.rsplit("}", 1)[-1] if "}" in text else text


def _strip_namespaces(root: ET.Element) -> None:
    for elem in root.iter():
        if isinstance(elem.tag, str):
            elem.tag = _local_name(elem.tag)


def _positive_int(text: str | None, fallback: int = 1) -> int:
    raw = (text or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return fallback


def _pitch_parts(note: ET.Element) -> tuple[str, float, int] | None:
    pitch = note.find("pitch")
    if pitch is None:
        return None
    step_el = pitch.find("step")
    octave_el = pitch.find("octave")
    if step_el is None or octave_el is None:
        return None
    step = (step_el.text or "").strip().upper()
    if step not in _STEP_SEMITONES:
        return None
    try:
        octave = int((octave_el.text or "").strip())
    except ValueError:
        return None
    alter = 0.0
    alter_el = pitch.find("alter")
    if alter_el is not None and alter_el.text and alter_el.text.strip():
        try:
            alter = float(alter_el.text.strip())
        except ValueError:
            alter = 0.0
    return step, alter, octave


def _midi_number(parts: tuple[str, float, int]) -> float:
    step, alter, octave = parts
    return (octave + 1) * 12 + _STEP_SEMITONES[step] + alter


def _staff_count_for_part(part: ET.Element) -> int:
    declared = [
        int((el.text or "").strip())
        for el in part.iter("staves")
        if (el.text or "").strip().isdigit() and int((el.text or "").strip()) > 0
    ]
    used = [
        int((st.text or "").strip())
        for note in part.iter("note")
        if (st := note.find("staff")) is not None
        and (st.text or "").strip().isdigit()
        and int((st.text or "").strip()) > 0
    ]
    return max(declared + used + [1])


def _set_or_create_child(parent: ET.Element, tag: str, text: str) -> ET.Element:
    elem = parent.find(tag)
    if elem is None:
        elem = ET.SubElement(parent, tag)
    elem.text = text
    return elem


def _scale_measure_durations(measure: ET.Element, factor: int) -> None:
    if factor == 1:
        return
    for tag in ("duration",):
        for elem in measure.iter(tag):
            raw = (elem.text or "").strip()
            if raw.isdigit():
                elem.text = str(int(raw) * factor)


def _measure_cursor_delta(measure: ET.Element) -> int:
    """Compute net cursor advance across all children of a measure."""
    pos = 0
    last_start = 0
    for child in measure:
        tag = child.tag
        if tag == "note":
            dur = _positive_int(child.findtext("duration"), 0)
            if child.find("chord") is not None:
                continue
            last_start = pos
            pos += dur
        elif tag == "backup":
            pos -= _positive_int(child.findtext("duration"), 0)
        elif tag == "forward":
            last_start = pos
            pos += _positive_int(child.findtext("duration"), 0)
    _ = last_start
    return max(0, pos)


def _normalize_note_staff_and_voice(
    note: ET.Element, staff_num: int, voice_offset: int
) -> None:
    voice_el = note.find("voice")
    if voice_el is not None and (voice_el.text or "").strip().isdigit():
        voice_val = int((voice_el.text or "").strip()) + voice_offset
    else:
        voice_val = 1 + voice_offset
    if voice_el is None:
        voice_el = ET.Element("voice")
        insert_idx = 0
        for idx, child in enumerate(list(note)):
            if child.tag in ("pitch", "rest", "duration", "tie", "chord"):
                insert_idx = idx + 1
        note.insert(insert_idx, voice_el)
    voice_el.text = str(voice_val)

    staff_el = note.find("staff")
    if staff_el is None:
        staff_el = ET.Element("staff")
        insert_idx = len(note)
        for idx, child in enumerate(list(note)):
            if child.tag in ("beam", "notations", "lyric"):
                insert_idx = idx
                break
        note.insert(insert_idx, staff_el)
    staff_el.text = str(staff_num)


def _merge_two_piano_parts(root: ET.Element) -> bool:
    """Merge a 2-part (1 staff each) piano score into 1 part with 2 staves."""
    parts = root.findall("part")
    if len(parts) != 2:
        return False
    part1, part2 = parts[0], parts[1]
    if _staff_count_for_part(part1) != 1 or _staff_count_for_part(part2) != 1:
        return False
    m1_list = part1.findall("measure")
    m2_list = part2.findall("measure")
    if not m1_list or len(m1_list) != len(m2_list):
        return False

    # Collect voice ceiling from part1 so part2 voices never collide.
    p1_voices = [
        int((v.text or "").strip())
        for v in part1.iter("voice")
        if (v.text or "").strip().isdigit()
    ]
    voice_offset = max(p1_voices + [1])

    div1 = 1
    div2 = 1
    clef1: ET.Element | None = None
    clef2: ET.Element | None = None
    for idx, (m1, m2) in enumerate(zip(m1_list, m2_list)):
        d1_el = m1.find("./attributes/divisions")
        if d1_el is not None:
            div1 = _positive_int(d1_el.text, div1)
        d2_el = m2.find("./attributes/divisions")
        if d2_el is not None:
            div2 = _positive_int(d2_el.text, div2)

        common_div = math.lcm(div1, div2)
        f1 = common_div // div1
        f2 = common_div // div2
        m1_clone = copy.deepcopy(m1)
        m2_clone = copy.deepcopy(m2)
        _scale_measure_durations(m1_clone, f1)
        _scale_measure_durations(m2_clone, f2)

        if idx == 0:
            attrs1 = m1_clone.find("attributes")
            if attrs1 is None:
                attrs1 = ET.Element("attributes")
                m1_clone.insert(0, attrs1)
            _set_or_create_child(attrs1, "divisions", str(common_div))
            _set_or_create_child(attrs1, "staves", "2")
            c1 = attrs1.find("clef")
            if c1 is not None:
                c1.set("number", "1")
                clef1 = copy.deepcopy(c1)
            else:
                clef1 = ET.SubElement(attrs1, "clef", {"number": "1"})
                _set_or_create_child(clef1, "sign", "G")
                _set_or_create_child(clef1, "line", "2")
            c2 = m2_clone.find("./attributes/clef")
            if c2 is not None:
                clef2 = copy.deepcopy(c2)
                clef2.set("number", "2")
            else:
                clef2 = ET.Element("clef", {"number": "2"})
                _set_or_create_child(clef2, "sign", "F")
                _set_or_create_child(clef2, "line", "4")
            # Remove existing extra clefs in m1 attributes and append clef2
            for old_c in list(attrs1.findall("clef")):
                if old_c.get("number") == "2":
                    attrs1.remove(old_c)
            attrs1.append(clef2)
            # If part1 missed key/time, inherit from part2
            if attrs1.find("key") is None and (k2 := m2_clone.find("./attributes/key")) is not None:
                attrs1.append(copy.deepcopy(k2))
            if attrs1.find("time") is None and (t2 := m2_clone.find("./attributes/time")) is not None:
                attrs1.append(copy.deepcopy(t2))
        else:
            attrs1 = m1_clone.find("attributes")
            if attrs1 is not None:
                d_el = attrs1.find("divisions")
                if d_el is not None:
                    d_el.text = str(common_div)
            elif d1_el is not None or d2_el is not None:
                attrs1 = ET.Element("attributes")
                _set_or_create_child(attrs1, "divisions", str(common_div))
                m1_clone.insert(0, attrs1)

        # Normalize staff/voice in part1 measure
        for note in m1_clone.findall("note"):
            _normalize_note_staff_and_voice(note, 1, 0)
        p1_advance = _measure_cursor_delta(m1_clone)

        # Carry over sound tempo directions from part2 when part1 has none
        p1_has_sound = any(d.find("sound") is not None for d in m1_clone.findall("direction"))
        extra_children: list[ET.Element] = []
        if not p1_has_sound:
            for d2 in m2_clone.findall("direction"):
                if d2.find("sound") is not None:
                    extra_children.append(d2)

        p2_items = [
            child
            for child in m2_clone
            if child.tag in ("note", "backup", "forward")
        ]
        for child in p2_items:
            if child.tag == "note":
                _normalize_note_staff_and_voice(child, 2, voice_offset)

        # Rebuild m1 in place
        m1.clear()
        m1.attrib.update(m1_clone.attrib)
        for child in extra_children:
            m1.append(child)
        for child in m1_clone:
            m1.append(child)
        if p2_items:
            if p1_advance > 0:
                backup = ET.SubElement(m1, "backup")
                _set_or_create_child(backup, "duration", str(p1_advance))
            for child in p2_items:
                m1.append(child)

        # Keep running divisions aligned with scaled output
        div1 = common_div
        div2 = common_div

    # Remove part2 and simplify part-list to a single score-part
    root.remove(part2)
    part_id = part1.get("id") or "P1"
    part1.set("id", part_id)
    part_list = root.find("part-list")
    if part_list is not None:
        first_sp = part_list.find("score-part")
        kept_name = first_sp.findtext("part-name") if first_sp is not None else "Piano"
        part_list.clear()
        sp = ET.SubElement(part_list, "score-part", {"id": part_id})
        _set_or_create_child(sp, "part-name", (kept_name or "Piano").strip() or "Piano")
    return True


def _cleanup_empty_notations(note: ET.Element) -> None:
    notations = note.find("notations")
    if notations is None:
        return
    technical = notations.find("technical")
    if technical is not None and len(technical) == 0:
        notations.remove(technical)
    if len(notations) == 0:
        note.remove(notations)


def _remove_tied_elements(note: ET.Element, tie_type: str) -> None:
    notations = note.find("notations")
    if notations is None:
        return
    for tied in list(notations.findall("tied")):
        if (tied.get("type") or "").strip().lower() == tie_type:
            notations.remove(tied)
    _cleanup_empty_notations(note)


def _fix_unmatched_ties(root: ET.Element) -> int:
    """Remove unmatched <tie>/<tied> start/stop pairs; return removed count."""
    open_ties: dict[tuple[Any, ...], list[tuple[ET.Element, ET.Element]]] = defaultdict(list)
    removed = 0
    for part_idx, part in enumerate(root.findall("part")):
        for measure in part.findall("measure"):
            for note in measure.findall("note"):
                pitch = _pitch_parts(note)
                if pitch is None:
                    continue
                staff = (note.findtext("staff") or "1").strip()
                voice = (note.findtext("voice") or "1").strip()
                step, alter, octave = pitch
                key = (part_idx, staff, voice, step, round(alter, 6), octave)
                for tie in list(note.findall("tie")):
                    t_type = (tie.get("type") or "").strip().lower()
                    if t_type == "start":
                        open_ties[key].append((note, tie))
                    elif t_type == "stop":
                        if open_ties[key]:
                            open_ties[key].pop()
                        else:
                            note.remove(tie)
                            _remove_tied_elements(note, "stop")
                            removed += 1
                    elif t_type:
                        note.remove(tie)
                        _remove_tied_elements(note, t_type)
                        removed += 1
    for entries in open_ties.values():
        for note, tie in entries:
            if tie in list(note):
                note.remove(tie)
            _remove_tied_elements(note, "start")
            removed += 1
    return removed


def _clean_fingerings(root: ET.Element) -> tuple[int, int]:
    """Normalize OCR-confused fingerings and drop invalid entries."""
    fixed = 0
    removed = 0
    for note in root.iter("note"):
        notations = note.find("notations")
        if notations is None:
            continue
        technical = notations.find("technical")
        if technical is None:
            continue
        for fing in list(technical.findall("fingering")):
            raw = fing.text or ""
            stripped = raw.strip()
            if stripped in _VALID_FINGERINGS:
                if raw != stripped:
                    fing.text = stripped
                    fixed += 1
                continue
            mapped = _FINGERING_OCR_MAP.get(stripped)
            if mapped is not None:
                fing.text = mapped
                fixed += 1
            else:
                technical.remove(fing)
                removed += 1
        _cleanup_empty_notations(note)
    return fixed, removed


def _note_to_rest(note: ET.Element) -> None:
    """Convert a pitched note into an equal-duration rest preserving measure length."""
    for tag in ("pitch", "tie", "stem", "beam", "notations", "accidental", "chord"):
        for child in list(note.findall(tag)):
            note.remove(child)
    if note.find("rest") is None:
        note.insert(0, ET.Element("rest"))


def _fix_out_of_range_notes(root: ET.Element) -> int:
    """Remove chord noise or convert standalone out-of-range notes to rests."""
    handled = 0
    for part in root.findall("part"):
        for measure in part.findall("measure"):
            notes = list(measure.findall("note"))
            for idx, note in enumerate(notes):
                pitch = _pitch_parts(note)
                if pitch is None:
                    continue
                midi = _midi_number(pitch)
                if _PIANO_LOW_MIDI <= midi <= _PIANO_HIGH_MIDI:
                    continue
                is_chord = note.find("chord") is not None
                next_is_chord = (
                    idx + 1 < len(notes) and notes[idx + 1].find("chord") is not None
                )
                if is_chord:
                    measure.remove(note)
                elif next_is_chord:
                    # Promote the next chord note to anchor, then remove this note.
                    chord_tag = notes[idx + 1].find("chord")
                    if chord_tag is not None:
                        notes[idx + 1].remove(chord_tag)
                    measure.remove(note)
                else:
                    _note_to_rest(note)
                handled += 1
    return handled


def apply_score_metadata(
    root: ET.Element,
    *,
    title: str | None = None,
    tempo: int | None = None,
    only_if_missing_tempo: bool = False,
    key_fifths: int | None = None,
    time_beats: int | None = None,
    time_beat_type: int | None = None,
) -> dict[str, Any]:
    """Update or inject title, tempo, key signature and time signature."""
    updated: dict[str, Any] = {"tempoSet": None, "keySet": None, "timeSet": None, "titleSet": None}
    if title is not None and title.strip():
        clean_title = title.strip()[:160]
        work = root.find("work")
        if work is None:
            work = ET.Element("work")
            root.insert(0, work)
        _set_or_create_child(work, "work-title", clean_title)
        updated["titleSet"] = clean_title

    parts = root.findall("part")
    if not parts:
        return updated
    first_measure = parts[0].find("measure")
    if first_measure is None:
        return updated
    attrs = first_measure.find("attributes")
    if attrs is None:
        attrs = ET.Element("attributes")
        first_measure.insert(0, attrs)

    if key_fifths is not None:
        fifths = int(key_fifths)
        if not -7 <= fifths <= 7:
            raise ValueError(f"key fifths must be in -7..7, got {fifths}")
        key_el = attrs.find("key")
        if key_el is None:
            key_el = ET.SubElement(attrs, "key")
        _set_or_create_child(key_el, "fifths", str(fifths))
        updated["keySet"] = fifths

    if time_beats is not None and time_beat_type is not None:
        beats = int(time_beats)
        beat_type = int(time_beat_type)
        if beats < 1 or beats > 32 or beat_type not in (1, 2, 4, 8, 16, 32):
            raise ValueError(f"invalid time signature: {beats}/{beat_type}")
        time_el = attrs.find("time")
        if time_el is None:
            time_el = ET.SubElement(attrs, "time")
        _set_or_create_child(time_el, "beats", str(beats))
        _set_or_create_child(time_el, "beat-type", str(beat_type))
        updated["timeSet"] = f"{beats}/{beat_type}"

    if tempo is not None:
        bpm = int(tempo)
        if bpm < 20 or bpm > 320:
            raise ValueError(f"tempo BPM must be in 20..320, got {bpm}")
        existing_sounds = [
            s for s in root.iter("sound") if s.get("tempo") is not None
        ]
        has_valid = False
        for s in existing_sounds:
            try:
                if float(s.get("tempo") or "0") > 0:
                    has_valid = True
                    break
            except ValueError:
                continue
        if not (only_if_missing_tempo and has_valid):
            if existing_sounds and not only_if_missing_tempo:
                existing_sounds[0].set("tempo", str(bpm))
                for s in root.iter("per-minute"):
                    s.text = str(bpm)
                    break
            else:
                direction = ET.Element("direction", {"placement": "above"})
                dt = ET.SubElement(direction, "direction-type")
                metro = ET.SubElement(dt, "metronome")
                _set_or_create_child(metro, "beat-unit", "quarter")
                _set_or_create_child(metro, "per-minute", str(bpm))
                ET.SubElement(direction, "sound", {"tempo": str(bpm)})
                insert_pos = 1 if len(first_measure) > 0 and first_measure[0].tag == "attributes" else 0
                first_measure.insert(insert_pos, direction)
            updated["tempoSet"] = bpm

    return updated


def postprocess_element(
    root: ET.Element,
    options: PostprocessOptions | None = None,
) -> dict[str, Any]:
    """Apply safe Cadence fixes in place and return a compact JSON report."""
    opts = options or PostprocessOptions()
    _strip_namespaces(root)
    report: dict[str, Any] = {
        "mergedParts": False,
        "removedTies": 0,
        "fixedFingerings": 0,
        "removedFingerings": 0,
        "removedOutOfRange": 0,
        "tempoSet": None,
        "keySet": None,
        "timeSet": None,
        "titleSet": None,
        "actions": [],
    }
    if opts.merge_piano_parts and _merge_two_piano_parts(root):
        report["mergedParts"] = True
        report["actions"].append("merged 2 parts into 1 part × 2 staves")
    if opts.fix_unmatched_ties:
        removed_ties = _fix_unmatched_ties(root)
        report["removedTies"] = removed_ties
        if removed_ties:
            report["actions"].append(f"removed {removed_ties} unmatched tie(s)")
    if opts.clean_fingerings:
        fixed, removed = _clean_fingerings(root)
        report["fixedFingerings"] = fixed
        report["removedFingerings"] = removed
        if fixed or removed:
            report["actions"].append(
                f"fingerings: fixed {fixed}, removed {removed}"
            )
    if opts.fix_out_of_range:
        oor = _fix_out_of_range_notes(root)
        report["removedOutOfRange"] = oor
        if oor:
            report["actions"].append(f"handled {oor} out-of-range note(s)")

    tempo_val = opts.force_tempo if opts.force_tempo is not None else opts.default_tempo
    meta_res = apply_score_metadata(
        root,
        title=opts.title,
        tempo=tempo_val,
        only_if_missing_tempo=(opts.force_tempo is None and opts.default_tempo is not None),
        key_fifths=opts.key_fifths,
        time_beats=opts.time_beats,
        time_beat_type=opts.time_beat_type,
    )
    report.update(meta_res)
    if meta_res["tempoSet"] is not None:
        report["actions"].append(f"set tempo={meta_res['tempoSet']} BPM")
    if meta_res["keySet"] is not None:
        report["actions"].append(f"set key fifths={meta_res['keySet']}")
    if meta_res["timeSet"] is not None:
        report["actions"].append(f"set time={meta_res['timeSet']}")
    if meta_res["titleSet"] is not None:
        report["actions"].append("updated work title")
    return report


def serialize_partwise_bytes(root: ET.Element) -> bytes:
    """Serialize an ElementTree root as UTF-8 no-BOM MusicXML bytes."""
    body = ET.tostring(root, encoding="utf-8", xml_declaration=False)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + body
