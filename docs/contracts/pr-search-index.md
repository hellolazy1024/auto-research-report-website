# 日报 PR 的双语静态检索（#240）

`flow-index.json` 保留原有 day/version/number/workId/title，增加可选 originalTitle 和 searchText。展示仍使用中文 title，目的地仍绑定日报 SHA 与条目号。前端只读取同一份静态索引，去重会合并所有日报的标题和搜索文本，保留首次记录的链接以及原有分类冲突规则。大小写、常见连字符和空白统一；workspace 可以匹配原题中的 workspaces。

发布端从当前条目正文的前 32768 字符中提取最多 128 个、每个最多 80 字符的实际英文词；不扫描相邻条目或 URL，不生成译词。已有四条缺失的原题保存在 `data/pr-search-titles.json`：2026-12-09 经 GitHub PR API 核对，记录 workId、源 URL、当时 head SHA、观察日期和适用日报版本。观察日期说明原题的取证时间，不声称它就是日报发布日的历史标题。原始日报 JSON 与 SHA 不变。

新增原题时，核对上游标题并补充该登记表，只绑定确实含该 PR 的固定日报版本；修改日报版本后须重新审查绑定。登记表校验来源、SHA、重复键和大小限制，缺少原题的条目仍可按中文标题及正文英文词搜索。

重新生成：在仓库根目录运行 `python -c "import sys,json; from pathlib import Path; sys.path.insert(0, 'scripts'); from report_archive import write_flow_index; p=Path('public/word-reports'); write_flow_index(p,json.loads((p/'catalog.json').read_text(encoding='utf-8')))"`。Word/pipeline 的既有发布函数也会自动生成这些字段。

验证：`python -m unittest discover -s scripts -p 'test_pr_search_index.py'` 与 CommandSearchModal 的真实发布索引回归用例。索引当前约 0.5 MB；不执行逐次 GitHub 请求。
