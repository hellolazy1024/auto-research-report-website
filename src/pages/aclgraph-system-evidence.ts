// Reading placement only; findings and boundaries come from card evidence.
export const systemEvidence: Record<string, { primary: string; relations: string[] }> = {
  "pr-vllm-67279": {
    "primary": "cleanup",
    "relations": [
      "cleanup",
      "release"
    ]
  },
  "paper-zeng2025medusa": {
    "primary": "reuse",
    "relations": [
      "reuse",
      "bind"
    ]
  },
  "paper-liu2026foundry": {
    "primary": "bind",
    "relations": [
      "bind",
      "reuse",
      "capture"
    ]
  },
  "pr-vllm-ascend-21921": {
    "primary": "dispatch",
    "relations": [
      "capture",
      "dispatch"
    ]
  },
  "paper-zeng2026gcr": {
    "primary": "restore",
    "relations": [
      "restore"
    ]
  },
  "pr-vllm-67583": {
    "primary": "cleanup",
    "relations": [
      "cleanup",
      "serve"
    ]
  },
  "paper-kabakibo2026breakingice": {
    "primary": "capture",
    "relations": [
      "capture",
      "reuse"
    ]
  },
  "pr-vllm-ascend-22754": {
    "primary": "reuse",
    "relations": [
      "reuse"
    ]
  }
};
