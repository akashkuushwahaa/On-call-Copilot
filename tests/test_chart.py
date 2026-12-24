import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="helm not installed")

CHART = Path(__file__).parents[1] / "charts" / "oncall-copilot"


def render(*args):
    return subprocess.run(["helm", "template", "x", str(CHART), *args], capture_output=True, text=True, check=True).stdout


def test_ollama_disabled_renders_nothing_extra():
    out = render("--set", "ollama.enabled=false")
    assert "ollama" not in out.lower() and "TRIAGE_MODEL" not in out


def test_ollama_enabled_renders_server_and_copilot_env():
    docs = render("--set", "ollama.enabled=true").split("\n---")
    ollama = {d.split("\nkind: ")[1].split("\n")[0]: d for d in docs if "\n  name: oncall-copilot-ollama\n" in d}
    assert set(ollama) == {"Deployment", "Service", "PersistentVolumeClaim", "NetworkPolicy"}
    assert "storage: 2Gi" in ollama["PersistentVolumeClaim"]
    assert "mountPath: /root/.ollama" in ollama["Deployment"]
    for name, value in (("CONTEXT_LENGTH", "1024"), ("NUM_PARALLEL", "1"), ("KEEP_ALIVE", "-1")):
        assert f'{{name: OLLAMA_{name}, value: "{value}"}}' in ollama["Deployment"]
    assert "memory: 600Mi" in ollama["Deployment"] and "memory: 1Gi" in ollama["Deployment"]
    assert "app: oncall-copilot\n" in ollama["NetworkPolicy"] and "port: 11434" in ollama["NetworkPolicy"]
    out = "\n---".join(docs)
    assert '{name: TRIAGE_MODEL, value: "ollama:oncall-triage:0.6b"}' in out
    assert '{name: OLLAMA_HOST, value: "http://oncall-copilot-ollama:11434"}' in out
