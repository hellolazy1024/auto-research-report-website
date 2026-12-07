"""Synthetic source/model HTTP responses for the real installed producer path only."""

import html
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx


def start_original_runner(args, token):
    import reportlab
    from research_execution.runner import main
    from sage_vllm_daily.topics.verification import REVIEW_PROMPT

    events = args.state_dir / "controlled-provider-events.jsonl"
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    stamp = now.isoformat().replace("+00:00", "Z")
    original_request = httpx.HTTPTransport.handle_request

    def provider(transport, request):
        if args.budget_origin and str(request.url).startswith(
            args.budget_origin + "/internal/site-budget/"
        ):
            return original_request(transport, request)
        if request.url.host == "export.arxiv.org":
            name = "arxiv"
            response = httpx.Response(
                200,
                text=f"""<feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
              <opensearch:totalResults>1</opensearch:totalResults>
              <opensearch:startIndex>0</opensearch:startIndex>
              <opensearch:itemsPerPage>24</opensearch:itemsPerPage>
              <entry><id>https://arxiv.org/abs/2611.12345v2</id>
                <title>KV Cache Sharing</title><summary>Controlled cache reuse evidence.</summary>
                <published>{stamp}</published><updated>{stamp}</updated>
                <author><name>Controlled Author</name></author><category term="cs.DC"/>
              </entry></feed>""",
            )
        elif request.url.host == "api.github.com":
            name = "github"
            rows = []
            if "repo:vllm-project/vllm-ascend" not in request.url.params["q"]:
                rows = [
                    {
                        "number": 701,
                        "repository_url": "https://api.github.com/repos/vllm-project/vllm",
                        "state": "closed",
                        "title": "KV cache cleanup",
                        "body": "Controlled evidence: change cleanup after a repeated request. No paired performance measurement.",
                        "created_at": stamp,
                        "updated_at": stamp,
                        "closed_at": stamp,
                        "pull_request": {
                            "html_url": "https://github.com/vllm-project/vllm/pull/701",
                            "merged_at": stamp,
                        },
                    }
                ]
            response = httpx.Response(
                200, json={"total_count": len(rows), "incomplete_results": False, "items": rows}
            )
        elif request.url.host == "opencode.ai" and request.method == "POST":
            name = "model"
            messages = json.loads(request.content)["messages"]
            if REVIEW_PROMPT in messages[0]["content"]:
                user = html.unescape(html.unescape(messages[1]["content"]))
                scoped = json.JSONDecoder().raw_decode(user[user.index("{") :])[0]
                output = {
                    "approved": True,
                    "issues": [],
                    "supplementQueries": [],
                    "gapAssessments": [],
                    "prAssessments": [
                        {
                            "sourceId": identity,
                            "verdict": "supported",
                            "relevanceSupported": True,
                            "reason": "Controlled source supports the scoped cleanup change.",
                            "sourceIds": [identity],
                        }
                        for identity in scoped["requiredPRIds"]
                    ],
                }
            else:
                output = {
                    "prDecisions": [
                        {
                            "sourceId": "pr-vllm-701",
                            "relevance": "direct",
                            "reason": "The controlled description changes repeated-request cache cleanup.",
                            "problem": "Repeated requests require cache cleanup.",
                            "optimization": "Change repeated-request cache cleanup.",
                            "effects_and_limits": "No paired performance measurement is present in this controlled source.",
                        }
                    ],
                    "gaps": [],
                }
            response = httpx.Response(
                200,
                json={
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 20,
                        "opencode": {"billing_source": "go", "list_cost": "0.00001"},
                    },
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": json.dumps(output)},
                            "finish_reason": "stop",
                        }
                    ],
                },
            )
        else:
            # No real transport, proxy or network fallback is available in this harness.
            raise AssertionError("Unexpected external destination in controlled producer")
        # Metadata only; never record prompts, query strings, credentials or reports.
        with events.open("a") as stream:
            stream.write(json.dumps({"testOnly": True, "provider": name}) + "\n")
        return response

    httpx.HTTPTransport.handle_request = provider
    # The config contains generated synthetic credentials and only isolated paths.
    # ReportLab's bundled test font yields a real PDF; this does not validate CJK layout.
    settings = {
        "ENGINE_DATA_DIR": str(args.state_dir),
        "ENGINE_SERVER_TOKEN": token,
        "ENGINE_MINIMUM_FREE_BYTES": "0",
        "RESEARCH_MODEL_BACKEND": "opencode-go",
        "OPENCODE_GO_API_KEY": "controlled-no-network-model-key",
        "TOPIC_PDF_FONT": str(Path(reportlab.__file__).parent / "fonts/Vera.ttf"),
    }
    if args.budget_origin:
        settings["ENGINE_SITE_BUDGET_ORIGIN"] = args.budget_origin
    config = args.state_dir / "controlled-runner.json"
    config.write_text(json.dumps(settings))
    config.chmod(0o600)
    sys.argv = ["research-execution", "--config", str(config), "--port", str(args.port)]
    main()
