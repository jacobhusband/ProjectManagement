import json
import os
import zipfile
import pytest
from pathlib import Path

import project_setup_cad
import project_setup


@pytest.mark.parametrize("failure", ["prep", "xref", "viewport", "race", ""])
def test_pending_lighting_sheet_preserves_existing_rcp(tmp_path, failure):
    arch, xrefs, elec, tpl = (tmp_path / name for name in ("Arch", "Xrefs", "Electrical", "Template"))
    for folder in (arch, xrefs, elec, tpl):
        folder.mkdir()
    acad = tmp_path / "accoreconsole.exe"
    acad.touch()
    name = "3969- A3- RCP.dwg"
    (arch / name).write_bytes(b"latest")
    (xrefs / name).write_bytes(b"older")
    (xrefs / ("ACIES-BG-01-" + name)).write_bytes(b"prior")
    sheet = elec / "E-2 Lighting.dwg"
    source = tpl / sheet.name
    source.write_bytes(b"blank")
    other = elec / "E-1 Power.dwg"
    other.write_bytes(b"existing")
    pending = {}
    summary = project_setup.execute_plan([
        dict(kind="sheet", source=str(source), target=str(target)) for target in (sheet, other)
    ], pending_sheets=pending)
    assert pending == {str(sheet): str(source)}
    assert not summary["copied"] and not sheet.exists()
    selection = project_setup_cad.discover_arch_backgrounds(arch, xrefs, acad)["recommended"]
    assert selection["rcpId"] == f"file::{arch / name}"
    selection["titleblockId"] = ""

    def worker(acad, dll, drawing, job, workspace):
        assert not sheet.exists()
        if job["Operation"] == "setup-inspect":
            return {"files": []}
        if job["Operation"] == "setup-prep-xref":
            assert drawing.read_bytes() == b"latest"
            if not failure:
                (xrefs / ("ACIES-BG-02-" + name)).write_bytes(b"concurrent")
            if failure != "prep":
                Path(job["Output"]).write_bytes(b"clean")
            return {"modelExtents": dict(minX=0, minY=0, maxX=1200, maxY=600)}
        assert job["Operation"] == "setup-apply"
        prefix = "ACIES-BG-02-" if failure else "ACIES-BG-03-"
        assert job["Setup"]["Xrefs"][0]["Path"] == "..\\Xrefs\\" + prefix + name
        assert (workspace / "Xrefs" / (prefix + name)).read_bytes() == b"clean"
        if failure == "race":
            sheet.write_bytes(b"user")
        Path(job["Output"]).write_bytes(b"configured")
        return {"attachedXrefs": int(failure != "xref"), "viewportCreated": failure != "viewport"}

    def apply():
        return project_setup_cad.apply_backgrounds(
            copied_sheets=[], pending_sheets=pending, electrical_folder=elec, xrefs_folder=xrefs,
            template_folder=tpl, arch_folder=arch, style="E-0", selection=selection,
            autocad_path=acad, worker=worker, dll=Path("fake.dll"))

    if failure == "prep":
        with pytest.raises(ValueError, match="prepared Xref"):
            apply()
        assert not sheet.exists()
    else:
        result = apply()
        assert bool(result["failed"]) == bool(failure)
        if failure == "race":
            assert sheet.read_bytes() == b"user"
        elif failure:
            assert not sheet.exists()
        else:
            assert sheet.read_bytes() == b"configured"
            assert result["sheetsConfigured"][0]["file"] == str(sheet)
            assert (xrefs / ("ACIES-BG-02-" + name)).read_bytes() == b"concurrent"
            assert (xrefs / ("ACIES-BG-03-" + name)).read_bytes() == b"clean"
    assert other.read_bytes() == b"existing"
    assert source.read_bytes() == b"blank"
    assert (xrefs / name).read_bytes() == b"older"
    assert (xrefs / ("ACIES-BG-01-" + name)).read_bytes() == b"prior"


@pytest.mark.parametrize("match", [True, False])
def test_electrical_border_is_shared_only_for_matched_sheet_fields(tmp_path, match):
    arch, xrefs, elec, tpl = (tmp_path / name for name in ("Arch", "Xrefs", "Electrical", "Template"))
    for folder in (arch, xrefs, elec, tpl):
        folder.mkdir()
    acad = tmp_path / "accoreconsole.exe"
    acad.touch()
    (xrefs / "x-TB.dwg").write_bytes(b"original")
    (xrefs / "ACIES-BG-01-E-TB.dwg").write_bytes(b"prior")
    names = ["E-0 Cover.dwg", "E-5 Schedules.dwg"]
    manifest = {"sheets": [{"fileName": n, "defaultSheetTitle": n[4:-4]} for n in names]}
    (tpl / "template_manifest.json").write_text(json.dumps(manifest))
    for name in names:
        (tpl / name).write_bytes(b"template")

    def worker(acad, dll, drawing, job, workspace):
        assert job["Operation"] == "setup-apply"
        assert not job.get("AlignTitleblockGuides")
        path = Path(job["ElectricalBorder"])
        assert path == workspace / "Xrefs" / "ACIES-BG-02-E-TB.dwg"
        Path(job["Output"]).write_bytes(b"sheet")
        if not match:
            return {}
        if not path.exists():
            path.write_bytes(b"blank attributes")
        return {"electricalBorder": path.name}

    result = project_setup_cad.apply_backgrounds(
        copied_sheets=[], pending_sheets={elec / n: tpl / n for n in names},
        electrical_folder=elec, xrefs_folder=xrefs, template_folder=tpl, arch_folder=arch,
        style="E-0", selection={"titleblockId": ""}, autocad_path=acad, worker=worker, dll=Path("fake.dll"))
    assert not result["failed"] and len(result["sheetsConfigured"]) == 2
    assert (xrefs / "x-TB.dwg").read_bytes() == b"original"
    assert (xrefs / "ACIES-BG-01-E-TB.dwg").read_bytes() == b"prior"
    variant = xrefs / "ACIES-BG-02-E-TB.dwg"
    assert variant.exists() == match
    if match:
        assert variant.read_bytes() == b"blank attributes"
        assert result["electricalBorder"] == str(variant)


def test_load_template_manifest_reads_file(tmp_path):
    manifest_file = tmp_path / "template_manifest.json"
    manifest_file.write_text(
        json.dumps({"schemaVersion": 1, "sheets": [{"fileName": "E-1 Power.dwg", "archBackground": "floor_plan"}]}),
        encoding="utf-8",
    )
    loaded = project_setup_cad.load_template_manifest(str(tmp_path))
    assert loaded["schemaVersion"] == 1
    assert loaded["sheets"][0]["archBackground"] == "floor_plan"


def test_discover_arch_backgrounds_classifies_loose_dwgs(tmp_path):
    arch = tmp_path / "Arch" / "2026-12-01 Permit"
    xrefs = tmp_path / "Xrefs"
    arch.mkdir(parents=True)
    xrefs.mkdir(parents=True)

    (arch / "x-TB 30x42.dwg").write_bytes(b"dwg")
    (arch / "A1.0 Floor Plan.dwg").write_bytes(b"dwg")
    (arch / "A2.0 Reflected Ceiling Plan RCP.dwg").write_bytes(b"dwg")
    (arch / "A0.1 Site Plan.dwg").write_bytes(b"dwg")
    (arch / "A4.0 Exterior Elevations.dwg").write_bytes(b"dwg")

    info = project_setup_cad.discover_arch_backgrounds(str(tmp_path / "Arch"), str(xrefs))
    rec = info["recommended"]
    assert rec["titleblockId"].endswith("x-TB 30x42.dwg")
    assert rec["floorPlanId"].endswith("A1.0 Floor Plan.dwg")
    assert rec["rcpId"].endswith("A2.0 Reflected Ceiling Plan RCP.dwg")
    assert rec["sitePlanId"].endswith("A0.1 Site Plan.dwg")


def test_discover_arch_backgrounds_falls_back_to_newest_zip(tmp_path):
    arch = tmp_path / "Arch"
    xrefs = tmp_path / "Xrefs"
    arch.mkdir()
    xrefs.mkdir()

    zpath = arch / "2026-12-10 Arch CAD.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("A101_FLOOR_PLAN.dwg", b"dwg")
        zf.writestr("A102_RCP.dwg", b"dwg")
        zf.writestr("TITLEBLOCK.dwg", b"dwg")

    info = project_setup_cad.discover_arch_backgrounds(str(arch), str(xrefs))
    rec = info["recommended"]
    assert "A101_FLOOR_PLAN.dwg" in rec["floorPlanId"]
    assert "A102_RCP.dwg" in rec["rcpId"]
    assert "TITLEBLOCK.dwg" in rec["titleblockId"]


