"""The AI Assistant pop-out window: chats travel between windows as snapshots.

pywebview is replaced by fakes, so no real window opens.
"""

import json
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import main as main_module
from main import Api


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        for handler in list(self.handlers):
            handler()


class FakeEvents:
    def __init__(self):
        self.closed = FakeEvent()
        self.closing = FakeEvent()


class FakeWindow:
    def __init__(self, title="", url=""):
        self.title = title
        self.url = url
        self.events = FakeEvents()
        self.scripts = []
        self.on_top = False
        self.restored = 0
        self.destroyed = False

    def run_js(self, script):
        self.scripts.append(script)

    def restore(self):
        self.restored += 1

    def show(self):
        pass

    def destroy(self):
        self.destroyed = True
        self.events.closed.fire()


class AiAssistantPopoutBridgeTests(unittest.TestCase):
    def setUp(self):
        self.api = Api.__new__(Api)  # the bridge needs none of Api's setup
        self.main_window = FakeWindow("main")
        self.windows = [self.main_window]
        self.created = []

        def fake_create_window(title, url, **kwargs):
            win = FakeWindow(title, url)
            win.kwargs = kwargs
            self.created.append(win)
            self.windows.append(win)
            return win

        patcher_windows = patch.object(main_module.webview, "windows", self.windows)
        patcher_create = patch.object(main_module.webview, "create_window", side_effect=fake_create_window)
        patcher_windows.start()
        patcher_create.start()
        self.addCleanup(patcher_windows.stop)
        self.addCleanup(patcher_create.stop)

    def snapshot(self, title):
        return {"version": 1, "chats": [{"id": "chat_1", "title": title, "messages": []}], "activeChatId": "chat_1"}

    def test_open_hands_over_the_snapshot_once_and_reuses_the_window(self):
        res = self.api.ai_assistant_popout_open(self.snapshot("first"), {"width": 600, "height": 700})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(self.created), 1)
        popout = self.created[0]
        self.assertTrue(popout.url.endswith("ai_assistant_popout.html"))
        self.assertIs(popout.kwargs["js_api"], self.api)
        self.assertEqual((popout.kwargs["width"], popout.kwargs["height"]), (600, 700))

        taken = self.api.ai_assistant_popout_take_state()["snapshot"]
        self.assertEqual(taken["chats"][0]["title"], "first")
        self.assertIsNone(self.api.ai_assistant_popout_take_state()["snapshot"])

        again = self.api.ai_assistant_popout_open(self.snapshot("ignored"))
        self.assertTrue(again["reused"])
        self.assertEqual(len(self.created), 1)
        self.assertGreaterEqual(popout.restored, 1)

    def test_bad_geometry_falls_back_to_defaults(self):
        self.api.ai_assistant_popout_open(self.snapshot("x"), {"width": "huge", "height": 5, "x": None})
        kwargs = self.created[0].kwargs
        self.assertEqual((kwargs["width"], kwargs["height"]), (560, 820))
        self.assertIsNone(kwargs["x"])

    def test_dictation_only_launches_from_the_foreground_assistant_window(self):
        self.api.ai_assistant_popout_open(self.snapshot("pop out"))
        popout = self.created[0]
        for handle, window in enumerate((self.main_window, popout), start=1):
            window.native = SimpleNamespace(
                Handle=SimpleNamespace(ToInt64=Mock(return_value=handle)),
                InvokeRequired=True,
                Invoke=Mock(side_effect=lambda action: action()),
            )
        foreground = Mock(return_value=1)
        key_state = Mock(return_value=0)
        modules = {
            "System": SimpleNamespace(Action=lambda action: action),
            "win32api": SimpleNamespace(GetAsyncKeyState=key_state),
            "win32gui": SimpleNamespace(GetForegroundWindow=foreground),
            "win32con": SimpleNamespace(VK_SHIFT=16, VK_CONTROL=17, VK_MENU=18, VK_LWIN=91, VK_RWIN=92),
        }
        with patch.dict(sys.modules, modules), patch.object(sys, "platform", "win32"), \
                patch.object(main_module, "_send_windows_voice_typing_shortcut", return_value=True) as send:
            self.assertEqual(self.api.ai_assistant_start_dictation()["status"], "ok")
            self.assertEqual(self.api.ai_assistant_start_dictation(True)["status"], "error")
            send.assert_called_once()
            foreground.return_value = 2
            self.assertEqual(self.api.ai_assistant_start_dictation(True)["status"], "ok")
            self.assertEqual(send.call_count, 2)
            key_state.return_value = -32768
            self.assertEqual(self.api.ai_assistant_start_dictation(True)["status"], "error")
            self.assertEqual(send.call_count, 2)
        self.main_window.native.Invoke.assert_called_once()
        self.assertEqual(popout.native.Invoke.call_count, 3)

    def test_native_close_returns_latest_synced_chats_without_opening_panel(self):
        self.api.ai_assistant_popout_open(self.snapshot("handed"))
        self.api.ai_assistant_popout_take_state()
        self.api.ai_assistant_popout_sync_state(self.snapshot("latest"))

        self.created[0].events.closed.fire()  # the user clicked the window's X

        self.assertIn("receiveDockBack", self.main_window.scripts[-1])
        self.assertIn(json.dumps({"open": False}), self.main_window.scripts[-1])
        returned = self.api.ai_assistant_take_returned_state()["snapshot"]
        self.assertEqual(returned["chats"][0]["title"], "latest")
        self.assertIsNone(self.api.ai_assistant_take_returned_state()["snapshot"])

    def test_dock_back_closes_window_and_reopens_panel(self):
        self.api.ai_assistant_popout_open(self.snapshot("handed"))
        res = self.api.ai_assistant_popout_dock_back(self.snapshot("docked"), True)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(self.created[0].destroyed)
        self.assertIn(json.dumps({"open": True}), self.main_window.scripts[-1])
        self.assertEqual(
            self.api.ai_assistant_take_returned_state()["snapshot"]["chats"][0]["title"], "docked"
        )
        # A later open creates a fresh window.
        self.api.ai_assistant_popout_open(self.snapshot("again"))
        self.assertEqual(len(self.created), 2)

    def test_messages_cross_between_windows(self):
        self.assertEqual(self.api.ai_assistant_popout_command("prompt", {"promptText": "x"})["status"], "closed")
        self.api.ai_assistant_popout_open(self.snapshot("s"))
        popout = self.created[0]

        self.api.ai_assistant_popout_command("prompt", {"promptText": 'quote " and </script>'})
        self.assertIn("handleRemoteCommand", popout.scripts[-1])
        self.assertIn(json.dumps('quote " and </script>'), popout.scripts[-1])

        self.api.ai_assistant_popout_to_main("status", {"running": 2, "unread": 0})
        self.assertIn('handleFromPopout("status"', self.main_window.scripts[-1])

        self.assertEqual(self.api.ai_assistant_popout_set_on_top(True)["onTop"], True)
        self.assertTrue(popout.on_top)

    def test_app_shutdown_closes_popout_without_handing_back(self):
        self.api.ai_assistant_popout_open(self.snapshot("s"))
        self.api._application_closing = threading.Event()
        self.api._application_closing.set()
        self.api.close_ai_popout_for_shutdown()
        self.assertTrue(self.created[0].destroyed)
        self.assertEqual(self.main_window.scripts, [])


if __name__ == "__main__":
    unittest.main()
