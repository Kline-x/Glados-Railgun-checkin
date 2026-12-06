import json
import logging
import os
import re
import sys
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from logging_config import init_logger


class CheckinStatus(Enum):
    """签到状态"""

    SUCCESS = 0
    REPEAT = 1
    FAILURE = -2


class ExchangePlan(Enum):
    """兑换计划"""

    PLAN100 = "plan100"
    PLAN200 = "plan200"
    PLAN500 = "plan500"


class APIEndpoint(Enum):
    """API端点"""

    CHECKIN = "/api/user/checkin"
    STATUS = "/api/user/status"
    POINTS = "/api/user/points"
    EXCHANGE = "/api/user/exchange"


class LogEmoji:
    """日志 Emoji 常量"""

    SUCCESS = "✅"
    FAIL = "❌"
    REPEAT = "🔄"
    PENDING = "⏳"
    CHECKIN = "🎫"
    STATUS = "📊"
    POINTS = "💰"
    EXCHANGE = "🎁"
    START = "🚀"
    END = "🏁"
    COOKIE = "🍪"
    DOMAIN = "🌐"
    WARNING = "⚠️ "
    ERROR = "🔴"
    INFO = "ℹ️ "


# 各平台合法 User-Agent（版本号无关，仅平台 token 关键）
PLATFORM_UA = {
    "Windows": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "macOS": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Linux": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "iPhone": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1",
    "iOS": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1",
    "Android": "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
}

_HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
ALLOWED_ACCOUNT_FIELDS = ("name", "origin", "cookie", "user-agent")

TURNSTILE_FALLBACK_HINT = (
    "检测到 Cloudflare Turnstile 人机验证拦截，纯 HTTP 脚本无法在无真实浏览器环境下完成验证；"
    "请改用本仓库 extension/ 浏览器扩展在本地可见窗口完成签到。"
)


def normalize_origin(raw: str) -> str:
    """将 origin 归一化为纯小写主机名；非法格式返回空串。"""
    text = (raw or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = f"https://{text}"
    try:
        host = (urlsplit(text).hostname or "").strip().lower()
    except ValueError:
        return ""
    if not host or "." not in host or not _HOSTNAME_RE.match(host):
        return ""
    return host


def diagnose_cookie(cookie: str) -> List[str]:
    """诊断 Cookie 格式问题"""
    warnings = []
    has_gld = "gld:sess=" in cookie
    has_gld_sig = "gld:sess.sig=" in cookie
    has_koa = "koa:sess=" in cookie
    has_koa_sig = "koa:sess.sig=" in cookie

    if has_koa and not has_gld:
        warnings.append(
            "检测到当前 Cookie 仍是旧版 koa:sess 格式。新站已升级为 gld:sess / gld:sess.sig，若鉴权失败请登录 glados.cloud 重新复制最新 Cookie。"
        )
    elif not has_gld and not has_koa:
        warnings.append(
            "未检测到有效 Session 凭据（缺少 gld:sess 或 koa:sess），请检查是否完整复制了 Cookie。"
        )

    if has_gld and not has_gld_sig:
        warnings.append("Cookie 缺少 gld:sess.sig 签名，可能导致无法通过鉴权。")
    elif has_koa and not has_koa_sig and not has_gld:
        warnings.append("Cookie 缺少 koa:sess.sig 签名，可能导致无法通过鉴权。")

    return warnings


@dataclass()
class AccountSpec:
    """单个账号配置实体（兼容 JSON 数组与旧版字符串格式）"""

    index: int
    cookie: str
    name: str = ""
    origin: str = ""
    user_agent: str = ""

    @property
    def label(self) -> str:
        return f"{self.index}:{self.name}" if self.name else str(self.index)


def parse_accounts(raw_cookies: str, default_ua: str = "") -> List[AccountSpec]:
    """解析 GLADOS_COOKIES：支持 JSON 数组格式及旧版 & / 换行分隔格式，并对重复 Cookie 去重。"""
    text = (raw_cookies or "").lstrip("\ufeff").strip()
    if not text:
        return []

    raw_items: List[Tuple[str, str, str, str]] = []
    if text.startswith(("[", "{")):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"GLADOS_COOKIES 不是合法的 JSON 数组: {e}") from e
        if not isinstance(parsed, list):
            raise ValueError("GLADOS_COOKIES JSON 格式必须是数组，例如 [{\"cookie\": \"...\"}]")
        if not parsed:
            raise ValueError("GLADOS_COOKIES 账号数组为空")

        for pos, item in enumerate(parsed, 1):
            if not isinstance(item, dict):
                raise ValueError(f"第 {pos} 项必须是对象，例如 {{\"cookie\": \"...\"}}")
            unknown = [k for k in item if k not in ALLOWED_ACCOUNT_FIELDS]
            if unknown:
                raise ValueError(f"第 {pos} 项包含未知字段 {unknown}，仅允许 {list(ALLOWED_ACCOUNT_FIELDS)}")
            cookie = str(item.get("cookie") or "").strip()
            if not cookie:
                raise ValueError(f"第 {pos} 项缺少必填字段 cookie")
            name = str(item.get("name") or "").strip()
            raw_origin = str(item.get("origin") or "").strip()
            origin = normalize_origin(raw_origin)
            if raw_origin and not origin:
                logger.warning(f"{LogEmoji.WARNING} 第 {pos} 项 origin='{raw_origin}' 格式无效，将回退使用默认域名列表。")
            ua = " ".join(str(item.get("user-agent") or "").split()) or default_ua
            raw_items.append((name, origin, cookie, ua))
    else:
        for line in text.replace("\r", "\n").split("\n"):
            for seg in line.split("&"):
                c = seg.strip()
                if c:
                    raw_items.append(("", "", c, default_ua))

    accounts: List[AccountSpec] = []
    seen_cookies: Dict[str, str] = {}
    for name, origin, cookie, ua in raw_items:
        if cookie in seen_cookies:
            logger.warning(f"{LogEmoji.WARNING} 检测到重复 Cookie（与账号 {seen_cookies[cookie]} 相同），已自动去重跳过。")
            continue
        spec = AccountSpec(
            index=len(accounts) + 1,
            cookie=cookie,
            name=name,
            origin=origin,
            user_agent=ua,
        )
        seen_cookies[cookie] = spec.label
        accounts.append(spec)

    return accounts