def test_choose_page_setup():
    setups = {"24x36": "ACIES-24x36", "30x42": "ACIES-30x42", "36x48": "ACIES-36x48"}
    assert project_setup_cad._choose_page_setup(36.0, 24.0, setups) == "ACIES-24x36"
    assert project_setup_cad._choose_page_setup(42.0, 30.0, setups) == "ACIES-30x42"
    assert project_setup_cad._choose_page_setup(48.0, 36.0, setups) == "ACIES-36x48"


@pytest.mark.parametrize("second_only", [False, True])
@pytest.mark.parametrize("existing", [False, True])
def test_apply_backgrounds_orchestration_with_mock_worker(tmp_path, second_only, existing):
    arch = tmp_path / "Arch"
    elec = tmp_path / "Electrical"
    xrefs = tmp_path / "Xrefs"
    tpl = tmp_path / "Template"
    for d in (arch, elec, xrefs, tpl):
        d.mkdir()

    (arch / "Arch_TB.dwg").write_bytes(b"tb")
    original = (xrefs if existing else arch) / "A1.0 Floor Plan.dwg"
    original.write_bytes(b"fp")
    if existing:
        (xrefs / "ACIES-BG-01-A1.0 Floor Plan.dwg").write_bytes(b"previous")
    expected = ("ACIES-BG-02-" if existing else "") + original.name
    sheet = elec / "E01.00 Power.dwg"
    sheet.write_bytes(b"sheet")
    fake_acad = tmp_path / "accoreconsole.exe"
    fake_acad.write_bytes(b"exe")

    calls = []

    def fake_worker(acad, dll, drawing, job, workspace):
        calls.append(job["Operation"])
        op = job["Operation"]
        if op == "setup-inspect":
            return {
                "files": [
                    {
                        "file": f,
                        "paperWidth": 36.0,
                        "paperHeight": 24.0,
                        "rawModelExtents": {"MinX": 3, "MinY": -4, "MaxX": 39, "MaxY": 20},
                        "viewports": [] if "Arch_TB" in f else [
                            {
                                "layout": "A1.0",
                                "centerX": 16.0,
                                "centerY": 12.0,
                                "width": 24.0,
                                "height": 18.0,
                                "viewTargetX": 500.0,
                                "viewTargetY": 300.0,
                                "viewCenterX": 0.0,
                                "viewCenterY": 0.0,
                                "viewHeight": 864.0,
                                "customScale": 1.0 / 48.0,
                                "twistAngle": 0.0,
                            }
                        ],
                        "sheetNumberAnchor": {"text": "A1.0", "x": 33.5, "y": 1.2, "height": 0.375, "rotation": 0.0},
                        "sheetTitleAnchor": {"text": "FLOOR PLAN", "x": 33.5, "y": 5.0, "height": 0.25, "rotation": 0.0},
                        "viewTitleAnchor": {"text": "FLOOR PLAN", "x": 4.5, "y": 2.4, "offsetX": 0.5, "offsetY": -0.6},
                    }
                    for f in job["Files"]
                ]
            }
        if op == "setup-prep-titleblock":
            assert job["Setup"]["TitleblockScale"] == 1
            Path(job["Output"]).write_bytes(b"tb-clean")
            return {"width": 36.0, "height": 24.0, "normalized": True}
        if op == "setup-prep-xref":
            assert job["Setup"]["StyleBackground"]
            Path(job["Output"]).write_bytes(b"xref-clean")
            return {"insunits": 1, "modelExtents": {"minX": 0, "minY": 0, "maxX": 1000, "maxY": 600}}
        if op == "setup-apply":
            assert job["AlignTitleblockGuides"]
            assert job["Setup"]["PageSetupName"] == "ACIES-24x36"
            assert job["Setup"]["SheetNumber"] == "E01.00"
            assert job["Setup"]["ExactViewport"]["CustomScale"] == 1.0 / 48.0
            assert job["Setup"]["Xrefs"][0]["Path"] == "..\\Xrefs\\" + expected
            Path(job["Output"]).write_bytes(b"sheet-configured")
            return {"viewportCreated": True, "scaleLabel": '1/4"=1\'-0"', "attachedXrefs": 1}
        raise AssertionError(f"Unexpected op: {op}")

    disc = project_setup_cad.discover_arch_backgrounds(str(arch), str(xrefs), str(fake_acad))
    if second_only:
        selected = disc["recommended"]
        selected["zones"] = [
            dict(id="level-1", enabled=False, floorPlanId="excluded"),
            dict(id="level-2", enabled=True, floorPlanId=selected["floorPlanId"], rcpId=""),
        ]
        selected.update(floorPlanId="excluded", rcpId="excluded-rcp", floorCrop={"digest": "old"})
    res = project_setup_cad.apply_backgrounds(
        copied_sheets=[str(sheet)],
        electrical_folder=str(elec),
        xrefs_folder=str(xrefs),
        template_folder=str(tpl),
        arch_folder=str(arch),
        style="E00.00",
        selection=disc["recommended"],
        autocad_path=str(fake_acad),
        worker=fake_worker,
        dll=Path("fake.dll"),
    )

    assert calls == ["setup-inspect", "setup-prep-titleblock", "setup-prep-xref", "setup-apply"]
    assert res["titleblockPrepared"] is True
    assert res["pageSetup"] == "ACIES-24x36"
    assert len(res["xrefsPrepared"]) == 1
    assert len(res["sheetsConfigured"]) == 1
    assert res["failed"] == []
    assert (xrefs / "x-TB.dwg").read_bytes() == b"tb-clean"
    assert sheet.read_bytes() == b"sheet-configured"
    assert original.read_bytes() == b"fp"
    assert (xrefs / expected).read_bytes() == b"xref-clean"
    if existing:
        assert (xrefs / "ACIES-BG-01-A1.0 Floor Plan.dwg").read_bytes() == b"previous"
        assert not any(s["fileName"].startswith("ACIES-BG-") for s in project_setup_cad._scan_dwg_sources(arch, xrefs))


@pytest.mark.parametrize("width,height,size,factor", [
    (34, 22, "22x34", 1), (17, 11, "22x34", 2),
    (18, 12, "24x36", 2), (35.995, 24, "24x36", 1),
    (42.126, 30, "30x42", 1), (21.063, 15, "30x42", 2),
    (48*25.4, 36*25.4, "36x48", 1/25.4), (3.5, 2.5, "30x42", 12),
    (20, 20/1.5, "24x36", 1.8),
])
def test_titleblock_fit(width, height, size, factor):
    key, scale = project_setup_cad._sheet_fit(width, height)
    assert key == size
    assert scale == pytest.approx(factor)
    assert project_setup_cad._choose_page_setup(width*scale, height*scale, {}) == "ACIES-" + size


def test_repeated_bound_insert_and_conflict():
    block = dict(name="3969- XTTBL", width=35.995, height=24, handle="1A")
    info = {"titleblockBlocks": [dict(name="Logo", width=2, height=1, handle="2"),
                                 block, dict(block, handle="3")]}
    assert project_setup_cad._titleblock_candidate(info, False) == (("24x36", 1), block)
    info["titleblockBlocks"].append(dict(block, name="Border", handle="4"))
    with pytest.raises(ValueError, match="Multiple"):
        project_setup_cad._titleblock_candidate(info, False)


