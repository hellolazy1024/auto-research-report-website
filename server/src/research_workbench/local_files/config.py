"""Explicit operator configuration; defaults never send private images off-host."""

from dataclasses import dataclass, field

from ..retrieval.transport_security import SecretValue, validate_endpoint


@dataclass(frozen=True)
class LocalFilesConfig:
    concurrency: int = 2
    timeout_seconds: int = 180
    ocr_command: str = "tesseract"
    ocr_languages: str = "eng"
    vision_url: str = field(default="", repr=False)
    vision_model: str = ""
    vision_key: SecretValue | str = field(default="", repr=False)
    vision_remote_approved: bool = False

    def __post_init__(self):
        if type(self.concurrency) is not int or not 1 <= self.concurrency <= 4:
            raise ValueError("invalid local file concurrency")
        if type(self.timeout_seconds) is not int or not 1 <= self.timeout_seconds <= 600:
            raise ValueError("invalid local file timeout")
        if type(self.vision_remote_approved) is not bool:
            raise ValueError("invalid image transmission policy")
        for value in (self.ocr_command, self.ocr_languages, self.vision_model):
            if not isinstance(value, str) or len(value) > 200 or any(ord(c) < 32 for c in value):
                raise ValueError("invalid local file parser configuration")
        if self.vision_url:
            validate_endpoint(self.vision_url, allow_private_http=True)
        key = (
            self.vision_key
            if isinstance(self.vision_key, SecretValue)
            else SecretValue(self.vision_key)
        )
        object.__setattr__(self, "vision_key", key)

    @classmethod
    def from_env(cls, env):
        flag = env.get("WORKBENCH_LOCAL_FILES_VISION_REMOTE_APPROVED", "0")
        if flag not in {"0", "1"}:
            raise ValueError("invalid image transmission policy")
        try:
            return cls(
                concurrency=int(env.get("WORKBENCH_LOCAL_FILES_CONCURRENCY", "2")),
                timeout_seconds=int(env.get("WORKBENCH_LOCAL_FILES_TIMEOUT_SECONDS", "180")),
                ocr_command=env.get("WORKBENCH_LOCAL_FILES_OCR_COMMAND", "tesseract"),
                ocr_languages=env.get("WORKBENCH_LOCAL_FILES_OCR_LANGUAGES", "eng"),
                vision_url=env.get("WORKBENCH_LOCAL_FILES_VISION_URL", ""),
                vision_model=env.get("WORKBENCH_LOCAL_FILES_VISION_MODEL", ""),
                vision_key=env.get("WORKBENCH_LOCAL_FILES_VISION_KEY", ""),
                vision_remote_approved=flag == "1",
            )
        except (TypeError, ValueError):
            raise ValueError("invalid local file parser configuration") from None

    def parser_options(self):
        return dict(
            ocrCommand=self.ocr_command,
            ocrLanguages=self.ocr_languages,
            visionUrl=self.vision_url,
            visionModel=self.vision_model,
            visionKey=self.vision_key.value,
            visionRemoteApproved=self.vision_remote_approved,
        )
