import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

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
    assert "memory: 600Mi" in ollama["Deployment"] and "memory: 1536Mi" in ollama["Deployment"]
    assert "app: oncall-copilot\n" in ollama["NetworkPolicy"] and "port: 11434" in ollama["NetworkPolicy"]
    out = "\n---".join(docs)
    assert '{name: TRIAGE_MODEL, value: "ollama:oncall-triage:0.6b"}' in out
    assert '{name: OLLAMA_HOST, value: "http://oncall-copilot-ollama:11434"}' in out


def test_chart_strategies_are_recreate_and_clear_rolling_update():
    strategies = {d["metadata"]["name"]: d["spec"]["strategy"] for d in yaml.safe_load_all(render())
                  if d and d["kind"] == "Deployment"}
    assert strategies == {n: {"type": "Recreate", "rollingUpdate": None}
                          for n in ("oncall-copilot", "oncall-copilot-redis", "oncall-copilot-ollama")}


def test_chart_copilot_webhook_token_env():
    deploy = next(d for d in yaml.safe_load_all(render())
                  if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "oncall-copilot")
    env = {e["name"]: e for e in deploy["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["WEBHOOK_TOKEN"]["valueFrom"]["secretKeyRef"] == {
        "name": "oncall-copilot-secrets", "key": "WEBHOOK_TOKEN", "optional": True}


def test_kps_values_webhook_auth():
    values = yaml.safe_load((CHART.parents[1] / "deploy" / "kube-prometheus-values.yaml").read_text(encoding="utf-8"))
    am = values["alertmanager"]
    assert "oncall-copilot-webhook" in am["alertmanagerSpec"]["secrets"]
    receiver = next(r for r in am["config"]["receivers"] if r["name"] == "copilot")
    auth = receiver["webhook_configs"][0]["http_config"]["authorization"]
    assert auth["type"] == "Bearer"
    assert auth["credentials_file"] == "/etc/alertmanager/secrets/oncall-copilot-webhook/token"


def _ollama_deploy(*args):
    return next(d for d in yaml.safe_load_all(render(*args))
                if d and d["kind"] == "Deployment" and d["metadata"]["name"] == "oncall-copilot-ollama")


def test_ollama_pulls_missing_model_from_hf():
    c = _ollama_deploy("--set", "ollama.pull=hf.co/u/r:Q4_K_M")["spec"]["template"]["spec"]["containers"][0]
    script = c["lifecycle"]["postStart"]["exec"]["command"][-1]
    env = {e["name"]: e["value"] for e in c["env"]}
    assert env["PULL"] == "hf.co/u/r:Q4_K_M" and env["MODEL"] == "oncall-triage:0.6b"
    assert 'ollama show "$MODEL"' in script and 'ollama pull "$PULL"' in script and 'ollama cp "$PULL" "$MODEL"' in script
    assert script.rstrip().endswith("exit 0")  # a failed pull must not crash-loop Ollama: triage falls back


def test_ollama_no_pull_when_unset():
    c = _ollama_deploy("--set", "ollama.pull=")["spec"]["template"]["spec"]["containers"][0]
    assert "lifecycle" not in c and "PULL" not in {e["name"] for e in c["env"]}