@pytest.mark.parametrize("mode", ["good", "missing", "invalid", "existing"])
def test_bound_titleblock_auto(tmp_path, mode):
    arch, xrefs, elec = (tmp_path / name for name in ("Arch", "Xrefs", "Electrical"))
    for folder in (arch, xrefs, elec):
        folder.mkdir()
    for name in ("A-130.dwg", "A-140.dwg"):
        (arch / name).write_bytes(b"plan")
    sheet = elec / "E-1 Power.dwg"
    sheet.write_bytes(b"sheet")
    tb = xrefs / "x-TB.dwg"
    acad = tmp_path / "accoreconsole.exe"
    acad.touch()
    sel = project_setup_cad.discover_arch_backgrounds(arch, xrefs, acad)["recommended"]
    assert sel["titleblockId"] == "auto"
    tb.write_bytes(b"existing")
    assert sel["floorPlanId"].endswith("A-130.dwg")
    assert sel["rcpId"].endswith("A-140.dwg")

    def worker(acad, dll, drawing, job, workspace):
        if job["Operation"] == "setup-inspect":
            return {"files": [
                {"file": f, "rawModelExtents": {"MaxX": 3600, "MaxY": 2400},
                 "titleblockBlocks": [] if mode == "missing" or "130" in f else [
                     dict(name="AAA_Titleblock", width=21, height=15, handle="FC", layout="Layout1")]}
                for f in job["Files"]]}
        Path(job["Output"]).write_bytes(b"prepared")
        if job["Operation"] == "setup-prep-titleblock":
            assert drawing.name == "A-140.dwg"
            assert job["Setup"]["ExtractHandle"] == "FC"
            assert job["Setup"]["TitleblockScale"] == 2
            return dict(width=42 if mode == "good" else 420, height=30, normalized=True)
        return {}

    def apply():
        return project_setup_cad.apply_backgrounds(
            copied_sheets=[sheet] if mode == "existing" else [sheet, tb],
            electrical_folder=elec, xrefs_folder=xrefs, template_folder=tmp_path,
            arch_folder=arch, style="E-0", selection=sel, autocad_path=acad,
            worker=worker, dll=Path("fake.dll"))
    if mode == "good":
        result = apply()
        assert result["titleblock"]["layout"] == "Layout1"
        assert result["pageSetup"] == "ACIES-30x42"
        assert tb.read_bytes() == b"prepared"
    else:
        with pytest.raises(ValueError, match="titleblock|Titleblock|Existing"):
            apply()
        assert tb.read_bytes() == b"existing"
        assert sheet.read_bytes() == b"sheet"
    assert (arch / "A-140.dwg").read_bytes() == b"plan"


def test_aaa_detail_viewports_do_not_replace_plan_auto_fit():
    detail = dict(width=6.69, height=4.08, centerX=33.64, centerY=18.03, customScale=.25)
    plan = dict(width=23, height=18, centerX=15, centerY=14, customScale=1/48)
    assert project_setup_cad._plan_viewport([detail], 42, 30) is None
    assert project_setup_cad._plan_viewport([detail, plan], 42, 30) == plan
    assert project_setup_cad._plan_viewport([dict(plan, centerX=40)], 42, 30) is None


def test_override_and_unsupported_sizes():
    assert project_setup_cad._sheet_fit(17, 11, "22x34") == ("22x34", 2)
    assert project_setup_cad._sheet_fit(17, 11, "36x48") is None
    assert project_setup_cad._sheet_fit(0, 11) is None
    assert project_setup_cad._sheet_fit(24, 36) is None
    assert project_setup_cad._sheet_fit(50, 12) is None


@pytest.mark.parametrize("zipped", [False, True])
def test_titleblock_media_follows_dwg_without_replacing_existing(tmp_path, zipped):
    stage, xrefs = tmp_path / "stage", tmp_path / "Xrefs"
    stage.mkdir()
    xrefs.mkdir()
    (xrefs / "existing.jpg").write_bytes(b"preserve")
    if zipped:
        archive = tmp_path / "background.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("old/logo.png", b"other")
            zf.writestr("new/logo.png", b"correct")
        source = dict(kind="zipEntry", zipPath=archive, entryName="new/A-130.dwg")
    else:
        (tmp_path / "logo.png").write_bytes(b"correct")
        source = dict(kind="file", path=tmp_path / "A-130.dwg")
    missing = project_setup_cad._copy_titleblock_media(
        source, ["logo.png", "existing.jpg", "missing.jpg"], stage, xrefs)
    assert missing == ["missing.jpg"]
    for folder in (xrefs, stage):
        assert (folder / "logo.png").read_bytes() == b"correct"
        assert (folder / "existing.jpg").read_bytes() == b"preserve"
    with pytest.raises(ValueError):
        project_setup_cad._copy_titleblock_media(source, ["../other.png"], stage, xrefs)


def test_newark_main_viewport_precedes_overall_paper_view():
    plan = dict(centerX=15.0547, centerY=15.3035, width=28.595, height=28.045, customScale=1/48)
    overall = dict(centerX=41.92, centerY=12.12, width=115.885, height=49.277, customScale=1)
    detail = dict(centerX=33.64, centerY=18.03, width=6.695, height=4.08, customScale=.25)
    assert project_setup_cad._plan_viewport([plan, overall, detail], 42, 30) == plan


def test_cross_sheet_evidence_is_limited_to_sibling_drawings(tmp_path):
    def source(name):
        return dict(id=name, kind="file", path=str(tmp_path / name), fileName=Path(name).name)
    base = source("current/Power.dwg")
    peer = source("current/A-1.1 Ceiling.dwg")
    other = source("old/A-9.9.dwg")
    def record(code):
        return {"titleblockBlocks": [{"evidence": [{"Code": code, "X": .91, "Y": .04}]}]}
    found = project_setup_cad._field_evidence(
        base, [(base, record("A-1.0")), (peer, record("A-1.1")), (other, record("A-9.9"))],
        [base, peer, other], tmp_path)
    assert found[0]["X"] == .91
    assert {item["Code"] for item in found} == {"A-1.1"}


def test_spare_modelspace_plan_uses_pdf_numbering_without_sending_pdf_text(tmp_path):
    import fitz
    setup = project_setup_cad.project_setup
    arch = tmp_path / "Arch"
    arch.mkdir()
    (arch / "Floor Plan.dwg").touch()
    with fitz.open() as doc:
        for code in ["A-1.0", "A-1.1", "A-2.0"]:
            page = doc.new_page(width=2448, height=1584)
            page.insert_text((30, 50), "A99.99", fontsize=44)
            page.insert_text((2240, 1520), code, fontsize=28)
        doc.save(arch / "Architect Set.pdf")
    evidence = setup.gather_evidence(str(tmp_path), "Sample", "", str(arch), "")
    assert evidence["arch"]["samples"] == []
    assert evidence["arch"]["pdfSamples"] == ["A-1.0", "A-1.1", "A-2.0"]
    assert setup.decide_locally(evidence)["style"] == "E-0.0"
    src = dict(id="a", path=str(arch / "Floor Plan.dwg"), kind="file", fileName="Floor Plan.dwg")
    result = project_setup_cad._field_evidence(src, [], [src], arch)
    assert result[0]["Code"] == "A-1.0" and result[0]["X"] > .9
    assert project_setup_cad._titleblock_candidate({}, False) is None


def test_sufficient_filename_evidence_skips_pdf_scan(tmp_path, monkeypatch):
    for name in ["A01.00.dwg", "A02.01.dwg", "Architect.pdf"]:
        (tmp_path / name).touch()
    setup = project_setup_cad.project_setup
    monkeypatch.setattr(setup, "architectural_pdf_codes", lambda paths: pytest.fail("unneeded PDF scan"))
    evidence = setup.gather_evidence("", "Sample", "", str(tmp_path), "")
    assert setup.decide_locally(evidence)["style"] == "E00.00"


def test_modelspace_bound_border_and_metadata_filter(tmp_path):
    (tmp_path / "._TB.dwg").touch()
    (tmp_path / "__MACOSX").mkdir()
    (tmp_path / "__MACOSX/TB.dwg").touch()
    (tmp_path / "Floor Plan.dwg").touch()
    scan = project_setup_cad.discover_arch_backgrounds(tmp_path, "")
    assert scan["recommended"]["titleblockId"] == "auto"
    block = dict(name="Titleblock", width=36, height=24, handle="2A", layout="Model")
    assert project_setup_cad._titleblock_candidate({"titleblockBlocks":[block]}, False) == (("24x36", 1), block)


def test_pdf_signage_reports_missing_without_blocking_lettering(tmp_path):
    assert project_setup_cad._copy_titleblock_media(
        {"kind": "file"}, ["Signage.pdf"], tmp_path, tmp_path) == ["Signage.pdf"]


def test_architect_set_search_excludes_unrelated_pdfs(tmp_path):
    root = tmp_path / "PDF"
    root.mkdir()
    for name in ["Architectural set.pdf", "Electrical Permit.pdf", "Mechanical.pdf"]:
        (root / name).touch()
    paths = project_setup_cad.project_setup.architectural_pdf_paths(str(tmp_path / "Arch"))
    assert [Path(path).name for path in paths] == ["Architectural set.pdf"]


