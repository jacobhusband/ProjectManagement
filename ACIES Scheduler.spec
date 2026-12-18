# -*- mode: python ; coding: utf-8 -*-


import os
import sys

spec_dir = globals().get('SPECPATH')
project_root = os.path.abspath(spec_dir) if spec_dir else os.path.abspath(os.getcwd())
build_config_dir = os.path.join(project_root, 'build-config')
if build_config_dir not in sys.path:
    sys.path.insert(0, build_config_dir)

from version_info import build_version_info

main_version_info = build_version_info(
    project_root,
    file_description='ACIES Scheduler',
    internal_name='ACIES Scheduler',
    original_filename='ACIES Scheduler.exe',
)
helper_version_info = build_version_info(
    project_root,
    file_description='ACIES Scheduler PDF Tools Helper',
    internal_name='acies-pdf-tools',
    original_filename='acies-pdf-tools.exe',
)

MAIN_EXCLUDES = [
    'cv2',
    'PIL._avif',
    'PIL.AvifImagePlugin',
    'tkinter',
    '_tkinter',
    'tcl',
    'tk',
    'pytest',
    'pydoc_data',
    'doctest',
    'idlelib',
    'lib2to3',
    'turtledemo',
    'pip',
    'wheel',
    'setuptools',
    'pywin',
    'pythonwin',
    'win32ui',
]

HELPER_EXCLUDES = MAIN_EXCLUDES + [
    'numpy',
    'PIL',
    'onnxruntime',
    'tokenizers',
    'scipy',
    'matplotlib',
    'unittest',
    'yaml',
    'pkg_resources',
    'google',
    'aiohttp',
    'openpyxl',
    'docx',
    'cryptography',
    'lxml',
    'pydantic',
    'pydantic_core',
    'webview',
    'clr',
    'pythonnet',
    'win32com',
    'pythoncom',
    'pywintypes',
    'pillow_heif',
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('assets/acies-modern-logo.png', 'assets'), ('modern-workspace.css', '.'), ('deliverables-workspace.css', '.'), ('industry.css', '.'), ('industry-projects.js', '.'), ('industry-shell.js', '.'), ('VERSION', '.'), ('index.html', '.'), ('app-bootstrap.js', '.'), ('styles.css', '.'), ('script.js', '.'), ('symbol_counter.css', '.'), ('symbol_counter_ui.js', '.'), ('panel_schedule_export.css', '.'), ('panel_schedule_export_ui.js', '.'), ('panel_schedule_ai.css', '.'), ('panel_schedule_ai_ui.js', '.'), ('intake_proposals.css', '.'), ('intake_proposals_ui.js', '.'), ('ai_assistant.css', '.'), ('ai_assistant_ui.js', '.'), ('guided_copilot.css', '.'), ('guided_copilot_ui.js', '.'), ('ai_assistant_popout.html', '.'),('vendor/chart.umd.min.js', 'vendor'), (os.environ.get('ACIES_BUILD_ENV_FILE') or '.env', '.'), ('assets\\acies.png', 'assets'), ('assets\\acies.ico', 'assets'), ('assets\\lighting', 'assets\\lighting'), ('assets\\title24', 'assets\\title24'), ('scripts\\merge_pdfs.py', 'scripts'), ('scripts\\shrink_pdf.py', 'scripts'), ('scripts\\strip_pdf_layers.py', 'scripts'), ('scripts\\detect_pdf_size.py', 'scripts'), ('scripts\\PlotDWGs.ps1', 'scripts'), ('scripts\\ManageLayersDWGs.ps1', 'scripts'), ('scripts\\ManageXrefPathsDWGs.ps1', 'scripts'), ('scripts\\ManageXrefsAndLayersDWGs.ps1', 'scripts'), ('scripts\\ListDwgXrefs.ps1', 'scripts'), ('scripts\\AutoCadDiscovery.ps1', 'scripts'), ('scripts\\removeXREFPaths.ps1', 'scripts'), ('scripts\\RunSheetSetup.ps1', 'scripts'), ('scripts\\StripRefPaths.dll', 'scripts'), ('scripts/PrepareXrefs-bin', 'scripts/PrepareXrefs-bin'), ('scripts/SheetSetup-bin', 'scripts/SheetSetup-bin'), ('scripts/CleanCAD-bin', 'scripts/CleanCAD-bin'), ('scripts/XrefsAndLayersWorker-bin', 'scripts/XrefsAndLayersWorker-bin'), ('templates', 'templates'), ('CircuitBreakerAI\\ElectricalPanels\\Template.xlsx', 'CircuitBreakerAI\\ElectricalPanels'), ('WireSizerApplication\\\\dist', 'WireSizerApplication\\\\dist'), ('project-pages-editor\\\\dist', 'project-pages-editor\\\\dist')],
    hiddenimports=['pillow_heif', '_pillow_heif'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=MAIN_EXCLUDES,
    noarchive=False,
    optimize=0,
)
# Drop unused Pillow AVIF native extension (7.5 MB) if pulled in by a hook.
a.binaries = [
    entry for entry in a.binaries
    if not os.path.basename(entry[0]).lower().startswith('_avif')
]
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
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=main_version_info,
    icon=['assets\\acies.ico'],
)

# Console helper the CAD scripts run in place of a system Python (see
# scripts/pdf_helper_runner.py). It has to be a console program so PowerShell can
# wait for it and read its output.
helper_a = Analysis(
    ['scripts/pdf_helper_runner.py'],
    pathex=['scripts'],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=HELPER_EXCLUDES,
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
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=helper_version_info,
    icon=['assets\\acies.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    helper_exe,
    helper_a.binaries,
    helper_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='ACIES Scheduler',
)
