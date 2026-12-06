import json
import logging
import os
import unittest
from unittest.mock import MagicMock, patch

import checkin
from logging_config import AlignedFormatter, redact


class TestLoggingRedaction(unittest.TestCase):
    def test_redact_cookies_bearer_and_webhooks(self):
        raw = (
            "cookie: gld:sess=secret123; gld:sess.sig=sig456; koa:sess=old789; "
            "'cookie': 'gld:sess=singlequote999'; "
            "Authorization: Bearer tok_abc; "
            "url1=https://open.feishu.cn/open-apis/bot/v2/hook/feishu_sec_001 "
            "url2=https://oapi.dingtalk.com/robot/send?access_token=ding_sec_002 "
            "url3=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom_sec_003 "
            "url4=https://discord.com/api/webhooks/123456/discord_sec_004 "
            "url5=https://sctapi.ftqq.com/SCT999888SECRET.send"
        )
        redacted = redact(raw)
        for secret in (
            "secret123",
            "sig456",
            "old789",
            "singlequote999",
            "tok_abc",
            "feishu_sec_001",
            "ding_sec_002",
            "wecom_sec_003",
            "discord_sec_004",
            "SCT999888SECRET",
        ):
            self.assertNotIn(secret, redacted)
        self.assertIn("gld:sess=[REDACTED]", redacted)
        self.assertIn("Bearer [REDACTED]", redacted)
        self.assertIn("/open-apis/bot/v2/hook/[REDACTED]", redacted)
        self.assertIn("access_token=[REDACTED]", redacted)
        self.assertIn("key=[REDACTED]", redacted)
        self.assertIn("/api/webhooks/123456/[REDACTED]", redacted)
        self.assertIn("sctapi.ftqq.com/[REDACTED].send", redacted)

    def test_formatter_percent_args_and_exception_redaction(self):
        fmt = AlignedFormatter("%(levelname)s - %(message)s")
        # 1) '{"cookie": "%s"}' 不应因提前替换而抛 TypeError
        rec1 = logging.LogRecord("test", logging.INFO, __file__, 10, '{"cookie": "%s"}', ("gld:sess=val1",), None)
        out1 = fmt.format(rec1)
        self.assertNotIn("val1", out1)
        self.assertIn("[REDACTED]", out1)
        self.assertEqual(rec1.levelname, "INFO")

        # 2) "Bearer %s" 拼接后再脱敏不应泄露
        rec2 = logging.LogRecord("test", logging.WARNING, __file__, 11, "Auth: Bearer %s", ("my_jwt_token",), None)
        out2 = fmt.format(rec2)
        self.assertNotIn("my_jwt_token", out2)
        self.assertIn("Bearer [REDACTED]", out2)

        # 3) Exception 对象参数中包含飞书 Webhook URL 时必须脱敏
        err = RuntimeError("HTTPSConnectionPool: url /open-apis/bot/v2/hook/real_hook_secret timed out")
        rec3 = logging.LogRecord("test", logging.ERROR, __file__, 12, "推送异常: %s", (err,), None)
        out3 = fmt.format(rec3)
        self.assertNotIn("real_hook_secret", out3)
        self.assertIn("/open-apis/bot/v2/hook/[REDACTED]", out3)


class TestAccountParsing(unittest.TestCase):
    def test_parse_json_array_and_dedupe(self):
        raw = json.dumps(
            [
                {
                    "name": "主号",
                    "origin": "https://glados.cloud/console/checkin",
                    "cookie": "gld:sess=a; gld:sess.sig=b",
                    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
                },
                {
                    "name": "重复号",
                    "cookie": "gld:sess=a; gld:sess.sig=b",
                },
                {
                    "cookie": "koa:sess=c; koa:sess.sig=d",
                },
            ]
        )
        accounts = checkin.parse_accounts(raw)
        self.assertEqual(len(accounts), 2)
        self.assertEqual(accounts[0].name, "主号")
        self.assertEqual(accounts[0].label, "1:主号")
        self.assertEqual(accounts[0].origin, "glados.cloud")
        self.assertIn("Macintosh", accounts[0].user_agent)
        self.assertEqual(accounts[1].index, 2)
        self.assertEqual(accounts[1].label, "2")

    def test_parse_legacy_ampersand_and_newline(self):
        raw = "gld:sess=1; gld:sess.sig=2 & gld:sess=3; gld:sess.sig=4\ngld:sess=1; gld:sess.sig=2"
        accounts = checkin.parse_accounts(raw, default_ua="CustomUA/1.0")
        self.assertEqual(len(accounts), 2)
        self.assertEqual(accounts[0].user_agent, "CustomUA/1.0")

    def test_parse_rejects_unknown_fields(self):
        with self.assertRaises(ValueError):
            checkin.parse_accounts('[{"cookie": "gld:sess=1", "extra": 123}]')