def log_method(func):
    """日志装饰器"""

    def wrapper(self, *args, **kwargs):
        method_name = func.__name__
        try:
            return func(self, *args, **kwargs)
        except Exception as e:
            logger.error(
                f"{LogEmoji.COOKIE}[{self.cookie_label}] {LogEmoji.DOMAIN}[{self.domain}] "
                f"{LogEmoji.ERROR} {method_name} 执行失败: {e}"
            )

            default_errors = {
                "checkin": {
                    "status": "签到失败",
                    "points": "0",
                    "message": f"执行失败: {e}",
                    "code": CheckinStatus.FAILURE,
                    "turnstile": False,
                },
                "get_status": ("None 天", -2),
                "get_points": ("None 积分", None),
                "exchange": "兑换失败",
            }

            if method_name in default_errors:
                error_template = default_errors[method_name]
                if isinstance(error_template, dict):
                    return error_template.copy()
                return error_template
            raise

    return wrapper


class Config:
    """应用配置"""

    ENV_PUSH_KEY = "PUSHDEER_SENDKEY"
    ENV_SERVERCHAN_KEY = "SERVERCHAN_SENDKEY"
    ENV_WEBHOOK_URL = "NOTIFY_WEBHOOK_URL"
    ENV_WEBHOOK_TYPE = "NOTIFY_WEBHOOK_TYPE"  # auto|generic|feishu|dingtalk|wecom|discord
    ENV_COOKIES = "GLADOS_COOKIES"
    ENV_EXCHANGE_PLAN = "GLADOS_EXCHANGE_PLAN"
    ENV_VERBOSE = "GLADOS_VERBOSE"
    ENV_DOMAINS = "GLADOS_DOMAINS"
    ENV_USER_AGENT = "GLADOS_USER_AGENT"

    DEFAULT_VERBOSE = False
    DEFAULT_DOMAINS = ["glados.cloud"]

    EXCHANGE_PLANS = {
        ExchangePlan.PLAN100.value: 100,
        ExchangePlan.PLAN200.value: 200,
        ExchangePlan.PLAN500.value: 500,
    }

    def __init__(self, env: Optional[Dict[str, str]] = None):
        self._env = env if env is not None else os.environ
        self.push_key: str = ""
        self.serverchan_key: str = ""
        self.webhook_url: str = ""
        self.webhook_type: str = "auto"
        self.accounts: List[AccountSpec] = []
        self.cookies_list: List[str] = []
        self.cookie_warnings: List[str] = []
        self.exchange_plan: str = ""
        self.verbose: bool = self.DEFAULT_VERBOSE
        self.domains: List[str] = self.DEFAULT_DOMAINS.copy()
        self.custom_ua: str = ""
        self.load_error: str = ""
        self._load_config()

    def _load_config(self) -> None:
        """加载配置"""
        push_key_env = self._env.get(self.ENV_PUSH_KEY)
        serverchan_key_env = self._env.get(self.ENV_SERVERCHAN_KEY)
        webhook_url_env = self._env.get(self.ENV_WEBHOOK_URL)
        webhook_type_env = self._env.get(self.ENV_WEBHOOK_TYPE)
        raw_cookies_env = self._env.get(self.ENV_COOKIES)
        exchange_plan_env = self._env.get(self.ENV_EXCHANGE_PLAN)
        verbose_env = self._env.get(self.ENV_VERBOSE)
        domains_env = self._env.get(self.ENV_DOMAINS)
        custom_ua_env = self._env.get(self.ENV_USER_AGENT)

        self.push_key = push_key_env.strip() if push_key_env else ""
        self.serverchan_key = serverchan_key_env.strip() if serverchan_key_env else ""
        self.webhook_url = webhook_url_env.strip() if webhook_url_env else ""
        self.custom_ua = custom_ua_env.strip() if custom_ua_env else ""

        allowed_webhook_types = {"auto", "generic", "feishu", "dingtalk", "wecom", "discord"}
        if webhook_type_env:
            w_type = webhook_type_env.strip().lower()
            self.webhook_type = w_type if w_type in allowed_webhook_types else "auto"
        else:
            self.webhook_type = "auto"

        if not raw_cookies_env or not raw_cookies_env.strip():
            logger.warning(f"{LogEmoji.WARNING} 环境变量 '{self.ENV_COOKIES}' 未设置。")
            self.load_error = f"环境变量 '{self.ENV_COOKIES}' 未设置"
        else:
            try:
                self.accounts = parse_accounts(raw_cookies_env, default_ua=self.custom_ua)
                self.cookies_list = [acc.cookie for acc in self.accounts]
                if not self.accounts:
                    self.load_error = f"环境变量 '{self.ENV_COOKIES}' 未包含任何有效账号"
            except ValueError as e:
                logger.error(f"{LogEmoji.ERROR} 解析 {self.ENV_COOKIES} 失败: {e}")
                self.load_error = str(e)

            for acc in self.accounts:
                warns = diagnose_cookie(acc.cookie)
                for w in warns:
                    logger.warning(f"{LogEmoji.COOKIE}[{acc.label}] {LogEmoji.WARNING} {w}")
                    self.cookie_warnings.append(f"账号 {acc.label}: {w}")

        if exchange_plan_env:
            ep = exchange_plan_env.strip().lower()
            if ep in self.EXCHANGE_PLANS:
                self.exchange_plan = ep
                logger.info(f"{LogEmoji.SUCCESS} 使用指定的兑换计划: {self.exchange_plan}")
            else:
                logger.warning(
                    f"{LogEmoji.WARNING} 环境变量 '{self.ENV_EXCHANGE_PLAN}' 的值 '{exchange_plan_env}' 无效，跳过自动兑换。"
                )
                self.exchange_plan = ""
        else:
            self.exchange_plan = ""

        if domains_env:
            custom_domains = [normalize_origin(d) for d in domains_env.split(",")]
            custom_domains = [d for d in custom_domains if d]
            if custom_domains:
                self.domains = custom_domains
                logger.info(f"{LogEmoji.SUCCESS} 使用自定义域名列表: {self.domains}")

        if verbose_env is not None:
            v_lower = verbose_env.lower().strip()
            self.verbose = v_lower in ["true", "1", "yes", "y"]

        logger.info(f"{LogEmoji.INFO} 共加载了 {len(self.accounts)} 个账号用于签到。")
        logger.info(f"{LogEmoji.INFO} 默认目标域名列表: {', '.join(self.domains)}")
        logger.info(f"{LogEmoji.INFO} 当前 PushDeer 推送: {'已配置' if self.push_key else '未配置'}。")
        logger.info(f"{LogEmoji.INFO} 当前 Server酱 推送: {'已配置' if self.serverchan_key else '未配置'}。")
        logger.info(f"{LogEmoji.INFO} 当前 Webhook 推送: {'已配置 (' + self.webhook_type + ')' if self.webhook_url else '未配置'}。")
        logger.info(f"{LogEmoji.INFO} 全局自定义 User-Agent: {'已配置' if self.custom_ua else '未配置（使用账号级 UA 或设备自适应）'}。")
        logger.info(f"{LogEmoji.INFO} 自动兑换计划: {self.exchange_plan or '已关闭（默认）'}。")
        logger.info(f"{LogEmoji.INFO} 详细日志输出: {self.verbose}。")


