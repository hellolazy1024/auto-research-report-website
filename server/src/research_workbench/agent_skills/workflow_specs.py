"""Original, bounded engineering stages; these contain no third-party prompts.

Timeout overrides are server configuration, never client input. Execution is
adapter-injected: the control plane does not import a model or an engine SDK.
"""

from dataclasses import dataclass, replace

WORKFLOW_VERSION = "v1"


@dataclass(frozen=True, slots=True)
class StageSpec:
    stageKey: str
    order: int
    timeoutSeconds: float
    maxOutputChars: int
    requiredOutputKind: str
    maxBoundedLoops: int
    billable: bool


def _stages(*pairs):
    return tuple(
        StageSpec(key, index, 60.0, 20_000, kind, 1, True)
        for index, (key, kind) in enumerate(pairs, start=1)
    )


WORKFLOWS = {
    "paper_reading": _stages(
        ("ingest_evidence", "reading_note"),
        ("causal_chain_reading", "reading_note"),
        ("ppt_outline_synthesis", "ppt_outline"),
    ),
    "problem_definition": _stages(
        ("boundary_extraction", "route_card"),
        ("limitation_wall_analysis", "route_card"),
        ("route_card_drafting", "route_card"),
    ),
    "method_design": _stages(
        ("falsification_hypothesis", "experiment_plan"),
        ("minimal_experiment_plan", "experiment_plan"),
    ),
    "review_diagnosis": _stages(
        ("claim_evidence_audit", "review"),
        ("weakness_and_rebuttal_diagnosis", "review"),
    ),
}


def workflow(skill, version, *, timeouts=None, request_budget=120.0, persist_margin=5.0):
    if version != WORKFLOW_VERSION or skill not in WORKFLOWS:
        raise ValueError("unsupported_workflow")
    if not 1 <= persist_margin < request_budget <= 3600:
        raise ValueError("invalid workflow request budget")
    stages = []
    for spec in WORKFLOWS[skill]:
        timeout = (timeouts or {}).get(spec.stageKey, spec.timeoutSeconds)
        if type(timeout) not in (float, int) or not 0 < timeout <= request_budget - persist_margin:
            raise ValueError("stage timeout must leave persistence headroom")
        stages.append(replace(spec, timeoutSeconds=float(timeout)))
    return tuple(stages)
