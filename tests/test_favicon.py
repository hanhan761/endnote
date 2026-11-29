import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from endnote.server import Server
from endnote.service import Settings, Store


class FaviconTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Settings(str(Path(self.tmp.name) / 'test.db')))
        self.server = Server(('127.0.0.1', 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = 'http://127.0.0.1:' + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
        self.tmp.cleanup()

    def test_icon_is_public_svg_with_get_and_head(self):
        for method in ('GET', 'HEAD'):
            with urlopen(Request(self.origin + '/endnote/favicon.svg?v=20261003', method=method)) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), 'image/svg+xml')
                data = response.read()
                if method == 'GET':
                    self.assertEqual(ElementTree.fromstring(data).tag, '{http://www.w3.org/2000/svg}svg')
                else:
                    self.assertEqual(data, b'')

    def test_home_and_nested_dashboard_link_the_icon(self):
        for route in ('/endnote/', '/endnote/dashboard/' + 'x' * 43):
            with urlopen(self.origin + route) as response:
                self.assertIn(b'rel="icon"', response.read())


if __name__ == '__main__':
    unittest.main()
