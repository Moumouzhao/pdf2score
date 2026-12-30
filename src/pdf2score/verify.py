"""MusicXML QC summary for Cadence v1.2.

This module never prints or returns raw XML. It emits only the compact JSON
summary required by the project contract.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .mxl import MxlError, read_musicxml_bytes

SUMMARY_KEYS = (
    "format",
    "partCount",
    "staffCount",
    "measureCount",
    "noteCount",
    "hasTempo",
    "validFingerings",
    "invalidFingerings",
    "outOfRangeNotes",
    "unmatchedTies",
    "warnings",
)

_STEP_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_PIANO_LOW_MIDI = 21   # A0
_PIANO_HIGH_MIDI = 108  # C8
_VALID_FINGERINGS = {"1", "2", "3", "4", "5"}


class VerifyError(RuntimeError):
    """Raised when a MusicXML file cannot be opened or parsed."""


def _local_name(tag: Any) -> str:
    text = str(tag)
    return text.rsplit("}", 1)[-1] if "}" in text else text


def _strip_namespaces(root: ET.Element) -> None:
    for elem in root.iter():
        if isinstance(elem.tag, str):
            elem.tag = _local_name(elem.tag)


def _load_root(path: Path | str) -> ET.Element:
    try:
        raw = read_musicxml_bytes(path)
    except (OSError, MxlError) as exc:
        raise VerifyError(str(exc)) from exc
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise VerifyError(f"malformed MusicXML: {exc}") from exc
    _strip_namespaces(root)
    return root


def _staff_count_for_part(part: ET.Element) -> int:
    declared: list[int] = []
    for elem in part.iter("staves"):
        text = (elem.text or "").strip()
        if text.isdigit() and int(text) > 0:
            declared.append(int(text))
    used: list[int] = []
    for note in part.iter("note"):
        staff = note.find("staff")
        if staff is not None and staff.text and staff.text.strip().isdigit():
            value = int(staff.text.strip())
            if value > 0:
                used.append(value)
    return max(declared + used + [1])


def _has_positive_int(parent: ET.Element, tag: str) -> bool:
    for elem in parent.iter(tag):
        text = (elem.text or "").strip()
        if text.isdigit() and int(text) > 0:
            return True
    return False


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


def _tie_key(
    part_index: int,
    note: ET.Element,
    pitch_parts: tuple[str, float, int],
) -> tuple[Any, ...]:
    staff_el = note.find("staff")
    voice_el = note.find("voice")
    staff = (staff_el.text or "").strip() if staff_el is not None else "1"
    voice = (voice_el.text or "").strip() if voice_el is not None else "1"
    step, alter, octave = pitch_parts
    return (part_index, staff, voice, step, round(alter, 6), octave)


def verify_element(root: ET.Element) -> dict[str, Any]:
    """Return the 11-field Cadence QC summary for a parsed XML root element."""
    _strip_namespaces(root)
    format_name = _local_name(root.tag) if isinstance(root.tag, str) else "unknown"
    warnings: list[str] = []
    if format_name != "score-partwise":
        warnings.append("root element is not score-partwise")

    parts = root.findall("part")
    part_count = len(parts)
    if part_count == 0:
        warnings.append("no parts found")

    staff_count = 0
    measure_counts: list[int] = []
    note_count = 0
    incomplete_pitch_count = 0
    out_of_range = 0
    unmatched_ties = 0
    has_key = False
    has_time = False
    unsupported_tie_types: set[str] = set()
    open_ties: dict[tuple[Any, ...], int] = defaultdict(int)

    for part_index, part in enumerate(parts):
        measures = part.findall("measure")
        measure_counts.append(len(measures))
        staff_count += _staff_count_for_part(part)
        if not _has_positive_int(part, "divisions"):
            warnings.append(f"missing <divisions> in part {part_index + 1}")
        if any(True for _ in part.iter("key")):
            has_key = True
        if any(True for _ in part.iter("time")):
            has_time = True

        for measure in measures:
            for note in measure.findall("note"):
                if note.find("pitch") is None:
                    continue
                note_count += 1
                pitch_parts = _pitch_parts(note)
                if pitch_parts is None:
                    incomplete_pitch_count += 1
                    continue
                midi = _midi_number(pitch_parts)
                if midi < _PIANO_LOW_MIDI or midi > _PIANO_HIGH_MIDI:
                    out_of_range += 1
                key = _tie_key(part_index, note, pitch_parts)
                for tie in note.findall("tie"):
                    tie_type = (tie.get("type") or "").strip().lower()
                    if tie_type == "start":
                        open_ties[key] += 1
                    elif tie_type == "stop":
                        if open_ties[key] > 0:
                            open_ties[key] -= 1
                        else:
                            unmatched_ties += 1
                    elif tie_type:
                        unsupported_tie_types.add(tie_type)

    unmatched_ties += sum(open_ties.values())
    measure_count = max(measure_counts) if measure_counts else 0

    has_tempo = False
    for sound in root.iter("sound"):
        tempo = sound.get("tempo")
        if tempo is None:
            continue
        try:
            if float(tempo) > 0:
                has_tempo = True
        except ValueError:
            continue

    valid_fingerings = 0
    invalid_fingerings = 0
    for fingering in root.iter("fingering"):
        if (fingering.text or "").strip() in _VALID_FINGERINGS:
            valid_fingerings += 1
        else:
            invalid_fingerings += 1

    if part_count > 0:
        accepted_layout = (part_count == 1 and staff_count == 2) or (
            part_count == 2 and staff_count == 2
        )
        if not accepted_layout:
            warnings.append(f"layout check: parts={part_count}, staves={staff_count}")
        if not has_key:
            warnings.append("missing <key>")
        if not has_time:
            warnings.append("missing <time>")
        if not has_tempo:
            warnings.append("missing <sound tempo>")
        if len(parts) > 1 and len(set(measure_counts)) > 1:
            warnings.append("parts have different measure counts")
    if incomplete_pitch_count:
        warnings.append(f"notes with incomplete pitch: {incomplete_pitch_count}")
    if invalid_fingerings:
        warnings.append(f"invalid fingerings: {invalid_fingerings}")
    if out_of_range:
        warnings.append(f"out-of-range notes: {out_of_range}")
    if unmatched_ties:
        warnings.append(f"unmatched ties: {unmatched_ties}")
    for tie_type in sorted(unsupported_tie_types):
        warnings.append(f"unsupported tie type: {tie_type}")

    summary = {
        "format": format_name,
        "partCount": part_count,
        "staffCount": staff_count,
        "measureCount": measure_count,
        "noteCount": note_count,
        "hasTempo": has_tempo,
        "validFingerings": valid_fingerings,
        "invalidFingerings": invalid_fingerings,
        "outOfRangeNotes": out_of_range,
        "unmatchedTies": unmatched_ties,
        "warnings": warnings,
    }
    assert tuple(summary.keys()) == SUMMARY_KEYS
    return summary


def verify_xml_bytes(raw: bytes) -> dict[str, Any]:
    """Parse raw MusicXML bytes and return the 11-field QC summary."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise VerifyError(f"malformed MusicXML: {exc}") from exc
    return verify_element(root)


def verify_file(path: Path | str) -> dict[str, Any]:
    """Return the 11-field Cadence QC summary for a .mxl/.musicxml file."""
    return verify_element(_load_root(path))


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(
        prog="verify_musicxml.py",
        description="Emit a compact JSON QC summary for a MusicXML/.mxl file (never XML text).",
    )
    parser.add_argument("file", help="path to .mxl, .musicxml, or .xml")
    parser.add_argument("--json", action="store_true", help="emit JSON summary (default)")
    args = parser.parse_args(argv)
    try:
        summary = verify_file(args.file)
    except VerifyError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        return 1
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
