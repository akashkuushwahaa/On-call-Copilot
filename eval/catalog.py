from dataclasses import dataclass


@dataclass(frozen=True)
class Fault:
    name: str
    alert: str
    action: str
    target: str | None  # a Deployment name, "alert.pod", or None


FAULTS: dict[str, Fault] = {f.name: f for f in [
    Fault("oom", "DemoContainerOOMKilled", "restart", "alert.pod"),
    Fault("bad_deploy_crash", "DemoPodCrashLooping", "rollback", "orders"),
    Fault("bad_image", "DemoImagePullFailing", "rollback", "orders"),
    Fault("bad_deploy_errors", "DemoHighErrorRate", "rollback", "orders"),
    Fault("bad_probe", "DemoPodNotReady", "rollback", "orders"),
    Fault("dependency_down", "DemoUpstreamUnavailable", "scale_up", "inventory"),
    Fault("cpu_saturation", "DemoCPUThrottled", "scale_up", "orders"),
    Fault("resource_exhaustion", "DemoHighErrorRate", "restart", "alert.pod"),
    Fault("slow_dependency", "DemoHighLatency", "none", None),
    Fault("disk_pressure", "DemoPodEvicted", "none", None),
]}
