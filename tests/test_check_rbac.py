import pathlib
import subprocess
import sys

SCRIPT = pathlib.Path(__file__).parent.parent / "scripts" / "check-rbac.py"
OK_CR = "kind: ClusterRole\nmetadata: {name: r}\nrules:\n- {apiGroups: [''], resources: [pods], verbs: [get]}\n"


def run(doc):
    return subprocess.run([sys.executable, str(SCRIPT)], input=doc, capture_output=True, text=True, check=False)


def test_ok():
    assert run(OK_CR).returncode == 0


def test_cluster_role_with_secrets_fails():
    p = run(OK_CR.replace("[pods]", "[secrets]"))
    assert p.returncode == 1 and "secrets" in p.stderr


def test_list_kind_is_checked():
    doc = "kind: List\nitems:\n- " + OK_CR.replace("[pods]", "[secrets]").replace("\n", "\n  ")
    assert run(doc).returncode == 1
    assert run("kind: List\nitems:\n- " + OK_CR.replace("\n", "\n  ")).returncode == 0


def test_null_rules_do_not_crash():
    p = run(OK_CR + "---\nkind: Role\nmetadata: {name: x}\nrules:\n")
    assert p.returncode == 0 and "Traceback" not in p.stderr
