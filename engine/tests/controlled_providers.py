"""Run the installed engine while controlling only external HTTP responses."""

import json
import sys
from pathlib import Path

import httpx
from frozen_research_http import FrozenResearchHTTP


def start_original_runner(args, token):
    import reportlab
    from research_execution.runner import main
    from sage_vllm_daily.topics import query

    events = args.state_dir / "controlled-provider-events.jsonl"
    fixture = FrozenResearchHTTP()
    original_request = httpx.HTTPTransport.handle_request

    def provider(transport, request):
        if args.budget_origin and str(request.url).startswith(
            args.budget_origin + "/internal/site-budget/"
        ):
            return original_request(transport, request)
        response = fixture.external(request)
        with events.open("a") as stream:
            stream.write(json.dumps({"testOnly": True, "provider": fixture.events[-1]}) + "\n")
        return response

    httpx.HTTPTransport.handle_request = provider
    query.MINIMUM_INTERVAL_SECONDS = 0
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
