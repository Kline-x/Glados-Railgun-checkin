import datetime
import logging
import logging.config
import re

"""北京时间（UTC+8）"""
BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))

LEVEL_TAGS = {
    "DEBUG": "[D]",
    "INFO": "[I]",
    "WARNING": "[W]",
    "ERROR": "[E]",
    "CRITICAL": "[C]",
}

"""日志脱敏规则：抹掉 GLaDOS 会话字段、Bearer 凭证以及各推送平台 Webhook 密钥"""
_SECRET_PATTERNS = (
    (re.compile(r"\b((?:koa|gld):[A-Za-z0-9_.-]+=)([^;\s\"']+)"), r"\1[REDACTED]"),
    (re.compile(r"([\"']cookie[\"']\s*:\s*[\"'])([^\"']+)([\"'])", re.IGNORECASE), r"\1[REDACTED]\3"),
    (re.compile(r"(Bearer\s+)([A-Za-z0-9._~+/=-]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(/open-apis/bot/v2/hook/)([A-Za-z0-9_-]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(/api/webhooks/\d+/)([A-Za-z0-9_.-]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"([?&](?:access_token|key|pushkey|sendkey)=)([^&\s\"']+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(sctapi\.ftqq\.com/)([A-Za-z0-9]+)(\.send)", re.IGNORECASE), r"\1[REDACTED]\3"),
)


def redact(text):
    """对日志文本做敏感信息脱敏"""
    if not isinstance(text, str) or not text:
        return text
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class AlignedFormatter(logging.Formatter):
    """将日志级别显示为固定 3 字符短标签（[W]/[I]/[E]...）；使用北京时间并在完整渲染后统一脱敏"""

    def formatTime(self, record, datefmt=None):
        dt = datetime.datetime.fromtimestamp(record.created, tz=BEIJING_TZ)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        copy = logging.makeLogRecord(record.__dict__)
        copy.levelname = LEVEL_TAGS.get(record.levelname, f"[{record.levelname[0]}]")
        rendered = super().format(copy)
        return redact(rendered)


LOGGING_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "()": "logging_config.AlignedFormatter",
            "format": "%(asctime)s - %(levelname)s - %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
            "level": "INFO",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
}


def init_logger():
    """初始化日志"""
    logging.config.dictConfig(LOGGING_CONFIG)
    return logging.getLogger()