def test_model_only_plan_gets_border_from_neighbor(tmp_path):
    arch, elec, xrefs = (tmp_path / path for path in ("Arch", "Electrical", "Xrefs"))
    for path in (arch, elec, xrefs):
        path.mkdir()
    for name in ("Floor Plan.dwg", "A-2.0.dwg"):
        (arch / name).write_bytes(b"dwg")
    sheet = elec / "E-1 Power.dwg"
    sheet.write_bytes(b"sheet")
    acad = tmp_path / "accoreconsole.exe"
    acad.touch()

    def worker(acad, dll, drawing, job, workspace):
        op = job["Operation"]
        if op == "setup-inspect":
            return {"files": [
                {"file": f, "titleblockBlocks": [
                    dict(name="Border", width=42, height=30, handle="CC", layout="A2")
                ] if f.endswith("A-2.0.dwg") else []} for f in job["Files"]]}
        if op == "setup-prep-titleblock":
            assert drawing.name == "A-2.0.dwg"
            Path(job["Output"]).write_bytes(b"border")
            return dict(width=42, height=30, normalized=True, fieldRoles=["NO","TITLE"])
        if op == "setup-prep-xref":
            assert drawing.name == "Floor Plan.dwg"
        if op == "setup-apply":
            assert Path(job["Setup"]["FieldSource"]).read_bytes() == b"border"
        Path(job["Output"]).write_bytes(b"ok")
        return {}

    result = project_setup_cad.apply_backgrounds(
        copied_sheets=[sheet], electrical_folder=elec, xrefs_folder=xrefs, arch_folder=arch,
        template_folder=tmp_path, style="E-0", autocad_path=acad, worker=worker, dll=Path("test.dll"),
        selection={"titleblockId": "auto", "floorPlanId": "file::" + str(arch / "Floor Plan.dwg")})
    assert result["failed"] == []
    assert result["titleblock"]["layout"] == "A2"
    assert len(result["xrefsPrepared"]) == 1


def _page_file(path, *pages):
    import pymupdf
    path.parent.mkdir(exist_ok=True, parents=True)
    with pymupdf.open() as doc:
        for w, h in pages:
            doc.new_page(width=w*72, height=h*72)
        doc.save(path)


def test_landlord_sources_are_manual_only(tmp_path):
    setup = project_setup_cad.project_setup
    arch = tmp_path / "LL plans" / "Tenant" / "Arch"
    for name in ("LL electrical plans.pdf", "LL Plans/Electrical plans.pdf",
                 "LL Plans/Issue/Arch A1.0.pdf", "Land Lord/Titleblock.dwg",
                 "LL-A1.0 Floor Plan.dwg", "LL Plans/Issue/A2.0 RCP.dwg",
                 "Mall/Wall A-101 Floor Plan.dwg", "Mall/Architect.pdf"):
        path = arch / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    assert setup.architectural_pdf_paths(arch) == [str(arch / "Mall/Architect.pdf")]
    assert setup._scan_sheet_names(arch) == ["Wall A-101 Floor Plan.dwg"]
    scan = project_setup_cad.discover_arch_backgrounds(arch, "")
    assert scan["recommended"]["floorPlanId"].endswith("Wall A-101 Floor Plan.dwg")
    assert not scan["recommended"]["rcpId"]
    assert scan["recommended"]["titleblockId"] == "auto"
    assert sum(c["label"].startswith("[Landlord]") for c in scan["candidates"]) == 3


def test_landlord_archive_and_members(tmp_path):
    (tmp_path / "LL Floor Plan.dwg").touch()
    for name in ("20990101_LL Drawings.zip", "20261001 Architect.zip"):
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            archive.writestr("LL Plans/Floor Plan.dwg", "test")
            archive.writestr("Tenant/A-1.dwg", "test")
    scan = project_setup_cad.discover_arch_backgrounds(tmp_path, "")
    assert scan["recommended"]["floorPlanId"].endswith("20261001 Architect.zip::Tenant/A-1.dwg")


@pytest.mark.parametrize("size", list(project_setup_cad.SHEET_SIZES))
def test_pdf_matches_anonymous_model_border_only_with_evidence(tmp_path, size):
    cad = project_setup_cad
    w, h = cad.SHEET_SIZES[size]
    src = dict(fileName="Tenant A1.dwg", path=str(tmp_path / "Tenant A1.dwg"))
    _page_file(tmp_path / "Tenant A1.pdf", (8.5, 11), (h, w-.01))
    _page_file(tmp_path / "Other.pdf", (42, 30))
    block = dict(name="Group-1", pdfOnly=True, width=w, height=h, layout="Model",
                 handle="A", evidence=[{"Code": "A1"}])
    info = dict(titleblockBlocks=[block], viewports=[{}])
    groups = [[("floor_plan", src, info, False)]]
    assert cad._titleblock_candidate(info, False) is None
    assert cad._choose_border(groups, "", tmp_path) == [
        ("floor_plan", ((size, 1), block), dict(size=size, fileName="Tenant A1.pdf", page=2))]
    block["evidence"] = []
    assert not cad._choose_border(groups, "", tmp_path)
    info.clear()
    info["rawModelExtents"] = dict(MaxX=w, MaxY=h)
    assert not cad._choose_border(groups, "", tmp_path)


def test_pdf_tiebreak_and_conflicts(tmp_path):
    cad = project_setup_cad
    src = dict(fileName="Tenant.dwg", path=str(tmp_path / "Tenant.dwg"))
    _page_file(tmp_path / "Arch.pdf", (36, 24))
    _page_file(tmp_path / "LL Plans/Arch.pdf", (42, 30))
    _page_file(tmp_path / "Half.pdf", (18, 12))
    (tmp_path / "Bad.pdf").write_bytes(b"invalid")
    small = dict(name="Titleblock", handle="1", width=36, height=24)
    large = dict(name="Border", handle="2", width=42, height=30)
    info = dict(titleblockBlocks=[small, large])
    groups = [[("titleblock", src, info, False)]]
    assert cad._choose_border(groups, "", tmp_path)[0][1][1] == small
    _page_file(tmp_path / "Other.pdf", (42, 30))
    with pytest.raises(ValueError, match="conflicting"):
        cad._choose_border(groups, "", tmp_path)
    assert cad._choose_border(groups, "30x42", tmp_path)[0][1][1] == large
    info["titleblockBlocks"] = [large]
    assert cad._choose_border(groups, "", tmp_path)[0][2] is None


def test_landlord_parent_above_arch_inside_project(tmp_path):
    cad = project_setup_cad
    arch = tmp_path / "Reference" / "LL Plans" / "Arch"
    arch.mkdir(parents=True)
    (arch / "Floor Plan.dwg").touch()
    (arch / "Architecture.pdf").touch()
    assert not cad.project_setup.architectural_pdf_paths(arch, tmp_path)
    scan = cad.discover_arch_backgrounds(arch, "", project_root=tmp_path)
    assert not any(scan["recommended"].values())
    assert scan["candidates"][0]["label"].startswith("[Landlord]")


def _electrical_set(path, last="E-2"):
    import pymupdf
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((24, 30), "SHEET INDEX\nE-1\nE-2\nE-1")
        doc.new_page().insert_text((24, 30), last)
        doc.save(path)


def test_prior_project_requires_same_architect_and_complete_set(tmp_path):
    import titleblock_fallback as fb
    root = tmp_path / "Studio" / "Tenant" / "2026" / "269999 New"
    projects = []
    for number, studio in (("250001","Studio"), ("250002","Other"), ("250003","Studio")):
        old = tmp_path / studio / "Tenant" / "2025" / number
        (old / "Xrefs").mkdir(parents=True)
        (old / "Xrefs/x-TB.dwg").touch()
        _electrical_set(old / "PDF/Permit/Electrical.pdf", "E-3" if number=="250003" else "E-2")
        projects.append(dict(path=str(old), id=number))
    assert [i for i, _ in fb.previous_borders(root, projects, "269999")] == ["250001"]
    def inspect(path):
        return dict(rawModelExtents=dict(MinX=12,MinY=10,MaxX=54,MaxY=40),
                    frameLines=[[50,10.5,50,39.5],[50,25,53.5,25]], text="OLD ADDRESS")
    result = project_setup_cad._stand_in(root, projects, "269999", "New shop", "", [], "", inspect)
    assert result[0] == "30x42"
    spec = result[1]
    assert spec["ProjectLabel"] == "269999 New shop"
    assert [38,15,41.5,15] in spec["BorderLines"]
    assert "OLD ADDRESS" not in str(spec)
    assert project_setup_cad._stand_in(root, projects, "", "", "", [], "24x36", inspect)[0] == "24x36"


