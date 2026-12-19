"""Unit tests for local_agent_service.py and AI Assistant app wiring."""

import base64
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import local_agent_service as las  # noqa: E402


class LocalAgentCommandAndDetectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="acies-agent-test-")
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_detect_agents_finds_executables_from_custom_dirs(self):
        fake_path = os.path.join(self.tmp_dir, "bin")
        fake_lad = os.path.join(self.tmp_dir, "LocalAppData")
        os.makedirs(fake_path, exist_ok=True)
        os.makedirs(os.path.join(fake_lad, "agy", "bin"), exist_ok=True)
        os.makedirs(os.path.join(fake_lad, "OpenAI", "Codex", "bin"), exist_ok=True)

        claude_exe = os.path.join(fake_path, "claude.exe" if os.name == "nt" else "claude")
        codex_exe = os.path.join(fake_lad, "OpenAI", "Codex", "bin", "codex.exe")
        agy_exe = os.path.join(fake_lad, "agy", "bin", "agy.exe")
        for p in (claude_exe, codex_exe, agy_exe):
            Path(p).write_text("bin", encoding="utf-8")

        self.assertEqual(
            claude_exe,
            las.find_claude_executable(path_env=fake_path, local_app_data=fake_lad, user_profile=self.tmp_dir),
        )
        self.assertEqual(
            codex_exe,
            las.find_codex_executable(path_env="", local_app_data=fake_lad, app_data=self.tmp_dir),
        )
        agy_agent = las.detect_antigravity(path_env="", local_app_data=fake_lad)
        self.assertTrue(agy_agent.is_installed)
        self.assertTrue(agy_agent.is_cli_headless)
        self.assertEqual(agy_exe, agy_agent.executable_path)

    def test_build_command_for_claude_codex_and_antigravity(self):
        ws = os.path.join(self.tmp_dir, "ws with space")
        os.makedirs(ws, exist_ok=True)
        last_msg = os.path.join(ws, "last.txt")
        img = os.path.join(ws, "shot.png")
        extra_dir = os.path.join(self.tmp_dir, "proj_dir")

        # Claude Code
        claude = las.DetectedLocalAgent(las.AGENT_CLAUDE, "Claude Code", os.path.join(self.tmp_dir, "claude.exe"), True)
        cmd_init, is_str = las.LocalAgentService.build_command(
            claude, ws, last_msg, continue_session=False, extra_readable_dirs=[extra_dir]
        )
        self.assertFalse(is_str)
        self.assertIn("-p", cmd_init)
        self.assertNotIn("--continue", cmd_init)
        self.assertIn(extra_dir, cmd_init)

        cmd_resume, _ = las.LocalAgentService.build_command(claude, ws, last_msg, continue_session=True)
        self.assertIn("--continue", cmd_resume)

        # Codex CLI (.cmd wrapper with spaces in path on Windows)
        codex_dir = os.path.join(self.tmp_dir, "OneDrive - ACIES", "node")
        os.makedirs(codex_dir, exist_ok=True)
        codex_cmd_path = os.path.join(codex_dir, "codex.cmd")
        codex = las.DetectedLocalAgent(las.AGENT_CODEX, "Codex CLI", codex_cmd_path, True)
        codex_init, codex_is_str = las.LocalAgentService.build_command(
            codex, ws, last_msg, continue_session=False, attached_images=[img]
        )
        if os.name == "nt":
            self.assertTrue(codex_is_str)
            self.assertIn("cmd.exe /c", codex_init)
            self.assertIn(codex_cmd_path, codex_init)
            self.assertIn("--sandbox read-only", codex_init)
            self.assertIn("-i", codex_init)
        codex_res, _ = las.LocalAgentService.build_command(codex, ws, last_msg, continue_session=True)
        self.assertIn("resume --last", codex_res if isinstance(codex_res, str) else " ".join(codex_res))

        # Antigravity CLI
        agy = las.DetectedLocalAgent(las.AGENT_ANTIGRAVITY, "Antigravity CLI", os.path.join(self.tmp_dir, "agy.exe"), True)
        agy_init, _ = las.LocalAgentService.build_command(
            agy, ws, last_msg, continue_session=False, extra_readable_dirs=[extra_dir]
        )
        self.assertIn("--input-format", agy_init)
        self.assertIn("stream-json", agy_init)
        self.assertIn("--settings", agy_init)
        self.assertIn(extra_dir, agy_init)
        self.assertNotIn("--continue", agy_init)

        agy_res, _ = las.LocalAgentService.build_command(agy, ws, last_msg, continue_session=True)
        self.assertIn("--continue", agy_res)

    def test_build_command_blocks_computer_use_and_mcp_servers(self):
        ws = os.path.join(self.tmp_dir, "ws")
        os.makedirs(ws, exist_ok=True)
        last_msg = os.path.join(ws, "last.txt")

        claude = las.DetectedLocalAgent(las.AGENT_CLAUDE, "Claude Code", os.path.join(self.tmp_dir, "claude.exe"), True)
        for resume in (False, True):
            cmd, _ = las.LocalAgentService.build_command(claude, ws, last_msg, continue_session=resume)
            self.assertIn("--strict-mcp-config", cmd)
            self.assertIn("--no-chrome", cmd)
            self.assertEqual("Read,Glob,Grep", cmd[cmd.index("--tools") + 1])

        codex = las.DetectedLocalAgent(las.AGENT_CODEX, "Codex CLI", os.path.join(self.tmp_dir, "codex.exe"), True)
        for resume in (False, True):
            cmd, is_str = las.LocalAgentService.build_command(codex, ws, last_msg, continue_session=resume)
            self.assertFalse(is_str)
            # Lockdown flags are exec options, so they come before `resume`.
            self.assertEqual(["exec", *las.CODEX_LOCKDOWN_ARGS], cmd[1:1 + 1 + len(las.CODEX_LOCKDOWN_ARGS)])
            self.assertEqual("gpt-6.3-astra", cmd[cmd.index("--model") + 1])
            self.assertIn("computer_use", cmd)
            self.assertIn("mcp_servers.node_repl.enabled=false", cmd)
            # Headless runs can't answer escalation requests, so none are asked.
            self.assertEqual("-c", cmd[cmd.index("approval_policy=never") - 1])

    def test_output_writes_are_scoped_on_new_and_resumed_runs(self):
        ws = Path(self.tmp_dir) / "chat workspace"
        output_dir = ws / "outputs"
        output_dir.mkdir(parents=True)
        last_message = str(ws / "last.txt")
        project = self.tmp_dir
        claude = las.DetectedLocalAgent(las.AGENT_CLAUDE, "Claude Code", "claude.exe", True)
        codex = las.DetectedLocalAgent(las.AGENT_CODEX, "Codex CLI", "codex.exe", True)
        antigravity = las.DetectedLocalAgent(las.AGENT_ANTIGRAVITY, "Antigravity", "agy.exe", True)

        for resume in (False, True):
            args, _ = las.LocalAgentService.build_command(
                claude, str(ws), last_message, continue_session=resume,
                extra_readable_dirs=[project], output_dir=str(output_dir),
            )
            self.assertEqual("Read,Glob,Grep,Edit,Write", args[args.index("--tools") + 1])
            settings = json.loads(Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8"))
            self.assertEqual(["Edit(/outputs/**)"], settings["permissions"]["allow"])
            self.assertEqual("default", args[args.index("--permission-mode") + 1])

            read_only, _ = las.LocalAgentService.build_command(
                codex, str(ws), last_message, continue_session=resume, output_dir=str(output_dir),
            )
            self.assertEqual("read-only", read_only[read_only.index("--sandbox") + 1])

            args, _ = las.LocalAgentService.build_command(
                antigravity, str(ws), last_message, continue_session=resume,
                extra_readable_dirs=[project], output_dir=str(output_dir),
            )
            settings = json.loads(Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8"))
            self.assertEqual(["read_file(*)", f"write_file({output_dir.as_posix()})"], settings["permissions"]["allow"])
            self.assertIn("command(*)", settings["permissions"]["deny"])
            self.assertNotIn(project, args)

    def test_app_saves_only_valid_text_outputs(self):
        folder = Path(self.tmp_dir).resolve() / "outputs"
        folder.mkdir()
        files = [
            {"name": "draft.md", "content": "Test text"},
            {"name": "../outside.md", "content": "Do not write"},
            {"name": "COM1.txt", "content": "Do not write"},
            {"name": "tool.cmd", "content": "Do not write"},
        ]
        raw = f"```json\n{json.dumps({'outputFiles': files})}\n```"
        extracted = las.extract_agent_actions_from_text(raw)
        self.assertEqual("", las.format_clean_assistant_response(raw, extracted))
        result = las._save_text_outputs(str(folder), extracted["outputFiles"])
        self.assertIn("Saved [draft.md]", result)
        self.assertIn("Could not save 3", result)
        self.assertEqual(["draft.md"], [p.name for p in folder.iterdir()])
        self.assertFalse((folder.parent / "outside.md").exists())
        self.assertEqual("Test text", (folder / "draft.md").read_text(encoding="utf-8"))

    def test_auth_error_detection_and_login_commands(self):
        res = las.evaluate_headless_run_result(
            exit_code=1,
            output_text="Failed to authenticate. OAuth session expired.",
            error_text="",
            agent_kind=las.AGENT_CLAUDE,
        )
        self.assertFalse(res["succeeded"])
        self.assertTrue(res["isAuthError"])
        self.assertIn("claude auth login", res["errorMessage"])

        fake_claude = os.path.join(self.tmp_dir, "claude.exe")
        fake_codex = os.path.join(self.tmp_dir, "codex.cmd")
        fake_agy = os.path.join(self.tmp_dir, "agy.exe")
        for p in (fake_claude, fake_codex, fake_agy):
            Path(p).write_text("x", encoding="utf-8")

        self.assertIn(
            "auth login",
            las.LocalAgentService.build_cli_login_command(
                las.DetectedLocalAgent(las.AGENT_CLAUDE, "Claude Code", fake_claude, True)
            ),
        )
        self.assertIn(
            " login",
            las.LocalAgentService.build_cli_login_command(
                las.DetectedLocalAgent(las.AGENT_CODEX, "Codex CLI", fake_codex, True)
            ),
        )
        self.assertEqual(
            f'"{fake_agy}" login',
            las.LocalAgentService.build_cli_login_command(
                las.DetectedLocalAgent(las.AGENT_ANTIGRAVITY, "Antigravity CLI", fake_agy, True)
            ),
        )


class AntigravityStreamParserTests(unittest.TestCase):
    def test_parses_text_deltas_tool_activity_and_result(self):
        parser = las.AntigravityStreamParser()
        text_lines = []
        activity_lines = []

        events = [
            json.dumps({
                "event": "step_update",
                "conversation_id": "conv-123",
                "step_update": {
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "C:\\ws\\PROJECTS_OVERVIEW.md"}},
                },
            }),
            json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_type": "agent_response",
                    "state": "ACTIVE",
                    "text_delta": "Hello **Jacob**\nLine 2",
                },
            }),
            json.dumps({
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "Hello **Jacob**\nLine 2",
                },
            }),
        ]

        for line in events:
            parser.process_line(line, text_lines.append, activity_lines.append)

        self.assertEqual("conv-123", parser.conversation_id)
        self.assertFalse(parser.has_error_status)
        self.assertEqual("Hello **Jacob**\nLine 2", parser.get_final_output())
        self.assertTrue(any("PROJECTS_OVERVIEW.md" in a for a in activity_lines))
        self.assertEqual(["Hello **Jacob**", "Line 2"], text_lines)

    def test_flags_denied_actions_when_no_output(self):
        parser = las.AntigravityStreamParser()
        parser.process_line(
            json.dumps({
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "",
                    "denied_actions": [{"display_name": "run_command"}],
                },
            }),
            lambda _: None,
            lambda _: None,
        )
        self.assertTrue(parser.has_error_status)
        self.assertIn("run_command", parser.result_error)


class ProjectContextAndHistoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="acies-ctx-test-")
        self.app_dir = self._tmp.name
        self.proj_folder = os.path.join(self.app_dir, "sample_project_folder")
        os.makedirs(os.path.join(self.proj_folder, "Electrical"), exist_ok=True)
        Path(os.path.join(self.proj_folder, "Electrical", "E01.00 Power.dwg")).write_text("dwg", encoding="utf-8")

        yesterday = (date.today() - timedelta(days=1)).strftime("%m/%d/%Y")
        in_three_days = (date.today() + timedelta(days=3)).strftime("%m/%d/%Y")

        tasks = [
            {
                "id": "250421",
                "name": "BofA, 3400 W. Magnolia Blvd., Burbank, CA",
                "nick": "Burbank",
                "path": self.proj_folder,
                "pinned": True,
                "notes": "<p>Main service is 400A. <img src='data:image/png;base64,AAAA1234=='/></p>",
                "page": {"html": "<h2>Scope</h2><p>Lighting &amp; power remodel</p>"},
                "deliverables": [
                    {
                        "id": "dlv_1",
                        "name": "Permit Set",
                        "due": yesterday,
                        "status": "In progress",
                        "notes": "Need panel schedule updates",
                        "tasks": [{"text": "Update Panel A", "done": False}],
                    },
                    {
                        "id": "dlv_2",
                        "name": "Lighting Submittal Review",
                        "due": in_three_days,
                        "status": "Waiting",
                    },
                ],
            },
            {
                "id": "260110",
                "name": "Tesla Service Center - Irvine",
                "nick": "Irvine",
                "path": "",
                "pinned": False,
                "deliverables": [
                    {"id": "dlv_3", "name": "Record Drawings", "due": "", "status": "Complete"}
                ],
            },
        ]
        notes = {
            "version": 1,
            "scratchpad": "<p>Call architect about panel clearance</p>",
            "pages": [{"id": "pg_1", "title": "Title 24 Notes", "page": {"html": "<p>Check NRCC-LTI-E</p>"}}],
        }
        timesheets = {
            "weeks": {
                "2026-12-07": {
                    "entries": [
                        {
                            "projectId": "250421",
                            "projectName": "BofA Burbank",
                            "deliverableName": "Permit Set",
                            "mon": 4,
                            "tue": 3.5,
                        }
                    ]
                }
            }
        }
        Path(os.path.join(self.app_dir, "tasks.json")).write_text(json.dumps(tasks), encoding="utf-8")
        Path(os.path.join(self.app_dir, "notes.json")).write_text(json.dumps(notes), encoding="utf-8")
        Path(os.path.join(self.app_dir, "timesheets.json")).write_text(json.dumps(timesheets), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_prepare_context_workspace_isolates_focused_project_and_deliverable(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(
            focus_project_id="250421",
            focus_deliverable_id="dlv_1",
            include_project_folder=True,
        )

        self.assertEqual("project", info["scope"])
        self.assertEqual(2, info["projectCount"])
        self.assertEqual(2, info["activeDeliverableCount"])
        self.assertEqual("250421", info["focusedProject"]["id"])
        self.assertEqual("dlv_1", info["focusedDeliverable"]["id"])
        self.assertEqual("Permit Set", info["focusedDeliverable"]["name"])
        self.assertEqual([self.proj_folder], info["extraReadableDirs"])

        ws = Path(info["workspaceDir"])
        self.assertEqual("project_250421", ws.name)
        # Other projects' global index files are NOT staged in a single-project workspace
        self.assertFalse((ws / "PROJECTS_OVERVIEW.md").exists())
        self.assertFalse((ws / "PROJECTS_INDEX.json").exists())

        proj_data = json.loads((ws / "PROJECT_DATA.json").read_text(encoding="utf-8"))
        self.assertEqual("250421", proj_data["id"])
        self.assertNotIn("data:image/png;base64,AAAA1234", json.dumps(proj_data))
        self.assertIn("Main service is 400A.", proj_data["notes"])

        active_md = (ws / "ACTIVE_PROJECT_CONTEXT.md").read_text(encoding="utf-8")
        self.assertIn("Currently Selected Deliverable (Primary Focus)", active_md)
        self.assertIn("Permit Set", active_md)
        self.assertIn("SELECTED", active_md)
        self.assertIn("Lighting & power remodel", active_md)
        self.assertIn("E01.00 Power.dwg", active_md)
        self.assertNotIn("260110", active_md)

        proj_ts = json.loads((ws / "PROJECT_TIMESHEETS.json").read_text(encoding="utf-8"))
        self.assertIn("2026-12-07", proj_ts["weeks"])
        agy_settings = json.loads((ws / ".agy_headless_settings.json").read_text(encoding="utf-8"))
        self.assertIn("read_file(*)", agy_settings["permissions"]["allow"])
        self.assertTrue((ws / "INTAKE_PROPOSALS_SCHEMA.md").is_file())

        prompt = svc.build_prompt("What is left on this deliverable?", info, is_resuming=False, include_project_folder=True)
        self.assertIn("STRICTLY THIS PROJECT ONLY", prompt)
        self.assertIn("Permit Set", prompt)
        self.assertNotIn("PROJECTS_OVERVIEW.md", prompt)

    def test_message_only_workspace_stages_no_project_data(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(
            focus_project_id="250421",
            focus_deliverable_id="dlv_1",
            include_project_folder=True,
            include_workspace_context=False,
            session_id="chat_abc",
        )

        self.assertEqual("none", info["scope"])
        self.assertIsNone(info["focusedProject"])
        self.assertEqual([], info["extraReadableDirs"])
        ws = Path(info["workspaceDir"])
        self.assertEqual("message_only", ws.name)
        staged = sorted(p.name for p in ws.iterdir())
        self.assertEqual([".agy_headless_settings.json", "INTAKE_PROPOSALS_SCHEMA.md"], staged)

        prompt = svc.build_prompt("Summarize this email", info, is_resuming=False)
        self.assertIn("Message-Only Mode", prompt)
        self.assertNotIn("PROJECTS_OVERVIEW.md", prompt)
        self.assertNotIn("ACTIVE_PROJECT_CONTEXT.md", prompt)
        self.assertNotIn("250421", prompt)
        self.assertEqual("Follow up", svc.build_prompt("Follow up", info, is_resuming=True))

    def test_read_only_runs_ask_for_write_access_instead_of_writing(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(include_workspace_context=False, session_id="chat_write")
        prompt = svc.build_prompt("Save this as a draft file", info, is_resuming=False)
        self.assertIn("File access is read-only for this turn", prompt)
        self.assertIn('"writeAccessRequest"', prompt)

        self.assertIn("propose them with `emailSaves`", prompt)

        info["outputDir"] = str(Path(info["workspaceDir"]) / "outputs")
        prompt = svc.build_prompt("Save this as a draft file", info, is_resuming=False)
        self.assertNotIn('"writeAccessRequest"', prompt)
        # Allowing file writing still doesn't reach the server folders.
        self.assertIn("propose them with `emailSaves`", prompt)

        reply = 'I would save it as draft.md.\n\n```json\n{"writeAccessRequest": {"reason": "  Saving   draft.md. "}}\n```'
        actions = las.extract_agent_actions_from_text(reply)
        self.assertEqual({"reason": "Saving draft.md."}, actions["writeAccessRequest"])
        self.assertEqual("I would save it as draft.md.", las.format_clean_assistant_response(reply, actions))

        bare = '```json\n{"writeAccessRequest": {"reason": "Saving draft.md."}}\n```'
        self.assertEqual(
            "I need permission to save files to finish this.",
            las.format_clean_assistant_response(bare, las.extract_agent_actions_from_text(bare)),
        )

    def test_empty_context_sources_is_message_only(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(focus_project_id="250421", context_sources=[])
        self.assertEqual("none", info["scope"])
        self.assertEqual([], info["contextFiles"])

    def test_folder_only_sources_stage_folder_listing_without_project_data(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(
            focus_project_id="250421",
            context_sources=["folder"],
            session_id="chat_folder",
        )

        self.assertEqual("project", info["scope"])
        self.assertEqual(["folder"], info["contextSources"])
        self.assertEqual([self.proj_folder], info["extraReadableDirs"])
        ws = Path(info["workspaceDir"])
        self.assertEqual(
            [".agy_headless_settings.json", "INTAKE_PROPOSALS_SCHEMA.md", "PROJECT_FOLDER.md"],
            sorted(p.name for p in ws.iterdir() if p.is_file()),
        )
        self.assertIn("E01.00 Power.dwg", (ws / "PROJECT_FOLDER.md").read_text(encoding="utf-8"))

        prompt = svc.build_prompt("Which drawings are in the set?", info, is_resuming=False)
        self.assertIn("`PROJECT_FOLDER.md`", prompt)
        self.assertIn(self.proj_folder, prompt)
        self.assertNotIn("ACTIVE_PROJECT_CONTEXT.md", prompt)
        self.assertIn("Not attached by the engineer: deliverables & project notes, emails, timesheets, global notes", prompt)

    def test_deliverable_folder_and_emails_sources_exclude_other_context(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(
            focus_project_id="250421",
            focus_deliverable_id="dlv_1",
            context_sources=["emails", "folder"],
            session_id="chat_dlv_default",
            extra_context_files={"PROJECT_EMAILS_RECENT.json": {"inbox": {"messages": []}}},
        )

        self.assertEqual("project", info["scope"])
        self.assertEqual(["emails", "folder"], info["contextSources"])
        self.assertEqual([self.proj_folder], info["extraReadableDirs"])
        self.assertEqual("dlv_1", info["focusedDeliverable"]["id"])
        ws = Path(info["workspaceDir"])
        self.assertEqual(
            [
                ".agy_headless_settings.json",
                "INTAKE_PROPOSALS_SCHEMA.md",
                "PROJECT_EMAILS_RECENT.json",
                "PROJECT_FOLDER.md",
            ],
            sorted(p.name for p in ws.iterdir() if p.is_file()),
        )

        prompt = svc.build_prompt("Any updates on this deliverable?", info, is_resuming=False)
        self.assertIn("Currently Selected Deliverable", prompt)
        self.assertIn("`PROJECT_FOLDER.md`", prompt)
        self.assertIn("`PROJECT_EMAILS_RECENT.json`", prompt)
        self.assertIn(self.proj_folder, prompt)
        self.assertNotIn("ACTIVE_PROJECT_CONTEXT.md", prompt)
        self.assertNotIn("250422", prompt)
        self.assertIn("Not attached by the engineer: deliverables & project notes, timesheets, global notes", prompt)

    def test_deliverables_and_emails_sources_and_stale_files_are_removed(self):
        svc = las.LocalAgentService(self.app_dir)
        everything = svc.prepare_context_workspace(
            focus_project_id="250421",
            context_sources=["deliverables", "emails", "folder", "timesheets", "notes"],
            session_id="chat_switch",
            extra_context_files={"PROJECT_EMAILS_RECENT.json": {"inbox": {"messages": []}}},
        )
        ws = Path(everything["workspaceDir"])
        for name in ("ACTIVE_PROJECT_CONTEXT.md", "PROJECT_DATA.json", "PROJECT_TIMESHEETS.json", "NOTES_SUMMARY.json"):
            self.assertTrue((ws / name).is_file(), name)
        self.assertFalse((ws / "PROJECT_FOLDER.md").exists())  # folder snapshot lives in the deep-dive
        self.assertIn("E01.00 Power.dwg", (ws / "ACTIVE_PROJECT_CONTEXT.md").read_text(encoding="utf-8"))

        # Same chat, narrower sources: the earlier snapshot files must not linger.
        narrowed = svc.prepare_context_workspace(
            focus_project_id="250421",
            context_sources=["deliverables", "emails"],
            session_id="chat_switch",
            extra_context_files={"PROJECT_EMAILS_RECENT.json": {"inbox": {"messages": []}}},
        )
        self.assertEqual(str(ws), narrowed["workspaceDir"])
        self.assertEqual([], narrowed["extraReadableDirs"])
        self.assertEqual(
            [
                ".agy_headless_settings.json",
                "ACTIVE_PROJECT_CONTEXT.md",
                "INTAKE_PROPOSALS_SCHEMA.md",
                "PROJECT_DATA.json",
                "PROJECT_EMAILS_RECENT.json",
            ],
            sorted(p.name for p in ws.iterdir() if p.is_file()),
        )
        self.assertNotIn("E01.00 Power.dwg", (ws / "ACTIVE_PROJECT_CONTEXT.md").read_text(encoding="utf-8"))

        resumed = svc.build_prompt("And the panel schedule?", narrowed, is_resuming=True)
        self.assertIn("Files: ACTIVE_PROJECT_CONTEXT.md, PROJECT_DATA.json.", resumed)
        self.assertIn("Not attached: project folder, timesheets, global notes.", resumed)
        self.assertTrue(resumed.endswith("And the panel schedule?"))

    def test_all_projects_scope_honors_sources(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(context_sources=["timesheets", "folder"])
        self.assertEqual("all", info["scope"])
        self.assertEqual([], info["extraReadableDirs"])
        self.assertEqual(["TIMESHEETS_RECENT.json"], [f["name"] for f in info["contextFiles"]])
        prompt = svc.build_prompt("Hours this week?", info, is_resuming=False)
        self.assertNotIn("project folder", prompt.split("Not attached by the engineer:")[1].split(".")[0])

    def test_file_attachments_are_staged_with_text_versions(self):
        src_dir = Path(self.app_dir) / "incoming"
        src_dir.mkdir()
        eml = src_dir / "RFI 12.eml"
        eml.write_text(
            "From: Pat GC <pat@example.com>\r\nTo: Jacob <jacob@example.com>\r\n"
            "Subject: RFI 12 panel location\r\nDate: Mon, 7 Dec 2026 09:00:00 -0800\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\nCan panel LP-1 move 4 ft east?\r\n",
            encoding="utf-8",
        )
        notes = src_dir / "notes.txt"
        notes.write_text("plain text", encoding="utf-8")

        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(
            include_workspace_context=False,
            attached_file_paths=[str(eml), str(notes), str(src_dir / "missing.pdf")],
        )

        files = {f["name"]: f for f in info["stagedFiles"]}
        self.assertEqual({"RFI 12.eml", "notes.txt"}, set(files))
        self.assertTrue(Path(files["RFI 12.eml"]["path"]).is_file())
        eml_text = Path(files["RFI 12.eml"]["textPath"]).read_text(encoding="utf-8")
        self.assertIn("Subject: RFI 12 panel location", eml_text)
        self.assertIn("From: Pat GC <pat@example.com>", eml_text)
        self.assertIn("Can panel LP-1 move 4 ft east?", eml_text)
        self.assertNotIn("textPath", files["notes.txt"])

        prompt = svc.build_prompt("What does the GC want?", info, is_resuming=True)
        self.assertIn("### Attached Files", prompt)
        self.assertIn(files["RFI 12.eml"]["textPath"], prompt)

    def test_save_file_data_url_keeps_name_and_rejects_bad_input(self):
        svc = las.LocalAgentService(self.app_dir)
        payload = base64.b64encode(b"%PDF-1.4 test").decode("ascii")
        rec = svc.history.save_file_data_url(f"data:application/pdf;base64,{payload}", 'Spec: "E" sheet.pdf')
        self.assertIsNotNone(rec)
        self.assertEqual('Spec: "E" sheet.pdf', rec["name"])
        self.assertEqual("Spec_ _E_ sheet.pdf", Path(rec["path"]).name)
        self.assertEqual(b"%PDF-1.4 test", Path(rec["path"]).read_bytes())
        self.assertIsNone(svc.history.save_file_data_url("not a data url", "x.pdf"))
        self.assertIsNone(svc.history.save_file_data_url("data:application/pdf;base64,", "x.pdf"))

    def test_prepare_context_workspace_all_projects_stages_global_overview(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace()

        self.assertEqual("all", info["scope"])
        self.assertIsNone(info["focusedProject"])
        ws = Path(info["workspaceDir"])
        self.assertEqual("all_projects", ws.name)

        overview = (ws / "PROJECTS_OVERVIEW.md").read_text(encoding="utf-8")
        self.assertIn("250421", overview)
        self.assertIn("260110", overview)
        self.assertIn("Overdue Deliverables", overview)
        self.assertIn("Upcoming Deliverables", overview)

        index_raw = (ws / "PROJECTS_INDEX.json").read_text(encoding="utf-8")
        self.assertNotIn("data:image/png;base64,AAAA1234", index_raw)
        self.assertIn("Main service is 400A.", index_raw)
        self.assertTrue((ws / "NOTES_SUMMARY.json").is_file())
        self.assertTrue((ws / "TIMESHEETS_RECENT.json").is_file())

    def test_extract_proposals_from_assistant_reply(self):
        reply = (
            "Here is the staged deliverable:\n\n"
            "```json\n"
            '{"proposals":[{"type":"new_deliverable","confidence":"high","summary":"Add Record Docs",'
            '"project":{"id":"250421","name":"BofA Burbank"},'
            '"deliverable":{"name":"Record Documents","due":"","status":"In progress"}}]}\n'
            "```\n"
        )
        extracted = las.extract_proposals_from_text(reply)
        self.assertIsNotNone(extracted)
        self.assertEqual(1, extracted["count"])
        self.assertEqual("Record Documents", extracted["proposals"][0]["deliverable"]["name"])

    def test_strip_action_json_and_format_concise_inbox_message(self):
        raw_reply = (
            "I reviewed your inbox and found 8 items.\n\n"
            "```json\n"
            '{"proposals":[{"type":"new_deliverable","project":{"id":"250421"},"deliverable":{"name":"Permit Set"}}]}\n'
            "```\n"
        )
        stripped = las.strip_action_json_blocks(raw_reply)
        self.assertNotIn('"proposals"', stripped)
        self.assertNotIn("```", stripped)
        self.assertEqual("I reviewed your inbox and found 8 items.", stripped)

        self.assertTrue(las.is_email_proposal_request("review my email and give me new proposals"))
        self.assertFalse(las.is_email_proposal_request("what is the voltage of panel A?"))

        actions = las.extract_agent_actions_from_text(raw_reply)
        formatted = las.format_clean_assistant_response(
            raw_reply,
            actions,
            auto_stage_result={"status": "ok", "addedCount": 8, "duplicateCount": 0, "pendingCount": 8},
            is_email_proposals=True,
        )
        self.assertEqual("There are now (8) new proposals located in the inbox.", formatted)
        self.assertNotIn("{", formatted)
        self.assertNotIn("json", formatted.lower())

    def test_extract_all_agent_actions_timesheet_email_and_pdf_editor(self):
        reply = (
            "Done!\n\n```json\n"
            + json.dumps({
                "timesheetEntries": [
                    {"projectId": "250421", "projectName": "BofA Burbank", "deliverableName": "Permit Set", "hours": 3.5, "date": "2026-12-08", "notes": "Plan check"},
                    {"projectId": "260110", "hours": 0},
                ],
                "emailDraft": {
                    "to": "arch@example.com",
                    "cc": "pm@acies.com",
                    "subject": "250421 Electrical Permit Set",
                    "body": "Hi,\n\nAttached are the updated sheets.",
                },
                "pdfEditorActions": [
                    {"path": "M:\\Project\\Submittals\\Electrical\\Lighting.pdf", "label": "Open Lighting Submittal"},
                ],
            })
            + "\n```\n"
        )
        actions = las.extract_agent_actions_from_text(reply)
        self.assertEqual(1, actions["timesheetEntries"]["count"])
        self.assertEqual(3.5, actions["timesheetEntries"]["totalHours"])
        self.assertEqual("arch@example.com", actions["emailDraft"]["to"])
        self.assertEqual("250421 Electrical Permit Set", actions["emailDraft"]["subject"])
        self.assertEqual(1, len(actions["pdfEditorActions"]))
        self.assertEqual("Open Lighting Submittal", actions["pdfEditorActions"][0]["label"])

    def test_find_project_submittal_pdfs_and_pdf_editor_exe(self):
        sub_dir = os.path.join(self.proj_folder, "Submittals", "Electrical", "Lighting")
        os.makedirs(sub_dir, exist_ok=True)
        orig_pdf = os.path.join(sub_dir, "Submittal_Lighting_V1.pdf")
        reviewed_pdf = os.path.join(sub_dir, "Submittal_Lighting_V1_ACIES_Markup.pdf")
        Path(orig_pdf).write_text("%PDF", encoding="utf-8")
        Path(reviewed_pdf).write_text("%PDF", encoding="utf-8")

        found = las.find_project_submittal_pdfs(self.proj_folder)
        self.assertEqual(2, len(found))
        # Unreviewed original should sort ahead of reviewed copy
        self.assertEqual("Submittal_Lighting_V1.pdf", found[0]["name"])
        self.assertFalse(found[0]["isReviewed"])
        self.assertTrue(found[1]["isReviewed"])

        fake_editor_root = os.path.join(self.app_dir, "AciesPDFEditor")
        rel_exe = os.path.join(
            fake_editor_root, "src", "AciesPdfEditor.App", "bin", "Release", "net8.0-windows10.0.19041.0", "AciesPdfEditor.App.exe"
        )
        os.makedirs(os.path.dirname(rel_exe), exist_ok=True)
        Path(rel_exe).write_text("exe", encoding="utf-8")
        self.assertEqual(os.path.normpath(rel_exe), las.find_acies_pdf_editor_exe(search_roots=[fake_editor_root]))

    def test_parallel_sessions_use_isolated_workspaces_and_batch_poll(self):
        svc = las.LocalAgentService(self.app_dir)
        ws_a = svc.prepare_context_workspace(
            focus_project_id="250421",
            session_id="chat_parallel_a",
            extra_context_files={"EXTRA_A.json": {"from": "A"}},
        )
        ws_b = svc.prepare_context_workspace(
            focus_project_id="250421",
            session_id="chat_parallel_b",
            extra_context_files={"EXTRA_B.json": {"from": "B"}},
        )

        self.assertNotEqual(ws_a["workspaceDir"], ws_b["workspaceDir"])
        self.assertTrue((Path(ws_a["workspaceDir"]) / "EXTRA_A.json").is_file())
        self.assertFalse((Path(ws_a["workspaceDir"]) / "EXTRA_B.json").exists())
        self.assertTrue((Path(ws_b["workspaceDir"]) / "EXTRA_B.json").is_file())
        self.assertFalse((Path(ws_b["workspaceDir"]) / "EXTRA_A.json").exists())

        # Batch polling returns independent status entries for each run ID
        with svc._lock:
            svc._runs["run_a"] = las._AgentRunState(
                run_id="run_a", agent_kind="codex", agent_display_name="Codex CLI",
                session_id="chat_parallel_a", started_at=0.0, status="running", output_lines=["line A"],
            )
            svc._runs["run_b"] = las._AgentRunState(
                run_id="run_b", agent_kind="claude", agent_display_name="Claude Code",
                session_id="chat_parallel_b", started_at=0.0, status="completed", final_output="done B",
            )
        batch = svc.poll_runs(["run_a", "run_b"])
        self.assertEqual("running", batch["run_a"]["status"])
        self.assertEqual("line A", batch["run_a"]["streamText"])
        self.assertEqual("completed", batch["run_b"]["status"])
        self.assertEqual("done B", batch["run_b"]["finalOutput"])

    def test_extra_context_files_staged_and_referenced_in_prompt(self):
        svc = las.LocalAgentService(self.app_dir)
        info = svc.prepare_context_workspace(
            focus_project_id="250421",
            extra_context_files={
                "TODAY_WORK_AND_EMAILS.json": {"todayDate": "2026-12-08", "sentEmailsToday": {"count": 2}},
            },
        )
        self.assertIn("TODAY_WORK_AND_EMAILS.json", info["stagedExtraFiles"])
        self.assertTrue((Path(info["workspaceDir"]) / "TODAY_WORK_AND_EMAILS.json").is_file())
        prompt = svc.build_prompt("Fill out my timesheet", info, is_resuming=False)
        self.assertIn("TODAY_WORK_AND_EMAILS.json", prompt)

    def test_conversation_continues_across_source_changes_scope_changes_and_service_restart(self):
        service = las.LocalAgentService(self.app_dir)
        agent = las.DetectedLocalAgent(las.AGENT_CODEX, "Codex CLI", sys.executable, True)
        session_id = "chat_timesheet"
        history = [
            {"role": "user", "text": "Draft my timesheet for this week."},
            {"role": "assistant", "text": "I found two hours for the selected project."},
        ]
        ok = {"succeeded": True, "outputText": "Done", "errorMessage": "", "isAuthError": False}
        failed = {**ok, "succeeded": False, "errorMessage": "Session expired"}

        def run_inline(*, target, args, **kwargs):
            return SimpleNamespace(start=lambda: target(*args))

        def run(svc, sources, focus="250421", cli_results=(ok,)):
            with patch.object(las.threading, "Thread", side_effect=run_inline), patch.object(
                svc, "detect_agent", return_value=agent
            ), patch.object(svc, "_execute_cli_once", side_effect=cli_results) as execute:
                result = svc.start_run(
                    agent.kind, "Can you do it for this scope?", session_id=session_id,
                    focus_project_id=focus, context_sources=sources, conversation_history=history,
                )
                self.assertEqual("started", result["status"], result)
                self.assertEqual("completed", svc.poll_run(result["runId"])["status"])
                return [call.args[2:] for call in execute.call_args_list]

        prompt, _, resumed = run(service, ["folder", "timesheets"])[0]
        self.assertFalse(resumed)
        self.assertIn(history[0]["text"], prompt)

        attempts = run(service, ["folder", "timesheets"], cli_results=(failed, ok))
        self.assertEqual([True, False], [attempt[2] for attempt in attempts])
        self.assertNotIn(history[0]["text"], attempts[0][0])
        self.assertIn(history[0]["text"], attempts[1][0])

        prompt, info, resumed = run(service, ["timesheets"])[0]
        self.assertFalse(resumed)
        self.assertIn(history[1]["text"], prompt)
        self.assertEqual([], info["extraReadableDirs"])

        prompt, info, resumed = run(service, ["timesheets"], focus="")[0]
        self.assertFalse(resumed)
        self.assertEqual("all", info["scope"])
        self.assertIn(history[0]["text"], prompt)

        prompt, info, resumed = run(service, ["timesheets"])[0]
        self.assertFalse(resumed)
        self.assertEqual("project", info["scope"])
        self.assertIn(history[1]["text"], prompt)

        service.history.save_session({"id": session_id, "messages": history})
        restarted = las.LocalAgentService(self.app_dir)
        history = restarted.history.load_session(session_id)["messages"]
        prompt, _, resumed = run(restarted, ["timesheets"])[0]
        self.assertFalse(resumed)
        self.assertIn(history[0]["text"], prompt)
        self.assertIn(history[1]["text"], prompt)
        self.assertTrue(prompt.endswith("### Engineer Message\nCan you do it for this scope?"))

    def test_recent_prompt_history_excludes_ui_errors_and_raw_actions_and_limits_long_transcripts(self):
        history = [{"role": "user", "text": "old " * 6000}] * 6 + [
            {"role": "system", "text": "Project switched"},
            {"role": "assistant", "text": "Connection error", "isError": True},
            {"role": "user", "text": "Draft my timesheet"},
            {"role": "assistant", "text": 'Two hours.\n```json\n{"timesheetEntries": []}\n```'},
        ]
        lines = las._format_chat_history(history)
        self.assertLessEqual(len("\n".join(lines)), las.MAX_CHAT_HISTORY_PROMPT_CHARS)
        self.assertEqual([
            {"role": "user", "text": "Draft my timesheet"},
            {"role": "assistant", "text": "Two hours."},
        ], [json.loads(line) for line in lines[-2:]])
        self.assertNotIn("Project switched", "\n".join(lines))
        self.assertNotIn("Connection error", "\n".join(lines))

    def test_history_store_roundtrip_and_image_save(self):
        store = las.AgentChatHistoryStore(self.app_dir)
        saved = store.save_session({
            "id": "chat_test1",
            "agentKind": "claude",
            "agentDisplayName": "Claude Code",
            "scope": "project",
            "projectId": "250421",
            "messages": [{"role": "user", "text": "Summarize 250421"}],
        })
        self.assertEqual("chat_test1", saved["id"])

        items = store.list_sessions()
        self.assertEqual(1, len(items))
        self.assertEqual("Summarize 250421", items[0]["title"])

        loaded = store.load_session("chat_test1")
        self.assertEqual("250421", loaded["projectId"])

        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")
        img_rec = store.save_image_data_url(f"data:image/png;base64,{png_b64}", "clip.png")
        self.assertIsNotNone(img_rec)
        self.assertTrue(os.path.isfile(img_rec["path"]))

        self.assertTrue(store.delete_session("chat_test1"))
        self.assertIsNone(store.load_session("chat_test1"))


class EmailScanAllowedTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="acies-email-scan-test-")
        self.app_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, email_scan_allowed):
        stage_calls = []
        svc = las.LocalAgentService(
            self.app_dir,
            stage_proposals_fn=lambda raw, source: stage_calls.append(raw)
            or {"status": "ok", "addedCount": 0, "duplicateCount": 0, "pendingCount": 0},
        )
        agent = las.DetectedLocalAgent(las.AGENT_CLAUDE, "Claude Code", "claude", True)
        run_state = las._AgentRunState(
            run_id="run_x", agent_kind=agent.kind, agent_display_name=agent.display_name,
            session_id="chat_x", started_at=0.0,
        )
        cli_result = {"succeeded": True, "outputText": "Here's the draft.", "errorMessage": "", "isAuthError": False}
        with patch.object(svc, "build_prompt", return_value="prompt"), patch.object(
            svc, "_execute_cli_once", return_value=cli_result
        ):
            svc._run_worker(
                run_state, agent, "Draft an email to the architect about the deliverable",
                {"workspaceDir": self.app_dir}, False, False, "", email_scan_allowed,
            )
        return run_state, stage_calls

    def test_email_sounding_message_is_treated_as_inbox_scan_by_default(self):
        _, stage_calls = self._run(True)
        self.assertEqual([None], stage_calls)

    def test_blocked_email_scan_runs_as_a_normal_chat(self):
        run_state, stage_calls = self._run(False)
        self.assertEqual([], stage_calls)
        self.assertEqual("Here's the draft.", run_state.final_output)


class AiAssistantWiringTests(unittest.TestCase):
    def test_html_and_specs_include_ai_assistant_assets(self):
        html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="aiAssistantBtn"', html)
        self.assertIn('id="aiAssistantDrawer"', html)
        self.assertIn('id="aiActiveChatsBar"', html)
        self.assertNotIn('id="aiQuickRecsBar"', html)
        self.assertIn('id="aiIntegrationsView"', html)
        self.assertIn('href="ai_assistant.css', html)
        self.assertIn('src="ai_assistant_ui.js', html)

        for spec_rel in ("ACIES Scheduler.spec", "build-config/ACIES Scheduler.spec"):
            spec_text = (REPO_ROOT / spec_rel).read_text(encoding="utf-8")
            self.assertIn("ai_assistant.css", spec_text, spec_rel)
            self.assertIn("ai_assistant_ui.js", spec_text, spec_rel)
            self.assertIn("ai_assistant_popout.html", spec_text, spec_rel)

    def test_popout_page_loads_the_assistant_and_header_has_layout_controls(self):
        html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        for control_id in ("aiLayoutBtn", "aiLayoutMenu", "aiDrawerResizer"):
            self.assertIn(f'id="{control_id}"', html)

        popout = (REPO_ROOT / "ai_assistant_popout.html").read_text(encoding="utf-8")
        self.assertIn('class="ai-popout-root"', popout)
        self.assertIn('src="ai_assistant_ui.js', popout)
        self.assertIn('href="ai_assistant.css', popout)
        self.assertIn("app-bootstrap.js", popout)
        # Same script policy as the main window: no inline script.
        self.assertIn("script-src 'self'", popout)
        self.assertNotRegex(popout, r"<script>(?!\s*</script>)")

    def test_api_exposes_popout_bridge(self):
        source = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        for name in (
            "def ai_assistant_popout_open",
            "def ai_assistant_popout_take_state",
            "def ai_assistant_popout_sync_state",
            "def ai_assistant_popout_dock_back",
            "def ai_assistant_take_returned_state",
            "def ai_assistant_popout_command",
            "def ai_assistant_popout_to_main",
            "def ai_assistant_popout_set_on_top",
            "window.events.closing += api.close_ai_popout_for_shutdown",
        ):
            self.assertIn(name, source)


class IntegrationsHelperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="acies-int-test-")
        self.tmp_dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_setup_checks_only_probe_sign_in_and_never_expose_cli_output(self):
        for kind, args, response in [
            ("codex", ["login", "status"], (0, "", "Logged in with ChatGPT")),
            ("claude", ["auth", "status"], (0, '{"loggedIn":true,"email":"private"}', "")),
            ("antigravity", ["login", "--status"], (0, "private", "")),
        ]:
            agent = las.DetectedLocalAgent(kind, kind, __file__, True)
            with self.subTest(kind=kind), patch.object(las, "_run_quick_cli", return_value=response) as run:
                row = las.setup_agent_check(agent)
                run.assert_called_once_with(__file__, args, timeout=6.0)
                self.assertEqual(row["action"], "choose")
                self.assertNotIn("private", str(row))
                run.return_value = (124, "", "private")
                row = las.setup_agent_check(agent)
                self.assertEqual(row["action"], "sign_in")
                self.assertIn("Could not verify", row["detail"])
                self.assertNotIn("private", str(row))

    def test_missing_cli_and_codex_prerequisites(self):
        codex = las.DetectedLocalAgent("codex", "Codex CLI", None, True)
        desktop = las.DetectedLocalAgent("antigravity", "Antigravity", __file__, False)
        with patch.object(las, "_run_quick_cli") as probe, patch.object(las, "codex_installer_ready") as ready:
            ready.return_value = False
            self.assertEqual(las.setup_agent_check(codex)["target"], "node")
            ready.return_value = True
            self.assertEqual(las.setup_agent_check(codex)["target"], "codex")
            self.assertEqual(las.setup_agent_check(desktop)["action"], "install")
            probe.assert_not_called()

    def test_fixed_installer_commands(self):
        with patch.object(las.subprocess, "Popen") as launch, patch.object(las.shutil, "which", return_value="installed"):
            self.assertEqual(las.launch_install_terminal("node & other")["status"], "error")
            launch.assert_not_called()
            for kind, package in [("dotnet8", "Microsoft.DotNet.DesktopRuntime.8"),
                                  ("node", "OpenJS.NodeJS.LTS"), ("claude", "Anthropic.ClaudeCode"),
                                  ("codex", "@openai/codex")]:
                self.assertEqual(las.launch_install_terminal(kind)["status"], "ok")
                self.assertIn(package, launch.call_args.args[0])

    def test_parse_claude_mcp_list_detects_m365_status(self):
        sample = (
            "Checking MCP server health...\n"
            "claude.ai Microsoft 365: https://microsoft365.mcp.claude.com/mcp - ! Needs authentication\n"
            "claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - √ Connected\n"
        )
        parsed = las.parse_claude_mcp_list(sample)
        self.assertEqual("needs_auth", parsed["microsoft365Status"])
        self.assertEqual(1, parsed["connectedCount"])
        self.assertEqual(2, len(parsed["servers"]))

    def test_enable_codex_apps_feature_updates_config_toml_safely(self):
        codex_dir = os.path.join(self.tmp_dir, ".codex")
        os.makedirs(codex_dir, exist_ok=True)
        cfg = os.path.join(codex_dir, "config.toml")
        Path(cfg).write_text('model = "gpt-test"\n[features]\napps = false\njs_repl = false\n', encoding="utf-8")

        self.assertFalse(las._read_codex_apps_flag(cfg))
        fake_missing = las.DetectedLocalAgent(las.AGENT_CODEX, "Codex CLI", None, True)
        res = las.enable_codex_apps_feature(codex_agent=fake_missing, user_profile=self.tmp_dir)
        self.assertEqual("ok", res["status"])
        self.assertTrue(las._read_codex_apps_flag(cfg))
        text = Path(cfg).read_text(encoding="utf-8")
        self.assertIn('model = "gpt-test"', text)
        self.assertIn("js_repl = false", text)

    def test_discover_and_sync_acies_skills_across_agents(self):
        src_skill = os.path.join(self.tmp_dir, ".gemini", "config", "skills", "acies-submittal-markups")
        os.makedirs(src_skill, exist_ok=True)
        Path(os.path.join(src_skill, "SKILL.md")).write_text("# Submittal Skill", encoding="utf-8")

        before = las.discover_acies_skills(user_profile=self.tmp_dir, extra_source_roots=[])
        self.assertEqual(["acies-submittal-markups"], before["allSkills"])
        self.assertEqual(2, before["missingSlots"])

        sync_res = las.sync_acies_skills_across_agents(user_profile=self.tmp_dir, extra_source_roots=[])
        self.assertEqual("ok", sync_res["status"])
        self.assertEqual(0, sync_res["missingSlots"])
        self.assertTrue(
            os.path.isfile(os.path.join(self.tmp_dir, ".claude", "skills", "acies-submittal-markups", "SKILL.md"))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(self.tmp_dir, ".codex", "skills", "acies-submittal-markups", "SKILL.md"))
        )

    def test_build_codex_daily_automation_prompt_mentions_queue_and_readonly_tasks(self):
        prompt = las.build_codex_daily_automation_prompt(self.tmp_dir)
        self.assertIn("Outlook Email connector", prompt)
        self.assertIn("intake_queue", prompt)
        self.assertIn("NEVER edit `tasks.json` directly", prompt)


class PanelScheduleActionTests(unittest.TestCase):
    def test_extracts_and_strips_panel_schedule_export_action(self):
        reply = (
            "I prepared **LP-AA (Existing)** for project `260944`.\n\n"
            "```json\n"
            + json.dumps(
                {
                    "panelScheduleExport": {
                        "projectId": "260944",
                        "outputPath": "C:/Users/JacobH/Documents/Local Projects/260944/Electrical/260944 Panels.xlsx",
                        "mode": "auto",
                        "panels": [
                            {
                                "panelName": "Panel LP-AA",
                                "condition": "EXISTING",
                                "voltage": "480/277V",
                                "phase": 3,
                                "wire": 4,
                                "busRating": "100A",
                                "mainType": "MLO",
                                "mounting": "SURFACE",
                                "enclosure": "NEMA 1",
                                "aicRating": "22kAIC",
                                "fedFrom": "DP-AA (100A/3P)",
                                "circuits": [
                                    {
                                        "circuitNumber": 1,
                                        "description": "Lighting - Floor",
                                        "breakerAmps": "20",
                                        "poles": 1,
                                        "loadType": "C",
                                        "va": 250,
                                    },
                                    {
                                        "circuitNumber": 8,
                                        "description": "EUH-1",
                                        "breakerAmps": "25",
                                        "poles": 1,
                                        "loadType": "D",
                                        "phaseKva": [4.8],
                                    },
                                    {
                                        "circuitNumber": 7,
                                        "description": "SPARE",
                                        "breakerAmps": "20",
                                        "poles": 1,
                                    },
                                ],
                            }
                        ],
                    }
                },
                indent=2,
            )
            + "\n```"
        )

        actions = las.extract_agent_actions_from_text(reply)
        ps = actions["panelScheduleExport"]
        self.assertIsNotNone(ps)
        self.assertEqual("260944", ps["projectId"])
        self.assertEqual("auto", ps["mode"])
        self.assertEqual(1, ps["panelCount"])

        pnl = ps["panels"][0]
        self.assertEqual("LP-AA", pnl["panelName"])
        self.assertEqual("100A MLO", pnl["mainRequirement"])
        self.assertEqual(2, pnl["activeCircuitCount"])
        self.assertEqual(5.05, pnl["connectedKva"])
        self.assertEqual([0.25], pnl["circuits"][0]["phaseKva"])
        self.assertEqual([], pnl["circuits"][1]["phaseKva"])  # ckt 7 SPARE
        self.assertEqual([4.8], pnl["circuits"][2]["phaseKva"])  # ckt 8 EUH-1

        cleaned = las.strip_action_json_blocks(reply)
        self.assertIn("LP-AA (Existing)", cleaned)
        self.assertNotIn("panelScheduleExport", cleaned)

    def test_schema_and_prompt_document_panel_schedule_export(self):
        self.assertIn("panelScheduleExport", las.INTAKE_PROPOSALS_SCHEMA_MD)
        self.assertIn("Template.xlsx", las.INTAKE_PROPOSALS_SCHEMA_MD)
        with tempfile.TemporaryDirectory(prefix="acies-prompt-test-") as tmp_dir:
            svc = las.LocalAgentService(tmp_dir)
            prompt = svc.build_prompt(
                user_message="Make a panel schedule for LP-AA",
                context_info={
                    "scope": "project",
                    "focusedProject": {"id": "260944", "name": "Northville"},
                    "contextSources": [las.CONTEXT_SOURCE_FOLDER],
                    "contextFiles": [{"name": "ACTIVE_PROJECT_CONTEXT.md", "description": "Active project"}],
                },
                is_resuming=False,
            )
        self.assertIn("panelScheduleExport", prompt)
        self.assertIn("read-only", prompt)

        main_src = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("def ai_agent_resolve_panel_schedule_target", main_src)
        self.assertIn("def ai_agent_export_panel_schedule", main_src)

    def test_extracted_panel_schedule_action_exports_to_template_xlsx(self):
        import panel_schedule_ai as psa

        template_path = REPO_ROOT / "CircuitBreakerAI" / "ElectricalPanels" / "Template.xlsx"
        if not template_path.is_file():
            self.skipTest("Template.xlsx not present")

        actions = las.extract_agent_actions_from_text(
            "```json\n"
            + json.dumps(
                {
                    "panelScheduleExport": {
                        "projectId": "260944",
                        "panels": [
                            {
                                "panelName": "LP-AA",
                                "condition": "EXISTING",
                                "voltage": "480/277V",
                                "phase": 3,
                                "wire": 4,
                                "busRating": "100A",
                                "mainType": "MLO",
                                "mounting": "SURFACE",
                                "enclosure": "NEMA 1",
                                "aicRating": "22kAIC",
                                "fedFrom": "DP-AA (100A/3P)",
                                "circuits": [
                                    {"circuitNumber": 1, "description": "LIGHTING - FLOOR", "breakerAmps": "20", "poles": 1, "loadType": "C", "va": 250},
                                    {"circuitNumber": 8, "description": "EUH-1", "breakerAmps": "25", "poles": 1, "loadType": "D", "va": 4800},
                                ],
                            }
                        ],
                    }
                }
            )
            + "\n```"
        )
        ps = actions["panelScheduleExport"]
        self.assertIsNotNone(ps)

        with tempfile.TemporaryDirectory(prefix="acies-ps-export-") as tmp_dir:
            out_path = os.path.join(tmp_dir, "Electrical", "260944 Panels.xlsx")
            normalized = [psa.normalize_extracted_panel(p, idx) for idx, p in enumerate(ps["panels"], start=1)]
            res = psa.export_panels_to_excel(
                panels=normalized,
                output_path=out_path,
                template_path=template_path,
                mode="new",
            )
            self.assertTrue(os.path.isfile(out_path))
            self.assertEqual(["LP-AA"], res["sheets"])


if __name__ == "__main__":
    unittest.main()
