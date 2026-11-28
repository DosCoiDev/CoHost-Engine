from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import http.client,json,threading
from overlay.server import handler

class OverlayHTTPTests(TestCase):
    def request(self,server,path):
        connection=http.client.HTTPConnection(*server.server_address,timeout=3)
        try:
            connection.request('GET',path);response=connection.getresponse()
            return response.status,response.read()
        finally:connection.close()

    def test_large_avatar_image_body_is_complete(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'assets').mkdir()
            # Transport fixture only, not an image intended for display.
            body=b'\x89PNG\r\n\x1a\n'+b'fixture'*210000
            (root/'assets/test.png').write_bytes(body)
            config={'overlay':{'host_a':{'image':'assets/test.png'}}}
            server=ThreadingHTTPServer(('127.0.0.1',0),handler(config,root))
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            try:
                status,actual=self.request(server,'/assets/host_a')
                self.assertEqual(status,200);self.assertEqual(actual,body)
            finally:server.shutdown();server.server_close();worker.join(1)

    def test_state_works_without_images_and_arbitrary_files_are_not_served(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);server=ThreadingHTTPServer(('127.0.0.1',0),handler({},root))
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            try:
                status,body=self.request(server,'/state');self.assertEqual(status,200)
                self.assertEqual(len(json.loads(body)['hosts']),2)
                self.assertEqual(self.request(server,'/assets/host_a')[0],404)
                self.assertEqual(self.request(server,'/assets/../../config.json')[0],404)
            finally:server.shutdown();server.server_close();worker.join(1)
