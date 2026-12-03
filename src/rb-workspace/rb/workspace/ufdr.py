"""Read a Cellebrite UFDR without mounting it: zip members + streamed report.xml."""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree.ElementTree import iterparse

SIG = b"PK\x03\x04"


@dataclass
class UfdrMember:
    zip_member: str
    device_path: str | None = None
    fs_name: str | None = None
    deleted_state: str | None = None
    report_md5: str | None = None
    report_sha256: str | None = None
    mtime: str | None = None
    size: int = 0


@dataclass
class UfdrIndex:
    members: list[UfdrMember] = field(default_factory=list)
    device_name: str | None = None
    meta: dict = field(default_factory=dict)


def open_zip(path: str | Path) -> zipfile.ZipFile:
    """Open the embedded zip, tolerating a non-zip prefix (as UFDRMount does)."""
    with open(path, "rb") as f:
        head = f.read(1 << 20)
    off = head.find(SIG)
    if off <= 0:
        return zipfile.ZipFile(path)
    data = Path(path).read_bytes()[off:]
    return zipfile.ZipFile(io.BytesIO(data))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def index_ufdr(path: str | Path) -> UfdrIndex:
    z = open_zip(path)
    names = set(z.namelist())
    idx = UfdrIndex()
    tagged: dict[str, UfdrMember] = {}
    report = next((n for n in names if n.lower().endswith("report.xml")), None)
    if report:
        case_fields: dict[str, str] = {}
        with z.open(report) as fh:
            for _ev, el in iterparse(fh, events=("end",)):
                tag = _local(el.tag)
                if tag == "field" and el.get("fieldType") not in (None, "None"):
                    case_fields[el.get("fieldType")] = (el.text or "").strip()
                elif tag == "item" and el.get("name") == "DeviceInfoSelectedManufacturer":
                    idx.meta["manufacturer"] = (el.text or "").strip()
                elif tag == "file":
                    m = UfdrMember(zip_member="")
                    m.fs_name = el.get("fs")
                    m.device_path = el.get("path")
                    m.deleted_state = el.get("deleted")
                    m.size = int(el.get("size") or 0)
                    for sub in el.iter():
                        st = _local(sub.tag)
                        if st == "timestamp" and sub.get("name") == "ModifyTime":
                            m.mtime = (sub.text or "").strip() or None
                        if st == "item":
                            n = sub.get("name")
                            v = (sub.text or "").strip()
                            if n == "Local Path":
                                m.zip_member = v.replace("\\", "/")
                            elif n == "MD5" and v:
                                m.report_md5 = v.lower()
                            elif n == "SHA256" and v:
                                m.report_sha256 = v.lower()
                    if m.zip_member and m.zip_member in names:
                        tagged[m.zip_member] = m
                        if m.fs_name and not idx.device_name:
                            idx.device_name = m.fs_name
                    el.clear()
        idx.meta["case_fields"] = case_fields
    for n in sorted(names):
        if n.endswith("/") or n == report:
            continue
        if n in tagged:
            idx.members.append(tagged[n])
        elif n.startswith("files/"):  # untagged members still count as evidence
            idx.members.append(UfdrMember(zip_member=n, size=z.getinfo(n).file_size))
    z.close()
    return idx
