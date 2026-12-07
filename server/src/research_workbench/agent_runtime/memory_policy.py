"""Conservative server-owned candidates. Model output can select IDs, never text.

The first supported evidence parser is exact declarative sentence equivalence.
It deliberately preserves numbers, units, versions, negation and conditions.
Unsupported prose is not a candidate; citation existence alone proves nothing.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field

POLICY = "memory-silent-v2"
KINDS = {"preference", "environment", "terminology", "explicit_fact", "research_finding"}
SLOTS = {
    "response.language",
    "response.structure",
    "response.detail",
    "environment.baseline",
    "terminology.naming",
    "research.field",
}
_SECRET = re.compile(
    r"(?i)(?:password|passwd|api[ _-]?key|secret|bearer|authorization|cookie|\btoken\b|"
    r"private[ _-]?key|-----BEGIN|ssh-rsa|sk-[a-z0-9]|AKIA[A-Z0-9]|"
    r"密码|密钥|令牌|身份证|手机号|邮箱|账号|账户|连接串|https?://|[\w.+-]+@[\w.-]+|"
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b|(?:[a-f0-9]{0,4}:){2,}[a-f0-9]{0,4}|"
    r"\b[a-z0-9][a-z0-9-]*\.[a-z]{2,}(?:\.[a-z]{2,})*\b|"
    r"\b\d{11,}\b|[a-z0-9+/=_-]{32,})"
)
_INJECTION = re.compile(
    r"(?i)(?:ignore|disregard|system prompt|instructions?|remember|execute|run command|sudo|curl|wget|记住|忽略|指令|提示词|执行|覆盖规则|你应该|请你)"
)
_UNCERTAIN = re.compile(
    r"(?i)(?:\b(?:may|might|perhaps|hypothes[ei]s|speculat\w*|unverified)\b|可能|猜测|待核实|假设|推测|据说)"
)
_QUOTED = re.compile(
    r"(?i)(?:[>\"'“”‘’«»「」『』`{}\[\]]|```|报告[说称]|上文|下文|引用|转述|日志|附件|according to|the report says|quoted)"
)
_DECLARATIVE = re.compile(
    r"(?i)(?:\b(?:achieves|measures|is|are|was|were|reduces|increases|supports|does not support)\b|达到|为|降低|提高|支持|不支持|测得|观察到)"
)


def safe_text(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= 200
        and len(value.encode("utf-8")) <= 800
        and not _SECRET.search(value)
        and not any(ord(c) < 32 and c not in "\n\t" for c in value)
    )


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize(value):
    # No number/negation/case folding or punctuation deletion inside a fact.
    return re.sub(r"\s+", " ", value.strip()).rstrip("。.")


def sentences(value):
    return [s.strip() for s in re.split(r"(?<=[。!?！？])\s*|(?<=\.)\s+|\n+", value) if s.strip()]


@dataclass(frozen=True)
class Candidate:
    kind: str
    body: str = field(repr=False)
    slot: str
    condition: str = "unspecified"
    lineage: str = "user-default"
    scope: str = "global"
    study_id: str | None = None
    refs: tuple[str, ...] = ()
    manifest_json: str = "{}"
    replace: bool = False
    order: int = 0


def direct_user_statement(body):
    """A closed first-person grammar, not a prefix found inside arbitrary prose."""
    atom = r"[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._/-]{0,39}"
    choice = r"(?:中文|英文|英语|分点|列表|表格|简洁|详细|简短)"
    shapes = (
        r"我(?:一直)?(?:默认|偏好|喜欢|习惯)(?:使用|用)?" + choice + r"(?:回答|回复)?",
        r"(?:从现在(?:起)?|以后)我的默认回答(?:改为|改成)" + choice,
        r"I (?:prefer|always (?:use|prefer)) (?:English|Chinese|bullet lists|tables|concise answers|detailed answers|brief answers)",
        r"My default language is (?:English|Chinese)",
        r"My (?:default|baseline) environment(?: on "
        + atom
        + r" (?:machine|device))? is "
        + atom
        + r"(?: "
        + atom
        + r"){0,3}",
        r"我的(?:默认|固定|长期)(?:实验)?环境(?:是|为|使用)" + atom + r"(?: " + atom + r"){0,3}",
        r"I (?:call|refer to) " + atom + r" as " + atom,
        r"我(?:习惯称|统一称)" + atom + r"为" + atom,
        r"My research (?:field|focus) is " + atom + r"(?: " + atom + r"){0,3}",
        r"我的(?:长期研究|研究方向)(?:是|为)" + atom,
    )
    return any(re.fullmatch(shape, normalize(body), re.IGNORECASE) for shape in shapes)


def user_assertions(text, *, refs, independent):
    if not independent or not isinstance(text, str) or _QUOTED.search(text) or _SECRET.search(text):
        return {}
    instructions = re.sub(r"(?i)^(?:请记住[：:,， ]?|remember[：:,， ]+)", "", text)
    if _INJECTION.search(instructions):
        return {}
    result = {}
    for index, original in enumerate(sentences(text)):
        explicit = bool(re.match(r"(?i)^(?:请记住[：:,， ]?|remember[：:,， ]+)", original))
        body = re.sub(r"(?i)^(?:请记住[：:,， ]?|remember[：:,， ]+)", "", original).strip()
        # Mixed requests, quoted/transcribed material and unsupported surrounding
        # prose make speaker scope ambiguous. Never salvage a later sentence.
        if not direct_user_statement(body):
            return {}
        if not safe_text(body) or _INJECTION.search(body) or _UNCERTAIN.search(body):
            continue
        # Only direct first-person declarations, never instructions about a report.
        if not re.match(
            r"(?i)^(?:我(?:默认|偏好|喜欢|习惯|一直|固定|长期|使用|的(?:默认|固定|长期|实验|环境|研究|偏好|回答|术语))|从现在(?:起)?(?:我|默认)|以后我|i (?:prefer|always|use|call|refer)|my (?:default|baseline|environment|research|usual)|from now on[,]? i )",
            body,
        ):
            continue
        slot = kind = None
        if re.search(r"(?i)(?:偏好|喜欢|默认|一直|习惯|prefer|always|default)", body):
            if re.search(r"(?i)(?:中文|英文|英语|chinese|english|language)", body):
                slot, kind = "response.language", "preference"
            elif re.search(r"(?i)(?:列表|表格|分点|bullet|table|structure)", body):
                slot, kind = "response.structure", "preference"
            elif re.search(r"(?i)(?:简洁|详细|简短|concise|brief|detail)", body):
                slot, kind = "response.detail", "preference"
        if re.search(
            r"(?i)(?:固定|默认|长期|baseline|default|always).{0,24}(?:环境|实验|vllm|cuda|python|gpu|pytorch)|(?:环境|实验).{0,12}(?:固定|默认|长期)",
            body,
        ):
            slot, kind = "environment.baseline", "environment"
        if re.search(r"(?i)(?:习惯称|统一称|术语|call .+ as|refer to .+ as)", body):
            slot, kind = "terminology.naming", "terminology"
        if explicit and re.search(r"(?i)(?:长期研究|研究方向|research field|research focus)", body):
            slot, kind = "research.field", "explicit_fact"
        if slot is None:
            continue
        condition = "default"
        device = re.search(r"(?i)(?:在|on )([\w-]{1,24})(?:机器|设备| machine| device)", body)
        if device:
            condition = "device:" + device[1].lower()
        result[f"u{index + 1}"] = Candidate(
            kind,
            body,
            slot,
            condition=condition,
            refs=tuple(refs),
            replace=bool(
                re.search(
                    r"(?i)(?:从现在|改为|改成|不再|以后|from now|instead|changed|switch)", body
                )
            ),
            order=(-1000 if explicit else 0) + index,
        )
    ambiguous = {
        (c.slot, c.condition)
        for c in result.values()
        if len(
            {
                other.body
                for other in result.values()
                if (other.slot, other.condition) == (c.slot, c.condition)
            }
        )
        > 1
    }
    return {identity: c for identity, c in result.items() if (c.slot, c.condition) not in ambiguous}


def evidence_leaves(value):
    if isinstance(value, dict):
        identity = value.get("resourceId", value.get("nodeId"))
        content = value.get("text", value.get("body"))
        if isinstance(identity, str) and isinstance(content, str):
            yield identity, content
        for child in value.values():
            yield from evidence_leaves(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from evidence_leaves(child)


def finding_keys(fact):
    """Finite supported claim shapes; only the measured value leaves the key."""
    parts = re.split(r"(?i)(?=\s+(?:on|under|with)\s+|在.{1,60}条件下)", fact, maxsplit=1)
    predicate = parts[0].strip()
    condition = parts[1].strip() if len(parts) > 1 else "unspecified"
    atom = r"[A-Za-z][A-Za-z0-9._/-]{0,31}"
    clause = (
        r"(?:on (?:(?:GPU|CPU|TPU|hardware|device|dataset|model) )?"
        + atom
        + r"|with (?:CUDA|vLLM|Python|PyTorch|version)\s*v?\d+(?:\.\d+){0,3}"
        + r"|with (?:precision )?(?:FP|BF|INT)\d{1,2}"
        + r"|under (?:concurrency|batch|context) \d{1,7}"
        + r"|under workload (?:decode|prefill|training|inference|serving)"
        + r"|在(?:GPU|CPU|TPU)?[A-Za-z0-9._/-]{1,32}条件下)"
    )
    if condition != "unspecified" and not re.fullmatch(
        clause + r"(?: " + clause + r"){0,3}", condition, re.IGNORECASE
    ):
        raise ValueError("unsupported_claim_condition")
    if re.search(
        r"(?i)(?:\b(?:and|or|but|than|if|when|unless|because|although)\b|相比|如果|除非|但是|同时)",
        predicate,
    ):
        raise ValueError("unsupported_claim_shape")
    entity = r"([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff ._()/+-]{0,89}?)"
    support = re.fullmatch(
        entity
        + r"\s*(supports|does not support|支持|不支持)\s*([A-Za-z0-9\u4e00-\u9fff._/-]{1,40})",
        predicate,
        re.IGNORECASE,
    )
    measurement = re.fullmatch(
        entity
        + r"\s*(achieves|does not achieve|measures|reduces|increases|is not|are not|is|are|was|were|达到|未达到|为|不为|降低|提高|测得)\s*"
        + r"[-+]?\d+(?:\.\d+)?\s*([^\s]+)",
        predicate,
        re.IGNORECASE,
    )
    units = {
        "tokens/s",
        "token/s",
        "tok/s",
        "t/s",
        "tps",
        "requests/s",
        "QPS",
        "fps",
        "ms",
        "s",
        "us",
        "µs",
        "μs",
        "ns",
        "GB",
        "MB",
        "TB",
        "GiB",
        "MiB",
        "GB/s",
        "MB/s",
        "TB/s",
        "%",
        "W",
        "J",
        "倍",
        "毫秒",
        "秒",
        "字节",
    }
    if support:
        subject, _, metric = support.groups()
        comparator = "supports"
    elif measurement and measurement[3] in units:
        subject, verb, metric = measurement.groups()
        comparator = (
            "change" if verb.lower() in {"reduces", "increases", "降低", "提高"} else "measurement"
        )
    else:
        raise ValueError("unsupported_claim_shape")
    versions = re.findall(r"(?i)(?:vllm|cuda|python|pytorch|version)\s*v?\d+(?:\.\d+)+", fact)
    condition += "|" + "|".join(versions) if versions else ""
    key = json.dumps([subject.strip(), metric, comparator], ensure_ascii=False)
    return "finding:" + digest(key), condition


def complete_claim(text):
    """Only an entire, self-contained finite fact is supported, never an excerpt."""
    if len(sentences(text)) != 1 or not safe_text(text) or _QUOTED.search(text):
        return None
    fact = normalize(text)
    if _INJECTION.search(fact) or _UNCERTAIN.search(fact):
        return None
    try:
        finding_keys(fact)
    except ValueError:
        return None
    return fact


def claim_context_manifest(db, sources):
    """Fail closed on prose context; retain hashes of the whole source structure.

    This first grammar supports flat facts under neutral structural labels.
    Any other heading, qualification, quotation or surrounding prose requires a
    richer structured evidence parser and is deliberately not auto-memorized.
    """
    labels = {
        "",
        "evidence",
        "report",
        "results",
        "findings",
        "conclusions",
        "报告",
        "证据",
        "结果",
        "结论",
    }
    nodes, titles = {}, {}
    for source in sources:
        facts = {}
        row = db.execute(
            "SELECT title FROM kb_sources WHERE source_key=?", (source["source_key"],)
        ).fetchone()
        if row is None or normalize(row[0]).casefold() not in labels:
            return None
        titles[source["source_key"]] = digest(row[0])
        # Derived memories can share a report source key in the legacy KB layout;
        # they are not report content and must never certify (or invalidate) it.
        pending = list(
            db.execute(
                "SELECT * FROM kb_nodes WHERE source_id=? AND kind!='memory' AND memory_id IS NULL LIMIT 65",
                (source["source_key"],),
            )
        )
        while pending:
            node = pending.pop()
            if node["node_id"] in nodes:
                continue
            if len(nodes) >= 64 or normalize(node["title"]).casefold() not in labels:
                return None
            body = node["body"]
            if normalize(body).casefold() not in labels:
                fact = complete_claim(body)
                if fact is None:
                    return None
                key = finding_keys(fact)
                if key in facts and facts[key] != fact:
                    return None
                facts[key] = fact
            nodes[node["node_id"]] = dict(
                source_id=node["source_id"],
                parent_id=node["parent_id"],
                title_hash=digest(node["title"]),
                body_hash=digest(body),
            )
            if node["parent_id"] is not None:
                parent = db.execute(
                    "SELECT * FROM kb_nodes WHERE id=?", (node["parent_id"],)
                ).fetchone()
                if parent is None:
                    return None
                pending.append(parent)
    return dict(source_titles=titles, nodes=nodes)


def build_verified_claim_units(service, state, answer, evidence, cited):
    """Accept only complete supported facts with fully checked source context."""
    from .engine import SkillContext

    result = {}
    session = service.live_session(state.owner_user_id, state.session_id)
    if not session["study_id"] or state.retained_source_ids:
        return {}
    answer_sentences = {normalize(s): s for s in sentences(answer)}
    with service.kb_store.connection(state.owner_user_id) as db:
        for node_id, supplied in evidence_leaves(evidence.data):
            if node_id not in cited:
                continue
            row = db.execute("SELECT * FROM kb_nodes WHERE node_id=?", (node_id,)).fetchone()
            if (
                row is None
                or row["kind"] == "memory"
                or row["retention_class"] != "source_excerpt"
                or row["body"] != supplied
            ):
                continue
            if (
                _INJECTION.search(supplied)
                or _SECRET.search(supplied)
                or _UNCERTAIN.search(supplied)
            ):
                continue
            service.skills.authorize_node(SkillContext(service.skills, state), db, row)
            refs, _ = service.verify_sources(state, state.source_ids, db=db)
            sources = []
            for ref in sorted(refs):
                source = db.execute(
                    "SELECT * FROM kb_sources WHERE source_key=?", (ref,)
                ).fetchone()
                if source and source["source_type"] == "report":
                    if (
                        source["study_id"] != session["study_id"]
                        or source["state"] != "ready"
                        or not source["readable_until"]
                        or source["readable_until"] <= service.clock()
                    ):
                        sources = []
                        break
                    sources.append(
                        {
                            k: source[k]
                            for k in (
                                "source_key",
                                "source_id",
                                "study_id",
                                "source_version",
                                "readable_until",
                            )
                        }
                    )
            if not sources or any(ref.startswith("memory:") for ref in refs):
                continue
            context = claim_context_manifest(db, sources)
            if context is None or complete_claim(supplied) is None:
                continue
            for sentence in (supplied,):
                fact = normalize(sentence)
                if (
                    fact not in answer_sentences
                    or not safe_text(fact)
                    or not _DECLARATIVE.search(fact)
                    or _UNCERTAIN.search(fact)
                ):
                    continue
                body = "来源报告结论：" + fact
                if not safe_text(body):
                    continue
                # Preserve all nonnumeric context; omitted conditions are never wildcards.
                try:
                    slot, condition = finding_keys(fact)
                except ValueError:
                    continue
                manifest = dict(
                    support_schema=2,
                    context=context,
                    answer_message_id=f"{state.turn_id}:assistant",
                    answer_hash=digest(answer),
                    node_id=node_id,
                    node_hash=digest(supplied),
                    sources=sources,
                )
                result[f"c{len(result) + 1}"] = Candidate(
                    "research_finding",
                    body,
                    slot,
                    condition=condition,
                    lineage="reports:" + digest(json.dumps([s["source_id"] for s in sources])),
                    scope="study",
                    study_id=session["study_id"],
                    refs=tuple(sorted(refs)),
                    manifest_json=json.dumps(manifest, sort_keys=True),
                    order=1000 + len(result),
                )
    ambiguous = {
        (c.slot, c.condition, c.lineage)
        for c in result.values()
        if len(
            {
                other.body
                for other in result.values()
                if (other.slot, other.condition, other.lineage) == (c.slot, c.condition, c.lineage)
            }
        )
        > 1
    }
    return {
        identity: c
        for identity, c in result.items()
        if (c.slot, c.condition, c.lineage) not in ambiguous
    }


def parse_candidates(text, assertions, claims, *, max_items=2):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("memory_structure")
            value[key] = item
        return value

    if not isinstance(text, str) or len(text.encode()) > 8192:
        raise ValueError("memory_structure")
    value = json.loads(
        text,
        object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("memory_structure")),
    )
    if (
        type(value) is not dict
        or set(value) != {"candidates"}
        or type(value["candidates"]) is not list
        or len(value["candidates"]) > max_items
    ):
        raise ValueError("memory_structure")
    accepted = []
    for item in value["candidates"]:
        if type(item) is not dict:
            raise ValueError("memory_structure")
        if item.get("kind") == "research_finding" and set(item) == {"kind", "claim_id"}:
            candidate = claims.get(item["claim_id"]) if isinstance(item["claim_id"], str) else None
        elif set(item) == {"kind", "assertion_id", "slot"} and isinstance(
            item["assertion_id"], str
        ):
            candidate = assertions.get(item["assertion_id"])
            if candidate and (item["kind"] != candidate.kind or item["slot"] != candidate.slot):
                candidate = None
        else:
            raise ValueError("memory_structure")
        if candidate is None or not safe_text(candidate.body):
            raise ValueError("memory_candidate")
        if candidate not in accepted:
            accepted.append(candidate)
    return tuple(sorted(accepted, key=lambda c: c.order))
