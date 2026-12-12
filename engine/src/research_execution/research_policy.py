"""Private research-only limits and the exact opt-in upstream P2 contract."""

import inspect
import json
import os
from dataclasses import dataclass, replace

ENV_KEYS = frozenset(
    {
        "RESEARCH_STAGE_POLICY",
        "RESEARCH_MAX_ATTEMPTS",
        "RESEARCH_MAX_SECONDS",
        "RESEARCH_MAX_TOKENS",
        "RESEARCH_TIMEOUT_SECONDS",
        "RESEARCH_STAGE_ROUTES",
    }
)
STAGES = ("planning", "reading", "synthesis", "review")
EFFORTS = {"deepseek-v4.1-flash": {"none", "high"}, "kimi-k3.1-pro": {"high", "max"}}


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("research limit out of bounds")
    return value


@dataclass(frozen=True)
class ResearchRoute:
    model: str
    reasoning_effort: str
    max_tokens: int
    timeout_seconds: int
    stage_tokens: int

    def __post_init__(self):
        if (
            not isinstance(self.model, str)
            or self.model not in EFFORTS
            or not isinstance(self.reasoning_effort, str)
            or self.reasoning_effort not in EFFORTS[self.model]
        ):
            raise ValueError("unreviewed research route")
        integer(self.max_tokens, 1, 16384)
        integer(self.timeout_seconds, 1, 240)
        integer(self.stage_tokens, self.max_tokens, 128000)


@dataclass(frozen=True)
class ResearchExecutionConfig:
    max_tokens: int = 16384
    timeout_seconds: int = 240
    max_seconds: int = 1800
    max_attempts: int = 64
    stage_policy: bool = False
    planning: ResearchRoute = ResearchRoute("deepseek-v4.1-flash", "none", 4096, 90, 32000)
    reading: ResearchRoute = ResearchRoute("kimi-k3.1-pro", "high", 8192, 180, 64000)
    synthesis: ResearchRoute = ResearchRoute("kimi-k3.1-pro", "high", 16384, 240, 96000)
    review: ResearchRoute = ResearchRoute("kimi-k3.1-pro", "high", 8192, 180, 64000)

    def __post_init__(self):
        integer(self.max_tokens, 1, 16384)
        integer(self.timeout_seconds, 1, 240)
        integer(self.max_seconds, 1, 2400)
        integer(self.max_attempts, 24, 64)
        if type(self.stage_policy) is not bool or any(
            not isinstance(getattr(self, stage), ResearchRoute) for stage in STAGES
        ):
            raise ValueError("invalid research policy")

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        switch = env.get("RESEARCH_STAGE_POLICY", "0")
        if switch not in {"0", "1"}:
            raise ValueError("RESEARCH_STAGE_POLICY must be 0 or 1")
        values = {"stage_policy": switch == "1"}
        for name in ("max_tokens", "timeout_seconds", "max_seconds", "max_attempts"):
            raw = env.get("RESEARCH_" + name.upper())
            if raw is not None:
                if (
                    not isinstance(raw, str)
                    or not raw.isascii()
                    or not raw.isdecimal()
                    or len(raw) > 8
                ):
                    raise ValueError("invalid research limit")
                values[name] = int(raw)
        config = cls(**values)
        if "RESEARCH_STAGE_ROUTES" not in env:
            return config
        raw = env["RESEARCH_STAGE_ROUTES"]
        if not config.stage_policy or not isinstance(raw, str) or len(raw) > 8192:
            raise ValueError("research routes require the P2 opt-in")

        def pairs(items):
            value = {}
            for key, item in items:
                if key in value:
                    raise ValueError("duplicate research route field")
                value[key] = item
            return value

        try:
            routes = json.loads(raw, object_pairs_hook=pairs)
        except RecursionError:
            raise ValueError("invalid research route depth") from None
        if not isinstance(routes, dict) or set(routes) - set(STAGES):
            raise ValueError("invalid research stages")
        fields = set(ResearchRoute.__dataclass_fields__)
        overrides = {}
        for stage, route in routes.items():
            if not isinstance(route, dict) or set(route) - fields:
                raise ValueError("invalid research route fields")
            overrides[stage] = replace(getattr(config, stage), **route)
        return replace(config, **overrides)

    def upstream_policy(self, client_type):
        if not self.stage_policy:
            return None
        import sage_vllm_daily.config as upstream

        if (
            not hasattr(upstream, "ResearchStagePolicy")
            or not hasattr(upstream, "ResearchStageConfig")
            or "research_stage_policy" not in inspect.signature(client_type).parameters
        ):
            raise ValueError("P2 research policy requires a compatible reviewed producer")
        routes = {}
        for stage in STAGES:
            route = getattr(self, stage)
            bounded = replace(
                route,
                max_tokens=min(route.max_tokens, self.max_tokens),
                timeout_seconds=min(route.timeout_seconds, self.timeout_seconds),
            )
            routes[stage] = upstream.ResearchStageConfig(**vars(bounded))
        return upstream.ResearchStagePolicy(
            **routes,
            max_attempts=self.max_attempts,
            reading_reserve=1,
            synthesis_reserve=2,
            review_reserve=2,
        )
