"""MusicXML normalization and .mxl packaging.

Cadence v1.2 contract:
- MusicXML is UTF-8 without BOM and uses a <score-partwise> root.
- .mxl contains META-INF/container.xml using forward slashes only.
- The rootfile name inside .mxl is ASCII and has no directory traversal.
"""

from __future__ import annotations

import os
import re
import secrets
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .paths import ensure_dir

CONTAINER_PATH = "META-INF/container.xml"
DEFAULT_MAIN_NAME = "score.musicxml"
MAX_XML_BYTES = 50 * 1024 * 1024
MAX_CONTAINER_BYTES = 1 * 1024 * 1024
_ROOTFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(?:musicxml|xml)$")
_XML_ENCODING_RE = re.compile(
    r'(<\?xml[^>]*?\bencoding\s*=\s*["\'])[^"\']*(["\'])',
    re.IGNORECASE | re.DOTALL,
)


class MxlError(ValueError):
    """Raised when MusicXML/.mxl input or packaging violates the contract."""


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def is_ascii_rootfile(name: str) -> bool:
    return bool(_ROOTFILE_RE.fullmatch(name))


def normalize_musicxml(data: bytes | str) -> tuple[bytes, ET.Element]:
    """Return UTF-8 no-BOM score-partwise bytes and its parsed root element."""
    if isinstance(data, str):
        text = data.lstrip("\ufeff").lstrip()
    else:
        try:
            text = data.decode("utf-8-sig").lstrip()
        except UnicodeDecodeError as exc:
            raise MxlError("MusicXML is not valid UTF-8") from exc
    if not text:
        raise MxlError("MusicXML is empty")

    if text.startswith("<?xml"):
        match = re.match(r"<\?xml[^>]*\?>", text, re.DOTALL)
        if not match:
            raise MxlError("invalid XML declaration")
        decl = match.group(0)
        if re.search(r"\bencoding\s*=", decl, re.IGNORECASE):
            decl = _XML_ENCODING_RE.sub(r"\1UTF-8\2", decl, count=1)
        else:
            decl = decl[:-2].rstrip() + ' encoding="UTF-8"?>'
        text = decl + text[match.end() :]
    else:
        text = '<?xml version="1.0" encoding="UTF-8"?>\n' + text

    raw = text.encode("utf-8")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise MxlError(f"malformed MusicXML: {exc}") from exc
    if _local_name(root.tag) != "score-partwise":
        raise MxlError(
            f"MusicXML root must be score-partwise, got {_local_name(root.tag)}"
        )
    return raw, root


def normalize_musicxml_bytes(data: bytes | str) -> bytes:
    """Return UTF-8 no-BOM score-partwise bytes with an explicit XML declaration."""
    raw, _ = normalize_musicxml(data)
    return raw


def build_container_xml(rootfile_name: str = DEFAULT_MAIN_NAME) -> bytes:
    if not is_ascii_rootfile(rootfile_name):
        raise MxlError(
            "rootfile name must be ASCII and match [A-Za-z0-9._-]+.(musicxml|xml)"
        )
    text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<container>\n"
        "  <rootfiles>\n"
        f'    <rootfile full-path="{rootfile_name}" '
        'media-type="application/vnd.recordare.musicxml+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )
    return text.encode("utf-8")


def _normalize_member_path(name: str) -> str:
    normalized = name.replace("\\", "/")
    if not normalized or normalized.startswith("/") or ":" in normalized:
        raise MxlError(f"unsafe rootfile path: {name}")
    parts = [part for part in normalized.split("/") if part]
    if not parts or any(part in ("..", ".") for part in parts):
        raise MxlError(f"unsafe rootfile path: {name}")
    return "/".join(parts)


def _read_zip_member_limited(
    zf: zipfile.ZipFile, member: str, max_bytes: int
) -> bytes:
    info = zf.getinfo(member)
    if info.file_size > max_bytes:
        raise MxlError(
            f"member exceeds size limit ({info.file_size} > {max_bytes}): {member}"
        )
    with zf.open(member, "r") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise MxlError(f"member exceeds size limit ({max_bytes} bytes): {member}")
    return data