def test_pdf_only_temporary_border(tmp_path):
    import pymupdf
    arch, elec, xrefs = (tmp_path / n for n in ("Arch", "Electrical", "Xrefs"))
    arch.mkdir()
    elec.mkdir()
    with pymupdf.open() as doc:
        page = doc.new_page(width=36*72,height=24*72)
        page.draw_rect((72,36,35.5*72,23.5*72))
        page.draw_line((32*72,36),(32*72,23.5*72))
        page.insert_text((300,300), "Seal and signature")
        doc.save(arch / "Architect.pdf")
    sheet = elec / "E-1 Power.dwg"
    sheet.touch()
    acad = tmp_path / "accoreconsole.exe"
    acad.touch()
    sel = project_setup_cad.discover_arch_backgrounds(arch, xrefs, acad, tmp_path)["recommended"]
    assert sel["titleblockId"] == "auto"

    def worker(acad, dll, drawing, job, workspace):
        spec = job["Setup"]
        assert "Seal" not in str(spec)
        Path(job["Output"]).write_bytes(b"temporary")
        if job["Operation"] == "setup-prep-titleblock":
            assert [1,.5,35.5,.5] in spec["BorderLines"]
            assert spec["TitleStripLeftX"] == 32
            return dict(width=36,height=24,temporary=True,normalized=True,titleStripLeftX=32)
        assert spec["SheetNumber"] == "E-1"
        assert spec["SheetNumberAnchor"]["X"] == 33.75
        return {}
    result = project_setup_cad.apply_backgrounds(
        copied_sheets=[sheet], project_root=tmp_path, electrical_folder=elec, xrefs_folder=xrefs,
        arch_folder=arch, template_folder=tmp_path, style="E-0", selection=sel,
        autocad_path=acad, worker=worker, dll=Path("fake.dll"))
    assert not result["failed"]
    assert result["titleblock"]["temporary"]
    assert "before issue" in result["warnings"][0]
    assert any("no viewport created" in msg for msg in result["warnings"])
    assert result["pageSetup"] == "ACIES-24x36"


def test_local_copy_recovers_architect_by_id_across_drive_and_share(tmp_path):
    import titleblock_fallback as fb
    root = tmp_path / "Local Projects" / "269999 New"
    prior = root.parent / "250001 Existing"
    (prior / "Xrefs").mkdir(parents=True)
    (prior / "Xrefs/x-TB.dwg").touch()
    _electrical_set(prior / "PDF/Permit/Electrical.pdf")
    projects = [dict(id="269999", path=r"M:\Studio\2026\269999 New"),
                dict(id="250001", path=r"\\office\Projects2\Studio\Client\2025\250001 Existing")]
    assert list(fb.previous_borders(root, projects, "269999")) == [("250001", prior/"Xrefs/x-TB.dwg")]
    projects.append(dict(id="269999", path=r"M:\Other\2026\269999 New"))
    assert not list(fb.previous_borders(root, projects, "269999"))


def test_prior_cad_fields_use_only_current_job_text():
    from titleblock_fallback import project_fields
    assert project_fields("269999 New Tenant, 123 Main St, Sunnyvale, CA", "269999") == {
        "ProjectLabel": "NEW TENANT", "CurrentNumber": "269999",
        "CurrentAddress": "123 MAIN ST", "CurrentCity": "SUNNYVALE, CA"}
    sparse = project_fields("New Tenant - Mall", "269999")
    assert sparse["ProjectLabel"] == "NEW TENANT - MALL"
    assert not sparse["CurrentAddress"] and not sparse["CurrentCity"]


@pytest.mark.parametrize("first", ["unreadable", "missing_image", "conflict", "ok"])
def test_try_all_full_borders_before_frame(tmp_path, monkeypatch, first):
    import titleblock_fallback as fb
    root = tmp_path / "269999 New Tenant"
    arch, elec, xrefs = (root / n for n in ("Arch", "Electrical", "Xrefs"))
    for folder in (arch, elec, xrefs):
        folder.mkdir(parents=True)
    sheet = elec / "E-1 Power.dwg"
    sheet.touch()
    acad = tmp_path / "accoreconsole.exe"
    acad.touch()
    previous = []
    for number in ("251002","251001"):
        path = tmp_path / number / "x-TB.dwg"
        path.parent.mkdir()
        path.write_bytes(number.encode())
        if number == "251001" or first != "missing_image":
            (path.parent / (number+".png")).write_bytes(b"logo")
        previous.append((number, path))
    if first == "conflict":
        (xrefs / "251002.png").write_bytes(b"existing")
    monkeypatch.setattr(fb, "previous_borders", lambda *args: iter(previous))
    sel = project_setup_cad.discover_arch_backgrounds(
        arch, xrefs, acad, root, projects=[{}], project_id="269999")["recommended"]
    assert sel["titleblockId"] == "auto"
    tried = []

    def worker(acad, dll, drawing, job, workspace):
        if job["Operation"] == "setup-inspect":
            path = Path(job["Files"][0])
            code = path.read_text()
            return {"files":[dict(file=str(path), rawModelExtents=dict(MaxX=42,MaxY=30),
                                  frameLines=[[38,0,38,30]],imageFiles=[code+".png","old_sig.png"])]}
        spec = job["Setup"]
        output = Path(job["Output"])
        if job["Operation"] == "setup-prep-titleblock":
            code = spec["PriorNumber"]
            tried.append(code)
            assert drawing.read_text() == code and drawing not in [p for _,p in previous]
            assert spec["CurrentNumber"] == "269999" and spec["ProjectLabel"] == "NEW TENANT"
            assert "BorderLines" not in spec
            if code=="251002" and first=="unreadable":
                raise RuntimeError("unknown job fields")
            output.write_bytes(b"full")
            return dict(reused=True, normalized=True, width=42,height=30,
                        fieldRoles=["TITLE","NO"],media=[code+".png"])
        assert Path(spec["FieldSource"]).read_bytes()==b"full"
        output.write_bytes(b"sheet")
        return {}
    result = project_setup_cad.apply_backgrounds(
        copied_sheets=[sheet], project_root=root, project_id="269999", electrical_folder=elec,
        xrefs_folder=xrefs, arch_folder=arch, template_folder=tmp_path, style="E-0", selection=sel,
        autocad_path=acad, worker=worker, dll=Path("fake.dll"))
    assert result["titleblock"]["reused"] and not result["titleblock"]["temporary"]
    assert tried == (["251002"] if first=="ok" else ["251002","251001"])
    assert (xrefs/(tried[-1]+".png")).read_bytes()==b"logo"
    assert not (xrefs/"old_sig.png").exists()
    if first=="conflict":
        assert (xrefs/"251002.png").read_bytes()==b"existing"


def test_prior_brand_preferred_within_same_firm(tmp_path):
    import titleblock_fallback as fb
    projects = []
    for number, brand in (("250001","Tenant"),("250002","Different")):
        old = tmp_path / "Studio" / "Retail" / (number+" "+brand)
        (old / "Xrefs").mkdir(parents=True)
        (old / "Xrefs/x-TB.dwg").touch()
        _electrical_set(old / "PDF/Permit/Electrical.pdf")
        projects.append(dict(id=number,path=str(old),name=brand))
    root = tmp_path / "Studio" / "Retail" / "269999 Tenant - New Store"
    assert [i for i,_ in fb.previous_borders(root, projects, "269999")] == ["250001","250002"]


def test_prior_outline_requires_one_complete_rectangle():
    import titleblock_fallback as fb
    sizes = project_setup_cad.SHEET_SIZES.values()
    frame = [[0,0,42,0], [42,30,0,30], [0,30,0,0], [42,0,42,30]]
    stray = [[43,20,47,20], [44,1,44,29]]
    assert fb.closed_sheet_box(frame+stray, sizes) == dict(MinX=0,MinY=0,MaxX=42,MaxY=30)
    assert fb.closed_sheet_box(frame[1:]+stray, sizes) is None
    second = [[x+50,y,u+50,v] for x,y,u,v in frame]
    assert fb.closed_sheet_box(frame+second, sizes) is None


def test_outlying_content_cannot_change_size_or_origin(tmp_path, monkeypatch):
    import titleblock_fallback as fb
    monkeypatch.setattr(fb, "previous_borders", lambda *args: [("260512", tmp_path/"x-TB.dwg")])
    lines = [[.012,.09,42.012,.09],[.012,30.09,42.012,30.09],
             [.012,.09,.012,30.09],[42.012,.09,42.012,30.09]]
    def inspect(path):
        return dict(rawModelExtents=dict(MinX=.012,MinY=.09,MaxX=47.2,MaxY=30.09),frameLines=lines)
    def reuse(path, info, spec, key):
        assert spec["PriorOutline"] == dict(MinX=.012,MinY=.09,MaxX=42.012,MaxY=30.09)
        assert spec["TitleblockScale"] == 1
        return {"result":"ok"}
    key, data, *_ = project_setup_cad._stand_in(
        tmp_path, [], "269999", "Sample", "", [], "", inspect, reuse)
    assert key == "30x42" and data == {"result":"ok"}


