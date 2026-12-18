import io
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, call, patch


def _ensure_google_genai_stub():
    try:
        from google import genai as _genai  # noqa: F401
        from google.genai import types as _types  # noqa: F401
        return
    except Exception:
        google_module = sys.modules.get("google")
        if google_module is None:
            google_module = types.ModuleType("google")
            google_module.__path__ = []
            sys.modules["google"] = google_module

        genai_module = types.ModuleType("google.genai")
        genai_types_module = types.ModuleType("google.genai.types")
        genai_module.types = genai_types_module
        google_module.genai = genai_module

        sys.modules["google.genai"] = genai_module
        sys.modules["google.genai.types"] = genai_types_module


def _ensure_webview_stub():
    try:
        import webview  # noqa: F401
        return
    except Exception:
        webview_module = types.ModuleType("webview")
        webview_module.windows = []
        webview_module.create_window = lambda *args, **kwargs: None
        webview_module.start = lambda *args, **kwargs: None
        sys.modules["webview"] = webview_module


def _ensure_dotenv_stub():
    try:
        from dotenv import load_dotenv as _load_dotenv  # noqa: F401
        return
    except Exception:
        dotenv_module = types.ModuleType("dotenv")
        dotenv_module.load_dotenv = lambda *args, **kwargs: False
        sys.modules["dotenv"] = dotenv_module


def _ensure_requests_stub():
    try:
        import requests  # noqa: F401
        return
    except Exception:
        requests_module = types.ModuleType("requests")
        requests_module.get = lambda *args, **kwargs: None
        sys.modules["requests"] = requests_module


def _ensure_pydantic_stub():
    try:
        from pydantic import BaseModel as _BaseModel, Field as _Field  # noqa: F401
        return
    except Exception:
        pydantic_module = types.ModuleType("pydantic")

        class BaseModel:
            pass

        def Field(*args, **kwargs):
            if args:
                return args[0]
            return kwargs.get("default")

        pydantic_module.BaseModel = BaseModel
        pydantic_module.Field = Field
        sys.modules["pydantic"] = pydantic_module


def _ensure_pil_stub():
    try:
        from PIL import Image as _image  # noqa: F401
        return
    except Exception:
        pil_module = types.ModuleType("PIL")
        pil_image_module = types.ModuleType("PIL.Image")
        pil_module.Image = pil_image_module
        sys.modules["PIL"] = pil_module
        sys.modules["PIL.Image"] = pil_image_module


def _ensure_openpyxl_stub():
    try:
        import openpyxl  # noqa: F401
        from openpyxl.worksheet.copier import WorksheetCopy as _WorksheetCopy  # noqa: F401
        return
    except Exception:
        openpyxl_module = types.ModuleType("openpyxl")
        worksheet_module = types.ModuleType("openpyxl.worksheet")
        copier_module = types.ModuleType("openpyxl.worksheet.copier")

        class WorksheetCopy:
            pass

        copier_module.WorksheetCopy = WorksheetCopy
        worksheet_module.copier = copier_module
        openpyxl_module.worksheet = worksheet_module

        sys.modules["openpyxl"] = openpyxl_module
        sys.modules["openpyxl.worksheet"] = worksheet_module
        sys.modules["openpyxl.worksheet.copier"] = copier_module


_ensure_google_genai_stub()
_ensure_webview_stub()
_ensure_dotenv_stub()
_ensure_requests_stub()
_ensure_pydantic_stub()
_ensure_pil_stub()
_ensure_openpyxl_stub()

import main as main_module
from main import Api


AUTO_SELECTED_FILES_LIST = r"C:\Temp\workroom-dwgs.txt"
AUTOCAD_CORE_PATH = r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe"
FALLBACK_STATUS_MESSAGE = "Workroom auto-select unavailable. Opening file picker..."

TOOL_CASES = (
    {
        "method_name": "run_publish_script",
        "tool_id": "toolPublishDwgs",
        "script_name": "PlotDWGs.ps1",
        "settings": {
            "autocadPath": AUTOCAD_CORE_PATH,
            "publishDwgOptions": {
                "automateProjectDisciplinePublish": False,
                "autoDetectPaperSize": False,
                "shrinkPercent": 85,
            },
        },
        "expected_args": (
            "-AcadCore",
            AUTOCAD_CORE_PATH,
            "-AutoDetectPaperSize",
            "0",
            "-AutoAcceptDetectedPaperSize",
            "0",
            "-ShrinkPercent",
            "85",
            "-StripPdfLayers",
            "1",
            "-RefreshExcelOleLinks",
            "1",
        ),
    },
    {
        "method_name": "run_manage_layers_script",
        "tool_id": "toolManageLayers",
        "script_name": "ManageLayersDWGs.ps1",
        "settings": {
            "autocadPath": AUTOCAD_CORE_PATH,
            "manageLayersOptions": {
                "scanAllLayers": False,
            },
        },
        "expected_args": (
            "-AcadCore",
            AUTOCAD_CORE_PATH,
            "-ScanAllLayers",
            "0",
        ),
    },
)


class WorkroomCadLaunchCommandTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)
        self.api.test_mode = False
        self.api._workroom_cad_file_cache = {}
        # AUTOCAD_CORE_PATH names the usual install folder, which exists on a PC with
        # AutoCAD; these tests are about the launch commands, not that PC's plot styles.
        plot_style_check = patch.object(
            main_module, "find_plot_style_table", return_value={"status": "unknown"}
        )
        plot_style_check.start()
        self.addCleanup(plot_style_check.stop)

    def test_cad_auto_select_trace_round_trip(self):
        with tempfile.TemporaryDirectory(prefix="acies-cad-trace-") as temp_dir:
            trace_path = Path(temp_dir) / "cad_auto_select_trace.log"
            with patch.object(main_module, "CAD_AUTO_SELECT_TRACE_FILE", str(trace_path)):
                clear_result = self.api.clear_cad_auto_select_trace()
                self.assertEqual("success", clear_result["status"])

                frontend_result = self.api.trace_cad_auto_select_event(
                    "frontend_probe",
                    {"toolId": "toolPublishDwgs"},
                )
                self.assertEqual("success", frontend_result["status"])

                self.api._trace_cad_auto_select(
                    "backend_probe",
                    count=2,
                    file_paths=[r"C:\Projects\123456\Electrical\one.dwg"],
                )

                trace_result = self.api.get_cad_auto_select_trace(20)

            self.assertEqual("success", trace_result["status"])
            self.assertEqual(str(trace_path), trace_result["path"])
            self.assertEqual(2, trace_result["lineCount"])
            self.assertEqual("frontend_probe", trace_result["entries"][0]["event"])
            self.assertEqual("frontend", trace_result["entries"][0]["trace_source"])
            self.assertEqual("toolPublishDwgs", trace_result["entries"][0]["toolId"])
            self.assertEqual("backend_probe", trace_result["entries"][1]["event"])
            self.assertEqual(2, trace_result["entries"][1]["count"])
            self.assertEqual(
                [r"C:\Projects\123456\Electrical\one.dwg"],
                trace_result["entries"][1]["file_paths"],
            )

    def test_open_project_cad_files_existing_session_and_titleblock(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sheet = root / 'Mechanical' / 'M1.dwg'
            border = root / 'Xrefs' / 'X-TB.dwg'
            for path in (sheet, border):
                path.parent.mkdir()
                path.touch()
            context = {'projectPath': temp_dir, 'discipline': 'Mechanical'}
            doc = MagicMock(FullName=str(sheet).upper())
            app = MagicMock()
            app.Documents.__iter__.return_value = [doc]
            ref = {'path': r'..\Xrefs\X-TB.dwg', 'space': 'paper'}
            rows = [{'sourceDwg': str(sheet), 'references': [ref, ref, {'path': 'floor.dwg', 'space': 'model'}]}]
            with patch.object(self.api, '_read_workflow_xref_scan_results', return_value=rows), \
                    patch.object(self.api, 'get_user_settings', return_value={}), \
                    patch.object(self.api, '_active_autocad', return_value=app) as active, \
                    patch.object(self.api, '_is_autocad_running', return_value=True), \
                    patch('main.subprocess.Popen') as launch, patch('main.os.startfile') as start:
                listing = self.api.list_project_titleblocks(context)
                self.assertEqual([{'path': str(border), 'titleblock': True, 'source': str(sheet)}],
                                 listing['references'])
                self.assertFalse(listing['incomplete'])
                self.assertEqual(str(sheet), listing['scannedSheet'])
                result = self.api.open_project_cad_files(context, [str(sheet), str(border)])
                self.assertEqual('success', result['status'])
                doc.Activate.assert_called_once_with()
                app.Documents.Open.assert_called_once_with(str(border))
                active.side_effect = RuntimeError('busy')
                self.assertEqual('error', self.api.open_project_cad_files(context, [str(sheet)])['status'])
                border.unlink()
                self.assertEqual('error', self.api.open_project_cad_files(context, [str(border)])['status'])
                self.assertEqual(2, active.call_count)
                launch.assert_not_called()
                start.assert_not_called()

    def test_list_project_titleblocks_scans_only_one_sheet(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            electrical = root / 'Electrical'
            electrical.mkdir()
            (electrical / 'Border.dwg').touch()
            first_sheet = electrical / 'E00.00 Cover sheet.dwg'
            second_sheet = electrical / 'E01.00 Power.dwg'
            third_sheet = electrical / 'E02.00 Lighting.dwg'
            border = root / 'Xrefs' / 'X-TB.dwg'
            border.parent.mkdir()
            for path in (first_sheet, second_sheet, third_sheet, border):
                path.touch()
            context = {'projectPath': temp_dir, 'discipline': 'Electrical'}
            rows = [{'sourceDwg': str(first_sheet), 'references': [{'path': r'..\Xrefs\X-TB.dwg', 'space': 'paper'}]}]
            with patch.object(self.api, '_read_workflow_xref_scan_results', return_value=rows) as scan_mock, \
                    patch.object(self.api, 'get_user_settings', return_value={}):
                listing = self.api.list_project_titleblocks(context)
            scan_mock.assert_called_once_with({}, [str(first_sheet)])
            self.assertEqual('success', listing['status'])
            self.assertFalse(listing['incomplete'])
            self.assertEqual(str(first_sheet), listing['scannedSheet'])
            self.assertEqual(
                [{'path': str(border), 'titleblock': True, 'source': str(first_sheet)}],
                listing['references'],
            )

    @patch.object(Api, '_open_in_running_autocad', return_value=None)
    def test_open_project_cad_files_only_opens_working_drawings(self, running):
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "123456 Test Project"
            electrical = project / "Electrical"
            electrical.mkdir(parents=True)
            (electrical / "Archive").mkdir()
            (electrical / "Archive" / "old.dwg").touch()
            (electrical / "notes.txt").touch()
            drawings = [electrical / "E01 power.dwg", electrical / "E02.DWG"]
            for drawing in drawings:
                drawing.touch()
            context = {'projectPath': str(project), 'discipline': 'Electrical'}
            paths = list(map(str, drawings))
            self.assertEqual(paths, self.api.list_project_cad_files(context)['files'])

            class _FakeDoc:
                def __init__(self, full_name):
                    self.FullName = full_name
                    self.Name = os.path.basename(full_name)
                    self.activated = 0

                def Activate(self):
                    self.activated += 1

                def GetVariable(self, name):
                    return 0 if name == 'CMDACTIVE' else ''

            class _FakeDocuments:
                def __init__(self, initial):
                    self._docs = list(initial)
                    self.opened_order = []

                @property
                def Count(self):
                    return len(self._docs)

                def __iter__(self):
                    return iter(list(self._docs))

                def Open(self, path):
                    self.opened_order.append(path)
                    doc = _FakeDoc(path)
                    self._docs.append(doc)
                    return doc

            fake_app = MagicMock()
            fake_docs = _FakeDocuments([_FakeDoc(paths[0])])
            fake_app.Documents = fake_docs
            fake_app.ActiveDocument = fake_docs._docs[0]
            fake_app.GetAcadState.return_value = MagicMock(IsQuiescent=True)
            proc = MagicMock()
            proc.poll.return_value = None

            with patch.object(self.api, 'get_user_settings', return_value={'autocadPath': 'acad.exe'}), \
                    patch.object(self.api, '_resolve_autocad_desktop_executable', return_value='acad.exe'), \
                    patch.object(self.api, '_active_autocad', return_value=fake_app), \
                    patch.object(self.api, '_AUTOCAD_COM_POLL_SECONDS', 0.001), \
                    patch.object(self.api, '_AUTOCAD_COM_SETTLE_SECONDS', 0.0), \
                    patch('main.subprocess.Popen', return_value=proc) as launch:
                self.assertEqual('error', self.api.open_project_cad_files(context, [])['status'])
                self.assertEqual('error', self.api.open_project_cad_files(context, paths + ['old.dwg'])['status'])
                launch.assert_not_called()
                result = self.api.open_project_cad_files(context, paths[1:])
                launch.assert_called_once_with(['acad.exe', paths[1]])
                multi_result = self.api.open_project_cad_files(context, paths)
                # Launches AutoCAD with ONLY the first drawing, then opens the rest via COM.
                launch.assert_called_with(['acad.exe', paths[0]])
                self.assertEqual('success', multi_result['status'])
                self.assertEqual(paths, multi_result['opened'])
                self.assertEqual([paths[1]], fake_docs.opened_order)
                drawings[0].unlink()
                self.assertEqual('error', self.api.open_project_cad_files(context, paths)['status'])
                self.assertEqual(2, launch.call_count)
            self.assertEqual('success', result['status'])
            self.assertEqual(paths[1:], result['opened'])

    def test_open_project_cad_files_waits_for_each_sheet_and_retries_com_busy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            electrical = Path(temp_dir) / 'Electrical'
            electrical.mkdir()
            drawings = [electrical / name for name in ('E01.dwg', 'E02.dwg', 'E03.dwg')]
            for drawing in drawings:
                drawing.touch()
            paths = list(map(str, drawings))
            context = {'projectPath': temp_dir, 'discipline': 'Electrical'}

            class _ComBusyError(Exception):
                hresult = -2147418111  # RPC_E_CALL_REJECTED

            events = []

            class _FakeDoc:
                def __init__(self, full_name, app_ref):
                    self.FullName = full_name
                    self.Name = os.path.basename(full_name)
                    self._app = app_ref

                def Activate(self):
                    events.append(('activate', self.Name))
                    self._app.ActiveDocument = self

                def GetVariable(self, name):
                    if name == 'CMDACTIVE':
                        return self._app.cmdactive
                    return ''

            class _FakeAutoCAD:
                def __init__(self):
                    self.Visible = False
                    self._docs = []
                    self.ActiveDocument = None
                    self.quiescent_checks_remaining = 0
                    self.cmdactive = 0
                    self.pending_doc = None
                    self.open_busy_once = True
                    self.Documents = self._DocsCollection(self)

                class _DocsCollection:
                    def __init__(self, app_ref):
                        self._app = app_ref

                    @property
                    def Count(self):
                        return len(self._app._docs)

                    def __iter__(self):
                        return iter(list(self._app._docs))

                    def Open(self, path):
                        if self._app.open_busy_once and os.path.basename(path) == 'E02.dwg':
                            self._app.open_busy_once = False
                            events.append(('busy_open', os.path.basename(path)))
                            raise _ComBusyError('Call was rejected by callee.')
                        # Verify previous sheet was already confirmed loaded before next Open.
                        events.append(('open_start', os.path.basename(path), len(self._app._docs)))
                        doc = _FakeDoc(path, self._app)
                        # Simulate asynchronous loading: not in Documents & busy for 2 polls.
                        self._app.pending_doc = doc
                        self._app.quiescent_checks_remaining = 2
                        self._app.cmdactive = 1
                        return doc

                def GetAcadState(self):
                    if self.quiescent_checks_remaining > 0:
                        self.quiescent_checks_remaining -= 1
                        if self.quiescent_checks_remaining == 0 and self.pending_doc is not None:
                            self._docs.append(self.pending_doc)
                            self.ActiveDocument = self.pending_doc
                            events.append(('open_done', self.pending_doc.Name))
                            self.pending_doc = None
                            self.cmdactive = 0
                        return MagicMock(IsQuiescent=False)
                    return MagicMock(IsQuiescent=True)

            fake_app = _FakeAutoCAD()
            # E01 is already open; E02 and E03 must be opened sequentially.
            existing_e01 = _FakeDoc(paths[0], fake_app)
            fake_app._docs.append(existing_e01)
            fake_app.ActiveDocument = existing_e01

            connect_attempts = [0]

            def active_side_effect():
                connect_attempts[0] += 1
                if connect_attempts[0] == 1:
                    raise _ComBusyError('Call was rejected by callee.')
                return fake_app

            with patch.object(self.api, '_active_autocad', side_effect=active_side_effect), \
                    patch.object(self.api, '_is_autocad_running', return_value=True), \
                    patch.object(self.api, '_AUTOCAD_COM_POLL_SECONDS', 0.001), \
                    patch.object(self.api, '_AUTOCAD_COM_SETTLE_SECONDS', 0.0), \
                    patch('main.subprocess.Popen') as launch:
                result = self.api.open_project_cad_files(context, paths)

            launch.assert_not_called()
            self.assertEqual('success', result['status'])
            self.assertEqual(paths, result['opened'])
            self.assertEqual([paths[0]], result['activated'])
            self.assertEqual(2, connect_attempts[0])
            # Confirm E02 finished opening ('open_done') BEFORE E03's Open ('open_start') was called.
            self.assertEqual(
                [
                    ('activate', 'E01.dwg'),
                    ('busy_open', 'E02.dwg'),
                    ('open_start', 'E02.dwg', 1),
                    ('open_done', 'E02.dwg'),
                    ('open_start', 'E03.dwg', 2),
                    ('open_done', 'E03.dwg'),
                ],
                events,
            )

    def test_open_project_cad_files_cancels_cleanly_between_sheets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            electrical = Path(temp_dir) / 'Electrical'
            electrical.mkdir()
            drawings = [electrical / name for name in ('E01.dwg', 'E02.dwg', 'E03.dwg')]
            for drawing in drawings:
                drawing.touch()
            paths = list(map(str, drawings))
            context = {'projectPath': temp_dir, 'discipline': 'Electrical'}
            activity_id = 'open-sheets-cancel-test'

            class _FakeDoc:
                def __init__(self, full_name):
                    self.FullName = full_name
                    self.Name = os.path.basename(full_name)

                def GetVariable(self, name):
                    return 0

            opened_docs = []

            class _FakeDocuments:
                @property
                def Count(self):
                    return len(opened_docs)

                def __iter__(self):
                    return iter(list(opened_docs))

                def Open(inner_self, path):
                    doc = _FakeDoc(path)
                    opened_docs.append(doc)
                    # User clicks Cancel right after sheet 1 starts opening.
                    self.api.cancel_activity(activity_id)
                    return doc

            fake_app = MagicMock()
            fake_app.Documents = _FakeDocuments()
            fake_app.GetAcadState.return_value = MagicMock(IsQuiescent=True)

            with patch.object(self.api, '_active_autocad', return_value=fake_app), \
                    patch.object(self.api, '_is_autocad_running', return_value=True), \
                    patch.object(self.api, '_AUTOCAD_COM_POLL_SECONDS', 0.001), \
                    patch.object(self.api, '_AUTOCAD_COM_SETTLE_SECONDS', 0.0):
                result = self.api.open_project_cad_files(context, paths, activity_id=activity_id)

            self.assertEqual('cancelled', result['status'])
            self.assertTrue(result.get('cancelled'))
            # Sheet 2 and Sheet 3 were never opened after cancellation.
            self.assertEqual([paths[0]], [d.FullName for d in opened_docs])

    def test_open_project_cad_files_stops_queue_when_sheet_times_out(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            electrical = Path(temp_dir) / 'Electrical'
            electrical.mkdir()
            drawings = [electrical / name for name in ('E01.dwg', 'E02.dwg')]
            for drawing in drawings:
                drawing.touch()
            paths = list(map(str, drawings))
            context = {'projectPath': temp_dir, 'discipline': 'Electrical'}

            opened_calls = []

            class _StuckDocuments:
                Count = 0

                def __iter__(self):
                    return iter([])

                def Open(self, path):
                    opened_calls.append(path)
                    return MagicMock(FullName=path)

            fake_app = MagicMock()
            fake_app.Documents = _StuckDocuments()
            # Simulate modal dialog keeping AutoCAD non-quiescent.
            fake_app.GetAcadState.return_value = MagicMock(IsQuiescent=False)

            with patch.object(self.api, '_active_autocad', return_value=fake_app), \
                    patch.object(self.api, '_is_autocad_running', return_value=True), \
                    patch.object(self.api, '_AUTOCAD_COM_POLL_SECONDS', 0.005), \
                    patch.object(self.api, '_AUTOCAD_READY_TIMEOUT_SECONDS', 0.02), \
                    patch.object(self.api, '_AUTOCAD_OPEN_TIMEOUT_SECONDS', 0.02):
                result = self.api.open_project_cad_files(context, paths)

            self.assertEqual('error', result['status'])
            self.assertEqual([], result['opened'])
            self.assertEqual(2, len(result['failed']))
            # Should not attempt to open E02 while AutoCAD is stuck.
            self.assertEqual([], opened_calls)

    def test_active_autocad_falls_back_to_versioned_progid(self):
        class _UnavailableError(Exception):
            hresult = -2147221021  # MK_E_UNAVAILABLE

        fake_app = MagicMock()
        tried = []

        def fake_get_active(progid):
            tried.append(progid)
            if progid == 'AutoCAD.Application.25':
                return fake_app
            raise _UnavailableError('Operation unavailable')

        fake_win32com_client = MagicMock(GetActiveObject=MagicMock(side_effect=fake_get_active))
        fake_win32com = MagicMock(client=fake_win32com_client)

        with patch.dict(sys.modules, {'win32com': fake_win32com, 'win32com.client': fake_win32com_client}), \
                patch.object(Api, '_autocad_progids', return_value=['AutoCAD.Application', 'AutoCAD.Application.25']):
            result = Api._active_autocad()

        self.assertIs(fake_app, result)
        self.assertEqual(['AutoCAD.Application', 'AutoCAD.Application.25'], tried)

    @patch.object(Api, '_open_in_running_autocad', return_value=None)
    def test_open_project_cad_files_startfile_hands_off_to_autocad_com(self, running):
        with tempfile.TemporaryDirectory() as temp_dir:
            electrical = Path(temp_dir) / 'Electrical'
            electrical.mkdir()
            drawings = [electrical / name for name in ('E01.dwg', 'E02.dwg')]
            for drawing in drawings:
                drawing.touch()
            paths = list(map(str, drawings))
            context = {'projectPath': temp_dir, 'discipline': 'Electrical'}

            class _FakeDoc:
                def __init__(self, full_name):
                    self.FullName = full_name
                    self.Name = os.path.basename(full_name)

                def GetVariable(self, name):
                    return 0

            class _FakeDocuments:
                def __init__(self, initial):
                    self._docs = list(initial)
                    self.opened_via_com = []

                @property
                def Count(self):
                    return len(self._docs)

                def __iter__(self):
                    return iter(list(self._docs))

                def Open(self, path):
                    self.opened_via_com.append(path)
                    doc = _FakeDoc(path)
                    self._docs.append(doc)
                    return doc

            fake_docs = _FakeDocuments([_FakeDoc(paths[0])])
            fake_app = MagicMock()
            fake_app.Documents = fake_docs
            fake_app.ActiveDocument = fake_docs._docs[0]
            fake_app.GetAcadState.return_value = MagicMock(IsQuiescent=True)

            with patch.object(self.api, 'get_user_settings', return_value={}), \
                    patch.object(self.api, '_is_autocad_running', return_value=True), \
                    patch.object(self.api, '_active_autocad', return_value=fake_app), \
                    patch.object(self.api, '_AUTOCAD_COM_POLL_SECONDS', 0.001), \
                    patch.object(self.api, '_AUTOCAD_COM_SETTLE_SECONDS', 0.0), \
                    patch.object(self.api, '_AUTOCAD_STARTFILE_HANDOFF_SECONDS', 0.2), \
                    patch('main.os.startfile') as startfile:
                result = self.api.open_project_cad_files(context, paths)

            # Only sheet 1 uses os.startfile; sheet 2 hands off to AutoCAD COM sequentially.
            startfile.assert_called_once_with(paths[0])
            self.assertEqual([paths[1]], fake_docs.opened_via_com)
            self.assertEqual('success', result['status'])
            self.assertEqual(paths, result['opened'])

    @patch.object(Api, '_open_in_running_autocad', return_value=None)
    def test_open_project_cad_files_reports_partial_failure(self, running):
        with tempfile.TemporaryDirectory() as temp_dir:
            electrical = Path(temp_dir) / 'Electrical'
            electrical.mkdir()
            for name in ('one.dwg', 'two.dwg'):
                (electrical / name).touch()
            with patch.object(self.api, 'get_user_settings', return_value={}), \
                    patch('main.os.startfile', side_effect=[OSError('No association'), None]):
                result = self.api.open_project_cad_files({'projectPath': str(electrical)},
                    [str(electrical / name) for name in ('one.dwg', 'two.dwg')])
            self.assertEqual('error', result['status'])
            self.assertEqual([str(electrical / 'two.dwg')], result['opened'])
            self.assertEqual(str(electrical / 'one.dwg'), result['failed'][0]['path'])

    def test_open_project_cad_files_requires_project_and_drawings(self):
        with patch('main.os.startfile') as startfile:
            self.assertEqual('error', self.api.open_project_cad_files()['status'])
            with tempfile.TemporaryDirectory() as temp_dir:
                context = {'projectPath': temp_dir, 'discipline': 'Electrical'}
                self.assertEqual('error', self.api.open_project_cad_files(context)['status'])
                (Path(temp_dir) / 'Electrical').mkdir()
                result = self.api.open_project_cad_files(context)
                self.assertIn('No DWG files', result['message'])
            startfile.assert_not_called()

    def test_script_worker_is_non_daemon_and_stops_cleanly(self):
        progress_seen = threading.Event()

        def record_status(_tool_id, message, activity_id=None):
            if message == "ready":
                progress_seen.set()

        command = [
            sys.executable,
            "-u",
            "-c",
            "import time; print('PROGRESS: ready', flush=True); time.sleep(30)",
        ]
        with patch.object(self.api, "_trace_cad_auto_select"), patch.object(
            self.api,
            "_notify_tool_status",
            side_effect=record_status,
        ):
            result = self.api._run_script_with_progress(command, "toolPublishDwgs")
            self.assertEqual("started", result["status"])
            self.assertTrue(progress_seen.wait(10), "CAD worker did not report startup progress")

            with self.api._script_worker_lock:
                workers = list(self.api._script_workers)
            self.assertEqual(1, len(workers))
            self.assertFalse(workers[0].daemon)

            self.assertTrue(self.api.stop_script_workers(timeout=10))

        with self.api._script_worker_lock:
            self.assertEqual(set(), self.api._script_workers)
            self.assertEqual(set(), self.api._script_processes)

    def test_failed_script_reports_and_logs_its_last_output(self):
        command = [
            sys.executable,
            "-c",
            "import sys; print('PROGRESS: starting'); "
            "print('The term Foo is not recognized'); sys.exit(3)",
        ]
        with patch.object(self.api, "_trace_cad_auto_select"), patch.object(
            self.api, "_notify_tool_status"
        ), self.assertLogs(level="WARNING") as logs:
            result = self.api._run_script_with_progress(
                command, "toolPublishDwgs", wait=True)

        self.assertEqual("error", result["status"])
        self.assertEqual(3, result["returnCode"])
        self.assertIn("error code 3", result["message"])
        self.assertIn("The term Foo is not recognized", result["message"])
        self.assertTrue(
            any("The term Foo is not recognized" in line for line in logs.output))

    def test_failed_script_error_includes_autocads_last_line(self):
        command = [
            sys.executable,
            "-c",
            "import sys; print('ACAD_OUTPUT[E1.dwg]: Regenerating model.'); "
            "print('ACAD_OUTPUT[E1.dwg]: Unable to load the plot style table'); "
            "print('PROGRESS: ERROR: E1.dwg - No PDFs were generated from layouts.'); "
            "sys.exit(1)",
        ]
        with patch.object(self.api, "_trace_cad_auto_select"), patch.object(
            self.api, "_notify_tool_status"
        ), self.assertLogs(level="WARNING") as logs:
            result = self.api._run_script_with_progress(
                command, "toolPublishDwgs", wait=True)

        self.assertEqual("error", result["status"])
        self.assertIn("No PDFs were generated", result["message"])
        self.assertIn(
            "AutoCAD's last line: Unable to load the plot style table", result["message"])
        self.assertTrue(any("Regenerating model." in line for line in logs.output))

    def test_resolve_workroom_context_accepts_snake_case_project_path(self):
        with tempfile.TemporaryDirectory(prefix="acies-context-path-") as temp_dir:
            selected_path = str(Path(temp_dir) / "260001 Example")
            result = self.api._resolve_workroom_context(
                {"discipline": ["Electrical"]},
                {
                    "source": "workroom",
                    "project_path": selected_path,
                    "discipline": "Mechanical",
                },
            )

        self.assertEqual("workroom", result["source"])
        self.assertEqual(selected_path, result["project_path"])
        self.assertEqual("Mechanical", result["discipline"])

    def test_default_directory_accepts_snake_case_project_path(self):
        with tempfile.TemporaryDirectory(prefix="acies-default-dir-") as temp_dir:
            result = self.api._resolve_launch_context_default_directory(
                {"source": "manual", "project_path": temp_dir}
            )

        self.assertEqual(str(Path(temp_dir)), result)

    def test_app_cad_picker_writes_valid_dwg_list_for_hidden_script(self):
        with tempfile.TemporaryDirectory(prefix="acies-app-cad-picker-") as temp_dir:
            temp_path = Path(temp_dir)
            first_dwg = temp_path / "E001.dwg"
            second_dwg = temp_path / "E002.DWG"
            ignored_file = temp_path / "notes.txt"
            for path in (first_dwg, second_dwg, ignored_file):
                path.write_text("", encoding="utf-8")

            with patch.object(
                self.api,
                "select_files",
                return_value={
                    "status": "success",
                    "paths": [str(first_dwg), str(ignored_file), str(second_dwg)],
                },
            ) as picker_mock:
                result = self.api._select_cad_files_in_app(temp_dir)

            self.assertEqual("success", result["status"])
            self.assertEqual(2, result["selection"]["count"])
            picker_mock.assert_called_once_with({
                "allow_multiple": True,
                "file_types": ["Drawing Files (*.dwg)", "All Files (*.*)"],
                "default_directory": temp_dir,
            })
            files_list_path = Path(result["selection"]["files_list_path"])
            try:
                self.assertEqual(
                    [str(first_dwg), str(second_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

    def _run_tool(self, case, auto_selection, auto_select_enabled=True):
        captured = []
        with patch.object(self.api, "get_user_settings", return_value=case["settings"]), patch.object(
            self.api,
            "_resolve_workroom_auto_file_selection",
            return_value=auto_selection,
        ), patch.object(
            self.api,
            "_is_workroom_auto_select_enabled",
            return_value=auto_select_enabled,
        ), patch.object(
            self.api,
            "_resolve_workroom_context",
            return_value={
                "source": "workroom",
                "project_path": r"C:\Projects\123456\Sheets",
                "discipline": "Electrical",
                "discipline_source": "launch_context",
            },
        ), patch.object(
            self.api,
            "_run_script_with_progress",
            side_effect=lambda command, tool_id, **kwargs: captured.append((command, tool_id, kwargs)),
        ), patch.object(
            self.api,
            "_select_cad_files_in_app",
            return_value={
                "status": "success",
                "selection": {
                    "files_list_path": AUTO_SELECTED_FILES_LIST,
                    "count": 2,
                    "resolution_mode": "app_file_picker",
                },
            },
        ), patch.object(self.api, "_notify_tool_status") as notify_mock:
            result = getattr(self.api, case["method_name"])({"source": "workroom"})
        return result, captured, notify_mock

    def test_workroom_cad_tools_pass_files_list_path_as_explicit_argv(self):
        auto_selection = {"files_list_path": AUTO_SELECTED_FILES_LIST}

        for case in TOOL_CASES:
            with self.subTest(method=case["method_name"]):
                result, captured, notify_mock = self._run_tool(case, auto_selection)

                self.assertEqual("success", result["status"])
                self.assertEqual("", result["activityId"])
                self.assertEqual(1, len(captured))

                command, tool_id, kwargs = captured[0]
                self.assertEqual(case["tool_id"], tool_id)
                self.assertEqual({"activity_id": None}, kwargs)
                self.assertIsInstance(command, list)
                self.assertGreaterEqual(len(command), 7)
                self.assertEqual("powershell.exe", command[0])
                self.assertEqual("-NoProfile", command[1])
                self.assertEqual("-ExecutionPolicy", command[2])
                self.assertEqual("Bypass", command[3])
                self.assertEqual("-File", command[4])
                self.assertTrue(command[5].endswith(case["script_name"]))

                for expected_arg in case["expected_args"]:
                    self.assertIn(expected_arg, command)

                files_list_index = command.index("-FilesListPath")
                self.assertEqual(AUTO_SELECTED_FILES_LIST, command[files_list_index + 1])
                notify_mock.assert_not_called()

    def test_workflow_blocking_manage_layers_passes_wait_true(self):
        manage_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_manage_layers_script"
        )
        captured = []
        with patch.object(self.api, "get_user_settings", return_value=manage_case["settings"]), \
                patch.object(self.api, "_resolve_workroom_auto_file_selection",
                             return_value={"files_list_path": AUTO_SELECTED_FILES_LIST, "count": 1}), \
                patch.object(
                    self.api,
                    "_run_script_with_progress",
                    side_effect=lambda command, tool_id, **kwargs: captured.append((command, tool_id, kwargs))
                    or {"status": "success"},
                ):
            result = self.api.run_manage_layers_script(
                {"source": "workroom", "workflowBlocking": True}
            )

        self.assertEqual("success", result["status"])
        self.assertEqual(1, len(captured))
        self.assertEqual("toolManageLayers", captured[0][1])
        self.assertTrue(captured[0][2]["wait"])

    def test_workflow_selected_dwg_files_bypass_manual_picker_when_auto_select_disabled(self):
        manage_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_manage_layers_script"
        )
        with tempfile.TemporaryDirectory(prefix="acies-workflow-dwgs-") as temp_dir:
            dwg_path = Path(temp_dir) / "E001.dwg"
            dwg_path.write_text("", encoding="utf-8")
            captured = []
            with patch.object(self.api, "get_user_settings", return_value=manage_case["settings"]), \
                    patch.object(
                        self.api,
                        "_run_script_with_progress",
                        side_effect=lambda command, tool_id, **kwargs: captured.append((command, tool_id, kwargs))
                        or {"status": "success"},
                    ), patch.object(self.api, "_notify_tool_status") as notify_mock:
                result = self.api.run_manage_layers_script({
                    "source": "manual",
                    "cadFilePaths": [str(dwg_path)],
                    "workflowPreselectedDwgFiles": True,
                })

            self.assertEqual("success", result["status"])
            self.assertEqual(1, len(captured))
            command = captured[0][0]
            self.assertIn("-FilesListPath", command)
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual([str(dwg_path)], files_list_path.read_text(encoding="utf-8").splitlines())
            finally:
                files_list_path.unlink(missing_ok=True)
            notify_mock.assert_called_once_with(
                "toolManageLayers",
                "Using auto-selected DWGs (1) via workflow_preselected_files...",
                activity_id=None,
            )

    def test_workroom_cad_tools_use_app_picker_when_auto_selection_is_empty(self):
        for case in TOOL_CASES:
            with self.subTest(method=case["method_name"]):
                result, captured, notify_mock = self._run_tool(case, auto_selection=None)

                self.assertEqual("success", result["status"])
                self.assertEqual("", result["activityId"])
                self.assertEqual(1, len(captured))

                command, tool_id, kwargs = captured[0]
                self.assertEqual(case["tool_id"], tool_id)
                self.assertEqual({"activity_id": None}, kwargs)
                self.assertIsInstance(command, list)
                self.assertIn("-FilesListPath", command)
                self.assertEqual(
                    AUTO_SELECTED_FILES_LIST,
                    command[command.index("-FilesListPath") + 1],
                )

                for expected_arg in case["expected_args"]:
                    self.assertIn(expected_arg, command)

                selection_message = (
                    "Select DWG files to publish..."
                    if case["tool_id"] == "toolPublishDwgs"
                    else "Select DWG files to update..."
                )
                notify_mock.assert_has_calls([
                    call(case["tool_id"], FALLBACK_STATUS_MESSAGE, activity_id=None),
                    call(case["tool_id"], selection_message, activity_id=None),
                    call(
                        case["tool_id"],
                        "Using selected DWGs (2)...",
                        activity_id=None,
                    ),
                ])

    def test_publish_tool_can_disable_pdf_layer_cleanup(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "stripPdfLayers": False,
            },
        }
        case = {**publish_case, "settings": settings}

        result, captured, _ = self._run_tool(
            case,
            auto_selection={"files_list_path": AUTO_SELECTED_FILES_LIST},
        )

        self.assertEqual("success", result["status"])
        self.assertEqual(1, len(captured))
        command = captured[0][0]
        strip_arg_index = command.index("-StripPdfLayers")
        self.assertEqual("0", command[strip_arg_index + 1])

    def test_publish_tool_can_disable_excel_ole_refresh(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "refreshExcelOleLinks": False,
            },
        }
        case = {**publish_case, "settings": settings}

        result, captured, _ = self._run_tool(
            case,
            auto_selection={"files_list_path": AUTO_SELECTED_FILES_LIST},
        )

        self.assertEqual("success", result["status"])
        command = captured[0][0]
        refresh_arg_index = command.index("-RefreshExcelOleLinks")
        self.assertEqual("0", command[refresh_arg_index + 1])

    def test_publish_excel_workbook_reports_newest_discipline_workbook(self):
        with tempfile.TemporaryDirectory(prefix="acies-publish-excel-") as temp_dir:
            project_path = Path(temp_dir)
            electrical = project_path / "Electrical"
            (electrical / "Sheets").mkdir(parents=True)
            dwg = electrical / "Sheets" / "E07.00.dwg"
            dwg.write_text("", encoding="utf-8")
            older = electrical / "Lighting calcs.xlsx"
            newer = electrical / "12345 Panels.xls"
            for path, age in ((older, 7200), (newer, 60)):
                path.write_text("", encoding="utf-8")
                stamp = time.time() - age
                os.utime(path, (stamp, stamp))
            (electrical / "~$12345 Panels.xls").write_text("", encoding="utf-8")
            (project_path / "Mechanical").mkdir()
            settings = {"activeDiscipline": "Electrical", "discipline": ["Electrical"]}

            from_files = self.api.get_publish_excel_workbook({"cadFilePaths": [str(dwg)]})
            with patch.object(self.api, "get_user_settings", return_value=settings):
                from_project = self.api.get_publish_excel_workbook({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                })
                mechanical = self.api.get_publish_excel_workbook({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                    "discipline": "Mechanical",
                })

        for result in (from_files, from_project):
            self.assertEqual("success", result["status"])
            self.assertEqual("12345 Panels.xls", result["name"])
            self.assertTrue(result["openInExcel"])
            self.assertEqual("Electrical", Path(result["folder"]).name)
        self.assertEqual("none", mechanical["status"])

    def test_automatic_project_publish_uses_selected_discipline_and_accepts_detected_size(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "discipline": ["Electrical", "Mechanical", "Plumbing"],
            "activeDiscipline": "Mechanical",
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": True,
                "autoDetectPaperSize": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-auto-publish-") as temp_dir:
            project_path = Path(temp_dir)
            discipline_path = project_path / "Mechanical"
            discipline_path.mkdir()
            first_dwg = discipline_path / "M001.dwg"
            second_dwg = discipline_path / "M002.DWG"
            for dwg_path in (first_dwg, second_dwg):
                dwg_path.write_text("", encoding="utf-8")

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ) as notify_mock:
                result = self.api.run_publish_script({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_not_called()
            self.assertEqual(1, len(captured))
            command = captured[0][0]
            self.assertEqual(
                "1",
                command[command.index("-AutoAcceptDetectedPaperSize") + 1],
            )
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual(
                    [str(first_dwg), str(second_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)
            notify_mock.assert_any_call(
                "toolPublishDwgs",
                "Using auto-selected DWGs (2) via project_discipline_auto_publish...",
                activity_id=None,
            )

    def test_partial_print_plots_only_the_picked_sheets(self):
        # Partial Print preselects sheets, which must win over automatic discipline
        # publish and over the Workroom's cached discipline DWG list.
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "discipline": ["Electrical"],
            "activeDiscipline": "Electrical",
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-partial-print-") as temp_dir:
            project_path = Path(temp_dir) / "Project"
            electrical = project_path / "Electrical"
            electrical.mkdir(parents=True)
            sheets = [electrical / name for name in ("E00.00.dwg", "E01.00.dwg", "E02.00.dwg")]
            elsewhere = Path(temp_dir) / "Other" / "M-1.dwg"
            elsewhere.parent.mkdir()
            for dwg_path in (*sheets, elsewhere):
                dwg_path.write_text("", encoding="utf-8")
            self.api._set_workroom_cad_file_cache_entry(
                str(project_path), "Electrical", str(electrical),
                [str(path) for path in sheets], "workroom_discipline_folder",
            )
            picked = [str(sheets[1]), str(elsewhere)]

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
            ) as picker_mock:
                result = self.api.run_publish_script(
                    {
                        "source": "workroom",
                        "projectPath": str(project_path),
                        "cadFilePaths": picked,
                        "workflowPreselectedDwgFiles": True,
                    },
                    None,
                    {"refreshExcelOleLinks": False},
                )

            self.assertEqual("success", result["status"])
            picker_mock.assert_not_called()
            command = captured[0][0]
            self.assertEqual("0", command[command.index("-RefreshExcelOleLinks") + 1])
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual(
                    picked, files_list_path.read_text(encoding="utf-8").splitlines()
                )
            finally:
                files_list_path.unlink(missing_ok=True)

    def test_publish_print_order_is_saved_and_follows_the_folder(self):
        with tempfile.TemporaryDirectory(prefix="acies-print-order-") as temp_dir, patch.object(
            main_module, "PUBLISH_PRINT_ORDER_FILE", str(Path(temp_dir) / "publish_print_order.json")
        ):
            electrical = Path(temp_dir) / "Project" / "Electrical"
            electrical.mkdir(parents=True)
            for name in ("E0.01.dwg", "E2.01.dwg", "E3.01.dwg", "E4.01.dwg"):
                (electrical / name).write_text("", encoding="utf-8")

            def listed():
                result = self.api.get_publish_print_list(None, str(electrical))
                self.assertEqual("success", result["status"])
                return [file["name"] for file in result["files"]]

            # With nothing saved the sheets list alphabetically.
            self.assertEqual(["E0.01.dwg", "E2.01.dwg", "E3.01.dwg", "E4.01.dwg"], listed())
            saved = self.api.save_publish_print_order(
                str(electrical), ["e4.01.DWG", "E0.01.dwg", "E3.01.dwg", "E2.01.dwg", "gone.dwg"])
            self.assertEqual("success", saved["status"])
            # Names keep the folder's spelling, and names that are not in the folder drop out.
            self.assertEqual(["E4.01.dwg", "E0.01.dwg", "E3.01.dwg", "E2.01.dwg"], saved["order"])
            self.assertEqual(["E4.01.dwg", "E0.01.dwg", "E3.01.dwg", "E2.01.dwg"], listed())
            with patch.object(self.api, "get_workroom_cad_files", return_value={}):
                manual_list = self.api.get_publish_print_list({
                    "source": "manual", "cadFilePaths": [str(electrical / "E2.01.dwg")],
                })
            self.assertEqual(saved["order"], [sheet["name"] for sheet in manual_list["files"]])

            # A new sheet goes after the sheet it sorts after; a deleted sheet drops out.
            (electrical / "E2.02.dwg").write_text("", encoding="utf-8")
            (electrical / "A0.00.dwg").write_text("", encoding="utf-8")
            (electrical / "E3.01.dwg").unlink()
            self.assertEqual(
                ["A0.00.dwg", "E4.01.dwg", "E0.01.dwg", "E2.01.dwg", "E2.02.dwg"], listed())

    def test_publish_without_the_dialog_plots_in_the_saved_print_order(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "discipline": ["Electrical"],
            "activeDiscipline": "Electrical",
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-print-order-run-") as temp_dir, patch.object(
            main_module, "PUBLISH_PRINT_ORDER_FILE", str(Path(temp_dir) / "publish_print_order.json")
        ):
            project_path = Path(temp_dir) / "Project"
            electrical = project_path / "Electrical"
            electrical.mkdir(parents=True)
            for name in ("E1.dwg", "E2.dwg", "E3.dwg"):
                (electrical / name).write_text("", encoding="utf-8")
            # Use the on-disk format written by the original ordered Publish dialog.
            order = ["E3.dwg", "E1.dwg", "E2.dwg"]
            order_file = Path(main_module.PUBLISH_PRINT_ORDER_FILE)
            order_file.write_text(json.dumps({
                "version": 1,
                "folders": {os.path.normcase(str(electrical)): {
                    "path": str(electrical), "order": order, "updatedAt": "2026-11-18T08:16:42",
                }},
            }), encoding="utf-8")
            original = order_file.read_bytes()
            print_list = self.api.get_publish_print_list(None, str(electrical))
            self.assertEqual(order, [sheet["name"] for sheet in print_list["files"]])

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(command),
            ):
                result = self.api.run_publish_script(
                    {"source": "projects-tab", "projectPath": str(project_path)})

            self.assertEqual("success", result["status"])
            command = captured[0]
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual(
                    [str(electrical / name) for name in order],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
                self.assertEqual(original, order_file.read_bytes())
            finally:
                files_list_path.unlink(missing_ok=True)

    def test_print_list_sheets_keep_automatic_publish_paper_size(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-print-list-") as temp_dir:
            sheets = [Path(temp_dir) / name for name in ("E2.dwg", "E1.dwg")]
            for sheet in sheets:
                sheet.write_text("", encoding="utf-8")
            for print_list, expected in ((True, "1"), (False, "0")):
                captured = []
                context = {
                    "source": "workroom",
                    "projectPath": temp_dir,
                    "cadFilePaths": [str(sheet) for sheet in sheets],
                    "workflowPreselectedDwgFiles": True,
                }
                if print_list:
                    context["publishPrintList"] = True
                with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                    self.api,
                    "_run_script_with_progress",
                    side_effect=lambda command, tool_id, **kwargs: captured.append(command),
                ):
                    self.api.run_publish_script(context)
                command = captured[0]
                self.assertEqual(expected, command[command.index("-AutoAcceptDetectedPaperSize") + 1])
                files_list_path = Path(command[command.index("-FilesListPath") + 1])
                try:
                    # The listed order is kept, not re-sorted.
                    self.assertEqual(
                        [str(sheet) for sheet in sheets],
                        files_list_path.read_text(encoding="utf-8").splitlines(),
                    )
                finally:
                    files_list_path.unlink(missing_ok=True)

    def test_automatic_project_publish_missing_selected_discipline_notifies_and_prompts(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "discipline": ["Electrical", "Mechanical", "Plumbing"],
            "activeDiscipline": "Plumbing",
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": True,
                "autoDetectPaperSize": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-auto-publish-missing-") as temp_dir:
            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
                return_value={
                    "status": "success",
                    "selection": {
                        "files_list_path": AUTO_SELECTED_FILES_LIST,
                        "count": 1,
                        "resolution_mode": "app_file_picker",
                    },
                },
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ) as notify_mock:
                result = self.api.run_publish_script({
                    "source": "projects-tab",
                    "projectPath": temp_dir,
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_called_once_with(str(Path(temp_dir)))
            command = captured[0][0]
            self.assertEqual(
                "0",
                command[command.index("-AutoAcceptDetectedPaperSize") + 1],
            )
            fallback_messages = [
                args[1]
                for args, _kwargs in notify_mock.call_args_list
                if len(args) > 1
            ]
            self.assertTrue(any(
                "could not find the Plumbing folder" in message
                and "Select the DWG files manually" in message
                for message in fallback_messages
            ))

    def test_projects_tab_publish_auto_selects_discipline_dwgs_with_default_settings(self):
        settings = {
            **main_module.build_default_user_settings(),
            "autocadPath": AUTOCAD_CORE_PATH,
            "discipline": ["Mechanical"],
            "activeDiscipline": "Mechanical",
        }
        with tempfile.TemporaryDirectory(prefix="acies-default-publish-") as temp_dir:
            project_path = Path(temp_dir)
            discipline_path = project_path / "Mechanical"
            discipline_path.mkdir()
            dwg_path = discipline_path / "M-1.dwg"
            dwg_path.write_text("", encoding="utf-8")

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ):
                result = self.api.run_publish_script({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                    "discipline": "Mechanical",
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_not_called()
            self.assertEqual(1, len(captured))
            command = captured[0][0]
            self.assertEqual(
                "1",
                command[command.index("-AutoAcceptDetectedPaperSize") + 1],
            )
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual(
                    [str(dwg_path)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

    def test_projects_tab_workroom_auto_select_finds_discipline_dwgs_when_auto_publish_off(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "discipline": ["Electrical", "Plumbing"],
            "activeDiscipline": "Plumbing",
            "workroomAutoSelectCadFiles": True,
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": False,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-projects-tab-auto-") as temp_dir:
            project_path = Path(temp_dir)
            discipline_path = project_path / "Plumbing"
            discipline_path.mkdir()
            dwg_path = discipline_path / "P-1.dwg"
            dwg_path.write_text("", encoding="utf-8")

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ):
                result = self.api.run_publish_script({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                    "discipline": "Plumbing",
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_not_called()
            self.assertEqual(1, len(captured))
            command = captured[0][0]
            self.assertEqual(
                "0",
                command[command.index("-AutoAcceptDetectedPaperSize") + 1],
            )
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual(
                    [str(dwg_path)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

    def test_projects_tab_publish_prompts_manually_when_both_auto_settings_off(self):
        publish_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_publish_script"
        )
        settings = {
            **publish_case["settings"],
            "discipline": ["Electrical"],
            "activeDiscipline": "Electrical",
            "workroomAutoSelectCadFiles": False,
            "publishDwgOptions": {
                **publish_case["settings"]["publishDwgOptions"],
                "automateProjectDisciplinePublish": False,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-projects-tab-manual-") as temp_dir:
            project_path = Path(temp_dir)
            discipline_path = project_path / "Electrical"
            discipline_path.mkdir()
            (discipline_path / "E01.00.dwg").write_text("", encoding="utf-8")

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
                return_value={
                    "status": "success",
                    "selection": {
                        "files_list_path": AUTO_SELECTED_FILES_LIST,
                        "count": 1,
                        "resolution_mode": "app_file_picker",
                    },
                },
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ):
                result = self.api.run_publish_script({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                    "discipline": "Electrical",
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_called_once_with(str(project_path))
            self.assertEqual(1, len(captured))

    def test_automatic_project_manage_layers_uses_active_discipline_dwgs(self):
        manage_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_manage_layers_script"
        )
        settings = {
            **manage_case["settings"],
            "discipline": ["Electrical", "Mechanical", "Plumbing"],
            "activeDiscipline": "Plumbing",
            "manageLayersOptions": {
                **manage_case["settings"]["manageLayersOptions"],
                "autoSelectProjectDisciplineDwgs": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-auto-manage-layers-") as temp_dir:
            project_path = Path(temp_dir)
            discipline_path = project_path / "Plumbing"
            discipline_path.mkdir()
            first_dwg = discipline_path / "P001.dwg"
            second_dwg = discipline_path / "P002.DWG"
            for dwg_path in (first_dwg, second_dwg):
                dwg_path.write_text("", encoding="utf-8")

            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ) as notify_mock:
                result = self.api.run_manage_layers_script({
                    "source": "projects-tab",
                    "projectPath": str(project_path),
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_not_called()
            self.assertEqual(1, len(captured))
            command = captured[0][0]
            files_list_path = Path(command[command.index("-FilesListPath") + 1])
            try:
                self.assertEqual(
                    [str(first_dwg), str(second_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)
            notify_mock.assert_any_call(
                "toolManageLayers",
                "Using auto-selected DWGs (2) via project_discipline_auto_manage_layers...",
                activity_id=None,
            )

    def test_automatic_project_manage_layers_missing_folder_prompts_for_files(self):
        manage_case = next(
            case for case in TOOL_CASES if case["method_name"] == "run_manage_layers_script"
        )
        settings = {
            **manage_case["settings"],
            "activeDiscipline": "Mechanical",
            "manageLayersOptions": {
                **manage_case["settings"]["manageLayersOptions"],
                "autoSelectProjectDisciplineDwgs": True,
            },
        }
        with tempfile.TemporaryDirectory(prefix="acies-auto-manage-layers-missing-") as temp_dir:
            captured = []
            with patch.object(self.api, "get_user_settings", return_value=settings), patch.object(
                self.api,
                "_run_script_with_progress",
                side_effect=lambda command, tool_id, **kwargs: captured.append(
                    (command, tool_id, kwargs)
                ),
            ), patch.object(
                self.api,
                "_select_cad_files_in_app",
                return_value={
                    "status": "success",
                    "selection": {
                        "files_list_path": AUTO_SELECTED_FILES_LIST,
                        "count": 1,
                        "resolution_mode": "app_file_picker",
                    },
                },
            ) as picker_mock, patch.object(
                self.api,
                "_notify_tool_status",
            ) as notify_mock:
                result = self.api.run_manage_layers_script({
                    "source": "projects-tab",
                    "projectPath": temp_dir,
                })

            self.assertEqual("success", result["status"])
            picker_mock.assert_called_once_with(str(Path(temp_dir)))
            self.assertEqual(1, len(captured))
            fallback_messages = [
                args[1]
                for args, _kwargs in notify_mock.call_args_list
                if len(args) > 1
            ]
            self.assertTrue(any(
                "could not find the Mechanical folder" in message
                and "Select the DWG files manually" in message
                for message in fallback_messages
            ))

    def test_automatic_project_publish_prefers_workroom_discipline_context(self):
        with tempfile.TemporaryDirectory(prefix="acies-auto-publish-workroom-") as temp_dir:
            discipline_path = Path(temp_dir) / "Plumbing"
            discipline_path.mkdir()
            dwg_path = discipline_path / "P001.dwg"
            dwg_path.write_text("", encoding="utf-8")

            result = self.api._resolve_project_discipline_publish_selection(
                {
                    "discipline": ["Electrical", "Mechanical", "Plumbing"],
                    "activeDiscipline": "Mechanical",
                },
                {
                    "source": "workroom",
                    "projectPath": temp_dir,
                    "discipline": "Plumbing",
                },
            )

            self.assertEqual("success", result["status"])
            self.assertEqual("Plumbing", result["discipline"])
            self.assertEqual("Plumbing", result["selection"]["discipline"])
            self.assertEqual(
                "project_discipline_auto_publish",
                result["selection"]["resolution_mode"],
            )
            files_list_path = Path(result["selection"]["files_list_path"])
            try:
                self.assertEqual(
                    [str(dwg_path)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

    def test_projects_tab_cad_tools_use_app_picker_with_project_directory(self):
        default_directory = r"C:\Projects\260243 BofA - Eastport Plaza"

        for case in TOOL_CASES:
            with self.subTest(method=case["method_name"]):
                captured = []
                with patch.object(self.api, "get_user_settings", return_value=case["settings"]), patch.object(
                    self.api,
                    "_resolve_workroom_auto_file_selection",
                    return_value=None,
                ), patch.object(
                    self.api,
                    "_is_workroom_auto_select_enabled",
                    return_value=False,
                ), patch.object(
                    self.api,
                    "_resolve_launch_context_default_directory",
                    return_value=default_directory,
                ), patch.object(
                    self.api,
                    "_run_script_with_progress",
                    side_effect=lambda command, tool_id, **kwargs: captured.append((command, tool_id, kwargs)),
                ), patch.object(
                    self.api,
                    "_select_cad_files_in_app",
                    return_value={
                        "status": "success",
                        "selection": {
                            "files_list_path": AUTO_SELECTED_FILES_LIST,
                            "count": 1,
                            "resolution_mode": "app_file_picker",
                        },
                    },
                ) as picker_mock, patch.object(
                    self.api,
                    "_notify_tool_status",
                ):
                    result = getattr(self.api, case["method_name"])(
                        {"source": "projects-tab", "projectPath": default_directory}
                    )

                self.assertEqual("success", result["status"])
                self.assertEqual("", result["activityId"])
                self.assertEqual(1, len(captured))

                command, tool_id, kwargs = captured[0]
                self.assertEqual(case["tool_id"], tool_id)
                self.assertEqual({"activity_id": None}, kwargs)
                self.assertIsInstance(command, list)
                self.assertIn("-FilesListPath", command)
                self.assertEqual(
                    AUTO_SELECTED_FILES_LIST,
                    command[command.index("-FilesListPath") + 1],
                )
                self.assertNotIn("-DefaultDirectory", command)
                picker_mock.assert_called_once_with(default_directory)

                for expected_arg in case["expected_args"]:
                    self.assertIn(expected_arg, command)

    def test_resolve_workroom_auto_file_selection_prefers_explicit_launch_context_paths(self):
        with tempfile.TemporaryDirectory(prefix="acies-workroom-cad-") as temp_dir:
            temp_path = Path(temp_dir)
            first_dwg = temp_path / "first.dwg"
            second_dwg = temp_path / "second.dwg"
            invalid_txt = temp_path / "ignore.txt"
            missing_dwg = temp_path / "missing.dwg"
            first_dwg.write_text("", encoding="utf-8")
            second_dwg.write_text("", encoding="utf-8")
            invalid_txt.write_text("", encoding="utf-8")

            launch_context = {
                "source": "workroom",
                "cadFilePaths": [
                    str(first_dwg),
                    "",
                    str(invalid_txt),
                    str(second_dwg),
                    str(first_dwg),
                    str(missing_dwg),
                ],
            }

            with patch.object(
                self.api,
                "_is_workroom_auto_select_enabled",
                return_value=True,
            ), patch.object(
                self.api,
                "_resolve_workroom_context",
                return_value={
                    "source": "workroom",
                    "project_path": r"C:\Projects\123456",
                    "discipline": "Electrical",
                    "discipline_source": "launch_context",
                },
            ), patch.object(
                self.api,
                "_resolve_workroom_discipline_folder",
            ) as resolve_folder_mock, patch.object(
                self.api,
                "_list_base_level_dwgs",
            ) as list_dwgs_mock:
                result = self.api._resolve_workroom_auto_file_selection(
                    {},
                    launch_context,
                    "run_publish_script",
                )

            self.assertIsNotNone(result)
            self.assertEqual("launch_context_explicit_files", result["resolution_mode"])
            self.assertEqual(2, result["count"])
            self.assertEqual(str(temp_path), result["folder_path"])
            self.assertEqual(r"C:\Projects\123456", result["project_path"])
            self.assertEqual("Electrical", result["discipline"])

            files_list_path = Path(result["files_list_path"])
            try:
                self.assertTrue(files_list_path.exists())
                self.assertEqual(
                    [str(first_dwg), str(second_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

            resolve_folder_mock.assert_not_called()
            list_dwgs_mock.assert_not_called()

    def test_get_workroom_cad_files_caches_detected_dwg_paths(self):
        with tempfile.TemporaryDirectory(prefix="acies-workroom-cad-") as temp_dir:
            temp_path = Path(temp_dir)
            first_dwg = temp_path / "first.dwg"
            second_dwg = temp_path / "second.dwg"
            first_dwg.write_text("", encoding="utf-8")
            second_dwg.write_text("", encoding="utf-8")

            with patch.object(
                self.api,
                "get_user_settings",
                return_value={},
            ), patch.object(
                self.api,
                "_resolve_workroom_context",
                return_value={
                    "source": "workroom",
                    "project_path": r"C:\Projects\777777",
                    "discipline": "Electrical",
                    "discipline_source": "launch_context",
                },
            ), patch.object(
                self.api,
                "_resolve_workroom_discipline_folder",
                return_value={
                    "resolved_folder": str(temp_path),
                    "mode": "project_path_child_folder",
                    "discipline": "Electrical",
                    "candidates": [str(temp_path)],
                },
            ), patch.object(
                self.api,
                "_list_base_level_dwgs",
                return_value=[str(first_dwg), str(second_dwg)],
            ):
                result = self.api.get_workroom_cad_files({"source": "workroom"})

            self.assertEqual("success", result["status"])
            self.assertEqual(2, len(result["files"]))

            cache_entry = self.api._get_workroom_cad_file_cache_entry(
                r"C:\Projects\777777",
                "Electrical",
            )
            self.assertIsNotNone(cache_entry)
            self.assertEqual(r"C:\Projects\777777", cache_entry["project_path"])
            self.assertEqual("Electrical", cache_entry["discipline"])
            self.assertEqual(str(temp_path), cache_entry["folder_path"])
            self.assertEqual("project_path_child_folder", cache_entry["resolution_mode"])
            self.assertEqual(
                [str(first_dwg), str(second_dwg)],
                cache_entry["files"],
            )

    def test_resolve_workroom_auto_file_selection_prefers_cached_detection_over_explicit_paths(self):
        with tempfile.TemporaryDirectory(prefix="acies-workroom-cad-") as temp_dir:
            temp_path = Path(temp_dir)
            cached_dwg = temp_path / "cached.dwg"
            explicit_dwg = temp_path / "explicit.dwg"
            cached_dwg.write_text("", encoding="utf-8")
            explicit_dwg.write_text("", encoding="utf-8")
            self.api._set_workroom_cad_file_cache_entry(
                r"C:\Projects\123456",
                "Electrical",
                str(temp_path),
                [str(cached_dwg)],
                "project_path_child_folder",
            )

            launch_context = {
                "source": "workroom",
                "cadFilePaths": [str(explicit_dwg)],
            }

            with patch.object(
                self.api,
                "_is_workroom_auto_select_enabled",
                return_value=True,
            ), patch.object(
                self.api,
                "_resolve_workroom_context",
                return_value={
                    "source": "workroom",
                    "project_path": r"C:\Projects\123456",
                    "discipline": "Electrical",
                    "discipline_source": "launch_context",
                },
            ), patch.object(
                self.api,
                "_resolve_workroom_discipline_folder",
            ) as resolve_folder_mock, patch.object(
                self.api,
                "_list_base_level_dwgs",
            ) as list_dwgs_mock:
                result = self.api._resolve_workroom_auto_file_selection(
                    {},
                    launch_context,
                    "run_publish_script",
                )

            self.assertIsNotNone(result)
            self.assertEqual("workroom_cached_detection", result["resolution_mode"])
            self.assertEqual(1, result["count"])
            self.assertEqual(str(temp_path), result["folder_path"])
            self.assertEqual(r"C:\Projects\123456", result["project_path"])
            self.assertEqual("Electrical", result["discipline"])

            files_list_path = Path(result["files_list_path"])
            try:
                self.assertTrue(files_list_path.exists())
                self.assertEqual(
                    [str(cached_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

            resolve_folder_mock.assert_not_called()
            list_dwgs_mock.assert_not_called()

    def test_workflow_preselected_files_override_cached_detection(self):
        with tempfile.TemporaryDirectory(prefix="acies-workflow-cache-") as temp_dir:
            temp_path = Path(temp_dir)
            cached_dwg = temp_path / "cached.dwg"
            explicit_dwg = temp_path / "explicit.dwg"
            cached_dwg.write_text("", encoding="utf-8")
            explicit_dwg.write_text("", encoding="utf-8")
            self.api._set_workroom_cad_file_cache_entry(
                r"C:\Projects\123456",
                "Electrical",
                str(temp_path),
                [str(cached_dwg)],
                "project_path_child_folder",
            )

            result = self.api._resolve_workroom_auto_file_selection(
                {"workroomAutoSelectCadFiles": True},
                {
                    "source": "workroom",
                    "projectPath": r"C:\Projects\123456",
                    "discipline": "Electrical",
                    "cadFilePaths": [str(explicit_dwg)],
                    "workflowPreselectedDwgFiles": True,
                },
                "run_manage_layers_script",
            )

            self.assertIsNotNone(result)
            self.assertEqual("workflow_preselected_files", result["resolution_mode"])
            self.assertEqual(1, result["count"])
            files_list_path = Path(result["files_list_path"])
            try:
                self.assertEqual([str(explicit_dwg)], files_list_path.read_text(encoding="utf-8").splitlines())
            finally:
                files_list_path.unlink(missing_ok=True)

    def test_invalid_workflow_preselected_files_do_not_fall_back_to_cache(self):
        with tempfile.TemporaryDirectory(prefix="acies-workflow-cache-invalid-") as temp_dir:
            temp_path = Path(temp_dir)
            cached_dwg = temp_path / "cached.dwg"
            cached_dwg.write_text("", encoding="utf-8")
            self.api._set_workroom_cad_file_cache_entry(
                r"C:\Projects\123456",
                "Electrical",
                str(temp_path),
                [str(cached_dwg)],
                "project_path_child_folder",
            )

            result = self.api._resolve_workroom_auto_file_selection(
                {"workroomAutoSelectCadFiles": True},
                {
                    "source": "workroom",
                    "projectPath": r"C:\Projects\123456",
                    "discipline": "Electrical",
                    "cadFilePaths": [str(temp_path / "missing.dwg")],
                    "workflowPreselectedDwgFiles": True,
                },
                "run_manage_layers_script",
            )

        self.assertIsNone(result)

    def test_resolve_workroom_auto_file_selection_falls_back_to_explicit_paths_when_cached_detection_is_stale(self):
        with tempfile.TemporaryDirectory(prefix="acies-workroom-cad-") as temp_dir:
            temp_path = Path(temp_dir)
            stale_dwg = temp_path / "stale.dwg"
            explicit_dwg = temp_path / "explicit.dwg"
            explicit_dwg.write_text("", encoding="utf-8")
            self.api._set_workroom_cad_file_cache_entry(
                r"C:\Projects\222222",
                "Mechanical",
                str(temp_path),
                [str(stale_dwg)],
                "project_path_child_folder",
            )

            launch_context = {
                "source": "workroom",
                "cadFilePaths": [str(explicit_dwg)],
            }

            with patch.object(
                self.api,
                "_is_workroom_auto_select_enabled",
                return_value=True,
            ), patch.object(
                self.api,
                "_resolve_workroom_context",
                return_value={
                    "source": "workroom",
                    "project_path": r"C:\Projects\222222",
                    "discipline": "Mechanical",
                    "discipline_source": "launch_context",
                },
            ), patch.object(
                self.api,
                "_resolve_workroom_discipline_folder",
            ) as resolve_folder_mock, patch.object(
                self.api,
                "_list_base_level_dwgs",
            ) as list_dwgs_mock:
                result = self.api._resolve_workroom_auto_file_selection(
                    {},
                    launch_context,
                    "run_publish_script",
                )

            self.assertIsNotNone(result)
            self.assertEqual("launch_context_explicit_files", result["resolution_mode"])
            self.assertEqual(1, result["count"])
            self.assertEqual(str(temp_path), result["folder_path"])
            self.assertEqual(r"C:\Projects\222222", result["project_path"])
            self.assertEqual("Mechanical", result["discipline"])

            files_list_path = Path(result["files_list_path"])
            try:
                self.assertTrue(files_list_path.exists())
                self.assertEqual(
                    [str(explicit_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

            resolve_folder_mock.assert_not_called()
            list_dwgs_mock.assert_not_called()

    def test_resolve_workroom_auto_file_selection_falls_back_to_folder_scan_when_explicit_paths_invalid(self):
        with tempfile.TemporaryDirectory(prefix="acies-workroom-cad-") as temp_dir:
            temp_path = Path(temp_dir)
            invalid_txt = temp_path / "ignore.txt"
            fallback_dwg = temp_path / "fallback.dwg"
            invalid_txt.write_text("", encoding="utf-8")
            fallback_dwg.write_text("", encoding="utf-8")

            launch_context = {
                "source": "workroom",
                "cadFilePaths": [str(invalid_txt), str(temp_path / "missing.dwg"), ""],
            }

            with patch.object(
                self.api,
                "_is_workroom_auto_select_enabled",
                return_value=True,
            ), patch.object(
                self.api,
                "_resolve_workroom_context",
                return_value={
                    "source": "workroom",
                    "project_path": r"C:\Projects\654321",
                    "discipline": "Mechanical",
                    "discipline_source": "launch_context",
                },
            ), patch.object(
                self.api,
                "_resolve_workroom_discipline_folder",
                return_value={
                    "resolved_folder": str(temp_path),
                    "mode": "project_path_child_folder",
                    "discipline": "Mechanical",
                    "candidates": [str(temp_path)],
                },
            ) as resolve_folder_mock, patch.object(
                self.api,
                "_list_base_level_dwgs",
                return_value=[str(fallback_dwg)],
            ) as list_dwgs_mock:
                result = self.api._resolve_workroom_auto_file_selection(
                    {},
                    launch_context,
                    "run_publish_script",
                )

            self.assertIsNotNone(result)
            self.assertEqual("project_path_child_folder", result["resolution_mode"])
            self.assertEqual(1, result["count"])
            self.assertEqual(str(temp_path), result["folder_path"])
            self.assertEqual(r"C:\Projects\654321", result["project_path"])
            self.assertEqual("Mechanical", result["discipline"])

            files_list_path = Path(result["files_list_path"])
            try:
                self.assertTrue(files_list_path.exists())
                self.assertEqual(
                    [str(fallback_dwg)],
                    files_list_path.read_text(encoding="utf-8").splitlines(),
                )
            finally:
                files_list_path.unlink(missing_ok=True)

            resolve_folder_mock.assert_called_once_with(r"C:\Projects\654321", "Mechanical")
            list_dwgs_mock.assert_called_once_with(str(temp_path))


class BundleStatusVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)
        self.api.github_repo = "jacobhusband/ElectricalCommands"
        self.api.release_tag = None

    def test_get_bundle_statuses_hides_get_attributes_bundle(self):
        with tempfile.TemporaryDirectory(prefix="acies-bundle-statuses-") as temp_dir:
            plugins_dir = Path(temp_dir)
            (plugins_dir / "ElectricalCommands.CleanCADCommands.bundle").mkdir()
            (plugins_dir / "ElectricalCommands.GetAttributesCommands.bundle").mkdir()
            self.api.app_plugins_folder = str(plugins_dir)

            release_info = {
                "tag": "v1.2.3",
                "assets": [
                    {
                        "name": "ElectricalCommands.CleanCADCommands-v1.2.3.zip",
                        "browser_download_url": "https://example.com/clean.zip",
                    },
                    {
                        "name": "ElectricalCommands.GetAttributesCommands-v1.2.3.zip",
                        "browser_download_url": "https://example.com/getattributes.zip",
                    },
                ],
                "release_notes": "",
                "html_url": "",
            }

            with patch.object(
                self.api,
                "_fetch_latest_bundle_release",
                return_value=release_info,
            ):
                result = self.api.get_bundle_statuses()

        self.assertEqual("success", result["status"])
        bundle_names = [item["bundle_name"] for item in result["data"]]
        self.assertIn("ElectricalCommands.CleanCADCommands.bundle", bundle_names)
        self.assertNotIn("ElectricalCommands.GetAttributesCommands.bundle", bundle_names)

    def test_install_single_bundle_returns_bundle_folder_metadata(self):
        with tempfile.TemporaryDirectory(prefix="acies-install-bundle-") as temp_dir:
            plugins_dir = Path(temp_dir)
            self.api.app_plugins_folder = str(plugins_dir)
            self.api._is_autocad_running = lambda: False
            self.api.release_tag = "v1.2.3"

            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as bundle_zip:
                bundle_zip.writestr("PackageContents.xml", "<ApplicationPackage />")

            class FakeResponse:
                def __init__(self, content):
                    self.content = content

                def raise_for_status(self):
                    return None

            asset = {
                "name": "ElectricalCommands.CleanCADCommands-v1.2.3.zip",
                "browser_download_url": "https://example.com/clean.zip",
            }

            with patch("main.requests.get", return_value=FakeResponse(archive_bytes.getvalue())):
                result = self.api.install_single_bundle(asset)

            expected_bundle = plugins_dir / "ElectricalCommands.CleanCADCommands.bundle"
            self.assertEqual("success", result["status"])
            self.assertEqual(str(expected_bundle), result["bundlePath"])
            self.assertEqual(str(plugins_dir), result["pluginsFolderPath"])
            self.assertTrue((expected_bundle / "version.txt").exists())

    def test_uninstall_bundle_returns_plugins_folder_metadata(self):
        with tempfile.TemporaryDirectory(prefix="acies-uninstall-bundle-") as temp_dir:
            plugins_dir = Path(temp_dir)
            bundle_dir = plugins_dir / "ElectricalCommands.CleanCADCommands.bundle"
            bundle_dir.mkdir(parents=True)
            self.api.app_plugins_folder = str(plugins_dir)
            self.api._is_autocad_running = lambda: False

            result = self.api.uninstall_bundle("ElectricalCommands.CleanCADCommands.bundle")

            self.assertEqual("success", result["status"])
            self.assertEqual(str(plugins_dir), result["pluginsFolderPath"])
            self.assertFalse(bundle_dir.exists())


if __name__ == "__main__":
    unittest.main()
