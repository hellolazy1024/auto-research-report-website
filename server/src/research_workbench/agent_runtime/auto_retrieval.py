"""Bounded, explainable intent routing. This module never grants data access."""

import json
import re

LABELS = {
    "kb_decision_search": "本人知识库",
    "public_daily_search": "公开资料",
    "note_lookup": "本人笔记",
    "feedback_lookup": "本人反馈",
}
ALIASES = {
    "public_daily_search": r"公开资料|网站资料|日报|专题|论文|public|papers?",
    "note_lookup": r"笔记|评论|批注|notes?|comments?",
    "feedback_lookup": r"反馈|评价|feedback",
    "kb_decision_search": r"我的报告|本人报告|研究报告|知识库|my reports?|knowledge base",
}


def keywords(query):
    quoted = re.findall(r'[“「"]([^”」"]{1,160})[”」"]', query)
    if quoted:
        return " ".join(quoted)[:512]
    technical = re.findall(r"[A-Za-z][A-Za-z0-9_.+/-]*(?: [A-Za-z][A-Za-z0-9_.+/-]*)*", query)
    technical = [
        word
        for word in technical
        if not re.fullmatch(
            r"(?i)(?:my |find |search |show |and |the |about |in |all |accepted |withdrawn |pending |please |notes?|comments?|feedback|public|papers?|reports?|knowledge base|only|not|do not|explain|compare|with|this|selection|selected text| )+",
            word,
        )
    ]
    if technical:
        # Remove English request scaffolding, preserving topic words.
        words = " ".join(technical)
        words = re.sub(
            r"(?i)\b(my|find|search|show|and|the|about|in|all|accepted|withdrawn|pending|please|notes?|comments?|feedback|public|papers?|reports?|only|not|do|explain|compare|with|this)\b",
            " ",
            words,
        )
        return " ".join(words.split())[:512]
    text = re.sub(
        r"最近[一二三四五六七八九十0-9]*[天周月年]?|今天|昨天|本周|上周|本月|上月|\d{4}-\d{2}-\d{2}",
        " ",
        query,
    )
    for pattern in (
        "|".join(ALIASES.values()),
        r"待补充证据|需要补充证据|未采纳|已采纳|被采纳|待审核|未审核|已撤回|未撤回|有帮助|存在问题|负面|正面|有效",
        r"请帮我|帮我|请问|请|查看|查找|查询|检索|寻找|搜索|结合|总结|解释|比较|对比|看看|关于|有关|相关|中的|我的|本人|哪些|有什么|有哪些|是否|现在|目前|已经|全部|所有|内容|情况|状态|处理|提交过|提出过|提出|提交|只查|只看|仅查|仅看|不要|排除|不查|不看|同时|以及|和|与|的|了|吗|呢|这段|这一段|上述|这句话|这条|这一条|怎么样|如何|是不是|有没有|已发布|已修改",
    ):
        text = re.sub(pattern, " ", text, flags=re.I)
    return " ".join(re.findall(r"[\w]+", text))[:512]


