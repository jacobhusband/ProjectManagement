import project_setup_cad as cad
import pytest


def test_multiview_floor_ignores_disconnected_sample_and_smaller_copy():
    walls = [[i, 0, i + 20, 400] for i in range(0, 600, 20)]
    walls += [[0, 1000, 500, 1300]] * 20 + [[8000, 8000, 8020, 8020]]
    prep = dict(insunits=1, planExtents=dict(MinX=0, MinY=0, MaxX=8020, MaxY=8020),
                wallBoxes=walls)
    crop = cad._floor_region(prep)
    assert crop == dict(MinX=-36, MinY=-36, MaxX=636, MaxY=436)
    assert cad._layout_plan([], dict(planExtents=crop), 42, 30, 38)["customScale"] == 1 / 48
    assert cad._floor_region(dict(prep, tenant=True)) is None
    assert cad._floor_region(dict(prep, insunits=4)) is None
    assert cad._floor_region(dict(prep, wallBoxes=walls[:30])) is None
    assert cad._floor_region(dict(prep, wallBoxes=[])) is None


def test_wall_crossing_a_gap_preserves_connected_plan():
    boxes = [[0, 0, 500, 400], [900, 0, 1300, 400]] * 25
    boxes.append([200, 200, 1100, 200])
    assert cad._floor_region(dict(insunits=1, wallBoxes=boxes,
                                  planExtents=dict(MinX=0, MinY=0, MaxX=1300, MaxY=400))) is None


@pytest.mark.parametrize("name", ["A0.0 SITE PLAN.dwg", "I220 - ENLARGED STOREFRONT PLAN AND ELEVATIONS.dwg",
                                  "A101 - SECTIONS.dwg", "A1 - RCP.dwg"])
def test_non_floor_sources_are_not_suggested_for_power(name):
    assert not cad._score_floor_plan(dict(fileName=name, origin="arch"))


@pytest.mark.parametrize("name", ["0066_POWER.dwg", "X-BLDG-AQ_ER.dwg", "207 - Main House - cad file.dwg"])
def test_floor_source_aliases(name):
    assert cad._score_floor_plan(dict(fileName=name, origin="arch")) > 0

def test_numbered_xref_requires_matching_border_and_no_other_candidates(tmp_path):
    arch = tmp_path / "Arch"
    arch.mkdir()
    for name in ["26445_XR-BRDR.dwg", "26445_Xref.dwg"]:
        (arch / name).touch()
    def pick():
        return cad.discover_arch_backgrounds(str(arch), "")["recommended"]["floorPlanId"]
    assert pick().endswith("26445_Xref.dwg")
    (arch / "26445_Xref.dwg").rename(arch / "22222_Xref.dwg")
    assert not pick()
    (arch / "26445_Xref.dwg").touch()
    assert not pick()


def test_equipment_floor_beats_denser_section_and_uses_large_scale():
    equipment = [[i * 26, (i % 3)*100, int(i in (3, 9))] for i in range(26)]
    equipment.extend([[i*8, 3500+i%3*100, 0] for i in range(80)])
    prep = dict(insunits=1, equipment=equipment, sketch=[[0, 0, 40, 0]])
    preview = cad._region_preview_data(prep)
    result, views = cad._apply_floor_region(prep, [{}], None, [], "Equipment.dwg")
    assert result["planExtents"] == preview["candidates"][0]["box"]
    assert result["planExtents"]["MaxY"] < 300
    vp = cad._layout_plan(views, result, 42, 30, 38)
    assert vp["customScale"] == 1/32 and vp["centerY"] > 20
    assert cad._equipment_plan(dict(prep, insunits=4)) is None
    duplicate = [[x, y-5000, t] for x,y,t in equipment[:26]]
    assert cad._equipment_plan(dict(prep, equipment=equipment+duplicate)) is None


def test_tenant_extent_precedes_wider_shell_and_wrapper():
    tenant = dict(MinX=-1678, MinY=-207, MaxX=-11, MaxY=2789)
    prep = dict(insunits=1, suite=tenant, shellEntities=704,
                planExtents=dict(tenant, MinX=-3372))
    result, views = cad._apply_floor_region(prep, [{}], None, [], "XR_1_FP TI.dwg")
    vp = cad._layout_plan(views, result, 48, 36, 44)
    assert vp["customScale"] == 1/96
    assert vp["centerX"] < 14 and vp["viewTargetX"] == -844.5
    assert cad._suite_area(dict(prep, shellEntities=0)) is None
    score = lambda n: cad._score_floor_plan(dict(fileName=n, origin="arch"))
    assert score("XR_1_FP TI.dwg") > score("A-101_Floor Plan.dwg")


