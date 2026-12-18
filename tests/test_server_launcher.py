"""End-to-end tests for the caching server launcher and publish_server.ps1."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLISH_SCRIPT = REPO_ROOT / "build-config" / "publish_server.ps1"


def _make_fake_portable_zip(dest_zip: Path, version_marker: str, *, extra_entries=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ACIES Scheduler/ACIES Scheduler.exe", f"exe-{version_marker}".encode("utf-8"))
        zf.writestr("ACIES Scheduler/acies-pdf-tools.exe", f"helper-{version_marker}".encode("utf-8"))
        zf.writestr(
            "ACIES Scheduler/ACIES Scheduler.exe.config",
            '<configuration><runtime><loadFromRemoteSources enabled="true" /></runtime></configuration>',
        )
        zf.writestr("ACIES Scheduler/_internal/VERSION", version_marker)
        for name, content in (extra_entries or {}).items():
            zf.writestr(name, content)
    raw = buf.getvalue()
    dest_zip.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _run_publish(target_dir: Path, zip_path: Path, *, extra_args=None):
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(PUBLISH_SCRIPT),
        "-TargetDir",
        str(target_dir),
        "-ZipPath",
        str(zip_path),
    ]
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def _run_launcher(launcher_exe: Path, cache_dir: Path, *, source_dir=None):
    env = os.environ.copy()
    env["ACIES_LAUNCHER_CACHE_DIR"] = str(cache_dir)
    env["ACIES_LAUNCHER_NO_UI"] = "1"
    env["ACIES_LAUNCHER_SYNC_ONLY"] = "1"
    if source_dir is not None:
        env["ACIES_LAUNCHER_SOURCE_DIR"] = str(source_dir)
    else:
        env.pop("ACIES_LAUNCHER_SOURCE_DIR", None)
    return subprocess.run(
        [str(launcher_exe)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


@unittest.skipUnless(sys.platform == "win32", "Windows-only server launcher tests")
class ServerLauncherEndToEndTests(unittest.TestCase):
    def test_publish_sync_cache_update_offline_and_copied_exe_fallback(self):
        with tempfile.TemporaryDirectory(prefix="acies-server-launcher-") as tmp:
            root = Path(tmp)
            server_dir = root / "ServerShare"
            cache_dir = root / "LocalCache"
            desktop_dir = root / "UserDesktop"
            server_dir.mkdir()
            desktop_dir.mkdir()

            # 1. Publish v1 to simulated server folder.
            zip_v1 = root / "v1.zip"
            sha_v1, _ = _make_fake_portable_zip(zip_v1, "2.5.3")
            pub1 = _run_publish(server_dir, zip_v1)
            self.assertEqual(0, pub1.returncode, pub1.stdout + "\n" + pub1.stderr)

            launcher_exe = server_dir / "ACIES Scheduler.exe"
            payload_dir = server_dir / "_acies-scheduler"
            manifest_path = payload_dir / "manifest.json"
            self.assertTrue(launcher_exe.is_file())
            self.assertTrue(manifest_path.is_file())
            # Launcher should stay tiny (< 256 KB).
            self.assertLess(launcher_exe.stat().st_size, 256 * 1024)

            manifest1 = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(sha_v1, manifest1["sha256"])
            build_id_1 = manifest1["buildId"]

            # 2. First launch syncs v1 into local cache.
            res1 = _run_launcher(launcher_exe, cache_dir)
            self.assertEqual(0, res1.returncode, res1.stdout + "\n" + res1.stderr)
            synced_exe_1 = Path(res1.stdout.strip())
            self.assertTrue(synced_exe_1.is_file())
            self.assertEqual("exe-2.5.3", synced_exe_1.read_text(encoding="utf-8"))
            self.assertEqual(build_id_1, (cache_dir / "current.txt").read_text(encoding="utf-8").strip())

            # 3. Second launch hits fast path without re-extracting (marker survives).
            fast_marker = synced_exe_1.parent / "cache-hit.marker"
            fast_marker.write_text("still-here", encoding="utf-8")
            res2 = _run_launcher(launcher_exe, cache_dir)
            self.assertEqual(0, res2.returncode, res2.stdout + "\n" + res2.stderr)
            self.assertEqual(synced_exe_1, Path(res2.stdout.strip()))
            self.assertTrue(fast_marker.is_file())

            # 4. Copying ACIES Scheduler.exe by itself to Desktop still finds server via fallback.
            desktop_exe = desktop_dir / "ACIES Scheduler.exe"
            shutil.copy2(launcher_exe, desktop_exe)
            res_desktop = _run_launcher(desktop_exe, cache_dir)
            self.assertEqual(0, res_desktop.returncode, res_desktop.stdout + "\n" + res_desktop.stderr)
            self.assertEqual(synced_exe_1, Path(res_desktop.stdout.strip()))

            # 5. Publish v2 -> launcher updates cache and prunes v1 cache folder.
            zip_v2 = root / "v2.zip"
            sha_v2, _ = _make_fake_portable_zip(zip_v2, "2.5.4")
            pub2 = _run_publish(server_dir, zip_v2)
            self.assertEqual(0, pub2.returncode, pub2.stdout + "\n" + pub2.stderr)
            manifest2 = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(sha_v2, manifest2["sha256"])
            build_id_2 = manifest2["buildId"]
            self.assertNotEqual(build_id_1, build_id_2)

            res3 = _run_launcher(desktop_exe, cache_dir)
            self.assertEqual(0, res3.returncode, res3.stdout + "\n" + res3.stderr)
            synced_exe_2 = Path(res3.stdout.strip())
            self.assertEqual("exe-2.5.4", synced_exe_2.read_text(encoding="utf-8"))
            self.assertEqual(build_id_2, (cache_dir / "current.txt").read_text(encoding="utf-8").strip())
            self.assertFalse((cache_dir / "versions" / build_id_1).exists())

            # 6. Offline fallback: remove server share; copied launcher still launches cached v2.
            shutil.rmtree(server_dir)
            res_offline = _run_launcher(desktop_exe, cache_dir)
            self.assertEqual(0, res_offline.returncode, res_offline.stdout + "\n" + res_offline.stderr)
            self.assertEqual(synced_exe_2, Path(res_offline.stdout.strip()))

    def test_launcher_rejects_bad_sha256_and_zip_slip(self):
        with tempfile.TemporaryDirectory(prefix="acies-server-sec-") as tmp:
            root = Path(tmp)
            server_dir = root / "ServerShare"
            cache_dir = root / "LocalCache"
            server_dir.mkdir()

            # Stage a valid launcher first.
            good_zip = root / "good.zip"
            _make_fake_portable_zip(good_zip, "2.5.3")
            pub = _run_publish(server_dir, good_zip)
            self.assertEqual(0, pub.returncode, pub.stdout + "\n" + pub.stderr)
            launcher_exe = server_dir / "ACIES Scheduler.exe"
            payload_dir = server_dir / "_acies-scheduler"
            manifest_path = payload_dir / "manifest.json"

            # Corrupt manifest SHA-256 -> launcher must fail and not write current.txt.
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["sha256"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            bad_hash_res = _run_launcher(launcher_exe, cache_dir)
            self.assertNotEqual(0, bad_hash_res.returncode)
            self.assertIn("SHA-256", bad_hash_res.stderr)
            self.assertFalse((cache_dir / "current.txt").exists())

            # Zip-slip attack -> launcher must reject and never create escaped file.
            evil_zip = payload_dir / "evil.zip"
            evil_sha, evil_len = _make_fake_portable_zip(
                evil_zip,
                "2.5.9",
                extra_entries={"../../escaped.txt": "pwned"},
            )
            manifest = {
                "version": "2.5.9",
                "buildId": "2.5.9-evil",
                "zipFile": "evil.zip",
                "zipBytes": evil_len,
                "sha256": evil_sha,
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            evil_res = _run_launcher(launcher_exe, cache_dir)
            self.assertNotEqual(0, evil_res.returncode)
            self.assertIn("Unsafe path", evil_res.stderr)
            self.assertFalse((cache_dir / "current.txt").exists())
            self.assertFalse((cache_dir / "escaped.txt").exists())
            self.assertFalse((root / "escaped.txt").exists())


if __name__ == "__main__":
    unittest.main()