class TestCheckinAndExchangeFlow(unittest.TestCase):
    def _mock_response(self, status_code=200, json_data=None, headers=None, text=""):
        resp = MagicMock()
        resp.status_code = status_code
        resp.ok = 200 <= status_code < 300
        resp.headers = headers or {"Content-Type": "application/json"}
        resp.text = text or (json.dumps(json_data) if json_data is not None else "")
        resp.json.return_value = json_data
        return resp

    def test_turnstile_failure_skips_exchange_and_reports_turnstile_diagnostic(self):
        cfg = checkin.Config(
            env={
                "GLADOS_COOKIES": "gld:sess=abc; gld:sess.sig=def",
                "GLADOS_EXCHANGE_PLAN": "plan200",
                "GLADOS_USER_AGENT": checkin.PLATFORM_UA["macOS"],
            }
        )
        checker = checkin.Checker(cfg)

        with patch.object(checkin.API, "_make_request") as mock_req:
            mock_req.side_effect = [
                self._mock_response(200, {"code": 0, "data": {"leftDays": "24.0"}}),
                self._mock_response(
                    200,
                    {
                        "code": 5,
                        "message": "Cloudflare verification failed. Nothing was recorded — please retry.",
                    },
                ),
                self._mock_response(200, {"code": 0, "points": "48.000000"}),
            ]
            checker.checkin_all()

        self.assertEqual(mock_req.call_count, 3)
        summary = checker.format_results()
        self.assertIn("Cloudflare 验证拦截", summary["title"])
        self.assertIn("extension/", summary["diagnostics"])
        self.assertEqual(summary["rows"][0]["exchange"], "")

    def test_transient_status_429_does_not_taint_successful_checkin(self):
        cfg = checkin.Config(env={"GLADOS_COOKIES": "gld:sess=abc; gld:sess.sig=def"})
        checker = checkin.Checker(cfg)

        with patch.object(checkin.API.session if hasattr(checkin.API, "session") else checkin.requests.Session, "get") as mock_get, \
             patch.object(checkin.requests.Session, "post") as mock_post:
            mock_get.side_effect = [
                self._mock_response(429, None, headers={"server": "cloudflare"}, text="Just a moment"),
                self._mock_response(200, {"code": 0, "points": "100"}),
            ]
            mock_post.return_value = self._mock_response(
                200, {"code": 0, "points": 10, "message": "Checkin! Got 10 Points"}
            )
            checker.checkin_all()

        summary = checker.format_results()
        self.assertEqual(summary["success"], 1)
        self.assertEqual(summary["diagnostics"], "")
        rendered = checkin.render_payload(summary)
        self.assertEqual(rendered, "#1  ✅ 签到成功  glados.cloud  获得 10 积分 · 剩余 None 天 · 总 100 积分")

    def test_insufficient_points_skips_exchange_even_on_success(self):
        cfg = checkin.Config(
            env={
                "GLADOS_COOKIES": '[{"name":"大号","origin":"glados.cloud","cookie":"gld:sess=abc; gld:sess.sig=def"}]',
                "GLADOS_EXCHANGE_PLAN": "plan200",
            }
        )
        checker = checkin.Checker(cfg)

        with patch.object(checkin.API, "_make_request") as mock_req:
            mock_req.side_effect = [
                self._mock_response(200, {"code": 0, "data": {"leftDays": "24"}}),
                self._mock_response(200, {"code": 0, "points": 12, "message": "Checkin! Got 12 Points"}),
                self._mock_response(200, {"code": 0, "points": "60"}),
            ]
            checker.checkin_all()

        self.assertEqual(mock_req.call_count, 3)
        summary = checker.format_results()
        self.assertEqual(summary["success"], 1)
        self.assertEqual(summary["rows"][0]["points"], "12")
        self.assertEqual(summary["rows"][0]["exchange"], "")

    def test_sufficient_points_executes_exchange(self):
        cfg = checkin.Config(
            env={
                "GLADOS_COOKIES": "gld:sess=abc; gld:sess.sig=def",
                "GLADOS_EXCHANGE_PLAN": "plan200",
            }
        )
        checker = checkin.Checker(cfg)

        with patch.object(checkin.API, "_make_request") as mock_req:
            mock_req.side_effect = [
                self._mock_response(200, {"code": 0, "data": {"leftDays": "5"}}),
                self._mock_response(200, {"code": 1, "repeated": True, "message": "Already checked in"}),
                self._mock_response(200, {"code": 0, "points": "220"}),
                self._mock_response(200, {"code": 0, "message": "Exchange success"}),
            ]
            checker.checkin_all()

        self.assertEqual(mock_req.call_count, 4)
        summary = checker.format_results()
        self.assertEqual(summary["repeat"], 1)
        self.assertEqual(summary["rows"][0]["exchange"], "兑换成功: plan200")

    def test_render_payload_matches_extension_format_verbatim(self):
        payload = {
            "rows": [
                {
                    "index": 1,
                    "name": "大号",
                    "emoji": "✅",
                    "status": "签到成功",
                    "domain": "glados.cloud",
                    "points": "10",
                    "days": "3935 天",
                    "points_total": "409 积分",
                    "exchange": "",
                },
                {
                    "index": 2,
                    "name": "",
                    "emoji": "🔄",
                    "status": "重复签到",
                    "domain": "glados.cloud",
                    "points": "2",
                    "days": "15 天",
                    "points_total": "20 积分",
                    "exchange": "",
                },
            ],
            "diagnostics": "",
        }
        expected = (
            "#1  大号  ✅ 签到成功  glados.cloud  获得 10 积分 · 剩余 3935 天 · 总 409 积分\n"
            "#2  未命名  🔄 重复签到  glados.cloud  获得 2 积分 · 剩余 15 天 · 总 20 积分"
        )
        self.assertEqual(checkin.render_payload(payload), expected)

    def test_main_exits_nonzero_when_cookies_missing(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit) as ctx:
                checkin.main()
            self.assertEqual(ctx.exception.code, 1)


