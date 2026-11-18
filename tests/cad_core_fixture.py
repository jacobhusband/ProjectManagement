"""Run a CAD test script with a fresh, disposable AutoCAD profile."""
from pathlib import Path
import subprocess
import tempfile


def run_core(args, **options):
    with tempfile.TemporaryDirectory(prefix="acies-fixture-") as folder:
        return subprocess.run([*args, "/isolate", Path(folder).name, folder], **options)