@pytest.mark.parametrize("width,height,strip,dx,dy,tenant,divisor", [
    (42,30,37.5,890,1595,False,64),
    (42,30,37.5,1500,1097,False,48),
    (42,30,37,1029,888,False,48),
    (42,30,37.1,1301,1257,False,48),
    (42,30,37,891,1226,False,48),
    (34,22,30.65,1257,918,False,64),
    (42,30,38.35,923,1083,True,64),
])
def test_power_fit_contains_full_architecture_and_clears_bars(width,height,strip,dx,dy,tenant,divisor):
    bounds = dict(MinX=-400,MinY=114,MaxX=dx-400,MaxY=dy+114)
    v = project_setup_cad._layout_plan([],dict(planExtents=bounds,tenant=tenant),width,height,strip)
    assert v["viewTargetX"] == dx/2-400
    assert v["viewTargetY"] == dy/2+114
    assert v["customScale"] == pytest.approx(1/divisor)
    assert v["width"] > dx/divisor and v["height"] > dy/divisor
    assert v["centerX"]-v["width"]/2 > .75
    assert v["centerX"]+v["width"]/2 < strip
    assert v["centerY"]-v["height"]/2 >= 1.24
    assert v["centerY"]+v["height"]/2 < height-.5


def test_mirror_preserves_valid_plan_and_reframes_clipped_model():
    vp = dict(width=23,height=18,centerX=15,centerY=14,viewTargetX=0,viewTargetY=0,
              viewCenterX=500,viewCenterY=300,viewHeight=864,customScale=1/48)
    prep = dict(planExtents=dict(MinX=0,MinY=0,MaxX=1000,MaxY=600))
    assert project_setup_cad._layout_plan([vp],prep,42,30,37) == vp
    assert project_setup_cad._layout_plan([dict(vp,viewCenterX=0)],prep,42,30,37) != vp
    assert project_setup_cad._layout_plan([dict(vp,customScale=1/50.73)],prep,42,30,37)["customScale"]==1/48


def test_power_selection_avoids_millwork_and_legend(tmp_path):
    for name in ["A12-00 - MILLWORK.dwg", "A03-01 - POWER AND COMMUNICATION PLAN.dwg",
                 "A03-01 - POWER AND COMMUNICATION PLAN-Legend.dwg"]:
        (tmp_path/name).touch()
    picked = project_setup_cad.discover_arch_backgrounds(tmp_path,"")["recommended"]
    assert picked["floorPlanId"].endswith("A03-01 - POWER AND COMMUNICATION PLAN.dwg")


def test_extended_titleblock_and_plan_filename_patterns(tmp_path):
    for name in ["XTITLEBLOCK.dwg", "250301a_fp01.dwg", "250301a_cp01.dwg"]:
        (tmp_path / name).touch()
    rec = project_setup_cad.discover_arch_backgrounds(tmp_path, "")["recommended"]
    assert rec["titleblockId"].endswith("XTITLEBLOCK.dwg")
    assert rec["floorPlanId"].endswith("250301a_fp01.dwg")
    assert rec["rcpId"].endswith("250301a_cp01.dwg")

    sub = tmp_path / "brdr_case"
    sub.mkdir()
    for name in ["26445_XR-BRDR.dwg", "3825- XBASE.dwg"]:
        (sub / name).touch()
    rec2 = project_setup_cad.discover_arch_backgrounds(sub, "")["recommended"]
    assert rec2["titleblockId"].endswith("26445_XR-BRDR.dwg")
    assert rec2["floorPlanId"].endswith("3825- XBASE.dwg")


def test_landlord_suffix_does_not_false_positive_on_store_name(tmp_path):
    name = "251009 GG COSTA MESA-LL - Sheet - A-106-00 - PROPOSED POWER AND DATA PLAN.dwg"
    (tmp_path / name).touch()
    rec = project_setup_cad.discover_arch_backgrounds(tmp_path, "")["recommended"]
    assert rec["floorPlanId"].endswith(name)
    assert rec["titleblockId"] == "auto"


def test_archive_fallback_when_no_top_level_arch_files(tmp_path):
    arc = tmp_path / "2026-09-28 Arch" / "Archive"
    arc.mkdir(parents=True)
    (arc / "PICKLR - RCP WITH TAGSe.dwg").touch()
    rec = project_setup_cad.discover_arch_backgrounds(tmp_path, "")["recommended"]
    assert rec["rcpId"].endswith("PICKLR - RCP WITH TAGSe.dwg")
    assert rec["titleblockId"] == "auto"


def test_pdf_dominant_size_ignores_isolated_appendix_page(tmp_path):
    pdf = tmp_path / "Bid Set.pdf"
    _page_file(pdf, (48, 36), (48, 36), (48, 36), (48, 36), (42, 30))
    assert project_setup_cad._pdf_page_sizes(pdf) == {"36x48": 1}


def test_choose_border_corroborates_size_with_arch_pdf(tmp_path):
    cad = project_setup_cad
    src = dict(fileName="3977- CONSULTANT TTBL.dwg", path=str(tmp_path / "3977- CONSULTANT TTBL.dwg"))
    _page_file(tmp_path / "3977- Backgrounds.pdf", (34, 22))
    info = dict(rawModelExtents=dict(MinX=0, MinY=0, MaxX=34.25, MaxY=22.15))
    groups = [[("titleblock", src, info, True)]]
    chosen = cad._choose_border(groups, "", tmp_path)
    assert chosen[0][1][0][0] == "22x34"


def test_standalone_titleblock_uses_model_extents_and_paper_block_without_viewports():
    cad = project_setup_cad
    # Raw extents polluted by distant entity, clean modelExtents is exact 42x30
    info_model = dict(
        rawModelExtents=dict(MinX=0, MinY=-3859, MaxX=658, MaxY=30),
        modelExtents=dict(MinX=0, MinY=0, MaxX=42, MaxY=30),
        titleblockBlocks=[],
        viewports=[],
    )
    cand = cad._titleblock_candidate(info_model, standalone=True)
    assert cand == (("30x42", 1), {})

    # Standalone titleblock DWG with unnamed paper-space block and no viewports
    info_paper = dict(
        titleblockBlocks=[dict(name="E1_30 x 42 Horizontal SLA", width=41.77, height=29.0, handle="AD25", layout="Layout1")],
        viewports=[],
    )
    cand2 = cad._titleblock_candidate(info_paper, standalone=True)
    assert cand2 is not None and cand2[0] == ("30x42", 1) and cand2[1]["handle"] == "AD25"


def test_abbreviated_titleblock_and_sheet_number_plan_discovery(tmp_path):
    for name in ["ShPadE3_Title.dwg", "2312 sps_x afp01.dwg"]:
        (tmp_path / name).touch()
    rec = project_setup_cad.discover_arch_backgrounds(tmp_path, "")["recommended"]
    assert rec["titleblockId"].endswith("ShPadE3_Title.dwg")
    assert rec["floorPlanId"].endswith("2312 sps_x afp01.dwg")

    sub = tmp_path / "sheet_nums"
    sub.mkdir()
    for name in ["250301a_bdr_20250609.dwg", "A-201.dwg", "A-202.dwg"]:
        (sub / name).touch()
    rec2 = project_setup_cad.discover_arch_backgrounds(sub, "")["recommended"]
    assert rec2["titleblockId"].endswith("250301a_bdr_20250609.dwg")
    assert rec2["floorPlanId"].endswith("A-201.dwg") or rec2["floorPlanId"].endswith("A-202.dwg")