class TestWebhookBackend(unittest.TestCase):
    def test_feishu_and_dingtalk_business_errors_detected_on_http_200(self):
        feishu_code_err = MagicMock(ok=True, status_code=200)
        feishu_code_err.json.return_value = {"code": 19001, "msg": "param invalid"}
        with patch("checkin.requests.post", return_value=feishu_code_err):
            self.assertFalse(checkin.WebhookBackend("https://open.feishu.cn/open-apis/bot/v2/hook/x").send("T", {"rows": []}))

        feishu_status_err = MagicMock(ok=True, status_code=200)
        feishu_status_err.json.return_value = {"StatusCode": 9499, "StatusMessage": "bad sign"}
        with patch("checkin.requests.post", return_value=feishu_status_err):
            self.assertFalse(checkin.WebhookBackend("https://open.feishu.cn/open-apis/bot/v2/hook/x").send("T", {"rows": []}))

        ding_err = MagicMock(ok=True, status_code=200)
        ding_err.json.return_value = {"errcode": 310000, "errmsg": "keywords not in content"}
        with patch("checkin.requests.post", return_value=ding_err):
            self.assertFalse(checkin.WebhookBackend("https://oapi.dingtalk.com/robot/send?access_token=x").send("T", {"rows": []}))

        wecom_err = MagicMock(ok=True, status_code=200)
        wecom_err.json.return_value = {"errcode": 93000, "errmsg": "invalid webhook url"}
        with patch("checkin.requests.post", return_value=wecom_err):
            self.assertFalse(checkin.WebhookBackend("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x").send("T", {"rows": []}))

    def test_discord_204_and_2000_char_truncation(self):
        discord_resp = MagicMock(ok=True, status_code=204)
        discord_resp.json.side_effect = ValueError("No content")
        long_diag = "A" * 2500
        with patch("checkin.requests.post", return_value=discord_resp) as mock_post:
            ok = checkin.WebhookBackend("https://discord.com/api/webhooks/123/abc").send(
                "Title", {"rows": [], "diagnostics": long_diag}
            )
        self.assertTrue(ok)
        sent_body = mock_post.call_args.kwargs["json"]
        self.assertEqual(len(sent_body["content"]), 2000)


if __name__ == "__main__":
    unittest.main()