class API:
    """API 调用"""

    CHECKIN_URL = APIEndpoint.CHECKIN.value
    STATUS_URL = APIEndpoint.STATUS.value
    POINTS_URL = APIEndpoint.POINTS.value
    EXCHANGE_URL = APIEndpoint.EXCHANGE.value

    def __init__(
        self,
        domain: str,
        cookie_index: int = 0,
        cookie_label: str = "",
        verbose: bool = False,
        custom_ua: str = "",
    ):
        self.domain: str = domain
        self.cookie_index: int = cookie_index
        self.cookie_label: str = cookie_label or str(cookie_index)
        self.verbose: bool = verbose
        self.custom_ua: str = custom_ua
        self.cloudflare_blocked: bool = False
        self.headers: Dict[str, str] = self._get_headers()
        self._device_ua_cache: Dict[str, str] = {}
        self.session = requests.Session()
        self.session.headers.update(self.headers)

        retry_strategy = Retry(
            total=2,
            backoff_factor=0.8,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET", "POST"),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

        # 非幂等请求（如积分兑换）禁用自动重试，防止网络波动时重复扣减积分
        self._no_retry_session = requests.Session()
        self._no_retry_session.headers.update(self.headers)
        no_retry_adapter = HTTPAdapter(max_retries=Retry(total=0))
        self._no_retry_session.mount("https://", no_retry_adapter)
        self._no_retry_session.mount("http://", no_retry_adapter)

    def close(self) -> None:
        """关闭 session"""
        for sess_attr in ("session", "_no_retry_session"):
            sess = getattr(self, sess_attr, None)
            if sess is not None:
                try:
                    sess.close()
                except Exception as e:
                    logger.error(f"{LogEmoji.ERROR} 关闭 session 时发生错误: {e}")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def _get_headers(self) -> Dict[str, str]:
        default_ua = self.custom_ua or PLATFORM_UA["Windows"]
        return {
            "origin": f"https://{self.domain}",
            "user-agent": default_ua,
        }

    def _log(self, level: str, emoji: str, message: str, force: bool = False) -> None:
        prefix = f"{LogEmoji.COOKIE}[{self.cookie_label}] {LogEmoji.DOMAIN}[{self.domain}]"
        log_message = f"{prefix} {emoji} {message}"

        if force or self.verbose:
            if level == "info":
                logger.info(log_message)
            elif level == "warning":
                logger.warning(log_message)
            elif level == "error":
                logger.error(log_message)

    def _get_full_url(self, path: str) -> str:
        return f"https://{self.domain}{path}"

    @staticmethod
    def _looks_like_cloudflare(response: requests.Response) -> bool:
        status = response.status_code
        if status not in (403, 429, 503):
            return False
        server = response.headers.get("server", "").lower()
        mitigated = response.headers.get("cf-mitigated", "").lower()
        body = (response.text or "")[:4000].lower()
        return (
            "cloudflare" in server
            or "cloudflare" in body
            or "just a moment" in body
            or "turnstile" in body
            or mitigated in ("challenge", "managed")
            or status == 429
        )

    def _make_request(
        self,
        url: str,
        method: str,
        data: Optional[Dict] = None,
        cookies: str = "",
        user_agent: Optional[str] = None,
        retry: bool = True,
    ) -> Optional[requests.Response]:
        """发送 HTTP 请求"""
        session_headers = self.headers.copy()
        if user_agent:
            session_headers["user-agent"] = user_agent
        session_headers["cookie"] = cookies
        target_session = self.session if retry else self._no_retry_session

        try:
            if method.upper() == "POST":
                response = target_session.post(url, headers=session_headers, data=data, timeout=(15, 30))
            elif method.upper() == "GET":
                response = target_session.get(url, headers=session_headers, timeout=(15, 30))
            else:
                self._log("error", LogEmoji.ERROR, f"不支持的 HTTP 方法: {method}", force=True)
                return None

            if not response.ok:
                if self._looks_like_cloudflare(response):
                    self.cloudflare_blocked = True
                    self._log(
                        "warning",
                        LogEmoji.WARNING,
                        f"向 {url} 请求被 Cloudflare 拦截或限流（HTTP {response.status_code}）。{TURNSTILE_FALLBACK_HINT}",
                        force=True,
                    )
                else:
                    body = response.text or ""
                    is_html = "html" in response.headers.get("Content-Type", "").lower() or body.lstrip()[:1] == "<"
                    snippet = "（HTML 响应，已省略）" if is_html else body[:200]
                    self._log(
                        "warning",
                        LogEmoji.WARNING,
                        f"向 {url} 发起的请求响应状态码 {response.status_code}。响应内容: {snippet}",
                        force=True,
                    )
                return None
            return response
        except requests.exceptions.RequestException as e:
            self._log("error", LogEmoji.ERROR, f"向 {url} 发起请求时发生网络错误: {e}", force=True)
            return None

    def _get_checkin_data(self) -> Dict[str, str]:
        return {"token": self.domain}

    @log_method
    def checkin(self, cookies: str) -> Dict[str, Any]:
        """执行签到，含自适应设备平台切换重试机制"""
        url = self._get_full_url(self.CHECKIN_URL)
        checkin_data = self._get_checkin_data()

        start_ua = self.custom_ua or self._device_ua_cache.get("_last") or self.headers.get("user-agent")
        raw = self._checkin_attempt(url, checkin_data, cookies, start_ua)

        if raw is not None and raw.get("code") == 4 and raw.get("reason") == "device-mismatch":
            login_device = raw.get("loginDevice")
            if not self.custom_ua:
                recover_ua = self._device_ua_cache.get(login_device) or PLATFORM_UA.get(login_device)
                if recover_ua and recover_ua != start_ua:
                    self._log(
                        "warning",
                        LogEmoji.WARNING,
                        f"设备平台不匹配 (loginDevice={login_device})，自动切换 UA 为对应平台重试...",
                        force=True,
                    )
                    raw = self._checkin_attempt(url, checkin_data, cookies, recover_ua)

        return self._parse_checkin(raw)

    def _checkin_attempt(self, url: str, data: Dict, cookies: str, user_agent: str) -> Optional[Dict]:
        response = self._make_request(url, "POST", data, cookies, user_agent=user_agent)
        if not response:
            return None
        try:
            raw = response.json()
        except ValueError:
            self._log("error", LogEmoji.ERROR, "签到响应不是合法的 JSON", force=True)
            return None

        if raw.get("code") == 4 and raw.get("reason") == "device-mismatch":
            login_device = raw.get("loginDevice")
            if login_device in PLATFORM_UA:
                self._device_ua_cache[login_device] = PLATFORM_UA[login_device]
        elif raw.get("code") in (CheckinStatus.SUCCESS.value, CheckinStatus.REPEAT.value):
            self._device_ua_cache["_last"] = user_agent

        return raw

    def _parse_checkin(self, raw: Optional[Dict]) -> Dict[str, Any]:
        """解析签到响应并格式化日志"""
        result: Dict[str, Any] = {
            "status": "签到失败",
            "points": "0",
            "message": "",
            "code": CheckinStatus.FAILURE,
            "turnstile": bool(self.cloudflare_blocked),
        }

        if not raw:
            result["message"] = "Cloudflare 拦截" if self.cloudflare_blocked else "网络请求失败"
            return result

        raw_code = raw.get("code", -2)
        if isinstance(raw_code, str) and raw_code.strip().lstrip("-").isdigit():
            code = int(raw_code.strip())
        else:
            code = raw_code
        message = str(raw.get("message", "无消息字段"))
        lower_msg = message.lower()
        points_val = raw.get("points", 0)
        try:
            points_int = int(float(points_val))
        except (TypeError, ValueError):
            points_int = 0
        points = str(points_int)

        is_turnstile = (
            code == 5
            or str(raw.get("reason", "")).lower() == "turnstile"
            or "turnstile" in lower_msg
            or "cloudflare" in lower_msg
        )
        if is_turnstile:
            self.cloudflare_blocked = True
            result["turnstile"] = True
            self._log(
                "error",
                LogEmoji.ERROR,
                f"Cloudflare Turnstile 验证未通过 (code={code}, message={message})。{TURNSTILE_FALLBACK_HINT}",
                force=True,
            )
            result["message"] = message
            return result

        if "please checkin via" in lower_msg:
            self._log("error", LogEmoji.ERROR, f"签到被拒：{message}（签到域名与账号所属站点不一致）", force=True)
            result["message"] = message
            return result

        repeated = raw.get("repeated")
        if repeated is True or code == CheckinStatus.REPEAT.value:
            self._log("info", LogEmoji.REPEAT, f"{{ code: {code}, message: {message} }}", force=True)
            result["code"] = CheckinStatus.REPEAT
            result["status"] = "重复签到"
            result["points"] = "0"
            result["message"] = message
            result["turnstile"] = False
            return result

        if code == CheckinStatus.SUCCESS.value:
            self._log("info", LogEmoji.SUCCESS, f"{{ code: {code}, points: {points}, message: {message} }}", force=True)
            result["code"] = CheckinStatus.SUCCESS
            result["status"] = "签到成功"
            result["points"] = points
            result["message"] = message
            result["turnstile"] = False
            return result

        reason = raw.get("reason", "")
        if code == 4:
            if reason == "device-mismatch":
                login_device = raw.get("loginDevice") or "未知"
                self._log(
                    "error",
                    LogEmoji.ERROR,
                    f"设备平台不匹配 (loginDevice={login_device})，建议配置提取 Cookie 时浏览器的 User-Agent",
                    force=True,
                )
            else:
                self._log(
                    "error",
                    LogEmoji.ERROR,
                    f"服务端拒绝签到 (code=4, reason={reason})，请检查账户状态或风控",
                    force=True,
                )
        elif code == -2:
            self._log(
                "error",
                LogEmoji.ERROR,
                f"无权限 (code=-2)：Cookie 可能已失效，请重新登录 {self.domain} 获取包含 gld:sess 的最新 Cookie",
                force=True,
            )
        else:
            self._log(
                "error",
                LogEmoji.ERROR,
                f"签到异常 (code={code}, message={message})",
                force=True,
            )

        result["code"] = CheckinStatus.FAILURE
        result["status"] = "签到失败"
        result["points"] = "0"
        result["message"] = message
        return result

    @log_method
    def get_status(self, cookies: str) -> Tuple[str, int]:
        """获取账号剩余天数状态"""
        url = self._get_full_url(self.STATUS_URL)
        response = self._make_request(url, "GET", cookies=cookies)

        if response:
            try:
                data = response.json()
            except ValueError:
                return "None 天", -2

            code = data.get("code", -2)
            payload = data.get("data")
            left_days = payload.get("leftDays") if isinstance(payload, dict) else None

            if left_days is not None:
                left_days_int = int(float(left_days))
                self._log("info", LogEmoji.SUCCESS, f"{{ code: {code}, leftDays: {left_days_int} 天 }}")
                return f"{left_days_int} 天", code
            self._log("info", LogEmoji.FAIL, f"{{ code: {code}, leftDays: {left_days} 天 }}", force=True)
            return "None 天", code

        self._log("warning", LogEmoji.WARNING, "获取状态失败", force=True)
        return "None 天", -2

    @log_method
    def get_points(self, cookies: str) -> Tuple[str, Optional[int]]:
        """获取总积分"""
        url = self._get_full_url(self.POINTS_URL)
        response = self._make_request(url, "GET", cookies=cookies, retry=False)

        if response:
            try:
                data = response.json()
            except ValueError:
                return "None 积分", None

            code = data.get("code", -2)
            points = data.get("points", None)

            if points is not None:
                points_int = int(float(points))
                self._log("info", LogEmoji.SUCCESS, f"{{ code: {code}, points: {points_int} 积分 }}")
                return f"{points_int} 积分", points_int
            self._log("info", LogEmoji.FAIL, f"{{ code: {code}, points: {points} 积分 }}", force=True)
            return "None 积分", None

        self._log("warning", LogEmoji.WARNING, "获取积分失败", force=True)
        return "None 积分", None

    @log_method
    def exchange(self, cookies: str, plan: str, required_points: int) -> str:
        """执行积分兑换（非幂等请求，不自动重试）"""
        url = self._get_full_url(self.EXCHANGE_URL)
        response = self._make_request(url, "POST", {"planType": plan}, cookies, retry=False)

        if response:
            try:
                data = response.json()
            except ValueError:
                return "兑换失败"

            code = data.get("code", -2)
            message = data.get("message", "未知错误")

            if code == 0:
                self._log("info", LogEmoji.SUCCESS, f"{{ code: {code}, message: {message} }}")
                return f"兑换成功: {plan}"
            self._log("info", LogEmoji.FAIL, f"{{ code: {code}, message: {message} }}", force=True)
            return f"兑换失败: {message}"

        self._log("warning", LogEmoji.WARNING, "兑换请求未完成", force=True)
        return "兑换未完成"


@dataclass()
class CheckinResult:
    """签到结果实体"""

    cookie_index: int
    domain: str
    name: str = ""
    status: str = "签到失败"
    points: str = "0"
    days: str = "None"
    points_total: str = "None"
    exchange: str = ""
    turnstile: bool = False
    message: str = ""
    code: CheckinStatus = CheckinStatus.FAILURE

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def render_payload(payload: dict, line_sep: str = "\n") -> str:
    """将结构化签到结果渲染为文本（与浏览器扩展 notifySummary 逐字对齐）"""
    rows = payload.get("rows", [])
    show_name = len(rows) > 1 and any(r.get("name") for r in rows)
    lines = []
    for r in rows:
        name_cell = f"{r.get('name') or '未命名'}  " if show_name else ""
        line = (
            f"#{r['index']}  {name_cell}{r['emoji']} {r['status']}  {r['domain']}  "
            f"获得 {r['points']} 积分 · 剩余 {r['days']} · 总 {r['points_total']}"
        )
        if r.get("exchange"):
            line += f" · {r['exchange']}"
        lines.append(line)

    note = payload.get("note")
    if note:
        lines.append(note)

    diagnostics = payload.get("diagnostics")
    if diagnostics:
        if lines:
            lines.append("")
        lines.append(diagnostics)

    return line_sep.join(lines)


class PushBackend:
    """推送后端抽象基类"""

    name: str = "base"

    def send(self, title: str, payload: dict) -> bool:
        raise NotImplementedError

    def _render(self, payload: dict) -> str:
        return render_payload(payload, "\n")


class PushDeerBackend(PushBackend):
    """PushDeer 推送后端"""

    name = "PushDeer"

    def __init__(self, push_key: str):
        self.push_key = push_key

    def send(self, title: str, payload: dict) -> bool:
        try:
            from pypushdeer import PushDeer

            ok = PushDeer(pushkey=self.push_key).send_text(title, desp=self._render(payload))
            if not ok:
                logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送失败: 接口返回失败。")
                return False
            logger.info(f"{LogEmoji.SUCCESS} [{self.name}] 推送发送成功。")
            return True
        except Exception as e:
            logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送失败: {e}")
            return False


class ServerChanBackend(PushBackend):
    """Server酱 推送后端"""

    name = "Server酱"

    def __init__(self, send_key: str):
        self.send_key = send_key

    def _render(self, payload: dict) -> str:
        return render_payload(payload, "  \n")

    def send(self, title: str, payload: dict) -> bool:
        try:
            from serverchan_sdk import sc_send
        except ImportError:
            logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送失败: 未安装 serverchan_sdk，请先执行 pip install serverchan-sdk。")
            return False

        try:
            resp = sc_send(sendkey=self.send_key, title=title, desp=self._render(payload))
            if isinstance(resp, dict) and resp.get("code") == 0:
                logger.info(f"{LogEmoji.SUCCESS} [{self.name}] 推送发送成功。")
                return True
            logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送失败: 接口返回 {resp}")
            return False
        except Exception as e:
            logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送失败: {e}")
            return False


class WebhookBackend(PushBackend):
    """通用 Webhook 推送后端（支持飞书 / 钉钉 / 企业微信 / Discord / Generic）"""

    name = "Webhook"

    def __init__(self, webhook_url: str, webhook_type: str = "auto"):
        self.webhook_url = webhook_url
        self.webhook_type = webhook_type

    @staticmethod
    def _detect_webhook_type(url: str) -> str:
        lower = url.lower()
        if "feishu.cn" in lower or "larksuite.com" in lower or "open.feishu" in lower:
            return "feishu"
        if "oapi.dingtalk.com" in lower:
            return "dingtalk"
        if "qyapi.weixin.qq.com" in lower:
            return "wecom"
        if "discord.com/api/webhooks" in lower or "discordapp.com/api/webhooks" in lower:
            return "discord"
        return "generic"

    @staticmethod
    def _build_payload(title: str, content: str, w_type: str) -> Dict[str, object]:
        text = f"{title}\n\n{content}".strip() if content else title
        if w_type == "feishu":
            return {"msg_type": "text", "content": {"text": text}}
        if w_type in ("dingtalk", "wecom"):
            return {"msgtype": "text", "text": {"content": text}}
        if w_type == "discord":
            return {"content": text[:2000]}
        return {
            "title": title,
            "content": content,
            "text": text,
            "message": text,
            "source": "Glados-Railgun-checkin",
        }

    @staticmethod
    def _is_business_ok(data: Any, w_type: str) -> bool:
        if not isinstance(data, dict):
            return True
        if w_type == "feishu":
            if "code" in data:
                return data.get("code") == 0
            if "StatusCode" in data:
                return data.get("StatusCode") == 0
            return True
        if w_type in ("dingtalk", "wecom"):
            return data.get("errcode", 0) == 0
        return True

    def send(self, title: str, payload: dict) -> bool:
        content = self._render(payload)
        w_type = self.webhook_type
        if w_type == "auto":
            w_type = self._detect_webhook_type(self.webhook_url)

        body = self._build_payload(title, content, w_type)
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "Glados-Railgun-checkin/2.1"}

        try:
            resp = requests.post(self.webhook_url, headers=headers, json=body, timeout=(10, 30))
            if not resp.ok:
                logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送失败: HTTP {resp.status_code}, body={resp.text[:200]}")
                return False
            try:
                resp_json = resp.json()
            except ValueError:
                resp_json = None
            if not self._is_business_ok(resp_json, w_type):
                logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送业务返回失败 (类型={w_type}): {resp_json}")
                return False
            logger.info(f"{LogEmoji.SUCCESS} [{self.name}] 推送发送成功 (类型={w_type}, HTTP {resp.status_code})。")
            return True
        except Exception as e:
            logger.error(f"{LogEmoji.ERROR} [{self.name}] 推送异常: {e}")
            return False