def plan_retrieval(query, selected_text=""):
    if not isinstance(query, str) or not query.strip() or len(query) > 32000:
        raise ValueError("invalid query")
    planned, excluded, warnings = [], [], []
    intent = re.sub(r'[“「"]([^”」"]*)[”」"]', " ", query)
    for tool, pattern in ALIASES.items():
        negative = rf"(?:不要|不查|不看|不检索|排除|不用|exclude\s+|without\s+|do not search\s+)(?:我的|本人|my\s+)?(?:{pattern})"
        if re.search(negative, intent, re.I):
            excluded.append(tool)
        elif re.search(pattern, intent, re.I):
            planned.append(tool)
    if re.search(
        r"^(?:请帮我|帮我|请|现在|立即|please\s+)?(?:删除|撤回|修改|发布|提交反馈|新增笔记|创建|生成.{0,8}报告|(?:delete|withdraw|edit|publish|create)\b)",
        intent,
        re.I,
    ) and not re.search(r"是否|有没有|哪些|已经|已被|状态", query):
        return dict(
            mode="rules_v1",
            sources=[],
            excluded=excluded,
            warnings=[],
            clarification="自动检索只读取资料，不执行修改、删除、撤回或发布。请在对应功能页面操作，或说明需要查询的信息。",
        )
    if (
        not planned
        and not selected_text
        and re.search(r"它们|这些结果|上面那些|那一条|that one|those results", intent, re.I)
    ):
        return dict(
            mode="rules_v1",
            sources=[],
            excluded=excluded,
            warnings=[],
            clarification="请说明要继续查询的主题或来源，或把对应结果作为引用加入问题。",
        )
    if not planned:
        planned = ["kb_decision_search", "public_daily_search", "note_lookup"]
    planned = [tool for tool in planned if tool not in excluded]
    keyword = keywords(query)
    from_selection = not keyword and bool(selected_text)
    if from_selection:
        keyword = keywords(selected_text[:512]) or selected_text[:160]
    filters = {}
    for name, choices in {
        "status": {
            "accepted": r"(?<!未)已采纳|(?<!未)被采纳|\baccepted\b",
            "declined": r"未采纳|不采纳|\bdeclined\b",
            "pending": r"待审核|未审核|\bpending\b",
            "needs_evidence": r"待补充证据|需要补充证据",
        },
        "state": {"withdrawn": r"已撤回|\bwithdrawn\b", "active": r"有效反馈|未撤回|\bactive\b"},
        "rating": {
            "helpful": r"有帮助|正面|\bhelpful\b",
            "problem": r"存在问题|负面|倒赞|\bnegative\b",
        },
    }.items():
        found = [value for value, pattern in choices.items() if re.search(pattern, intent, re.I)]
        if len(found) > 1 and "feedback_lookup" in planned:
            warnings.append("同类反馈条件包含多个值，本次保留全部状态，不将其中一个条件当成全部。")
        elif found and not re.search(r"是否|有没有|是不是|\bis\b|\bare\b", intent, re.I):
            filters[name] = found[0]
    if re.search(r"最近|今天|昨天|本周|上周|本月|上月|\d{4}-\d{2}-\d{2}", query):
        warnings.append("本次未应用时间范围过滤；请结合结果日期核对，不代表该时间段的完整统计。")
    sources = []
    for tool in planned:
        arguments = {
            "query": selected_text[:160]
            if from_selection and tool in {"note_lookup", "feedback_lookup"}
            else keyword
        }
        if tool in {"note_lookup", "feedback_lookup"}:
            arguments["limit"] = 3
        if tool == "feedback_lookup":
            arguments.update(filters)
        if tool in {"public_daily_search", "kb_decision_search"} and not keyword:
            continue
        sources.append(dict(tool=tool, arguments=arguments))
    return dict(
        mode="rules_v1",
        sources=sources,
        excluded=excluded,
        warnings=warnings,
        clarification=""
        if sources
        else "请补充要查找的主题或选取一段原文，也可以通过 @ 指定检索功能。",
    )


def compact_result(data, budget=5500):
    """Keep identifiers intact and bound model evidence separately from result cards."""

    def size(value):
        return len(json.dumps(value, ensure_ascii=False).encode())

    result = dict(data)
    key = next(
        (key for key in ("hits", "results", "notes", "items") if isinstance(data.get(key), list)),
        None,
    )
    if key is None:
        return (
            result
            if size(result) <= budget
            else {"truncated": True, "summary": "结果过大，请使用单项检索查看。"}
        )
    source = data[key]
    result[key] = []
    result["truncated"] = bool(data.get("truncated"))
    # Echoed filters are not needed to synthesize an answer; cards retain pagination.
    result.pop("lookup", None)
    result.pop("nextOffset", None)
    # Page diagnostics have a full copy on the tool card. Reserve answer space for evidence first.
    coverage = result.pop("fileCoverage", None)
    for original in source[:3]:
        item = dict(original)
        for field in (
            "text",
            "excerpt",
            "note_markdown",
            "highlight_text",
            "note",
            "highlightText",
            "result",
        ):
            if isinstance(item.get(field), str) and len(item[field]) > 600:
                item[field] = item[field][:600]
                item["textTruncated"] = True
        result[key].append(item)
        if size(result) > budget - 200:
            if len(result[key]) > 1:
                result[key].pop()
                break
            fields = {
                field: item[field]
                for field in (
                    "text",
                    "excerpt",
                    "note_markdown",
                    "highlight_text",
                    "note",
                    "highlightText",
                    "result",
                )
                if isinstance(item.get(field), str)
            }
            item["textTruncated"] = True
            low, high = 0, max((len(value) for value in fields.values()), default=0)
            while low < high:
                mid = (low + high + 1) // 2
                item.update({field: value[:mid] for field, value in fields.items()})
                if size(result) <= budget - 200:
                    low = mid
                else:
                    high = mid - 1
            item.update({field: value[:low] for field, value in fields.items()})
            if size(result) > budget - 200:
                result[key].pop()
            break
    result["truncated"] |= len(result[key]) < len(source) or any(
        item.get("textTruncated") for item in result[key]
    )
    for count in ("returnedItems", "returnedNotes", "returnedSections"):
        if count in result:
            result[count] = len(result[key])
    result["returnedForAnswer"] = len(result[key])
    if coverage is not None:
        result["fileCoverage"] = coverage
        if size(result) > budget:
            result["fileCoverageTruncated"] = True
            summaries = []
            result["fileCoverage"] = summaries
            for entry in coverage:
                summary = {
                    field: entry[field]
                    for field in ("fileId", "parseVersion", "totalPages")
                    if field in entry
                }
                missing = entry.get("missing", [])
                summary.update(
                    usablePageCount=len(entry.get("usablePages", [])),
                    hasReportedGaps=bool(missing or entry.get("missingTruncated")),
                    hasReportedIssues=bool(entry.get("issues")),
                    pagesWithReportedGaps=sorted(
                        {gap["page"] for gap in missing if isinstance(gap.get("page"), int)}
                    ),
                )
                summaries.append(summary)
                if size(result) > budget:
                    summaries.pop()
                    break
    if size(result) > budget:
        return {key: [], "truncated": True, "returnedForAnswer": 0}
    return result