def test_standalone_frame_box_and_filename_corroborated_fit():
    cad = project_setup_cad
    # Border at (-32.87, 0.59) -> (-0.62, 21.41) with notes outside
    lines = [
        [-32.87, 0.59, -0.62, 0.59],
        [-32.87, 21.41, -0.62, 21.41],
        [-32.87, 0.59, -32.87, 21.41],
        [-0.62, 0.59, -0.62, 21.41],
    ]
    info = dict(rawModelExtents=dict(MinX=-43.79, MinY=0, MaxX=10.43, MaxY=22.0), frameLines=lines)
    cand = cad._titleblock_candidate(info, standalone=True)
    assert cand is not None and cand[0] == ("22x34", 1)
    assert cand[1]["outline"] == {"MinX": -32.87, "MinY": 0.59, "MaxX": -0.62, "MaxY": 21.41}

    # 33.5 x 23.0 standalone border fits 24x36 unambiguously
    info_354 = dict(rawModelExtents=dict(MinX=0, MinY=0, MaxX=33.5, MaxY=23.0))
    assert cad._titleblock_candidate(info_354, standalone=True)[0] == ("24x36", 1)

    # 42.75 x 30.0 with explicit 30x42 filename hint fits 30x42
    info_240 = dict(rawModelExtents=dict(MinX=0, MinY=0, MaxX=42.75, MaxY=30.0))
    src_240 = dict(fileName="X-PORTOLA_RSM-TB_30x42.dwg", path="X-PORTOLA_RSM-TB_30x42.dwg")
    chosen = cad._choose_border([[("titleblock", src_240, info_240, True)]], "", "")
    assert chosen[0][1][0] == ("30x42", 1)


def test_multi_zone_discovery_and_plan_expansion(tmp_path):
    arch = tmp_path / "Arch"
    arch.mkdir()
    for name in [
        "FloorPlan-1STFLOORPLAN.dwg",
        "FloorPlan-2NDFLOORPLAN.dwg",
        "ReflectedCeilingPlan-FIRSTFLOORRCP.dwg",
        "ReflectedCeilingPlan-SECONDFLOORRCP.dwg",
    ]:
        (arch / name).touch()
    disc = project_setup_cad.discover_arch_backgrounds(arch, "")
    zones = disc["zones"]
    assert [z["label"] for z in zones] == ["Level 1", "Level 2"]
    assert zones[0]["floorPlanLabel"].endswith("FloorPlan-1STFLOORPLAN.dwg")
    assert zones[0]["rcpLabel"].endswith("ReflectedCeilingPlan-FIRSTFLOORRCP.dwg")
    assert zones[1]["floorPlanLabel"].endswith("FloorPlan-2NDFLOORPLAN.dwg")
    assert zones[1]["rcpLabel"].endswith("ReflectedCeilingPlan-SECONDFLOORRCP.dwg")

    import project_setup
    tpl_set = {
        "folder": str(tmp_path),
        "sheets": [
            {"fileName": "E-0 Cover sheet.dwg", "major": 0, "minor": 0, "rest": " Cover sheet"},
            {"fileName": "E-1 Power.dwg", "major": 1, "minor": 0, "rest": " Power"},
            {"fileName": "E-2 Lighting.dwg", "major": 2, "minor": 0, "rest": " Lighting"},
        ],
    }
    items = project_setup.build_plan(
        template_set=tpl_set, style="E-0",
        electrical_folder=str(tmp_path / "Electrical"),
        xrefs_folder=str(tmp_path / "Xrefs"),
        titleblock_sources=[], panels_workbook="", project_id="200029", folders=[],
        zones=zones,
    )
    labels = [it["label"] for it in items if it["kind"] == "sheet"]
    assert labels == [
        "E-0 Cover sheet.dwg",
        "E-1.1 Power - Level 1.dwg",
        "E-1.2 Power - Level 2.dwg",
        "E-2.1 Lighting - Level 1.dwg",
        "E-2.2 Lighting - Level 2.dwg",
    ]


def test_vertical_title_on_rotated_permit_page(tmp_path):
    import math
    import pymupdf
    import titleblock_fallback as fb
    path = tmp_path / "permit.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=30*72, height=42*72)
        page.insert_text((18*72, 38.8*72), "ELECTRICAL POOL PLAN", fontsize=18)
        page.insert_text((1.2*72, 39*72), "E-0.3", fontsize=28, rotate=270)
        page.set_rotation(270)
        doc.save(path)
    anchors = fb.pdf_strip_anchors(path, 1, 42, 30)
    title = anchors["SheetTitleAnchor"]
    assert title["Rotation"] == pytest.approx(math.pi/2)
    assert title["Y"] > 18 and title["BoxWidth"] > 2
    assert anchors["SheetNumberAnchor"].get("Rotation", 0) == 0


def test_single_second_floor_excludes_first_floor_rcp(tmp_path):
    arch = tmp_path / "Arch"
    arch.mkdir()
    for name in ("Level_2_Floor Plan.dwg", "Level_1_RCP.dwg"):
        (arch / name).touch()
    result = project_setup_cad.discover_arch_backgrounds(str(arch), str(tmp_path / "Xrefs"))
    assert not result["zones"]
    assert result["recommended"]["floorPlanId"].endswith("Level_2_Floor Plan.dwg")
    assert not result["recommended"]["rcpId"]

def test_plan_dependency_same_delivery_recursive_and_cycle(tmp_path):
    arch = tmp_path / "Arch"
    for folder in ("Current", "Old"):
        (arch / folder).mkdir(parents=True)
    for name in ("Plan.dwg", "XPlan.dwg", "Demo.dwg"):
        (arch / "Current" / name).write_bytes(b"current")
    (arch / "Old" / "XPlan.dwg").write_bytes(b"old")
    (arch / "Old" / "Missing.dwg").write_bytes(b"old")
    sources = project_setup_cad._scan_dwg_sources(arch, tmp_path / "Xrefs")
    plan = next(x for x in sources if x["fileName"] == "Plan.dwg")
    local = project_setup_cad._materialize_source(plan, tmp_path / "stage")
    calls = []

    def inspect(paths):
        calls.append(paths)
        return [{"file": p, "planLinks": ["Demo", "Plan.dwg", "XPlan.dwg"]} for p in paths]

    link = r"D:\obsolete\XPLAN.dwg"
    result = project_setup_cad._plan_dependencies(plan, sources, [link, "Missing.dwg"], local, inspect)
    assert list(result) == [link]
    staged = Path(result[link])
    assert staged.read_bytes() == b"current"
    assert (staged.parent / "Demo.dwg").read_bytes() == b"current"
    assert not (staged.parent / "Plan.dwg").exists()
    assert len(calls) == 2


def test_plan_dependency_zip_folder_and_ambiguity(tmp_path):
    arch = tmp_path / "Arch"
    arch.mkdir()
    with zipfile.ZipFile(arch / "current.zip", "w") as z:
        for name in ("Plan.dwg", "Refs/Base.dwg", "Archive/Base.dwg"):
            z.writestr("Current/" + name, name)
    sources = project_setup_cad._scan_dwg_sources(arch, tmp_path / "Xrefs")
    plan = next(x for x in sources if x["fileName"] == "Plan.dwg")
    local = project_setup_cad._materialize_source(plan, tmp_path / "stage")
    link = r".\Refs\BASE.dwg"
    resolve = project_setup_cad._plan_dependencies
    result = resolve(plan, sources, [link, "Base.dwg"], local)
    assert list(result) == [link]
    assert Path(result[link]).read_text() == "Refs/Base.dwg"
    duplicate = next(x for x in sources if "Refs/" in x["entryName"])
    assert not resolve(plan, sources + [duplicate], [link], local)


@pytest.mark.parametrize("raw", [r"..\outside.dwg", r"C:\old\Base.dwg", r"\\server\CAD\base.dwg",
                                 r"sub\..\base.dwg", "NUL.dwg", "evil:stream.dwg"])
def test_external_reference_rejects_unsafe_path(raw):
    assert project_setup_cad._relative_plan_path(raw) is None


