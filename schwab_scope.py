"""Corroborate Schwab ceiling-layer scope with the architectural A1.1 sheet."""
from pathlib import Path
import re

PLAN_CODES = {"MEP1.1", "E1.1", "E2.1", "E2.2", "E5.2"}


def classify(text, prefix):
    match = re.fullmatch(r"(\d+)-(\d+)", prefix)
    if not match:
        return None
    text = " ".join(text.upper().split())
    project = rf"\b{match[1]}[.-]0*{int(match[2])}\b"
    if not re.search(project, text) or not re.search(r"\bA1\.1\b", text):
        return None
    if "REFLECTED CEILING" not in text or "NEW 24" not in text:
        return None
    if "NO NEW WORK IN THIS ROOM" in text and "EXISTING GRID CEILING" in text:
        return "no-work"
    if "THROUGHOUT EXISTING SUITE" in text and "CEILING TILE AND GRID TO REMAIN" in text:
        return "remain"
    return None


def evidence(paths, base):
    import pymupdf
    xrefs = Path(paths["xrefsFolder"])
    arch = Path(paths.get("archFolder") or xrefs.parent / "Arch")
    prefix = base[2:base.lower().rindex("_bs")]
    if not arch.is_dir():
        return {}
    matches = []
    for pdf in arch.rglob("*.pdf"):
        if not re.search(r"A1[.]1|bkdgs|background|combined|architectural", pdf.name, re.I):
            continue
        if re.search(r"landlord|record drawings|\bLL\b", str(pdf.relative_to(arch)), re.I):
            continue
        try:
            with pymupdf.open(pdf) as doc:
                for index in range(min(len(doc), 60)):
                    kind = classify(doc[index].get_text(), prefix)
                    if kind:
                        matches.append((kind, str(pdf), index + 1))
        except (OSError, ValueError, RuntimeError):
            continue
    if len({entry[0] for entry in matches}) != 1:
        return {}
    kind, name, page = matches[0]
    return dict(kind=kind, pdf=name, page=page)


def setup(evidence, base, ceiling):
    if not evidence or not ceiling:
        return {}
    return dict(ScopeEvidence=evidence["kind"], ScopeBase=str(base), ScopeRcp=str(ceiling))
