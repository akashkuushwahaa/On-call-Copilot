"""Fail unless rendered RBAC is: read-only ClusterRoles, narrow namespaced write Roles.
Usage: helm template x charts/oncall-copilot | uv run python scripts/check-rbac.py"""
import sys

import yaml

READ = {"get", "list", "watch"}
errs = []
n_cluster = 0
docs = []
for d in yaml.safe_load_all(sys.stdin):
    if d and d.get("kind") == "List":
        docs += d.get("items") or []
    elif d:
        docs.append(d)
for d in docs:
    kind, name = d.get("kind"), d.get("metadata", {}).get("name")
    if kind not in ("ClusterRole", "Role"):
        continue
    n_cluster += kind == "ClusterRole"
    for r in d.get("rules") or []:
        verbs, res = set(r.get("verbs", [])), set(r.get("resources", []))
        if kind == "ClusterRole" and "secrets" in res:
            errs.append(f"ClusterRole {name}: must not name secrets")
        if kind == "ClusterRole" and not verbs <= READ:
            errs.append(f"ClusterRole {name}: non-read verbs {sorted(verbs - READ)}")
        if kind == "Role":
            if not verbs <= READ | {"patch", "delete"}:
                errs.append(f"Role {name}: forbidden verbs {sorted(verbs - READ - {'patch', 'delete'})}")
            if not res <= {"deployments", "pods"}:
                errs.append(f"Role {name}: forbidden resources {sorted(res - {'deployments', 'pods'})}")
            if "delete" in verbs and res != {"pods"}:
                errs.append(f"Role {name}: delete only allowed on pods, got {sorted(res)}")
            if "patch" in verbs and res != {"deployments"}:
                errs.append(f"Role {name}: patch only allowed on deployments, got {sorted(res)}")
if not n_cluster:
    errs.append("no ClusterRole rendered")
if errs:
    print("\n".join(errs), file=sys.stderr)
    sys.exit(1)
print("RBAC ok")
