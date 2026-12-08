"""Read project folders confirmed in the ACIES AutoCAD ribbon."""

import json
import os

PROJECT_MAP_DIRNAME = ".acies"
PROJECT_MAP_FILENAME = "project-map.json"


def read_project_map_folder(project_root, role):
    """The folder someone confirmed for ``role`` ("arch", "xrefs", "electrical", ...).

    Returns "" when nothing was confirmed or the confirmed folder no longer exists.
    Paths in the map are relative to the project folder, so a Work Locally copy
    resolves to its own folders.
    """
    root = str(project_root or "").strip()
    key = str(role or "").strip()
    if not root or not key:
        return ""
    path = os.path.join(root, PROJECT_MAP_DIRNAME, PROJECT_MAP_FILENAME)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return ""
    folders = data.get("folders") if isinstance(data, dict) else None
    if not isinstance(folders, dict):
        return ""
    entry = next(
        (value for name, value in folders.items() if str(name).lower() == key.lower()),
        None,
    )
    saved = entry.get("path") if isinstance(entry, dict) else entry
    saved = str(saved or "").strip()
    if not saved:
        return ""
    if saved == ".":
        resolved = root
    elif os.path.isabs(saved) or saved.startswith("\\\\"):
        resolved = saved
    else:
        resolved = os.path.join(root, saved)
    resolved = os.path.normpath(resolved)
    return resolved if os.path.isdir(resolved) else ""