def test_manual_crop_overrides_mirror_and_invalidates_after_edit(tmp_path):
    import hashlib
    local = tmp_path / "floor.dwg"
    local.write_bytes(b"before")
    box = dict(MinX=-200, MinY=-100, MaxX=600, MaxY=300)
    crop = dict(sourceId="a", digest=hashlib.sha256(b"before").hexdigest(), box=box)
    assert cad._validate_crop(crop, "a", local) == box
    prep, views = cad._apply_floor_region(dict(tenant=True), [{}], box, [], local.name)
    vp = cad._layout_plan(views, prep, 42, 30, 38)
    assert vp["viewTargetX"] == 200 and vp["viewTargetY"] == 100
    assert vp["width"] / vp["customScale"] == 800
    assert vp["height"] / vp["customScale"] == 400
    with pytest.raises(ValueError):
        cad._validate_crop(crop, "b", local)
    for value in [float("nan"), -200, -300, "600"]:
        with pytest.raises(ValueError):
            cad._validate_crop(dict(crop, box=dict(box, MaxX=value)), "a", local)
    local.write_bytes(b"changed")
    with pytest.raises(ValueError):
        cad._validate_crop(crop, "a", local)


@pytest.mark.parametrize("floor,shell,reverse", [
    ("X-CAMPUS-AQ_ER.dwg", "X-CAMPUS-AR_SB.dwg", False),
    ("XR_999_FP TI.dwg", "XR_999_FP base.dwg", True),
])
def test_shell_requires_same_package(tmp_path, floor, shell, reverse):
    def item(path):
        return dict(fileName=path.name, path=str(path), kind="file")
    source = item(tmp_path / floor)
    other = item(tmp_path / "old" / shell)
    assert not cad._shell_options(source, [other], tmp_path)
    (tmp_path / shell).touch()
    options = cad._shell_options(source, [item(tmp_path / shell), other], tmp_path)
    assert options["ReverseShellLink"] == reverse
    assert options["ShellLinkName"] == (floor if reverse else shell)[:-4]


def test_stacked_room_plans_and_elevations_keep_only_equipped_room():
    walls = [[0, y, 280, y+250] for y in (0, 360, 1100) for _ in range(24)]
    points = [[x, y, 0] for x in (25, 110, 190) for y in (400, 520)]
    prep = dict(insunits=1, equipment=points, wallBoxes=walls, sketch=[[0,0,10,0]],
                planExtents=dict(MinX=0, MinY=0, MaxX=280, MaxY=1350))
    result, views = cad._apply_floor_region(prep, [{"twistAngle": 1}], None, [], "Room.dwg")
    assert not views
    box = result["planExtents"]
    assert box == cad._region_preview_data(prep)["candidates"][0]["box"]
    assert 250 < box["MinY"] < 360 and 610 < box["MaxY"] < 1100
    vp = cad._layout_plan(views, result, 42, 30, 38)
    assert vp["height"]/vp["customScale"] == pytest.approx(box["MaxY"]-box["MinY"])
    assert cad._equipped_room(dict(prep, equipment=points+[[x,y-360,z] for x,y,z in points])) is None
    assert cad._equipped_room(dict(prep, insunits=4)) is None


def test_leisure_pool_preserves_equipped_right_hand_room():
    walls = [[76,54,460,318]] * 8 + [[569,127,858,270]] * 51
    points = [[x,y,0] for x in range(100,450,50) for y in (80,180,280)]
    points += [[650,y,0] for y in range(140,240,10)]
    prep = dict(insunits=1, equipment=points, wallBoxes=walls,
                planExtents=dict(MinX=0, MinY=0, MaxX=900, MaxY=600))
    result, _ = cad._apply_floor_region(prep, [], None, [], "Leisure Pool.dwg")
    crop = result["planExtents"]
    assert 460 < crop["MinX"] < 569 and crop["MaxX"] > 858
