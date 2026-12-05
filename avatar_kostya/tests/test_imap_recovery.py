import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from telemost_mail.imap_client import YandexImapClient


class ImapRecovery(unittest.TestCase):
    def test_cursor_does_not_skip_failed_fetch(self):
        conn = MagicMock()
        conn.uid.side_effect = [('OK', [b'11 12 13']), ('OK', [(b'11', b'raw')]), OSError('reset')]
        client = YandexImapClient('login', 'password')
        mail = SimpleNamespace(sender='telemost', body_text='body', transcript_text='', subject='meeting')
        with patch.object(client, '_connect', return_value=conn), patch('telemost_mail.imap_client._message_to_fetched', return_value=mail):
            mails, cursor = client.fetch_new_since_uid(min_uid_exclusive=10)
        self.assertEqual(cursor, 11)
        self.assertEqual(mails, [mail])
        self.assertEqual(conn.uid.call_args_list[1].args[2], '(BODY.PEEK[])')

    def test_failed_first_fetch_preserves_cursor(self):
        conn = MagicMock()
        conn.uid.side_effect = [('OK', [b'11 12']), ('NO', [])]
        client = YandexImapClient('login', 'password')
        with patch.object(client, '_connect', return_value=conn):
            mails, cursor = client.fetch_new_since_uid(min_uid_exclusive=10)
        self.assertEqual((mails, cursor), ([], 10))

    def test_connection_has_timeout_and_readonly_selection(self):
        conn = MagicMock()
        conn.select.return_value = ('OK', [])
        client = YandexImapClient('login', 'password')
        with patch('telemost_mail.imap_client._BoundedImapSSL', return_value=conn) as factory:
            self.assertIs(client._connect(), conn)
        factory.assert_called_once_with('imap.yandex.ru', 993, timeout=15.0)
        conn.select.assert_called_once_with('INBOX', readonly=True)


if __name__ == '__main__':
    unittest.main()
