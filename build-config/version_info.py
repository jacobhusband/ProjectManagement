"""Generate Windows PE version-info metadata for PyInstaller executables.

Embedding complete version metadata (CompanyName, ProductName, FileDescription,
FileVersion, OriginalFilename) lets Windows Explorer, SmartScreen, and antivirus
engines identify the binary instead of flagging blank PE metadata.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional, Tuple

COMPANY_NAME = "ACIES Engineering"
PRODUCT_NAME = "ACIES Scheduler"
LEGAL_COPYRIGHT = "Copyright (c) ACIES Engineering"


def read_project_version(project_root: os.PathLike[str] | str) -> str:
    """Read the semantic version string from VERSION in ``project_root``."""
    version_path = Path(project_root) / "VERSION"
    raw = version_path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"VERSION file is empty: {version_path}")
    return raw


def parse_version_tuple(version_str: str) -> Tuple[int, int, int, int]:
    """Convert a version string like '2.5.3' into a 4-part Windows version tuple."""
    parts = [int(p) for p in re.findall(r"\d+", str(version_str or ""))[:4]]
    if not parts:
        raise ValueError(f"Invalid version string: {version_str!r}")
    while len(parts) < 4:
        parts.append(0)
    return (parts[0], parts[1], parts[2], parts[3])


def build_version_info(
    project_root: os.PathLike[str] | str,
    *,
    file_description: str,
    internal_name: str,
    original_filename: str,
    product_name: str = PRODUCT_NAME,
    company_name: str = COMPANY_NAME,
    legal_copyright: str = LEGAL_COPYRIGHT,
):
    """Return a PyInstaller ``VSVersionInfo`` structure for Windows builds.

    Returns ``None`` on non-Windows hosts where PyInstaller's Windows version
    resource helper is unavailable.
    """
    try:
        from PyInstaller.utils.win32.versioninfo import (
            FixedFileInfo,
            StringFileInfo,
            StringStruct,
            StringTable,
            VSVersionInfo,
            VarFileInfo,
            VarStruct,
        )
    except Exception:
        return None

    version_str = read_project_version(project_root)
    version_tuple = parse_version_tuple(version_str)
    four_part_version = ".".join(str(part) for part in version_tuple)

    return VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=version_tuple,
            prodvers=version_tuple,
            mask=0x3F,
            flags=0x0,
            OS=0x40004,  # VOS_NT_WINDOWS32
            fileType=0x1,  # VFT_APP
            subtype=0x0,
            date=(0, 0),
        ),
        kids=[
            StringFileInfo(
                [
                    StringTable(
                        "040904B0",
                        [
                            StringStruct("CompanyName", company_name),
                            StringStruct("FileDescription", file_description),
                            StringStruct("FileVersion", four_part_version),
                            StringStruct("InternalName", internal_name),
                            StringStruct("LegalCopyright", legal_copyright),
                            StringStruct("OriginalFilename", original_filename),
                            StringStruct("ProductName", product_name),
                            StringStruct("ProductVersion", version_str),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )
