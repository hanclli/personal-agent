"""结构化日志与敏感信息脱敏。

安全要求（见 docs/architecture.md 第 7 节）：日志默认不得打印用户对话原文、
完整记忆内容与各类密钥。本模块提供 redact() 与 RedactingFilter，
所有业务日志应经脱敏后再输出。
"""
import logging
import re

# 匹配 Bearer <token> 与 key=value / "key": "value" 形式的敏感字段
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[^\s\"'\",}]+")
_SECRET_KV_RE = re.compile(
    r"(?i)((?:api[_-]?key|token|password|secret|authorization)\s*[:=]\s*\"?)[^\s\"'\",}\]]+"
)


def redact(message: str) -> str:
    """将字符串中的 Token、API Key、密码等敏感片段替换为 ***。"""
    redacted = _BEARER_RE.sub(r"\1***", message)
    redacted = _SECRET_KV_RE.sub(r"\1***", redacted)
    return redacted


class RedactingFilter(logging.Filter):
    """日志过滤器：在输出前对格式化消息做脱敏，防止密钥随日志外泄。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO))
    root = logging.getLogger()
    root.addFilter(RedactingFilter())
