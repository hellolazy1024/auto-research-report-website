"""Search the same reviewed, current daily report snapshots served by the website."""

import asyncio
import hashlib
import json
import re

from ..report_release import SafeDirectory


def _text(value):
    if isinstance(value, list):
        return " ".join(_text(item) for item in value)
    if isinstance(value, dict):
        return value.get("text", "") if isinstance(value.get("text"), str) else ""
    return ""


class PublishedDailySearch:
    def __init__(self, website):
        self.website = website

    async def __call__(self, query):
        return await asyncio.to_thread(self.search, query)

    def search(self, query):
        snapshot, root = None, None
        coverage = dict(
            status="unavailable",
            reportCount=0,
            firstDay=None,
            lastDay=None,
            url="/#/reports",
            message="公开日报目录暂不可用，请打开公开日报页面查看，或稍后重试。",
        )

        def read(name, limit):
            metadata = files[name]
            raw = root.read(name, size=metadata["size"], limit=limit)
            if hashlib.sha256(raw).hexdigest() != metadata["sha256"]:
                raise ValueError("published file changed")
            return json.loads(raw)

        try:
            snapshot = self.website.live_reports.acquire() if self.website.live_reports else None
            root = snapshot.root if snapshot else SafeDirectory(self.website.directory)
            files = snapshot.files if snapshot else self.website.files
            catalog = read("word-reports/catalog.json", 2 * 1024 * 1024)
            days = sorted(day for day in catalog["days"] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day))
            coverage.update(
                status="ready",
                reportCount=len(days),
                firstDay=days[0] if days else None,
                lastDay=days[-1] if days else None,
                message="检索范围为本站当前已发布的公开日报；无命中时可按日期打开日报核对。",
            )
            dates = set(re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", query))
            pr = re.search(r"(?:\bPR\s*#?\s*|#)(\d+)\b", query, re.I)
            words = set(re.findall(r"[a-z][a-z0-9_-]*", query.casefold())) - {
                "pr",
                "the",
                "and",
                "from",
                "in",
                "of",
                "please",
                "search",
                "report",
            }
            for word, alias in {"prefill": "预填", "decode": "解码", "kv": "键值"}.items():
                if word in words:
                    words.add(alias)
            # Strip question scaffolding before CJK bigram matching; retaining
            # generic words such as 资料 would make unrelated questions match.
            scaffold = (
                "请帮我",
                "公开日报",
                "来源链接",
                "相关资料",
                "相关内容",
                "有没有",
                "查询",
                "检索",
                "搜索",
                "查找",
                "找一下",
                "告诉我",
                "相关",
                "关于",
                "标题",
                "日期",
                "资料",
                "内容",
                "请",
                "从",
                "中",
                "的",
                "在",
                "里",
            )
            content = re.sub("|".join(sorted(scaffold, key=len, reverse=True)), " ", query)
            chinese = re.findall(r"[\u3400-\u9fff]{2,}", content)
            date_only = bool(dates) and not words and not chinese and not pr
            hits, consumed = [], 0
            selected = [day for day in reversed(days) if not dates or day in dates]
            for day in selected[:366]:
                published = catalog["days"][day]
                version = next(
                    row for row in published["versions"] if row["sha256"] == published["current"]
                )
                name = "word-reports/" + version["path"]
                if not name.startswith("word-reports/" + day + "/"):
                    raise ValueError("invalid report path")
                consumed += files[name]["size"]
                if consumed > 64 * 1024 * 1024:
                    coverage["status"] = "partial"
                    break
                report = read(name, 8 * 1024 * 1024)
                for section in report.get("sections", []):
                    for entry in section.get("blocks", []):
                        if entry.get("kind") != "entry":
                            continue
                        title = entry.get("title", "")
                        text = _text(entry.get("paragraphs", []))
                        work = entry.get("workId", "")
                        haystack = (title + " " + text + " " + work).casefold()
                        if pr and not re.search(r"#" + re.escape(pr[1]) + r"\b", work):
                            continue
                        score = sum(word in haystack for word in words)
                        score += sum(
                            part in haystack
                            or (
                                len(part) > 2
                                and sum(
                                    part[index : index + 2] in haystack
                                    for index in range(len(part) - 1)
                                )
                                / (len(part) - 1)
                                >= 0.6
                            )
                            for part in chinese
                        )
                        if not pr and not score and not date_only:
                            continue
                        number = str(entry.get("number", ""))
                        urls = [
                            part.get("url")
                            for paragraph in entry.get("paragraphs", [])
                            if isinstance(paragraph, list)
                            for part in paragraph
                            if isinstance(part, dict) and isinstance(part.get("url"), str)
                        ]
                        source_url = next((url for url in urls if url.startswith("https://")), None)
                        hits.append(
                            dict(
                                title=title,
                                day=day,
                                text=text[:3500],
                                url=source_url,
                                reportUrl=f"/#/reports/{day}?section={number}",
                                resourceId=f"public-daily:{day}:{published['current']}:{number}",
                                version=published["current"],
                                score=score + (100 if pr else 0),
                            )
                        )
            if len(selected) > 366:
                coverage["status"] = "partial"
            hits.sort(key=lambda hit: (hit["score"], hit["day"], hit["resourceId"]), reverse=True)
            if coverage["status"] == "partial":
                coverage["message"] = (
                    "本次只检索了部分已发布日报，请指定日期缩小范围，或打开公开日报页面查看。"
                )
            return dict(results=hits[:10], coverage=coverage)
        except (OSError, ValueError, KeyError, TypeError, StopIteration):
            coverage.update(
                status="unavailable",
                message="公开日报目录或文件暂不可用，请打开公开日报页面查看，或稍后重试。",
            )
            return dict(results=[], coverage=coverage)
        finally:
            if snapshot:
                snapshot.release()
            elif root:
                root.close()
