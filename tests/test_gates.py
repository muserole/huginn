"""Offline safeguards for access screens, status codes and ordinary articles."""
import unittest

from collector.common import Failure, check_response


class GateTest(unittest.TestCase):
    def rejected(self, kind, status=200, headers=None, text='', after=None):
        with self.assertRaises(Failure) as exc:
            check_response(status, headers or {}, text)
        self.assertEqual(exc.exception.kind, kind)
        self.assertEqual(exc.exception.retry_after, after)
        self.assertNotIn('private-marker', str(exc.exception))

    def test_http_status_and_backoff(self):
        for code in (401, 403, 407, 451):
            self.rejected('blocked', code)
        for code in (404, 410):
            self.rejected('missing', code)
        self.rejected('blocked', 503, {'CF-Mitigated': 'Challenge'})
        self.rejected('network', 503, {'Retry-After': '120'}, after=120)
        self.rejected('limited', 429, {'rEtRy-AfTer': '13'}, after=13)
        self.rejected('limited', 429, {'Retry-After': 'invalid'})
        self.rejected('layout', 302)
        check_response(304, {}, '')

    def test_access_screens(self):
        for fragment in (
            '<title>Just a moment...</title>',
            '<title>Attention Required! | Cloudflare</title>',
            '<h1>Access Denied</h1><p>private-marker</p>',
            '<p>Please verify <b>you</b> are human.</p>',
            '<h1>人机验证</h1>',
            '<p>请完成安全验证后继续</p>',
            '<form><input type=password name=private-marker></form>',
            '<iframe src="https://hcaptcha.example.com"></iframe>',
            '<div class="g-recaptcha"></div>',
            '<script src="/cdn-cgi/challenge-platform/check.js"></script>',
            '<?xml version="1.0" encoding="UTF-8"?><title>Access Denied</title>',
        ):
            with self.subTest(fragment=fragment):
                self.rejected('blocked', text=fragment)
        self.rejected('blocked', 503, text='<title>Security verification</title>')

    def test_normal_content(self):
        for fragment in (
            '<title>CAPTCHA and accessibility</title><article>CAPTCHA 研究进展</article>',
            '<article>经济展望</article><script src="/cdn-cgi/challenge-platform/js"></script>',
            '<script>const t = "verify you are human"</script><p>普通新闻</p>',
            '<article>简讯</article><footer><form><div class="g-recaptcha"></div></form></footer>',
            '<main>文献</main><div hidden><input type="password"></div>',
            '<html hidden><body>预览</body></html>',
            '<article>' + 'Climate risk. ' * 60 + '</article><div class="cf-turnstile"></div>',
        ):
            with self.subTest(fragment=fragment):
                check_response(200, {}, fragment)

    def test_attachments(self):
        self.rejected('blocked', headers={'Content-Type': 'application/PDF'})
        self.rejected('blocked', headers={'Content-Disposition': 'attachment; filename=sample'})
        self.rejected('blocked', text='\ufeff %PDF-1.4')
