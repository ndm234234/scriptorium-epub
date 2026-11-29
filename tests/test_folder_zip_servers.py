"""Starts each Python server and runs the `POST /__zip` contract against it."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sync_servers import SH, _find, _free_port, _library  # noqa: E402
from zip_contract import run_zip_contract  # noqa: E402


@pytest.mark.parametrize("kind", ["serve", "serve --gate", SH("Open Library.sh"), SH("Open Library (network).sh")])
def test_zip_contract(tmp_path, kind):
    lib = _library(tmp_path)
    env = dict(os.environ, LIBRARY_NO_BROWSER="1")
    gated = "gate" in kind or "network" in kind
    if kind.startswith("serve"):
        port = _free_port()
        cmd = [sys.executable, str(lib / "library_sync.py"), "--serve", str(lib), "--port", str(port)]
        if gated:
            cmd.append("--gate")
        ports = [port]
    else:
        ports = range(48765, 48785) if kind == "Open Library.sh" else range(48865, 48885)
        cmd = ["sh", str(lib / kind)]
    proc = subprocess.Popen(cmd, cwd=lib, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        port = _find(lib, ports, proc)
        assert run_zip_contract(f"http://127.0.0.1:{port}", lib, gated=gated) == []
        assert not (lib / "zip-check").exists()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