def model_queries(raw):
    """The model can supply text search terms, never executable arguments or owners."""
    if not isinstance(raw, str) or len(raw) > 8000:
        raise ValueError("invalid plan")
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"queries"}:
        raise ValueError("invalid plan")
    queries = value["queries"]
    if not isinstance(queries, list) or not 1 <= len(queries) <= 2:
        raise ValueError("invalid plan")
    result = []
    for query in queries:
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query) > 160
            or any(ord(c) < 32 for c in query)
        ):
            raise ValueError("invalid plan")
        if query.strip().casefold() not in {q.casefold() for q in result}:
            result.append(query.strip())
    # The final variant is a broad recall alias. Mixed-language phrases such as
    # "KV cache 量化" cannot match the existing literal-substring stores. Extract
    # their contiguous technical alias; the original query and specific variant
    # remain in the search, and the answer must still be supported by results.
    last = result[-1]
    if re.search(r"[\u4e00-\u9fff]", last):
        aliases = re.findall(r"[A-Za-z][A-Za-z0-9_.+/-]*(?: [A-Za-z][A-Za-z0-9_.+/-]*)*", last)
        if aliases:
            result[-1] = max(aliases, key=len).strip()
    return list(dict.fromkeys(result))


def search_variants(step, queries):
    # Keep the literal rule query first; at most two expansions, three searches/source.
    # An empty query means an intentional status/list request, never expand it.
    original = step["arguments"]["query"]
    values = [original]
    if original:
        for query in queries:
            if query.casefold() not in {q.casefold() for q in values}:
                values.append(query)
    return [dict(step, arguments=dict(step["arguments"], query=q)) for q in values[:3]]


def merge_search_results(pages):
    """Union for answer evidence only; original child cards retain exact pagination."""
    if len(pages) == 1:
        return compact_result(pages[0])
    first = pages[0]
    key = next(
        (k for k in ("hits", "results", "notes", "items") if isinstance(first.get(k), list)), None
    )
    if key is None:
        return compact_result(first)
    rows, seen = [], set()
    for page in pages:
        for row in page.get(key, []):
            identity = (
                row.get("id") or row.get("note_id") or row.get("noteId") or row.get("resourceId")
            )
            if identity is None:
                identity = json.dumps(row.get("target", row), sort_keys=True, ensure_ascii=False)
            if identity not in seen:
                seen.add(identity)
                rows.append(row)
    result = {
        "mode": first.get("mode", "query_union"),
        key: rows,
        "queryCount": len(pages),
        "countScope": "retrieved_unique_items",
        "truncated": any(p.get("truncated") or p.get("hasMore") for p in pages),
    }
    for count in ("returnedItems", "returnedNotes", "returnedSections"):
        if count in first:
            result[count] = len(rows)
    return compact_result(result)
