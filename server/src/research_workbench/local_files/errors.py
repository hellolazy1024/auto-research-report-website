from fastapi import HTTPException

MESSAGES = {
    "invalid_request": "请求字段无效。",
    "unsupported_format": "支持 PDF、TXT、MD、HTML。",
    "invalid_content": "文件内容与格式不符或文档损坏。",
    "encoding_unsupported": "请使用 UTF-8 或带 BOM 的 UTF-16 编码。",
    "file_too_large": "超过该格式的单文件上限。",
    "account_bytes_exceeded": "账户原件总容量不足。",
    "account_files_exceeded": "账户文件数已满。",
    "not_found": "内容不存在或当前账号无法访问。",
    "file_scope_unavailable": "当前对话或项目已无此文件的使用范围。",
    "source_deleted": "来源已删除。",
    "file_not_ready": "文件尚未入库。",
    "location_unavailable": "原位置不可用。",
    "idempotency_conflict": "上传标识已用于不同请求。",
    "upload_in_progress": "同一次上传正在接收，请稍后查询或重试。",
    "storage_unavailable": "文件存储暂不可用。",
    "page_unavailable": "单页原文暂不可用，请使用受控原件读取。",
    "forbidden": "当前账号无权执行此操作。",
    "parse_timeout": "解析达到时间上限。",
    "parse_resource_limit": "解析达到资源保护上限。",
    "pure_scan_unsupported": "首版需要带可提取正文的 PDF，暂不支持整篇纯扫描文件。",
    "pdf_encrypted": "请上传已解除加密的 PDF。",
    "character_limit": "提取内容超过字符保护上限。",
    "ocr_unconfigured": "受控环境未安装或未启用 OCR。",
    "vision_unconfigured": "未配置受控视觉模型，相关图像尚未复核。",
    "vision_egress_denied": "该视觉服务不在获准的受控页图处理范围。",
    "vision_service_failed": "视觉复核服务调用失败。",
    "ocr_service_failed": "本机 OCR 执行失败。",
    "unrecognized_region": "该页或区域经识别和复核仍无法辨认。",
    "original_missing": "原件缺失，请重新上传。",
    "parser_failed": "解析进程失败，保留原件以便重试。",
    "index_failed": "解析结果未能提交到知识库和索引。",
}
STATUS = {
    "not_found": 404,
    "source_deleted": 410,
    "file_scope_unavailable": 403,
    "forbidden": 403,
    "file_not_ready": 409,
    "location_unavailable": 409,
    "idempotency_conflict": 409,
    "upload_in_progress": 409,
    "file_too_large": 413,
    "account_bytes_exceeded": 413,
    "account_files_exceeded": 413,
    "storage_unavailable": 503,
    "page_unavailable": 503,
}


def fail(code, **extra):
    return HTTPException(
        STATUS.get(code, 400), {"code": code, "message": MESSAGES.get(code, code), **extra}
    )


def issue(code, category, *, retryable=False, **extra):
    return dict(
        code=code, category=category, message=MESSAGES.get(code, code), retryable=retryable, **extra
    )


class ParseError(Exception):
    def __init__(self, code, category="input", retryable=False):
        self.problem = issue(code, category, retryable=retryable)
        super().__init__(code)
