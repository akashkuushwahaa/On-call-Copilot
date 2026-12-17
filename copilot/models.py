from typing import Literal

from pydantic import BaseModel

Category = Literal[
    "oom", "bad_deploy_crash", "bad_image", "bad_deploy_errors", "bad_probe",
    "dependency_down", "cpu_saturation", "resource_exhaustion", "slow_dependency",
    "disk_pressure", "unknown",
]
Action = Literal["rollback", "restart", "scale_up", "none"]


class Alert(BaseModel):
    fingerprint: str
    alertname: str
    namespace: str
    pod: str | None
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: str


class Triage(BaseModel):
    category: Category
    confidence: float


class EvidenceItem(BaseModel):
    source: str
    text: str


class Evidence(BaseModel):
    items: list[EvidenceItem]

    def as_text(self) -> str:
        return "\n".join(f"[{i.source}] {i.text}" for i in self.items)


class Diagnosis(BaseModel):
    category: Category
    root_cause: str
    quotes: list[str]
    action: Action
    target: str | None  # Deployment name (rollback/scale_up) or pod name (restart)
