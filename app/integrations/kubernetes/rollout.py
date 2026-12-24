"""Whether a Deployment has finished rolling out, read from its own status like ``kubectl rollout status``."""


def rolled_out(deployment: dict) -> bool:
    """Every replica runs the newest template and is available."""
    meta, spec, status = deployment.get("metadata") or {}, deployment.get("spec") or {}, deployment.get("status") or {}
    wanted = spec.get("replicas", 1)
    return (status.get("observedGeneration", 0) >= meta.get("generation", 0)
            and status.get("updatedReplicas", 0) == wanted
            and status.get("replicas", 0) == wanted
            and status.get("availableReplicas", 0) == wanted)


def stalled(deployment: dict) -> str | None:
    """The Deployment's own reason for giving up on the rollout, once it has."""
    for c in (deployment.get("status") or {}).get("conditions") or []:
        if c.get("type") == "Progressing" and c.get("status") == "False":
            return c.get("message") or c.get("reason") or "the rollout stopped"
    return None
