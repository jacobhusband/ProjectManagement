# -*- mode: python ; coding: utf-8 -*-

import os


spec_dir = globals().get('SPECPATH')
project_root = os.path.abspath(os.path.join(spec_dir, os.pardir)) if spec_dir else os.path.abspath(os.getcwd())

a = Analysis(
    [os.path.join(project_root, 'main.py')],
    pathex=[project_root],
    binaries=[],
    datas=[
        (os.path.join(project_root, 'VERSION'), '.'),
        (os.path.join(project_root, 'index.html'), '.'),
        (os.path.join(project_root, 'app-bootstrap.js'), '.'),
        (os.path.join(project_root, 'styles.css'), '.'),
        (os.path.join(project_root, 'industry.css'), '.'),
        (os.path.join(project_root, 'modern-workspace.css'), '.'),
        (os.path.join(project_root, 'deliverables-workspace.css'), '.'),
        (os.path.join(project_root, 'industry-projects.js'), '.'),
        (os.path.join(project_root, 'industry-shell.js'), '.'),
        (os.path.join(project_root, 'script.js'), '.'),
        (os.path.join(project_root, 'symbol_counter.css'), '.'),
        (os.path.join(project_root, 'symbol_counter_ui.js'), '.'),
        (os.path.join(project_root, 'panel_schedule_export.css'), '.'),
        (os.path.join(project_root, 'panel_schedule_export_ui.js'), '.'),
        (os.path.join(project_root, 'intake_proposals.css'), '.'),
        (os.path.join(project_root, 'intake_proposals_ui.js'), '.'),
        (os.path.join(project_root, 'ai_assistant.css'), '.'),
        (os.path.join(project_root, 'ai_assistant_ui.js'), '.'),
        (os.path.join(project_root, 'ai_assistant_popout.html'), '.'),
        (os.path.join(project_root, 'vendor', 'chart.umd.min.js'), 'vendor'),
        (os.environ.get('ACIES_BUILD_ENV_FILE') or os.path.join(project_root, '.env'), '.'),
        (os.path.join(project_root, 'assets', 'acies.png'), 'assets'),
        (os.path.join(project_root, 'assets', 'acies.ico'), 'assets'),
        (os.path.join(project_root, 'assets', 'acies-modern-logo.png'), 'assets'),
        (os.path.join(project_root, 'assets', 'lighting'), os.path.join('assets', 'lighting')),
        (os.path.join(project_root, 'assets', 'title24'), os.path.join('assets', 'title24')),
        (os.path.join(project_root, 'scripts', 'merge_pdfs.py'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'shrink_pdf.py'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'strip_pdf_layers.py'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'detect_pdf_size.py'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'PlotDWGs.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'ManageLayersDWGs.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'ManageXrefPathsDWGs.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'ManageXrefsAndLayersDWGs.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'ListDwgXrefs.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'AutoCadDiscovery.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'removeXREFPaths.ps1'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'StripRefPaths.dll'), 'scripts'),
        (os.path.join(project_root, 'scripts', 'PrepareXrefs-bin'), 'scripts/PrepareXrefs-bin'),
        (os.path.join(project_root, 'scripts', 'XrefsAndLayersWorker-bin'), 'scripts/XrefsAndLayersWorker-bin'),
        # Clean Drawings worker, fetched by build-config/fetch_clean_cad_worker.py.
        (os.path.join(project_root, 'scripts', 'CleanCAD-bin'), 'scripts/CleanCAD-bin'),
        (os.path.join(project_root, 'templates'), 'templates'),
        (
            os.path.join(project_root, 'CircuitBreakerAI', 'ElectricalPanels', 'Template.xlsx'),
            os.path.join('CircuitBreakerAI', 'ElectricalPanels'),
        ),
        (os.path.join(project_root, 'WireSizerApplication', 'dist'), 'WireSizerApplication\\dist'),
        (os.path.join(project_root, 'project-pages-editor', 'dist'), 'project-pages-editor\\dist')
    ],
    hiddenimports=['pillow_heif', '_pillow_heif'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ACIES Scheduler',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(project_root, 'assets', 'acies.ico')],
)

# Console helper the CAD scripts run in place of a system Python (see
# scripts/pdf_helper_runner.py). It has to be a console program so PowerShell can
# wait for it and read its output.
helper_a = Analysis(
    [os.path.join(project_root, 'scripts', 'pdf_helper_runner.py')],
    pathex=[os.path.join(project_root, 'scripts')],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
helper_pyz = PYZ(helper_a.pure)
helper_exe = EXE(
    helper_pyz,
    helper_a.scripts,
    [],
    exclude_binaries=True,
    name='acies-pdf-tools',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(project_root, 'assets', 'acies.ico')],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    helper_exe,
    helper_a.binaries,
    helper_a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ACIES Scheduler',
)