class PushService:
    """推送服务组合聚合器"""

    def __init__(self, config: Optional[Config]):
        self.backends: List[PushBackend] = []
        if config:
            if getattr(config, "push_key", ""):
                self.backends.append(PushDeerBackend(config.push_key))
            if getattr(config, "serverchan_key", ""):
                self.backends.append(ServerChanBackend(config.serverchan_key))
            if getattr(config, "webhook_url", ""):
                self.backends.append(WebhookBackend(config.webhook_url, config.webhook_type))

    def send(self, title: str, payload: dict) -> bool:
        if not self.backends:
            logger.info(f"{LogEmoji.WARNING} 未配置任何推送密钥/URL，跳过推送通知。")
            return False

        backend_names = "、".join(b.name for b in self.backends)
        logger.info(f"{LogEmoji.INFO} 已配置 {len(self.backends)} 个推送渠道（{backend_names}），开始发送...")
        results = [backend.send(title, payload) for backend in self.backends]
        if any(results):
            logger.info(f"{LogEmoji.SUCCESS} 推送完成：{sum(results)}/{len(results)} 个渠道发送成功。")
            return True
        logger.error(f"{LogEmoji.ERROR} 全部推送渠道发送失败。")
        return False


class Checker:
    """签到核心协调器"""

    def __init__(self, config: Config):
        self.config = config
        self.results: List[CheckinResult] = []

    def _log(self, label: str, domain: str, emoji: str, message: str, force: bool = False) -> None:
        if self.config.verbose or force:
            logger.info(f"{LogEmoji.COOKIE}[{label}] {LogEmoji.DOMAIN}[{domain}] {emoji} {message}")

    def checkin_all(self):
        """执行所有签到任务"""
        accounts = self.config.accounts
        if not accounts and self.config.cookies_list:
            accounts = [
                AccountSpec(index=i, cookie=c, user_agent=self.config.custom_ua)
                for i, c in enumerate(self.config.cookies_list, 1)
            ]

        logger.info(f"{LogEmoji.INFO} 共 {len(accounts)} 个账号待处理")

        for acc in accounts:
            logger.info(f"{LogEmoji.START} ========== 开始处理账号 {acc.label} ==========")
            target_domains = [acc.origin] if acc.origin else self.config.domains

            for domain in target_domains:
                logger.info(f"{LogEmoji.INFO} ----- 账号 {LogEmoji.COOKIE}[{acc.label}] on {LogEmoji.DOMAIN}[{domain}] -----")
                result = self._checkin_on_domain(acc, domain)
                self.results.append(result)

                result_message = f"结果: {result.status}"
                if result.code == CheckinStatus.SUCCESS:
                    if self.config.verbose:
                        result_message = (
                            f"结果: {result.status}, 获得 {result.points} 积分, "
                            f"剩余 {result.days}, 总 {result.points_total}"
                        )
                    self._log(acc.label, domain, LogEmoji.SUCCESS, result_message, force=True)
                elif result.code == CheckinStatus.REPEAT:
                    self._log(acc.label, domain, LogEmoji.REPEAT, result_message, force=True)
                else:
                    self._log(acc.label, domain, LogEmoji.WARNING, result_message, force=True)

    def _checkin_on_domain(self, acc: AccountSpec, domain: str) -> CheckinResult:
        result = CheckinResult(cookie_index=acc.index, domain=domain, name=acc.name)

        with API(
            domain,
            acc.index,
            cookie_label=acc.label,
            verbose=self.config.verbose,
            custom_ua=acc.user_agent or self.config.custom_ua,
        ) as api:
            # 1. 查询剩余天数
            self._log(acc.label, domain, LogEmoji.STATUS, "查询剩余天数")
            days_str, _ = api.get_status(acc.cookie)
            result.days = days_str

            # 2. 执行签到
            self._log(acc.label, domain, LogEmoji.CHECKIN, "执行签到")
            checkin_result = api.checkin(acc.cookie)
            result.status = checkin_result["status"]
            result.code = checkin_result.get("code", CheckinStatus.FAILURE)
            result.points = str(checkin_result.get("points", 0))
            result.turnstile = bool(checkin_result.get("turnstile")) or (
                result.code == CheckinStatus.FAILURE and api.cloudflare_blocked
            )
            result.message = str(checkin_result.get("message", ""))

            # 3. 查询总积分
            self._log(acc.label, domain, LogEmoji.POINTS, "查询总积分")
            points_str, points_num = api.get_points(acc.cookie)
            result.points_total = points_str

            # 4. 自动兑换：仅在签到成功/重复且积分充足时发起兑换，避免无效报错
            if self.config.exchange_plan in self.config.EXCHANGE_PLANS:
                required_points = self.config.EXCHANGE_PLANS[self.config.exchange_plan]
                if result.code not in (CheckinStatus.SUCCESS, CheckinStatus.REPEAT):
                    self._log(acc.label, domain, LogEmoji.INFO, "本次签到未成功，跳过自动兑换。")
                elif points_num is not None and points_num < required_points:
                    self._log(
                        acc.label,
                        domain,
                        LogEmoji.INFO,
                        f"当前总积分 ({points_num}) 未达到 {self.config.exchange_plan} 所需积分 ({required_points})，跳过自动兑换。",
                    )
                else:
                    self._log(
                        acc.label,
                        domain,
                        LogEmoji.EXCHANGE,
                        f"开始兑换 {self.config.exchange_plan} (需要 {required_points} 积分)",
                    )
                    result.exchange = api.exchange(acc.cookie, self.config.exchange_plan, required_points)
            else:
                self._log(acc.label, domain, LogEmoji.INFO, "未配置自动兑换计划，跳过。")

        return result

    def get_results(self) -> List[Dict[str, Any]]:
        return [result.to_dict() for result in self.results]

    def format_results(self) -> dict:
        results = self.get_results()

        success_count = sum(1 for r in results if r["code"] == CheckinStatus.SUCCESS)
        repeat_count = sum(1 for r in results if r["code"] == CheckinStatus.REPEAT)
        fail_count = sum(1 for r in results if r["code"] == CheckinStatus.FAILURE)
        any_turnstile = any(r.get("turnstile") for r in results)

        status_emoji_map = {
            CheckinStatus.SUCCESS: LogEmoji.SUCCESS,
            CheckinStatus.REPEAT: LogEmoji.REPEAT,
            CheckinStatus.FAILURE: LogEmoji.ERROR,
        }

        title = f"GLaDOS 签到 · 成功 {success_count} · 失败 {fail_count} · 重复 {repeat_count}"
        if fail_count > 0 and success_count == 0 and repeat_count == 0:
            if any_turnstile:
                title = f"GLaDOS 签到被 Cloudflare 验证拦截 · 失败 {fail_count}"
            else:
                title = f"GLaDOS 签到异常（全失败，需检查 Cookie/网络） · 失败 {fail_count}"

        rows = []
        for i, res in enumerate(results, 1):
            rows.append(
                {
                    "index": i,
                    "name": res.get("name", ""),
                    "emoji": status_emoji_map.get(res["code"], LogEmoji.ERROR),
                    "status": res["status"],
                    "domain": res["domain"],
                    "points": res["points"],
                    "days": res["days"],
                    "points_total": res["points_total"],
                    "exchange": res.get("exchange", ""),
                }
            )

        diag_lines = []
        if getattr(self.config, "cookie_warnings", None):
            diag_lines.append("⚠️ Cookie 格式检测异常：")
            for w in self.config.cookie_warnings:
                diag_lines.append(f"• {w}")

        if any_turnstile:
            diag_lines.append(f"⚠️ {TURNSTILE_FALLBACK_HINT}")
        elif fail_count > 0 and success_count == 0 and repeat_count == 0:
            if not diag_lines:
                diag_lines.append("⚠️ 诊断提示：")
            diag_lines.extend(
                [
                    "1. 若日志显示无权限(code=-2)，说明当前 Cookie 已失效。请在浏览器登录站点复制最新的 gld:sess 与 gld:sess.sig 更新 GLADOS_COOKIES；",
                    "2. 若日志显示设备不匹配(code=4)，建议配置提取 Cookie 时浏览器的 User-Agent。",
                ]
            )

        return {
            "title": title,
            "rows": rows,
            "success": success_count,
            "fail": fail_count,
            "repeat": repeat_count,
            "diagnostics": "\n".join(diag_lines),
        }


