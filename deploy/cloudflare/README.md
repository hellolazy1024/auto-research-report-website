# Cache public report indexes at the edge

The workbench origin returns `public, max-age=0, s-maxage=60` for verified public report indexes. The Cache Rule makes the catalog, full flow index and lightweight flow summary eligible at Cloudflare. The edge follows the origin's shared TTL, and browsers continue to revalidate against the edge. On older releases the summary returns `404` with `no-store`. The expression is limited to the exact workbench host and paths with an empty query string. Use the existing default cache key.

## Deploy the rule

Find the zone's `http_request_cache_settings` entry point and check for the rule with ref `workbench_public_report_indexes`. Add the [rule payload](workbench-report-index-cache.json) to that ruleset with `POST /zones/{zone_id}/rulesets/{ruleset_id}/rules`. Update it with `PATCH /zones/{zone_id}/rulesets/{ruleset_id}/rules/{rule_id}` if the ref already exists. Check overlapping rules and their ordering with Cloudflare Trace. Keep the existing ruleset and its other rules. [Cloudflare API guide](https://developers.cloudflare.com/cache/how-to/cache-rules/create-api/)

## Verify and purge after publishing

Once the origin switches to the validated report snapshot, purge the canonical URLs in a single request under the zone. Follow the same sequence after restoring a previous snapshot.

```sh
curl --fail-with-body --silent --show-error \
  --header "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  --json '{"files":["https://workbench.sage.org.ai/word-reports/catalog.json","https://workbench.sage.org.ai/word-reports/flow-index.json","https://workbench.sage.org.ai/word-reports/flow-summary.json"]}' \
  "https://api.cloudflare.com/client/v4/zones/$CLOUDFLARE_ZONE_ID/purge_cache"
```

Check for `success: true` in the response. Use the canonical URLs to warm and probe the edge. Add `flow-summary` to the loop after the first snapshot that includes it is published. Make the requests from the same location within the 60-second TTL.

```sh
for index in catalog flow-index; do
  for attempt in 1 2; do
    curl --fail --silent --show-error --compressed --dump-header - --output /dev/null \
      --write-out 'TTFB %{time_starttransfer}s\n' \
      "https://workbench.sage.org.ai/word-reports/$index.json"
  done
done
```

Compare the Cloudflare location in `CF-Ray`, and record `CF-Cache-Status`, `Age` and TTFB. Expect a `HIT` on the repeated GET in the same location. In a browser, verify that statically published reports still resolve to the version recorded in the catalog and that index entries point to each day's current version. Also verify a normal page navigation, which revalidates the index. Use Cloudflare Trace for a query-string probe and `/api/session` to verify that the rule matches only the intended requests.

To roll back the edge change, disable the rule by ID and purge the same URLs. [Cloudflare cache purge](https://developers.cloudflare.com/cache/how-to/purge-cache/purge-by-single-file/)
