# -*- mode: python ; coding: utf-8 -*-


import os
import sys

spec_dir = globals().get('SPECPATH')
project_root = os.path.abspath(spec_dir) if spec_dir else os.path.abspath(os.getcwd())
build_config_dir = os.path.join(project_root, 'build-config')
if build_config_dir not in sys.path:
    sys.path.insert(0, build_config_dir)

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs
from version_info import build_version_info


def _collect_acies_pdf_editor_datas(project_root):
    """Bundle AciesPdfEditor Release output (win-x64 only, no PDB/XML docs)."""
    override = os.environ.get('ACIES_PDF_EDITOR_DIR')
    editor_dir = override or os.path.join(
        os.path.dirname(project_root),
        'AciesPDFEditor', 'src', 'AciesPdfEditor.App', 'bin', 'Release', 'net8.0-windows10.0.19041.0',
    )
    if not os.path.isfile(os.path.join(editor_dir, 'AciesPdfEditor.App.exe')):
        return []
    out = []
    for root, dirs, files in os.walk(editor_dir):
        rel_dir = os.path.relpath(root, editor_dir)
        norm_rel = rel_dir.replace('\\', '/').lower()
        if norm_rel == 'runtimes':
            dirs[:] = [d for d in dirs if d.lower() not in ('win-x86', 'win-arm64')]
        dest_dir = 'AciesPdfEditor' if rel_dir == '.' else os.path.join('AciesPdfEditor', rel_dir)
        for fname in files:
            low = fname.lower()
            if low.endswith('.pdb'):
                continue
            if low.startswith('microsoft.web.webview2.') and low.endswith('.xml'):
                continue
            out.append((os.path.join(root, fname), dest_dir))
    return out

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
    'onnxruntime',
    'tokenizers',
    'numpy',
    'pillow_heif',
    '_pillow_heif',
    'cryptography',
    'aiohttp',
    'yarl',
    'multidict',
    'frozenlist',
    'propcache',
    'aiohappyeyeballs',
    'aiosignal',
    'google',
    'google.genai',
    'google.auth',
    'pydantic',
    'pydantic_core',
    'httpx',
    'httpcore',
    'websockets',
    'anyio',
    'sniffio',
    'h11',
    'tenacity',
    'distro',
    'pyasn1',
    'pymupdf',
    'fitz',
]

HELPER_EXCLUDES = MAIN_EXCLUDES + [
    'numpy',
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
    'pypdfium2',
    'pypdfium2_raw',
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=collect_dynamic_libs('pypdfium2_raw'),
    datas=[('assets/acies-engineering.png', 'assets'), ('modern-workspace.css', '.'), ('timesheet-minimal.css', '.'), ('projects-minimal.css', '.'), ('deliverables-workspace.css', '.'), ('industry.css', '.'), ('industry-projects.js', '.'), ('industry-shell.js', '.'), ('VERSION', '.'), ('index.html', '.'), ('app-bootstrap.js', '.'), ('styles.css', '.'), ('script.js', '.'), ('project_setup_ui.js', '.'), ('project_setup.css', '.'), ('intake_proposals.css', '.'), ('intake_proposals_ui.js', '.'), ('ai_assistant.css', '.'), ('ai_assistant_ui.js', '.'), ('ai_assistant_popout.html', '.'),('vendor/chart.umd.min.js', 'vendor'), (os.environ.get('ACIES_BUILD_ENV_FILE') or '.env', '.'), ('assets\\acies.png', 'assets'), ('assets\\acies.ico', 'assets'), ('scripts\\merge_pdfs.py', 'scripts'), ('scripts\\shrink_pdf.py', 'scripts'), ('scripts\\strip_pdf_layers.py', 'scripts'), ('scripts\\detect_pdf_size.py', 'scripts'), ('scripts\\PlotDWGs.ps1', 'scripts'), ('scripts\\ManageLayersDWGs.ps1', 'scripts'), ('scripts\\ManageXrefPathsDWGs.ps1', 'scripts'), ('scripts\\ManageXrefsAndLayersDWGs.ps1', 'scripts'), ('scripts\\ListDwgXrefs.ps1', 'scripts'), ('scripts\\AutoCadDiscovery.ps1', 'scripts'), ('scripts\\removeXREFPaths.ps1', 'scripts'), ('scripts\\RunSheetSetup.ps1', 'scripts'), ('scripts\\StripRefPaths.dll', 'scripts'), ('scripts/PrepareXrefs-bin', 'scripts/PrepareXrefs-bin'), ('scripts/SheetSetup-bin', 'scripts/SheetSetup-bin'), ('scripts/CleanCAD-bin', 'scripts/CleanCAD-bin'), ('scripts/XrefsAndLayersWorker-bin', 'scripts/XrefsAndLayersWorker-bin'), ('templates', 'templates'), ('WireSizerApplication\\\\dist', 'WireSizerApplication\\\\dist')] + collect_data_files('pypdfium2', includes=['*.json']) + collect_data_files('pypdfium2_raw', includes=['*.json']) + _collect_acies_pdf_editor_datas(project_root),
    hiddenimports=['pypdfium2', 'pypdfium2_raw'],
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
    hiddenimports=['pypdf', 'PIL', 'PIL.Image', 'PIL.ImageOps'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=HELPER_EXCLUDES,
    noarchive=False,
    optimize=0,
)
# Drop unused Pillow AVIF native extension (7.5 MB) if pulled in by a hook.
helper_a.binaries = [
    entry for entry in helper_a.binaries
    if not os.path.basename(entry[0]).lower().startswith('_avif')
]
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