def pack_mxl(
    xml_data: bytes | str,
    dest: Path | str,
    main_name: str = DEFAULT_MAIN_NAME,
    *,
    already_normalized: bool = False,
) -> Path:
    """Normalize MusicXML and write a deterministic-structure .mxl archive."""
    if not is_ascii_rootfile(main_name):
        raise MxlError(
            "rootfile name must be ASCII and match [A-Za-z0-9._-]+.(musicxml|xml)"
        )
    raw = (
        xml_data
        if already_normalized and isinstance(xml_data, bytes)
        else normalize_musicxml_bytes(xml_data)
    )
    dest_path = Path(dest)
    ensure_dir(dest_path.parent)
    tmp = dest_path.with_name(f"{dest_path.name}.tmp-{secrets.token_hex(3)}")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(CONTAINER_PATH, build_container_xml(main_name))
            zf.writestr(main_name, raw)
        os.replace(tmp, dest_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return dest_path


def read_mxl_xml_bytes(path: Path | str, *, max_bytes: int = MAX_XML_BYTES) -> bytes:
    """Extract the rootfile bytes referenced by META-INF/container.xml."""
    src = Path(path)
    try:
        with zipfile.ZipFile(src, "r") as zf:
            names = zf.namelist()
            if CONTAINER_PATH not in names:
                raise MxlError("missing META-INF/container.xml in .mxl")
            container = _read_zip_member_limited(
                zf, CONTAINER_PATH, min(max_bytes, MAX_CONTAINER_BYTES)
            )
            try:
                root = ET.fromstring(container)
            except ET.ParseError as exc:
                raise MxlError(f"malformed META-INF/container.xml: {exc}") from exc
            rootfile = None
            for elem in root.iter():
                if _local_name(elem.tag) == "rootfile" and elem.get("full-path"):
                    rootfile = elem.get("full-path")
                    break
            if not rootfile:
                raise MxlError("container.xml has no rootfile full-path")
            member = _normalize_member_path(rootfile)
            lookup = {name.replace("\\", "/"): name for name in names}
            actual = lookup.get(member)
            if actual is None:
                raise MxlError(f"rootfile not found in .mxl: {member}")
            return _read_zip_member_limited(zf, actual, max_bytes)
    except zipfile.BadZipFile as exc:
        raise MxlError("invalid .mxl zip archive") from exc


def read_musicxml_bytes(path: Path | str, *, max_bytes: int = MAX_XML_BYTES) -> bytes:
    """Read raw XML bytes from .mxl, .musicxml, or .xml."""
    src = Path(path)
    suffix = src.suffix.lower()
    if suffix == ".mxl":
        return read_mxl_xml_bytes(src, max_bytes=max_bytes)
    if suffix in (".musicxml", ".xml"):
        size = src.stat().st_size
        if size > max_bytes:
            raise MxlError(
                f"MusicXML exceeds size limit ({size} > {max_bytes}): {src.name}"
            )
        return src.read_bytes()
    raise MxlError(f"unsupported MusicXML extension: {src.suffix or '(none)'}")


def write_musicxml(
    xml_data: bytes | str,
    dest: Path | str,
    *,
    already_normalized: bool = False,
) -> Path:
    """Write normalized UTF-8 no-BOM MusicXML atomically."""
    raw = (
        xml_data
        if already_normalized and isinstance(xml_data, bytes)
        else normalize_musicxml_bytes(xml_data)
    )
    dest_path = Path(dest)
    ensure_dir(dest_path.parent)
    tmp = dest_path.with_name(f"{dest_path.name}.tmp-{secrets.token_hex(3)}")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, dest_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return dest_path


def repack_to_mxl(
    raw_path: Path | str,
    dest: Path | str,
    main_name: str = DEFAULT_MAIN_NAME,
) -> Path:
    """Read a raw .mxl/.musicxml exported by an engine and repack it cleanly."""
    return pack_mxl(read_musicxml_bytes(raw_path), dest, main_name=main_name)
