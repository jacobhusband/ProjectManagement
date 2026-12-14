"""Account-specific CAD starting sets. Only trusted source folders supply files."""
import shutil
import tempfile
import re
from pathlib import Path


NOVI = "260944 Charles Schwab - Shoppes at College Park, Novi, MI"
POWER = "E2.1 POWER AND SYSTEM PLAN.dwg"
POWER_FOLDER = "Schwab E2.1"
SCHWAB = {
    "id": "@account/schwab",
    "label": "Charles Schwab · branch prototype",
    "instructions": [
        "Keep the 30 × 42 layouts, notes, legends, view titles and detail numbers. A DWG can contain several sheets.",
        "E2.1 uses view 1 at lower left and notes at right. Retain device alignment and seminar A/V where applicable. Check beverage, lobby and greeter details against this location.",
        "Review device dimensions, elevations, HVAC, roof, telecom, energy and ceiling coordination for scope. The prototype and Novi sheet lists differ.",
        "Working copies retain source design and references. Replace the site plan geometry, circuits, Xrefs, titleblock, project data and issue information. Review notes and remove old seals and signatures before plotting.",
    ],
}


def schwab_sources(template_root):
    yield Path(template_root) / "Charles Schwab", "CAD Template"
    yield Path.home() / "Documents" / "Local Projects" / NOVI / "Electrical", "Novi 260944 (local)"
    yield Path(r"M:\HHDA\Charles Schwab") / NOVI / "Electrical", "Novi 260944 (server)"


def account_set(project_root, project_name, template_root):
    parts = re.split(r"[\\/]+", str(project_root).rstrip("/\\"))
    if not (any(re.search(r"\bcharles[\s_-]+schwab\b", text, re.I)
                for text in (project_name or "", parts[-1]))
            or any(p.casefold() == "charles schwab" for p in parts[:-1])):
        return None
    for folder, label in schwab_sources(template_root):
        try:
            names = sorted((f.name for f in folder.iterdir()
                            if re.fullmatch(r"E(?:_MEP)?\d+\.\d+(?:[ _-].*)?\.dwg", f.name, re.I)
                            and f.is_file() and not f.is_symlink()), key=str.casefold)
        except OSError:
            continue
        if not any(re.match(r"E2\.1(?=[ ._-])", name, re.I) for name in names):
            continue
        return dict(SCHWAB, folder=str(folder), sourceLabel=label, preserve=True,
                    sheets=[{"fileName": n} for n in names],
                    optional=[n for n in names if re.match(r"E(?:_MEP|6\.)", n, re.I)])
    return dict(SCHWAB, folder="", sourceLabel="No editable branch set found",
                preserve=True, sheets=[], optional=[])


def validate_selection(account, request):
    if not account or not account["sheets"]:
        raise ValueError("Schwab source unavailable. Refresh Start Project.")
    if request.get("accountSource") != account["folder"] or request.get("accountFiles") != [
            sheet["fileName"] for sheet in account["sheets"]]:
        raise ValueError("The branch source changed. Refresh Start Project to review it.")
    if request.get("autoSetupBackgrounds") or request.get("includeTitleblock"):
        raise ValueError("Generic backgrounds and titleblocks cannot be applied to the branch set.")


def power_inputs(account, xrefs, project_id):
    """Select exactly one coordinated HHDA base and titleblock pair."""
    if (not account or not account["sourceLabel"].startswith("Novi ") or
            not project_id or str(project_id) == "260944" or
            not any(s["fileName"] == POWER for s in account["sheets"])):
        return None
    try:
        files = {p.name.casefold(): p.name for p in Path(xrefs).iterdir()
                 if p.is_file() and not p.is_symlink()} if xrefs else {}
    except OSError:
        return None
    pairs = []
    for key, name in files.items():
        if not re.fullmatch(r"x-[a-z0-9._-]+_tb([ ]+[(]e[)])?[.]dwg", key):
            continue
        prefix = key.rsplit("_tb", 1)[0]
        base = files.get(prefix+"_bs.dwg") or files.get(prefix+"_bs (e).dwg")
        if base:
            pairs.append((base, name))
    if len(pairs) != 1:
        return None
    base, tb = pairs[0]
    return dict(base=base, titleblock=tb, logo=files.get("acies_engineering_logo.jpeg"),
                folder=POWER_FOLDER, drawing=POWER)


