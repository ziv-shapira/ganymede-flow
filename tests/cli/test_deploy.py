"""Deployment: `gmd serve` stops on SIGTERM, and the files in deploy/ agree with each other and with the docs.

No Docker is needed: the files are read as text and the facts that must stay in step are checked.
Run:  python -m pytest tests/cli/test_deploy.py
"""
import re
import signal
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow_cli import cli  # noqa: E402,F401  (imported first: cli and serve_cmd import each other)
from ganymede_flow_cli.commands import serve_cmd  # noqa: E402
from ganymede_flow.project import ServeConfig  # noqa: E402

DEPLOY = ROOT / "deploy"


def read(name: str) -> str:
    return (DEPLOY / name).read_text(encoding="utf-8")


def test_sigterm_stops_the_server_like_ctrl_c():
    previous = serve_cmd._stop_on_sigterm()
    try:
        assert previous is not None, "this test runs in the main thread, where signals can be set"
        with pytest.raises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGTERM)
    finally:
        serve_cmd._restore_sigterm(previous)
    assert signal.getsignal(signal.SIGTERM) is previous            # not left behind for other code


def test_sigterm_handler_is_skipped_off_the_main_thread():
    import threading
    out = []
    t = threading.Thread(target=lambda: out.append(serve_cmd._stop_on_sigterm()))
    t.start()
    t.join()
    assert out == [None]                                           # no crash; nothing to restore
    serve_cmd._restore_sigterm(None)


def test_dockerfile_serves_on_the_container_network_with_the_journal_on_a_volume():
    d = read("Dockerfile")
    cmd = re.search(r"^CMD (\[.*\])$", d, re.M)
    assert cmd and '"gmd", "serve"' in cmd.group(1) and '"0.0.0.0"' in cmd.group(1)     # exec form: gmd is PID 1
    port = re.search(r'"--port", "(\d+)"', cmd.group(1)).group(1)
    assert port == str(ServeConfig().port)                         # the default the docs and the manifest name
    assert f"EXPOSE {port}" in d and f"127.0.0.1:{port}/health" in d      # the health check hits the same port
    assert "GANYMEDE_JOURNAL=/data/journal.db" in d and "VOLUME /data" in d
    assert re.search(r"^USER gmd$", d, re.M)                       # not root
    assert "ANTHROPIC_API_KEY" not in d.replace("-e ANTHROPIC_API_KEY", "")         # no secret baked into the image


def test_compose_keeps_secrets_out_of_the_file_and_the_port_on_loopback():
    c = read("docker-compose.yml")
    assert '"127.0.0.1:8787:8787"' in c                            # published on the host's loopback only
    assert "gmd-data:/data" in c                                   # the Dockerfile's volume
    cfg = ServeConfig()
    for name in ("ANTHROPIC_API_KEY", cfg.token_env, cfg.approver_token_env):
        assert re.search(rf"^\s+- {name}$", c, re.M), f"{name} is passed through by name, without a value"
    assert not re.search(r"(?i)(token|key|secret)\w*\s*[:=]\s*\S+", "\n".join(
        l for l in c.splitlines() if not l.lstrip().startswith("#"))), "no secret value in the compose file"


def test_systemd_unit_uses_loopback_and_a_state_folder():
    u = read("ganymede-flow.service")
    assert re.search(r"^ExecStart=\S*gmd serve --host 127\.0\.0\.1 --port 8787$", u, re.M)
    assert "EnvironmentFile=" in u and "StateDirectory=ganymede-flow" in u
    assert "GANYMEDE_JOURNAL=/var/lib/ganymede-flow/" in u         # StateDirectory's folder
    assert "KillSignal" not in u                                   # SIGTERM, which gmd now handles


def test_dockerignore_keeps_secrets_and_state_out_of_the_image():
    lines = read(".dockerignore").split()
    assert ".env" in lines and ".ganymede" in lines and ".git" in lines


def test_deployment_doc_names_every_deploy_file_and_is_linked():
    doc = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    for f in ("Dockerfile", "docker-compose.yml", "ganymede-flow.service"):
        assert f in doc, f
    assert "docs/deployment.md" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "docs/deployment.md" in (ROOT / "README.md").read_text(encoding="utf-8")