def test_external_reference_preserves_tree_and_existing_files(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    child = stage / "Base.dwg"
    child.write_bytes(b"test")
    files = project_setup_cad._external_plan_files({r".\Refs\Base.dwg": str(child)})
    root = tmp_path / "Xrefs"
    project_setup_cad._copy_plan_files(files, root)
    target = root / "Refs" / "Base.dwg"
    assert target.read_bytes() == b"test"
    target.write_bytes(b"previous")
    with pytest.raises(ValueError, match="preserved"):
        project_setup_cad._copy_plan_files(files, root)
    assert target.read_bytes() == b"previous"


def test_power_level_default_uses_issue_then_level(tmp_path):
    arch = tmp_path / "Arch"
    issue = arch / "2026-01-02 Issue"
    issue.mkdir(parents=True)
    for name in ("1st Floor Plan.dwg", "2nd Floor Plan.dwg", "4th Floor Plan.dwg", "Roof Floor Plan.dwg"):
        (issue / name).touch()
    os.utime(issue / "4th Floor Plan.dwg", (2000000000, 2000000000))
    def choose():
        return project_setup_cad.discover_arch_backgrounds(arch, "")["recommended"]["floorPlanId"]
    assert choose().endswith("1st Floor Plan.dwg")
    newer = arch / "2026-03-01 Issue"
    newer.mkdir()
    (newer / "2nd Floor Plan.dwg").touch()
    assert choose().endswith("2nd Floor Plan.dwg")
    (newer / "Power and Data Plan - Third Floor.dwg").touch()
    assert choose().endswith("Power and Data Plan - Third Floor.dwg")


def test_roof_alone_not_used_for_floor(tmp_path):
    (tmp_path / "XR_24612_Roof Plan.dwg").touch()
    assert not project_setup_cad.discover_arch_backgrounds(tmp_path, "")["recommended"]["floorPlanId"]


def test_recovered_floor_view_avoids_demo_and_preserves_target():
    floor = dict(layout="1ST FLOOR PLAN", width=43.6, height=34.94, centerX=23, centerY=17.7,
                 customScale=1/64, viewCenterX=947, viewCenterY=-670, viewTargetX=0, viewTargetY=0,
                 viewHeight=34.94*64, twistAngle=.12)
    views = [dict(floor,layout="1ST FLOOR DEMO",viewCenterY=2810),floor]
    result = project_setup_cad._layout_plan(views,dict(recoveredView=True),48,36,45.6)
    assert result["viewCenterY"] == -670 and result["twistAngle"] == .12
    assert result["customScale"] == 1/64
    assert result["centerX"]+result["width"]/2 < 45.6
    assert result["centerY"]-result["height"]/2 >= 1.24
    assert result["viewHeight"] == pytest.approx(64*result["height"])
    ceiling = dict(floor, layout="REFLECTED CEILING PLAN")
    assert project_setup_cad._layout_plan([ceiling],{},48,36,45.6,power=False)==ceiling
    assert project_setup_cad._layout_plan([ceiling],{},48,36,45.6) is None


def test_note_space_and_manual_crop():
    box = dict(MinX=0,MinY=0,MaxX=1507,MaxY=1129)
    auto = project_setup_cad._layout_plan([],dict(planExtents=box),42,30,39.2)
    assert auto["customScale"] == 1/64
    manual = project_setup_cad._layout_plan([],dict(planExtents=box,manualCrop=True),42,30,39.2)
    assert manual["customScale"] == 1/48
    small = project_setup_cad._layout_plan([],dict(planExtents=dict(box,MaxY=600)),42,30,39.2)
    assert small["centerY"] - small["height"]/2 > 12


def test_equal_wall_counts_favor_compact_copy():
    boxes = [[0,0,1500,1600]]*30 + [[2000,0,3010,755]]*30
    region = project_setup_cad._floor_region(dict(insunits=1,wallBoxes=boxes,
              planExtents=dict(MinX=0,MinY=0,MaxX=3010,MaxY=1600)))
    assert region["MinX"] == 1964 and region["MaxX"] == 3046


def test_connected_footprint_preserves_both_wings():
    boxes = [[400,500,1550,1060]]*80 + [[550,0,1549,250]]*22
    assert project_setup_cad._floor_region(dict(insunits=1,wallBoxes=boxes,
            planExtents=dict(MinX=-225,MinY=-56,MaxX=1560,MaxY=1103))) is None


def test_upper_plan_leaves_border_clearance_and_space_for_notes():
    box = dict(MinX=0, MinY=0, MaxX=600, MaxY=240)
    vp = project_setup_cad._layout_plan([], dict(planExtents=box), 34, 22, 31)
    assert vp["centerY"] + vp["height"]/2 <= 20.5
    assert vp["centerY"] - vp["height"]/2 > 10
    assert vp["customScale"] == 1/48


def test_equipment_room_half_scale_only_when_it_fits():
    def view(w):
        return project_setup_cad._layout_plan([], dict(
            planExtents=dict(MinX=0,MinY=0,MaxX=w,MaxY=450),equipmentPlan=True,
            boundedPlan=True),42,30,38)
    assert view(720)["customScale"] == 1/24
    assert view(900)["customScale"] == 1/32


def _multi_fixture(w, h, divisor=192):
    view = dict(viewCenterX=100, viewCenterY=-200, viewTargetX=500, viewTargetY=1000,
                customScale=1/divisor, width=w/divisor, height=h/divisor)
    prep = dict(insunits=1,planExtents=dict(MinX=600-w/2, MaxX=600+w/2,
                                           MinY=800-h/2, MaxY=800+h/2))
    return view, prep


@pytest.mark.parametrize("w,h", [(870,3720),(3720,870)])
def test_power_pair_covers_original_with_overlap(w,h):
    view, prep = _multi_fixture(w,h)
    pair = project_setup_cad._power_pair(view,prep,42,30,38)
    one,two = pair["ExactViewport"],pair["SecondViewport"]
    for v in (one,two):
        assert v["CustomScale"] == 1/96
        assert v["ViewHeight"] == pytest.approx(v["Height"]/v["CustomScale"])
        assert v["CenterX"] + v["Width"]/2 < pair["PlanDivider"] <= 32.5
        assert v["CenterY"] - v["Height"]/2 >= 1.25
        assert v["CenterY"] + v["Height"]/2 < 29.45
    if h>w:
        assert one["CenterX"] < pair["ColumnBreak"] < two["CenterX"]
        assert one["ViewTargetY"] + one["ViewHeight"]/2 == pytest.approx(800+h/2)
        assert two["ViewTargetY"] - two["ViewHeight"]/2 == pytest.approx(800-h/2)
        assert one["ViewHeight"] - (one["ViewTargetY"]-two["ViewTargetY"]) == pytest.approx(72)
    else:
        assert one["CenterY"] + one["Height"]/2 + .9 < two["CenterY"] - two["Height"]/2
        assert one["ViewTargetX"] - one["Width"]*48 == pytest.approx(600-w/2)
        assert two["ViewTargetX"] + two["Width"]*48 == pytest.approx(600+w/2)


@pytest.mark.parametrize("flag", ["manualCrop","suitePlan","tenant","equipmentPlan","recoveredView"])
def test_protected_crop_keeps_single_view(flag):
    view, prep = _multi_fixture(870,3720)
    prep[flag] = True
    assert project_setup_cad._power_pair(view,prep,42,30,38) is None


def test_power_pair_rejects_uncertain_geometry():
    view,prep = _multi_fixture(870,3720)
    for edit in (dict(twistAngle=.5),dict(customScale=1/48)):
        assert not project_setup_cad._power_pair(dict(view,**edit),prep,42,30,38)
    assert not project_setup_cad._power_pair(view,dict(prep,insunits=4),42,30,38)
    assert not project_setup_cad._power_pair(view,prep,42,30,0)
    assert not project_setup_cad._power_pair(view,prep,24,14,20)


def test_power_detail_retains_overview_and_ignores_remote_copy():
    view,prep = _multi_fixture(2050,900,96)
    prep.update(boundedPlan=True,wallBoxes=[[x,y,x+10,y+10] for x in range(0,500,20) for y in range(900,1200,20)])
    prep["wallBoxes"] += [[10000,11000,10100,11400]]*800
    assert not project_setup_cad._power_pair(view,prep,36,24,33)
    prep["detailHints"] = [(x,900,1) for x in range(150,351,40)] + [(x,1030,3) for x in range(150,351,80)]
    pair = project_setup_cad._power_pair(view,prep,36,24,33)
    detail,overall = pair["ExactViewport"],pair["SecondViewport"]
    assert overall["ViewTargetX"] == 600 and overall["ViewTargetY"] == 800
    assert overall["CustomScale"] == 1/96 and detail["CustomScale"] == 1/48
    assert detail["ViewTargetX"] < 600 and detail["ViewTargetY"] > 800
    assert detail["CenterY"]+detail["Height"]/2+.9 < overall["CenterY"]-overall["Height"]/2
    prep["detailHints"].append((12000,11000,1))
    assert not project_setup_cad._power_pair(view,prep,36,24,33)


def test_separate_room_plan_needs_unique_labelled_group():
    view, prep = _multi_fixture(2050,900,96)
    prep.update(boundedPlan=True,wallBoxes=[[100,3000,1100,3640]]*50,
                detailHints=[(200+i*100,3200,2) for i in range(6)])
    pair = project_setup_cad._power_pair(view,prep,36,24,33)
    assert pair["ExactViewport"]["CustomScale"] == 1/64
    assert pair["ExactViewport"]["ViewTargetY"] == 3320
    prep["wallBoxes"] += [[100,5000,1100,5640]]*50
    prep["detailHints"] += [(200+i*100,5200,2) for i in range(6)]
    assert not project_setup_cad._power_pair(view,prep,36,24,33)
