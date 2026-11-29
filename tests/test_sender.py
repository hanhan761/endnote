import unittest
from email import policy
from email.parser import BytesParser
from unittest.mock import patch

from endnote.service import smtp_sender


class SenderTests(unittest.TestCase):
    def test_display_name_and_original_envelope_for_both_tls_modes(self):
        for use_ssl in ('true', 'false'):
            with self.subTest(use_ssl=use_ssl), patch('endnote.service.smtplib.SMTP_SSL') as ssl_client, patch('endnote.service.smtplib.SMTP') as tls_client:
                config = dict(SMTP_HOST='smtp.example.invalid', SMTP_USERNAME='fixture',
                              SMTP_PASSWORD='fixture-only', SMTP_FROM='noreply@example.invalid',
                              SMTP_USE_SSL=use_ssl)
                smtp_sender(config)('recipient@example.invalid', '[endnote][成功] 测试任务', '测试正文', 'fixture')
                client = (ssl_client if use_ssl == 'true' else tls_client).return_value
                message = client.send_message.call_args.args[0]
                parsed = BytesParser(policy=policy.default).parsebytes(message.as_bytes())
                address = parsed['From'].addresses[0]
                self.assertEqual(address.display_name, 'endnote · 实验提醒')
                self.assertEqual(address.addr_spec, config['SMTP_FROM'])
                self.assertEqual(client.send_message.call_args.kwargs,
                                 dict(from_addr=config['SMTP_FROM'], to_addrs=['recipient@example.invalid']))
                self.assertEqual(str(parsed['Subject']), '[成功] 测试任务')
                client.login.assert_called_once_with('fixture', 'fixture-only')
                if use_ssl == 'false': client.starttls.assert_called_once()


if __name__ == '__main__': unittest.main()