def clean_power(account, paths, project_id, selection, autocad_path="", notify=lambda msg: None):
    """Build and plot a single independent sheet before publishing any files."""
    import project_setup_cad as cad
    import project_setup

    inputs = power_inputs(account, paths["xrefsFolder"], project_id)
    if not inputs or selection != inputs:
        raise ValueError("Branch references changed or ambiguous. Refresh Start Project.")
    target = Path(paths["electricalFolder"]) / POWER_FOLDER
    if target.exists():
        raise FileExistsError(f"Existing folder left unchanged: {target}")
    acad = Path(cad.resolve_accoreconsole(autocad_path))
    dll = cad.clean_drawings.plugin_for(acad)
    with tempfile.TemporaryDirectory(prefix="schwab-power-") as temp:
        root = Path(temp)
        source = root / "source.dwg"
        shutil.copyfile(Path(account["folder"]) / POWER, source)
        sheet = root / "output" / POWER
        refs = sheet.parent / "Xrefs"
        refs.mkdir(parents=True)
        files = []
        for key in ("base", "titleblock", "logo"):
            if inputs[key]:
                local = (refs if key == "logo" else root) / inputs[key]
                shutil.copyfile(Path(paths["xrefsFolder"]) / inputs[key], local)
                if key == "logo":
                    # AutoCAD resolves relative image names against the input DWG
                    # while setting the path, then against the saved sheet on reopen.
                    (root / "Xrefs").mkdir()
                    shutil.copyfile(local, root / "Xrefs" / inputs[key])
                else:
                    files.append(str(local))
        import schwab_scope
        import schwab_set
        scope = schwab_scope.evidence(paths, inputs["base"])
        rcp = schwab_set.references(paths["xrefsFolder"], inputs["base"]).get("Branch-RCP.dwg")
        if scope and rcp:
            shutil.copyfile(Path(paths["xrefsFolder"])/rcp, root/"scope-rcp.dwg")
        else:
            scope = {}
        scope_setup = schwab_scope.setup(scope, files[0], root/"scope-rcp.dwg")
        notify("Replacing Novi plan geometry and retaining Schwab notes and details...")
        result = cad.clean_drawings.run_worker(acad, dll, source, dict(
            Operation="setup-apply", Output=str(sheet), Files=files,
            Setup=dict(SchwabPowerOnly=True, CurrentNumber=str(project_id), **scope_setup)), root)
        if result.get("layout") != "E2.1" or not result.get("erased") or not result.get("kept"):
            raise ValueError("The CAD worker did not confirm branch cleanup.")
        result["scopeEvidence"] = scope
        notify("Plotting the cleaned E2.1 for review...")
        cad.clean_drawings.run_worker(acad, dll, sheet, dict(
            Operation="plot-review", Output=str(root / "plot"), Width=42, Height=30,
            Layouts=["E2.1"]), root)
        pdf = sheet.with_suffix(".pdf")
        shutil.copyfile(root / "plot" / "0000.pdf", pdf)
        products = [refs / "Branch-Base.dwg", refs / "Branch-TB.dwg", pdf, sheet]
        if inputs["logo"]:
            products.insert(0, refs / inputs["logo"])
        if not all(p.is_file() and p.stat().st_size for p in products):
            raise ValueError("Incomplete branch output.")
        target.mkdir(parents=True, exist_ok=False)
        (target / "Xrefs").mkdir()
        copied = []
        for product in products:
            dest = target / product.relative_to(sheet.parent)
            project_setup._copy_no_overwrite(product, dest)
            copied.append(str(dest))
    return dict(status="success", electricalFolder=str(target), copied=copied,
                created=[str(target)], failed=[], skipped=[], cleanup=result,
                message="Created E2.1 and review PDF. " + (
                    "Verify existing areas on E-EXISTING-REVIEW and check retained notes."
                    if result.get("shaded") else "No verified shading boundary. Check scope manually."))