logger = init_logger()


def main():
    """主程序入口"""
    exit_code = 0
    config: Optional[Config] = None
    try:
        logger.info(f"{LogEmoji.START} 步骤 1: 加载配置")
        config = Config()

        if not config.accounts:
            err_reason = config.load_error or "未找到有效的 Cookie"
            logger.error(f"{LogEmoji.ERROR} {err_reason}，退出程序。")
            payload = {
                "title": "# GLaDOS 签到配置错误",
                "rows": [],
                "diagnostics": f"配置异常：{err_reason}。请检查 GLADOS_COOKIES 环境变量或仓库 Secret。",
            }
            exit_code = 1
        else:
            logger.info(f"{LogEmoji.START} 步骤 2: 执行签到任务")
            checker = Checker(config)
            checker.checkin_all()

            logger.info(f"{LogEmoji.START} 步骤 3: 格式化汇总结果")
            payload = checker.format_results()
            logger.info(f"\n{LogEmoji.END} ========== 签到总结 ==========\n{payload['title']}\n{render_payload(payload)}")

    except Exception as e:
        logger.error(f"{LogEmoji.ERROR} 主程序执行发生未预期异常: {e}")
        payload = {"title": "# 脚本执行出错", "rows": [], "note": f"异常详情: {e}"}
        exit_code = 1

    logger.info(f"{LogEmoji.START} 步骤 4: 发送推送通知")
    push_service = PushService(config)
    push_service.send(payload["title"], payload)
    logger.info(f"{LogEmoji.END} 签到任务流程结束")

    if exit_code != 0:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
