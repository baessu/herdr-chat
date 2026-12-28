"""Server tests against tests/fake_hc.py. Run: python3 -m unittest discover -s tests"""
import http.client
import json
import re
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
TMP = tempfile.TemporaryDirectory()
T = Path(TMP.name)
(T / 'web').mkdir()
(T / 'web' / 'index.html').write_text('<h1>login</h1>')
(T / 'web' / 'app.js').write_text('// app')
(T / 'web' / 'data.json').write_text('{"private": 1}')
(T / 'secret.txt').write_text('SECRET')
R = T / 'home'           # 결과물 허용 범위(진짜 홈 대신)
D = R / 'docs'           # 문서 칸도 이 범위 안만 연다
D.mkdir(parents=True)
(D / 'ok.md').write_text('# 안녕')
(D / 'script.sh').write_text('echo SECRET')
(T / 'secret.key').write_text('SECRET')
(D / 'link.md').symlink_to(T / 'secret.key')
(D / 'big.md').write_bytes(b'x' * (2 * 1024 * 1024 + 1))
(D / 'swap.md').write_text('swap')
W = R / 'proj'           # t1 의 작업 폴더
for rel, body in {'proj/report.md': '# 보고서', 'proj/page.html': '<script>1</script>', 'proj/pic.png': 'PNG',
                  'proj/run.sh': 'echo', 'proj/api_key.md': 'SECRET', 'proj/.hidden/notes.md': 'SECRET',
                  'proj/node_modules/x.md': 'dep', 'proj/old.md': 'old', 'proj/swap.md': 'swap',
                  'notes/plan.md': '계획', 'other.md': 'SECRET', '.ssh/id.md': 'SECRET'}.items():
    (R / rel).parent.mkdir(parents=True, exist_ok=True)
    (R / rel).write_text(body)
os.utime(R / 'proj/old.md', (0, time.time() - 3 * 86400))
(W / 'link.md').symlink_to(R / '.ssh/id.md')
(T / 'outside.md').write_text('SECRET')
os.environ.update(HC_BIN=str(HERE / 'fake_hc.py'), FAKE_DOC_DIR=str(D), FAKE_CWD=str(W),
                  HERDR_CHAT_FILES_ROOT=str(R), FAKE_HC_LOG=str(T / 'hc.log'), HERDR_CHAT_WEB=str(T / 'web'),
                  HERDR_CHAT_LOG_DIR=str(T / 'logs'), HERDR_CORE_STATE=str(T / 'core'), HERDR_CHAT_CONFIG_DIR=str(T / 'cfg'), HERDR_CHAT_TOKEN_FILE=str(T / 'cfg' / 'token'))
sys.path.insert(0, str(HERE.parent))
os.environ['HERDR_CHAT_MACHINE_LABELS'] = 'local=iMac,macbook-pro=MacBook'  # 설정 읽기도 함께 시험
import server  # noqa: E402

server.mapping = server.transcripts = None  # 짝짓기는 팀원 A 의 테스트가 맡는다. 여기선 화면 대체만 본다.


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = server.make_server(0)
        cls.pushed = []  # 진짜 푸시 서비스로 나가지 않게 바꿔 끼운다
        if cls.srv.RequestHandlerClass.app.pusher:
            cls.srv.RequestHandlerClass.app.pusher.post = lambda e, b, h: cls.pushed.append(e) or 201
        cls.port = cls.srv.server_address[1]
        cls.token = (T / 'cfg' / 'token').read_text().strip()
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.RequestHandlerClass.app.hub.stop()
        cls.srv.shutdown()

    def req(self, method, path, body=None, auth=True, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        h = {'Authorization': f'Bearer {self.token}'} if auth else {}
        if body is not None:
            h['Content-Type'] = 'application/json'
        h.update(headers or {})
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw.decode()

    def test_token_file_private(self):
        self.assertEqual((T / 'cfg' / 'token').stat().st_mode & 0o777, 0o600)

    def test_auth_required(self):
        self.assertEqual(self.req('GET', '/api/terminals', auth=False)[0], 401)
        self.assertEqual(self.req('GET', '/api/terminals', headers={'Authorization': 'Bearer wrong'})[0], 401)
        self.assertEqual(self.req('POST', '/api/terminals/t1/send', {'text': 'x'}, auth=False)[0], 401)
        st, _ = self.req('GET', '/api/terminals', auth=False, headers={'Cookie': f'a=b; hc_token={self.token}'})
        self.assertEqual(st, 200)

    def test_terminals(self):
        st, d = self.req('GET', '/api/terminals')
        self.assertEqual(st, 200)
        by = {t['id']: t for t in d['terminals']}
        self.assertEqual(set(by), {'t1', 't2', 'mac/t3'})
        self.assertEqual(by['t1']['title'], '제목 t1')
        self.assertTrue(by['t1']['writable'])
        self.assertFalse(by['t2']['writable'])
        self.assertEqual(by['mac/t3']['machine'], 'mac')
        self.assertEqual(by['t1']['machine'], 'local')
        self.assertFalse(by['t1']['chat'])

    def test_terminals_space_tab(self):
        by = {t['id']: t for t in self.req('GET', '/api/terminals')[1]['terminals']}
        pick = lambda t: (t['space_id'], t['tab_id'], t['space'], t['tab'])  # noqa: E731
        self.assertEqual(pick(by['t1']), ('sp1', 'tb1', '시험', '클로드'))
        self.assertEqual(pick(by['t2']), (None, None, '시험', '셸 / 하위 · 탭'))  # 첫 ' / ' 에서만
        self.assertEqual(pick(by['mac/t3']), (None, None, '(위치 없음)', None))

    def test_layout_and_docs(self):
        st, d = self.req('GET', '/api/layout')
        self.assertEqual(st, 200)
        local = d['machines'][0]
        self.assertEqual(local['id'], 'local')
        self.assertEqual([s['name'] for s in local['spaces']], ['me', '내 프로젝트'])  # 빈 이름은 폴더 이름
        tab1, tab2 = local['spaces'][0]['tabs']
        self.assertEqual(tab1['items'][0], {'kind': 'terminal', 'id': 't1'})
        self.assertEqual((tab1['items'][1]['kind'], tab1['items'][1]['title']), ('doc', 'ok.md'))
        self.assertEqual(tab1['items'][2], {'kind': 'mod', 'mod': 'web-viewer'})
        self.assertNotIn(str(D), json.dumps(d))  # 경로는 내보내지 않는다
        self.assertEqual(tab2['items'][-1], {'kind': 'mod', 'mod': 'md-viewer'})  # 상대 경로는 문서로 안 연다
        ids = {i['title']: i['doc_id'] for i in tab1['items'] + tab2['items'] if i['kind'] == 'doc'}
        st, doc = self.req('GET', f"/api/docs/{ids['ok.md']}")
        self.assertEqual((st, doc['title'], doc['text']), (200, 'ok.md', '# 안녕'))
        self.assertIsInstance(doc['mtime_ms'], int)
        self.assertEqual(self.req('GET', f"/api/docs/{ids['script.sh']}")[0], 403)   # 확장자
        self.assertEqual(self.req('GET', f"/api/docs/{ids['link.md']}")[0], 403)     # 링크 끝이 .key
        self.assertEqual(self.req('GET', f"/api/docs/{ids['big.md']}")[0], 413)
        self.assertEqual(self.req('GET', f"/api/docs/{ids['gone.md']}")[0], 404)
        # 레이아웃을 읽은 뒤 링크로 바꿔치기해도 다른 파일은 안 열린다
        (D / 'swap.md').unlink()
        (D / 'swap.md').symlink_to(T / 'secret.txt')
        st, body = self.req('GET', f"/api/docs/{ids['swap.md']}")
        self.assertEqual(st, 403)
        self.assertNotIn('SECRET', str(body))

    def test_machines_and_remote_layout(self):
        st, d = self.req('GET', '/api/machines')
        self.assertEqual(st, 200)
        self.assertEqual([(m['id'], m['label'], m['state']) for m in d['machines']],
                         [('local', 'iMac', 'connected'), ('mac', 'mac', 'connected'),
                          ('macbook-pro', 'MacBook', 'unreachable')])
        self.assertEqual(d['machines'][2]['why'], '자는 중')
        by = {m['id']: m for m in self.req('GET', '/api/layout')[1]['machines']}
        self.assertEqual(by['macbook-pro'], {'id': 'macbook-pro', 'spaces': None, 'error': 'unreachable'})
        items = by['mac']['spaces'][0]['tabs'][0]['items']
        self.assertEqual(items[0], {'kind': 'terminal', 'id': 'mac/t3'})  # /api/terminals 와 같은 id
        self.assertEqual(items[1], {'kind': 'mod', 'mod': 'md-viewer', 'title': 'ok.md'})  # 원격 문서는 아직 못 연다
        terms = {t['id']: t for t in self.req('GET', '/api/terminals')[1]['terminals']}
        self.assertEqual((terms['mac/t3']['machine'], terms['mac/t3']['chat']), ('mac', False))

    def test_machine_events(self):
        hub = server.Hub()
        q = hub.subscribe()
        states = [[{'name': 'mb', 'state': 'unreachable'}], [{'name': 'mb', 'state': 'connected'}]]
        orig = server.hc_client.machines
        server.hc_client.machines = lambda: states.pop(0)
        try:
            hub._poll_machines()
            hub._poll_machines()
        finally:
            server.hc_client.machines = orig
        self.assertEqual(q.get_nowait(), b'event: machine\ndata: {"id": "mb", "state": "connected"}\n\n')

    def test_resolve_refreshes_stale_facts(self):
        # 생길 때 받은 정보(zsh)로 못 찾으면 hc get 으로 새로 받아 agy 를 찾는다(t1dg 실측).
        hub = server.Hub()
        stale = {'address': 't9', 'pid': 5, 'foreground': {'pid': 5, 'argv': ['/bin/zsh', '-lc', 'exec agy']}}
        new = {'pid': 5, 'foreground': {'pid': 5, 'argv': ['/x/agy', '--mode', 'plan']}}
        orig_get, orig_mapping = server.hc_client.get, server.mapping
        server.hc_client.get = lambda addr: new
        server.mapping = type('M', (), {'resolve': staticmethod(
            lambda f: {'kind': 'agy'} if 'agy' in f['foreground']['argv'][0] else None)})
        try:
            self.assertEqual(hub.resolve('t9', stale), {'kind': 'agy'})
            self.assertEqual(hub.facts['t9']['foreground']['argv'][0], '/x/agy')
        finally:
            server.hc_client.get, server.mapping = orig_get, orig_mapping

    def test_ls_cache(self):
        time.sleep(1.1)
        n = lambda: (T / 'hc.log').read_text().splitlines().count('["ls"]')  # noqa: E731
        before = n()
        for _ in range(3):
            self.req('GET', '/api/terminals/t1/screen')
        self.assertEqual(n() - before, 1)  # 1초 안의 요청은 hc ls 한 번

    def test_attach_name(self):
        n = server.attach_name
        self.assertEqual(n('../../.ssh/사진 (1).JPG'), '사진 (1).JPG')  # basename 만
        self.assertEqual(n('C:\\x\\..\\.env'), 'env.bin')
        self.assertEqual(n('a;rm -rf $HOME|b.txt'), 'a_rm -rf _HOME_b.txt')
        self.assertEqual(n('noext'), 'noext.bin')
        self.assertEqual(n(''), 'attachment.bin')
        self.assertEqual(n(None), 'attachment.bin')
        self.assertEqual(n('...'), 'attachment.bin')
        long = n('가' * 300 + '.pdf')
        self.assertEqual((len(long), long[-4:]), (120, '.pdf'))

    def test_attach(self):
        import base64
        import glob
        import tempfile
        pattern = os.path.join(tempfile.gettempdir(), 'herdr-chat-*')
        before = set(glob.glob(pattern))
        b64 = base64.b64encode('내용'.encode()).decode()
        st, d = self.req('POST', '/api/terminals/mac%2Ft3/attach', {'name': '../보고서 v1.md', 'data': b64})
        self.assertEqual(st, 200)
        self.assertEqual(d, {'ok': True, 'path': '/fake/files/mac/t3/보고서 v1.md', 'name': '보고서 v1.md',
                             'size': len('내용'.encode())})
        calls = [json.loads(x) for x in (T / 'hc.log').read_text().splitlines()]
        self.assertIn(['put', 'mac/t3', '보고서 v1.md', '내용', '0o700'], calls)
        self.assertEqual(set(glob.glob(pattern)), before)  # 임시 폴더가 남지 않는다
        st, d = self.req('POST', '/api/terminals/t2/attach', {'name': 'a.txt', 'data': b64})
        self.assertEqual((st, d['error']), (403, 'shell_blocked'))
        big = base64.b64encode(b'x' * (8 * 1024 * 1024 + 1)).decode()
        # other machines: hc put's 8MB is the limit
        st, d = self.req('POST', '/api/terminals/mac%2Ft3/attach', {'name': 'big.bin', 'data': big})
        self.assertEqual((st, d['error']), (413, 'file_too_large'))
        # this machine: over 8MB lands beside the terminal without hc (where hc put would put it)
        st, d = self.req('POST', '/api/terminals/t1/attach', {'name': 'big.bin', 'data': big})
        self.assertEqual(st, 200)
        self.assertEqual(d['path'], str(T / 'core' / 'default' / 'files' / 't1' / 'big.bin'))
        self.assertEqual(os.path.getsize(d['path']), 8 * 1024 * 1024 + 1)
        st, d = self.req('POST', '/api/terminals/t1/attach', {'name': 'big.bin', 'data': big})
        self.assertEqual(d['name'], 'big_1.bin')  # name taken: suffix, never overwrite
        self.assertEqual(self.req('POST', '/api/terminals/t1/attach', {'name': 'a', 'data': '%%%'})[0], 400)
        # 다른 요청은 본문 한도가 그대로(64KB)
        self.assertEqual(self.req('POST', '/api/terminals/t1/send', {'text': 'x' * 70000})[0], 413)
        audit = [json.loads(x) for x in (T / 'logs' / 'audit.jsonl').read_text().splitlines() if '"attach"' in x]
        self.assertIn({'id': 'mac/t3', 'result': 'ok', 'name': '보고서 v1.md', 'bytes': 6},
                      [{k: a[k] for k in ('id', 'result', 'name', 'bytes')} for a in audit])
        self.assertNotIn('내용', (T / 'logs' / 'audit.jsonl').read_text())
        self.assertEqual(set(glob.glob(pattern)), before)

    @unittest.skipIf(server.push is None, 'cryptography 없음')
    def test_push_api(self):
        st, d = self.req('GET', '/api/push/key')
        self.assertEqual(st, 200)
        self.assertEqual(len(server.push.unb64u(d['public_key'])), 65)
        import base64
        sub = {'endpoint': 'https://web.push.apple.com/abc',
               'keys': {'p256dh': d['public_key'], 'auth': base64.urlsafe_b64encode(b'x' * 16).decode().rstrip('=')}}
        st, r = self.req('POST', '/api/push/subscribe', {'subscription': sub, 'prefs': {'blocked': True}})
        self.assertEqual((st, r['prefs']), (200, {'blocked': True, 'done': False}))
        st, r = self.req('POST', '/api/push/subscribe', {'subscription': dict(sub, endpoint='https://evil.com/x')})
        self.assertEqual((st, r['error']), (400, 'endpoint_not_allowed'))
        self.assertEqual(self.req('POST', '/api/push/subscribe', {'subscription': sub}, auth=False)[0], 401)
        # 상태가 blocked 로 바뀌면 백그라운드로 보내고 감사 기록에 결과 코드만 남긴다
        app = self.srv.RequestHandlerClass.app
        app.pusher.last.clear()  # 앞 시험이 같은 터미널로 이미 보냈으면 60초 제한에 걸린다
        app._status_changed('mac/t3', 'blocked', 'working')
        for _ in range(50):
            if sub['endpoint'] in self.pushed:
                break
            time.sleep(0.05)
        self.assertIn(sub['endpoint'], self.pushed)
        time.sleep(0.1)
        audit = [json.loads(x) for x in (T / 'logs' / 'audit.jsonl').read_text().splitlines() if '"push"' in x]
        self.assertIn(('mac/t3', 201), [(a['id'], a['result']) for a in audit])
        st, r = self.req('POST', '/api/push/unsubscribe', {'endpoint': sub['endpoint']})
        self.assertEqual((st, r['removed']), (200, 1))

    def test_server_timing(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('GET', '/api/machines', headers={'Authorization': f'Bearer {self.token}'})
        r = c.getresponse()
        r.read()
        c.close()
        self.assertRegex(r.getheader('Server-Timing') or '', r'^app;dur=\d+(\.\d+)?$')

    def reads(self, *args):
        return [x for x in (T / 'hc.log').read_text().splitlines() if json.loads(x) == ['read', *args]]

    def test_screen_cache_and_blocked_prefetch(self):
        self.req('GET', '/api/terminals/t1/screen?lines=7')
        self.req('GET', '/api/terminals/t1/screen?lines=7')
        self.assertEqual(len(self.reads('--lines', '7', 't1')), 1)  # 2초 캐시
        self.req('POST', '/api/terminals/t1/keys', {'keys': ['enter']})
        self.req('GET', '/api/terminals/t1/screen?lines=7')
        self.assertEqual(len(self.reads('--lines', '7', 't1')), 2)  # 키를 누르면 캐시를 버린다
        # 가짜 events 가 t1 을 working → blocked 로 바꾸면 화면을 미리 읽는다
        self.req('GET', '/api/terminals')
        for _ in range(30):
            if self.reads('--lines', '60', 't1'):
                break
            time.sleep(0.1)
        self.assertTrue(self.reads('--lines', '60', 't1'))

    def test_messages_cache(self):
        calls, mtime = [], [1.0]

        class FakeTranscripts:
            @staticmethod
            def read_messages(kind, path, before=None, limit=50):
                calls.append(before)
                return [{'id': 'm1', 'role': 'user', 'text': 'hi', 'ts_ms': 1}], None

            @staticmethod
            def last_change(path):
                return mtime[0]

        app = self.srv.RequestHandlerClass.app
        orig = server.transcripts, app.hub.resolve
        server.transcripts, app.hub.resolve = FakeTranscripts, lambda a, f: {'kind': 'claude', 'path': '/x.jsonl'}
        try:
            for _ in range(2):
                st, d = self.req('GET', '/api/terminals/t1/messages?limit=5')
                self.assertEqual((st, d['source']), (200, 'transcript'))
            self.assertEqual(len(calls), 1)  # 기록 파일이 그대로면 다시 해석하지 않는다
            mtime[0] = 2.0
            self.req('GET', '/api/terminals/t1/messages?limit=5')
            self.req('GET', '/api/terminals/t1/messages?limit=5&before=c1')
            self.assertEqual(calls, [None, None, 'c1'])
        finally:
            server.transcripts, app.hub.resolve = orig

    def test_files(self):
        said = (f'결과는 {R}/notes/plan.md를 보세요. [키]({R}/.ssh/id.md) 와 {T}/outside.md, '
                f'{W}/run.sh, {W}/report.md:12 도 만들었습니다.')

        class FakeTranscripts:
            @staticmethod
            def read_messages(kind, path, before=None, limit=50):
                return [{'id': 'm1', 'role': 'assistant', 'text': said, 'ts_ms': 1}], None

        app = self.srv.RequestHandlerClass.app
        orig = server.transcripts, app.hub.resolve
        server.transcripts, app.hub.resolve = FakeTranscripts, lambda a, f: {'kind': 'claude', 'path': '/x.jsonl'}
        try:
            st, d = self.req('GET', '/api/terminals/t1/files')
        finally:
            server.transcripts, app.hub.resolve = orig
        self.assertEqual(st, 200)
        by = {f['name']: f for f in d['files']}
        # 숨김·키 이름·허용 안 된 확장자·홈 밖·의존성 폴더·24시간 지난 파일·숨김으로 가는 링크는 빠진다
        self.assertEqual(set(by), {'plan.md', 'report.md', 'page.html', 'pic.png', 'swap.md'})
        self.assertEqual((by['plan.md']['source'], by['plan.md']['rel']), ('mentioned', '~/notes/plan.md'))
        self.assertEqual((by['report.md']['source'], by['report.md']['rel']), ('mentioned', 'report.md'))
        self.assertEqual((by['page.html']['source'], by['page.html']['kind']), ('recent', 'html'))
        self.assertEqual(by['pic.png']['kind'], 'image')

        def get(fid, **kw):
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('GET', f'/api/files/{fid}', headers=kw.get('headers', {'Authorization': f'Bearer {self.token}'}))
            r = c.getresponse()
            body = r.read()
            c.close()
            return r, body

        r, body = get(by['report.md']['file_id'])
        self.assertEqual((r.status, body.decode()), (200, '# 보고서'))
        self.assertEqual(r.getheader('Content-Type'), 'text/markdown; charset=utf-8')
        r, _ = get(by['page.html']['file_id'], headers={'Cookie': 'hc_token=' + quote(self.token, safe='')})
        self.assertEqual(r.status, 200)  # iframe 처럼 쿠키만으로
        self.assertIn('sandbox allow-scripts', r.getheader('Content-Security-Policy'))
        self.assertEqual(r.getheader('X-Content-Type-Options'), 'nosniff')
        r, _ = get(by['pic.png']['file_id'])
        self.assertEqual((r.getheader('Content-Type'), r.getheader('Content-Security-Policy')), ('image/png', "frame-ancestors 'self'"))
        self.assertEqual(get(by['pic.png']['file_id'], headers={})[0].status, 401)
        # 목록 밖 id, 실제 있는 비밀 파일의 해시를 맞혀도 열리지 않는다
        import hashlib
        for fid in ('0' * 20, hashlib.sha256(os.path.realpath(R / 'other.md').encode()).hexdigest()[:20], '..%2f..'):
            r, body = get(fid)
            self.assertEqual(r.status, 404, fid)
            self.assertNotIn(b'SECRET', body)
        # 목록을 받은 뒤 링크로 바꿔치기하면 막힌다
        (W / 'swap.md').unlink()
        (W / 'swap.md').symlink_to(R / 'other.md')
        r, body = get(by['swap.md']['file_id'])
        self.assertEqual(r.status, 403)
        self.assertNotIn(b'SECRET', body)

    def test_safe_file_rules(self):
        ok = lambda rel: server.safe_file(str(R / rel)) is not None  # noqa: E731
        self.assertTrue(ok('proj/report.md'))
        for rel in ('.ssh/id.md', 'proj/.hidden/notes.md', 'proj/api_key.md', 'proj/run.sh', 'proj/link.md',
                    'proj/missing.md', '../outside.md'):
            self.assertFalse(ok(rel), rel)

    def test_docs_outside_layout(self):
        import hashlib
        guess = hashlib.sha256(str(T / 'secret.txt').encode()).hexdigest()[:20]
        for p in (f'/api/docs/{guess}', '/api/docs/..%2f..%2fsecret.txt', '/api/docs/%2Fetc%2Fpasswd',
                  '/api/docs/' + '0' * 20):
            st, body = self.req('GET', p)
            self.assertEqual(st, 404, p)
            self.assertNotIn('SECRET', str(body))
        self.assertEqual(self.req('GET', '/api/layout', auth=False)[0], 401)
        self.assertEqual(self.req('GET', '/api/docs/' + guess, auth=False)[0], 401)

    def test_messages_screen_fallback(self):
        st, d = self.req('GET', '/api/terminals/mac/t3/messages?limit=10')
        self.assertEqual(st, 200)
        self.assertEqual(d['source'], 'screen')
        self.assertEqual(len(d['messages']), 1)
        self.assertEqual(d['messages'][0]['tool']['name'], 'screen')
        self.assertIn('가짜 화면 mac/t3', d['messages'][0]['text'])
        self.assertIsNone(d['cursor'])
        st, d = self.req('GET', '/api/terminals/t1/screen?lines=5')
        self.assertEqual((st, d['status']), (200, 'working'))

    def test_encoded_id_and_cookie(self):
        st, d = self.req('GET', '/api/terminals/mac%2Ft3/messages')
        self.assertEqual((st, d['source']), (200, 'screen'))
        self.assertEqual(d['messages'][0]['id'], self.req('GET', '/api/terminals/mac%2Ft3/messages')[1]['messages'][0]['id'])
        cookie = {'Cookie': 'hc_token=' + quote(self.token, safe='')}
        self.assertEqual(self.req('POST', '/api/terminals/mac%2Ft3/interrupt', {}, auth=False, headers=cookie)[0], 200)
        self.assertIn(['interrupt', '--timeout', '5', 'mac/t3'],
                      [json.loads(x) for x in (T / 'hc.log').read_text().splitlines()])

    def test_unknown_and_invalid_terminal(self):
        self.assertEqual(self.req('GET', '/api/terminals/t9/messages')[0], 404)
        self.assertEqual(self.req('GET', '/api/terminals/-rf/messages')[0], 400)
        self.assertEqual(self.req('POST', '/api/terminals/a;b/send', {'text': 'x'})[0], 400)

    def test_shell_send_forbidden(self):
        for action, body in (('send', {'text': 'ls'}), ('keys', {'keys': ['enter']}), ('interrupt', {})):
            st, d = self.req('POST', f'/api/terminals/t2/{action}', body)
            self.assertEqual((st, d['error']), (403, 'shell_blocked'))

    def test_keys_allowlist(self):
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['enter', 'alt+x']})
        self.assertEqual((st, d['error']), (400, 'bad_keys'))
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['esc', '1', 'ctrl+c']})
        self.assertEqual((st, d), (200, {'ok': True}))

    def test_prompt_key_needs_open_prompt(self):
        # 승인 창 버튼의 숫자는 창이 닫혔으면 보내지 않는다(입력칸에 '3' 이 글자로 들어가던 문제).
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['3'], 'prompt': True})
        self.assertEqual((st, d['error']), (409, 'prompt_gone'))
        screen = 'Grant requested permission?\n> 1. Yes, grant permission\n  2. No, deny permission\nesc to cancel'
        orig = server.hc_client.read
        server.hc_client.read = lambda tid, lines=30: {'text': screen}
        self.addCleanup(setattr, server.hc_client, 'read', orig)
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['3'], 'prompt': True})
        self.assertEqual((st, d['error']), (409, 'prompt_gone'))  # 그런 번호는 없음
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['2'], 'prompt': True})
        self.assertEqual((st, d), (200, {'ok': True}))

    CU_SCREEN = ('─' * 60 + '\n'
                 '  │ Downloads 폴더에 어떤 파일이 있는지 Finder로 보기만\n\n'
                 '    ◉ Finder (full access)\n      ⚠ Can open, change, or delete any file\n\n'
                 '  Claude works in these apps in the background while\n\n'
                 '  With full access, Claude can change or delete files\n  This approval lasts up to 24 hours.\n\n'
                 '  ❯ Deny, and tell Claude what to do differently\n'
                 '    Allow for this session (1 app)\n\n\n'
                 '  enter to confirm · esc to cancel\n')

    def test_cursor_menu_prompt(self):
        # 실측 2026-12-28 computer-use 승인 창: 번호 없이 ❯ 로 고른다. 커서 기준 ↑/↓ 횟수 + Enter.
        p = server.prompt_of(self.CU_SCREEN)
        self.assertEqual([(o['label'], o['keys']) for o in p['options']],
                         [('Deny, and tell Claude what to do differently', ['enter']),
                          ('Allow for this session (1 app)', ['down', 'enter'])])
        moved = self.CU_SCREEN.replace('  ❯ Deny', '    Deny').replace('    Allow for', '  ❯ Allow for')
        self.assertEqual([o['keys'] for o in server.prompt_of(moved)['options']], [['up', 'enter'], ['enter']])
        self.assertIsNone(server.prompt_of(self.CU_SCREEN.replace('enter to confirm', 'esc to cancel')))
        orig = server.hc_client.read
        server.hc_client.read = lambda tid, lines=30: {'text': self.CU_SCREEN}
        self.addCleanup(setattr, server.hc_client, 'read', orig)
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['enter'], 'prompt': True})
        self.assertEqual(st, 200)
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['up', 'enter'], 'prompt': True})
        self.assertEqual((st, d['error']), (409, 'prompt_gone'))  # 커서가 이미 맨 위라 그런 선택지는 없음
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['down', 'enter'], 'prompt': True})
        self.assertEqual((st, d), (200, {'ok': True}))

    def test_idle_input_box(self):
        # 실측(2026-12-11 Antigravity): 답을 마친 Antigravity 화면. herdr 는 blocked 라 해도 고를 것이 없다.
        idle = ('  다음 단계로 바로 이어가겠습니다.\n' + '      1 artifact · /artifact to review\n'
                + '─' * 40 + '\n>\n' + '─' * 40 + '\n? for shortcuts      auto · Gemini 4 Neon\n')
        self.assertTrue(server.idle_input(idle))
        self.assertIsNone(server.prompt_of(idle))
        typed = idle.replace('\n>\n', '\n> 계속\n')
        self.assertFalse(server.idle_input(typed))
        self.assertFalse(server.idle_input('Do you want to proceed?\n❯ 1. Yes\n  2. No\n'))

    def test_seen_status_uses_screen(self):
        idle = '답을 마쳤습니다.\n' + '─' * 40 + '\n>\n' + '─' * 40 + '\n? for shortcuts\n'
        ask = 'Do you want to proceed?\n❯ 1. Yes\n  2. No\n'
        orig = server.hc_client.read
        try:
            server.hc_client.read = lambda addr, n: {'text': idle}
            f = {'status': {'state': 'blocked', 'msg': 'Approve plan'}, 'status_ms': 1}
            self.assertEqual(server.seen_status('t91', f), 'done')
            server.hc_client.read = lambda addr, n: {'text': ask}
            self.assertEqual(server.seen_status('t91', {**f, 'status_ms': 2}), 'blocked')  # 새 상태는 다시 읽는다
            self.assertEqual(server.seen_status('mac/t91', f), 'blocked')  # 다른 기기는 화면을 안 읽는다
            self.assertEqual(server.seen_status('t92', {'status': {'state': 'working'}}), 'working')
        finally:
            server.hc_client.read = orig

    def test_send_forces_past_fake_blocked(self):
        # 실측(2026-12-11 Antigravity): herdr 는 blocked('Approve plan')라 hc send 가 거절했지만 화면은 빈 입력칸이었다.
        app = self.srv.RequestHandlerClass.app
        idle = '끝.\n' + '─' * 40 + '\n>\n' + '─' * 40 + '\n? for shortcuts\n'
        ask = 'Allow creation of this file?\n> 1. Yes, allow creation\n  2. No, deny creation\n'
        sent = []
        orig = app.find, server.hc_client.read, server.hc_client.send
        app.find = lambda tid: {'address': tid, 'agent': 'antigravity', 'status': 'blocked'}
        server.hc_client.send = lambda tid, text, force=False: sent.append(force)
        try:
            server.hc_client.read = lambda tid, n: {'text': idle}
            app.act('t93', 'send', {'text': '계속'})
            server.hc_client.read = lambda tid, n: {'text': ask}
            app.act('t93', 'send', {'text': '계속'})  # 진짜 승인 창이면 강제로 넣지 않는다(herdr 가 거절)
        finally:
            app.find, server.hc_client.read, server.hc_client.send = orig
        self.assertEqual(sent, [True, False])

    def test_antigravity_subagent_prompt(self):
        screen = '\n'.join([
            '> 다음 단계도 계속 진행해 줘',
            '  │ image-generator needs approval for GenerateImage',
            '  │ ' + '─' * 40,
            '  │ ● GenerateImage(v14_hero_brickbook)',
            '  │ ctrl+k approve · alt+j manage',
            '─' * 50, '>', '─' * 50,
            '  ● Agent(image-generator: Hero Brickbook Nano Banana',
            'esc to cancel          auto · Gemini 4 Neon · high'])
        p = server.prompt_of(screen)
        self.assertEqual(p['question'], 'image-generator needs approval for GenerateImage')
        self.assertEqual(p['detail'], '● GenerateImage(v14_hero_brickbook)')
        self.assertEqual(p['options'], [{'n': 1, 'label': '승인', 'key': 'ctrl+k'}])
        orig = server.hc_client.read
        server.hc_client.read = lambda tid, lines=30: {'text': screen}
        self.addCleanup(setattr, server.hc_client, 'read', orig)
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['1'], 'prompt': True})
        self.assertEqual((st, d['error']), (409, 'prompt_gone'))
        st, d = self.req('POST', '/api/terminals/t1/keys', {'keys': ['ctrl+k'], 'prompt': True})
        self.assertEqual((st, d), (200, {'ok': True}))

    def test_send_limits_and_json_only(self):
        self.assertEqual(self.req('POST', '/api/terminals/t1/send', {'text': 'x' * 8001})[0], 400)
        st, _ = self.req('POST', '/api/terminals/t1/send', None, headers={'Content-Type': 'text/plain'})
        self.assertEqual(st, 415)

    def test_send_and_audit_has_no_text(self):
        secret = '-비밀 원문 SENTINEL-42'
        st, d = self.req('POST', '/api/terminals/mac/t3/send', {'text': secret})
        self.assertEqual((st, d), (200, {'ok': True}))
        calls = [json.loads(x) for x in (T / 'hc.log').read_text().splitlines()]
        self.assertIn(['send', 'mac/t3', '--', secret], calls)  # '-' 로 시작해도 '--' 뒤 본문
        audit = (T / 'logs' / 'audit.jsonl').read_text()
        self.assertNotIn('SENTINEL', audit)
        last = [json.loads(x) for x in audit.splitlines() if '"send"' in x and 'mac/t3' in x][-1]
        self.assertEqual((last['chars'], last['result']), (len(secret), 'ok'))

    def test_static_and_traversal(self):
        self.assertEqual(self.req('GET', '/', auth=False), (200, '<h1>login</h1>'))
        self.assertEqual(self.req('GET', '/app.js', auth=False), (200, '// app'))
        # 토큰 없이 데이터 파일을 달라면 로그인 화면만
        self.assertEqual(self.req('GET', '/data.json', auth=False), (200, '<h1>login</h1>'))
        self.assertEqual(self.req('GET', '/data.json')[1], {'private': 1})
        for p in ('/../secret.txt', '/%2e%2e/secret.txt', '/..%2fsecret.txt', '/%2e%2e%2f%2e%2e%2fetc/passwd'):
            st, body = self.req('GET', p)
            self.assertNotIn('SECRET', str(body), p)
            self.assertEqual(st, 404, p)

    def test_sse_first_event(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        self.assertEqual(self.req('GET', '/api/events', auth=False)[0], 401)
        # EventSource 는 헤더를 못 붙이므로 쿠키만으로 접속한다.
        c.request('GET', '/api/events', headers={'Cookie': 'hc_token=' + quote(self.token, safe='')})
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader('Content-Type').startswith('text/event-stream'))
        event = data = None
        while data is None:
            line = r.fp.readline().decode().rstrip('\n')
            if line.startswith('event: '):
                event = line[7:]
            elif line.startswith('data: '):
                data = json.loads(line[6:])
        c.close()
        self.assertEqual(event, 'terminal')
        self.assertEqual((data['id'], data['status']), ('t1', 'blocked'))


if __name__ == '__main__':
    unittest.main()


class ModeTest(unittest.TestCase):
    """권한 모드: 화면 읽기와 shift+tab 돌리기(실측 화면 줄 그대로)."""
    BOX = '─' * 20 + '\n❯ \n' + '─' * 20 + '\n'

    def test_claude_footer(self):
        self.assertEqual(server.claude_mode_of(self.BOX + '  ⏵⏵ auto mode on (shift+tab to cycle) · ← for agents'), 'auto')
        self.assertEqual(server.claude_mode_of(self.BOX + '  ⏸ manual mode on · ← for agents'), 'manual')
        self.assertEqual(server.claude_mode_of(self.BOX + '  ⏵⏵ accept edits on (shift+tab to cycle)'), 'accept-edits')
        self.assertIsNone(server.claude_mode_of('plan mode on 이라는 말이 본문에\n' + 'x\n' * 5 + self.BOX + '  ? for shortcuts'))

    def test_codex_picker(self):
        screen = ('  Update Model Permissions\n'
                  '  1. Ask for approval     Read and edit workspace files\n'
                  '  2. Approve for me       Only ask for actions detected as potentially unsafe\n'
                  '  3. Full Access          Use with caution\n'
                  '› 4. Read Only (current)  Read workspace files\n  enter select · esc back')
        rows, cur = server.codex_picker_of(screen)
        self.assertEqual((rows['Full Access'], rows['Read Only'], cur), ('3', '4', 'Read Only'))
        self.assertEqual(server.codex_picker_of('› Ask Codex to do anything'), ({}, None))

    def _cycle(self, start, available):
        """가짜 터미널: shift+tab 마다 available 안에서 다음 모드로."""
        texts = {m: t for m, _, t, _ in server.MODES['claude-code']}
        state = {'i': available.index(start), 'presses': 0}
        app = server.App.__new__(server.App)
        app.read_screen_fresh = lambda tid: self.BOX + f'  ⏵⏵ {texts[available[state["i"]]]} on'

        def keys(tid, names):
            state['presses'] += 1
            state['i'] = (state['i'] + 1) % len(available)
        orig = server.hc_client.keys
        server.hc_client.keys = keys
        self.addCleanup(setattr, server.hc_client, 'keys', orig)
        return app, state

    def test_claude_cycle_reaches_target(self):
        app, state = self._cycle('auto', ['auto', 'manual', 'accept-edits', 'plan'])
        self.assertEqual(app._set_claude_mode('t1', 'plan'), 'plan')
        self.assertEqual(state['presses'], 3)

    def test_claude_cycle_missing_mode(self):
        app, state = self._cycle('manual', ['auto', 'manual', 'accept-edits', 'plan'])
        with self.assertRaises(server.HcError) as e:
            app._set_claude_mode('t1', 'bypass')
        self.assertEqual(e.exception.code, 'mode_unavailable')
        self.assertEqual(state['presses'], 4)  # 한 바퀴 돌고 처음 모드로 돌아와 멈춤


class PromptTest(unittest.TestCase):
    """실측 화면(2026-11-28). Antigravity 1.5.18 은 숫자 키 하나로 바로 고른다(1 → 명령 실행 확인)."""
    AGY_NARROW = (
        "● Explored 1 file (output.txt)\n"
        "Run this command?\n"
        "> 1. Yes, run command\n"
        "  2. Yes, and always allow in this conversation for commands that start with\n"
        "'python3 - <<'EOF''\n"
        "  3. Yes, and always allow for commands that start with 'python3 - <<'EOF'' (Persist\n"
        "to settings.json)\n"
        "  4. No, cancel\n"
        "\n"
        "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n"
        "esc to cancel                                    accept-edits · Gemini 4 Neon · high\n")
    AGY_WIDE = (
        "● Ran (python3 -c 'print(6*7)' > herdr_out.txt) (ctrl+o to expand)\n\n"
        "Command\n" + "─" * 80 + "\n\n"
        "Requesting permission for:\n"
        "   python3 -c 'print(6*7)' > herdr_out.txt\n\n"
        "Run this command?\n"
        "> 1. Yes, run command\n"
        "  2. Yes, and always allow in this conversation for commands that start with 'python3'\n"
        "  3. Yes, and always allow for commands that start with 'python3' (Persist to settings.json)\n"
        "  4. No, cancel\n\n"
        "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n"
        "esc to cancel                                    accept-edits · Gemini 4 Argon · medium\n")

    def test_agy_wrapped_options(self):
        p = server.prompt_of(self.AGY_NARROW)
        self.assertEqual([o['n'] for o in p['options']], [1, 2, 3, 4])
        self.assertEqual(p['question'], 'Run this command?')
        self.assertTrue(p['options'][1]['label'].endswith("start with 'python3 - <<'EOF''"))
        self.assertEqual(p['options'][3]['label'], 'No, cancel')
        self.assertEqual(p['detail'], '')

    def test_agy_wide_has_command_detail(self):
        p = server.prompt_of(self.AGY_WIDE)
        self.assertEqual(len(p['options']), 4)
        self.assertIn("python3 -c 'print(6*7)'", p['detail'])

    def test_claude_box_unchanged(self):
        screen = ("─" * 40 + "\n Bash command\n\n   ls -la\n   List files\n\n Do you want to proceed?\n"
                  " ❯ 1. Yes\n   2. Yes, and don't ask again for ls commands in /tmp\n   3. No, and tell Claude what to do differently (esc)\n")
        p = server.prompt_of(screen)
        self.assertEqual(p['question'], 'Do you want to proceed?')
        self.assertEqual([o['n'] for o in p['options']], [1, 2, 3])
        self.assertIn('ls -la', p['detail'])


class DataSaveTest(unittest.TestCase):
    """Phone data: gzip for text bodies, and only the changed tail of the latest messages page."""

    def test_delta(self):
        import threading as th
        store, lock = {}, th.Lock()
        m = lambda i, t='x': {'id': f'm{i}', 'text': t}
        a = server.delta_messages(store, lock, {'source': 'transcript', 'messages': [m(1), m(2), m(3)]}, None)
        self.assertNotIn('delta', a)
        # window slid by one (m1 out), m3 grew, m4 is new
        b = server.delta_messages(store, lock, {'source': 'transcript', 'messages': [m(2), m(3, 'xy'), m(4)]}, a['etag'])
        self.assertEqual(b['delta'], {'base': a['etag'], 'drop': 1, 'keep': 1})
        self.assertEqual(b['messages'], [m(3, 'xy'), m(4)])
        rebuilt = a['messages'][1:2] + b['messages']
        self.assertEqual(rebuilt, [m(2), m(3, 'xy'), m(4)])
        # unchanged page: nothing to send
        c = server.delta_messages(store, lock, {'source': 'transcript', 'messages': rebuilt}, b['etag'])
        self.assertEqual((c['messages'], c['delta']['keep'], c['etag']), ([], 3, b['etag']))
        # unknown base or no overlap: full page
        self.assertNotIn('delta', server.delta_messages(store, lock, {'messages': [m(9)]}, 'nope'))
        self.assertNotIn('delta', server.delta_messages(store, lock, {'messages': [m(9)]}, a['etag']))

    def test_gzip(self):
        (T / 'web' / 'big.js').write_text('// pad\n' * 500)
        srv = server.make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for enc, want in (('gzip, br', 'gzip'), ('', None)):
                c = http.client.HTTPConnection('127.0.0.1', srv.server_address[1], timeout=10)
                c.request('GET', '/big.js', headers={'Accept-Encoding': enc, 'Cookie': 'hc_token=' + (T / 'cfg' / 'token').read_text().strip()})
                r = c.getresponse(); body = r.read(); c.close()
                self.assertEqual(r.getheader('Content-Encoding'), want)
                if want:
                    import gzip
                    self.assertEqual(gzip.decompress(body).decode(), '// pad\n' * 500)
                    self.assertEqual(int(r.getheader('Content-Length')), len(body))
        finally:
            srv.RequestHandlerClass.app.hub.stop()
            srv.shutdown()


class ViewTest(unittest.TestCase):
    """HTML 보기 주소: 토큰 없이 열리고, 같은 폴더 파일만, 숨김·비밀·폴더 밖·만료는 막는다."""

    @classmethod
    def setUpClass(cls):
        site = W / 'site'
        (site / 'img').mkdir(parents=True, exist_ok=True)
        (site / 'index.html').write_text('<link rel=stylesheet href="s.css"><img src="img/a.png">')
        (site / 's.css').write_text('body{}')
        (site / 'img' / 'a.png').write_bytes(b'PNG')
        (site / 'tool.sh').write_text('echo')
        (site / 'api_key.css').write_text('SECRET')
        cls.srv = server.make_server(0)
        cls.port = cls.srv.server_address[1]
        cls.token = (T / 'cfg' / 'token').read_text().strip()
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.app = cls.srv.RequestHandlerClass.app
        cls.fid = 'a' * 20
        cls.app._files[cls.fid] = ('local', str((site / 'index.html').resolve()))
        cls.app._files['b' * 20] = ('local', str((R / 'other.md').resolve()))

    @classmethod
    def tearDownClass(cls):
        cls.app.hub.stop()
        cls.srv.shutdown()

    def get(self, path, auth=False):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('GET', path, headers={'Authorization': f'Bearer {self.token}'} if auth else {})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body, r

    def link(self, fid=None):
        st, body, _ = self.get(f'/api/files/{fid or self.fid}/view', auth=True)
        self.assertEqual(st, 200)
        return json.loads(body)['url']

    def test_view(self):
        self.assertEqual(self.get(f'/api/files/{self.fid}/view')[0], 401)  # 열쇠는 토큰이 있어야 받는다
        url = self.link()
        base = url.rsplit('/', 1)[0]
        st, body, r = self.get(url)
        self.assertEqual(st, 200)
        self.assertIn('sandbox allow-scripts', r.getheader('Content-Security-Policy'))
        self.assertNotIn('allow-same-origin', r.getheader('Content-Security-Policy'))
        self.assertEqual(self.get(base + '/s.css')[:2], (200, b'body{}'))
        self.assertEqual(self.get(base + '/img/a.png')[:2], (200, b'PNG'))
        for bad in ('/tool.sh', '/api_key.css', '/../report.md', '/%2e%2e/report.md', '/img/../../report.md',
                    '/missing.png'):
            self.assertIn(self.get(base + bad)[0], (403, 404), bad)
        self.assertEqual(self.get('/v/' + 'f' * 32 + '/index.html')[0], 404)
        # md 같은 HTML 아닌 파일의 열쇠는 그 파일만 연다
        md = self.link('b' * 20)
        self.assertEqual(self.get(md)[0], 200)
        self.assertEqual(self.get(md.rsplit('/', 1)[0] + '/notes/plan.md')[0], 403)
        key = url.split('/')[2]
        self.app._views[key] = (*self.app._views[key][:2], time.time() - 1)
        self.assertEqual(self.get(url)[0], 404)  # 만료

    @staticmethod
    def remote_run(op, **args):
        # 다른 Mac 에서 돌 스크립트를 이 Mac 의 python3 로 그대로 돌려 본다(hc exec 대신).
        import subprocess
        import remote
        script = ('import json\nSRC = json.loads(%s)\nOP = %s\nARGS = json.loads(%s)\n' % (
            json.dumps(json.dumps(remote._source())), json.dumps(op), json.dumps(json.dumps(args)))) + remote.RUNNER
        r = subprocess.run([sys.executable, '-I', '-'], input=script.encode(), capture_output=True,
                           env={**os.environ, 'HERDR_CHAT_FILES_ROOT': str(R)}, check=True)
        return json.loads(r.stdout)

    def test_remote_server_path(self):
        # 서버의 다른 기기 경로 전체: 목록 → 열기 → 보기 주소(옆 파일 포함). remote.call 만 바꿔 끼운다.
        import remote
        app = self.app
        orig = server.remote, app.hub.facts_for, remote.call
        server.remote = remote
        remote.call = lambda machine, op, **a: self.remote_run(op, **a)
        app.hub.facts_for = lambda tid: {'cwd': str(W)}
        try:
            st, body, _ = self.get('/api/terminals/mac%2Ft3/files', auth=True)
            self.assertEqual(st, 200)
            by = {f['name']: f for f in json.loads(body)['files']}
            self.assertIn('index.html', by)
            fid = by['index.html']['file_id']
            self.assertEqual(app._files[fid][0], 'mac')
            st, body, _ = self.get(f'/api/files/{fid}', auth=True)
            self.assertEqual((st, body[:5]), (200, b'<link'))
            base = self.link(fid).rsplit('/', 1)[0]
            self.assertEqual(self.get(base + '/img/a.png')[:2], (200, b'PNG'))
            self.assertEqual(self.get(base + '/tool.sh')[0], 403)
        finally:
            server.remote, app.hub.facts_for, remote.call = orig

    def test_remote_ops(self):
        run = self.remote_run
        got = run('files', kind=None, path=None, cwd=str(W))
        self.assertIn('page.html', {f['name'] for f in got['files']})
        page = str((W / 'site' / 'index.html').resolve())
        import base64
        self.assertEqual(base64.b64decode(run('read', path=page)['data'])[:5], b'<link')
        self.assertEqual(base64.b64decode(run('view', page=page, rel='img/a.png')['data']), b'PNG')
        self.assertEqual(run('view', page=page, rel='../report.md')['status'], 403)
        self.assertEqual(run('read', path=str((W / 'api_key.md').resolve()))['error'], 'file_not_allowed')

    def test_big_html(self):
        # 그림이 박힌 발표 HTML(8MB 등)은 열리고, 앱이 직접 그리는 md 는 2MB 한도 그대로.
        big = W / 'site' / 'deck.html'
        big.write_bytes(b'<p>' + b'x' * (3 * 1024 * 1024) + b'</p>')
        bigmd = W / 'site' / 'huge.md'
        bigmd.write_bytes(b'x' * (2 * 1024 * 1024 + 1))
        self.app._files['c' * 20] = ('local', str(big.resolve()))
        self.app._files['d' * 20] = ('local', str(bigmd.resolve()))
        st, body, _ = self.get(self.link('c' * 20))
        self.assertEqual((st, len(body)), (200, big.stat().st_size))
        st, body, r = self.get(self.link('d' * 20))
        self.assertEqual(st, 413)
        self.assertIn('text/html', r.getheader('Content-Type'))  # 새 탭에서 JSON 대신 안내 글
        # 다른 기기: 4MB 출력 한도보다 큰 파일을 조각으로 나눠 받는다
        import remote
        calls = []
        orig = remote.call
        remote.call = lambda machine, op, **a: calls.append(a['offset']) or self.remote_run(op, **a)
        try:
            got = remote.fetch('mac', 'read', path=str(big.resolve()))
        finally:
            remote.call = orig
        self.assertEqual(got['data'], big.read_bytes())
        self.assertEqual(len(calls), 2)

    def test_progress_shell(self):
        # 받는 중 화면: 분모(그림 포함 크기), 열쇠 두 개, 보낸 양 세기, 열쇠 없으면 404
        st, body, _ = self.get(f'/api/files/{self.fid}/view', auth=True)
        v = json.loads(body)
        site = W / 'site'
        want = sum((site / n).stat().st_size for n in ('index.html', 's.css', 'img/a.png'))
        self.assertEqual(v['total'], want)
        self.assertEqual(v['frame'], v['tab'])  # 앱 안 칸과 새 탭이 같은 주소: 두 번 받지 않는다
        st, body, r = self.get(v['tab'])
        self.assertEqual(st, 200)
        self.assertIn(b'src="index.html"', body)
        self.assertIn("connect-src 'self'", r.getheader('Content-Security-Policy'))
        prog = lambda u: json.loads(self.get(u + '.progress')[1])['sent']  # noqa: E731
        self.assertEqual(prog(v['tab']), 0)
        base = v['tab'].rstrip('/')
        self.get(base + '/index.html'); self.get(base + '/s.css'); self.get(base + '/img/a.png')
        self.assertEqual(prog(v['tab']), want)
        self.get(v['tab'])
        self.assertEqual(prog(v['tab']), 0)  # 화면을 다시 열면 0 부터
        self.assertEqual(self.get('/v/' + 'e' * 32 + '/.progress')[0], 404)

    def test_compact_images(self):
        import shutil as sh
        import struct
        import zlib
        if not sh.which('cwebp'):
            self.skipTest('cwebp 없음')
        # 1600x400 잡음 PNG(약 2MB): 줄일 만한 크기
        w, h = 1600, 400
        raw = b''.join(b'\x00' + os.urandom(w * 3) for _ in range(h))
        chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)  # noqa: E731
        png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + \
            chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b'')
        (W / 'site' / 'img' / 'big.png').write_bytes(png)
        old_dir = server.SHRINK_DIR
        server.SHRINK_DIR = T / 'shrink'
        try:
            st, body, _ = self.get(f'/api/files/{self.fid}/view?compact=1', auth=True)
            v = json.loads(body)
            self.assertTrue(v['compact'])
            st, small, r = self.get(v['tab'] + 'img/big.png')
            self.assertEqual((st, r.getheader('Content-Type')), (200, 'image/webp'))
            self.assertLess(len(small), len(png) // 4)
            self.assertTrue(any((T / 'shrink').iterdir()))  # 다음에는 캐시에서
            # 진행 표시는 원본 크기로 센다
            self.assertEqual(json.loads(self.get(v['tab'] + '.progress')[1])['sent'], len(png))
            st, orig, r = self.get(v['full_tab'] + 'img/big.png')
            self.assertEqual((st, orig), (200, png))
            # 휴대폰이 아니면 줄이지 않는다
            v2 = json.loads(self.get(f'/api/files/{self.fid}/view', auth=True)[1])
            self.assertNotIn('full_tab', v2)
            self.assertEqual(self.get(v2['tab'] + 'img/big.png')[1], png)
        finally:
            server.SHRINK_DIR = old_dir

    def test_slim_fonts(self):
        try:
            from fontTools.fontBuilder import FontBuilder
            from fontTools.pens.ttGlyphPen import TTGlyphPen
            import brotli  # noqa: F401 - woff2 로 줄이려면 필요
        except ImportError:
            self.skipTest('fonttools·brotli 없음')
        import base64 as b64
        import io
        # 글자 5개짜리 작은 TTF 를 만들어 HTML 에 박고, 쓰인 글자만 남는지 본다
        chars = 'ABC가나'
        names = ['.notdef'] + ['g%d' % i for i in range(len(chars))]
        fb = FontBuilder(1000, isTTF=True)
        fb.setupGlyphOrder(names)
        fb.setupCharacterMap({ord(c): n for c, n in zip(chars, names[1:])})
        pen = TTGlyphPen(None)
        pen.moveTo((0, 0)); pen.lineTo((500, 0)); pen.lineTo((500, 500)); pen.closePath()
        fb.setupGlyf({n: pen.glyph() for n in names})
        fb.setupHorizontalMetrics({n: (600, 0) for n in names})
        fb.setupHorizontalHeader(ascent=800, descent=-200)
        fb.setupNameTable({'familyName': 'T', 'styleName': 'R'})
        fb.setupOS2(); fb.setupPost()
        buf = io.BytesIO(); fb.save(buf)
        uri = b'data:font/ttf;base64,' + b64.b64encode(buf.getvalue())
        page = b'<style>@font-face{src:url(' + uri + b') format("truetype")}</style><p>A\xea\xb0\x80</p>'
        slim = server.slim_fonts(page)
        self.assertIsNotNone(slim)
        self.assertIn(b'data:font/woff2;base64,', slim)
        self.assertIn(b'format("woff2")', slim)
        self.assertIn('A가'.encode(), slim)
        from fontTools.ttLib import TTFont
        m = re.search(rb'woff2;base64,([A-Za-z0-9+/=]+)', slim)
        cmap = TTFont(io.BytesIO(b64.b64decode(m.group(1)))).getBestCmap()
        self.assertIn(ord('가'), cmap)
        self.assertNotIn(ord('나'), cmap)  # 페이지에 없는 글자는 빠진다

    def test_reopen_uses_cache(self):
        # 다시 열면 같은 주소, 그대로면 304(본문 없음), 바뀌면 새로 받는다.
        v1 = json.loads(self.get(f'/api/files/{self.fid}/view', auth=True)[1])
        v2 = json.loads(self.get(f'/api/files/{self.fid}/view', auth=True)[1])
        self.assertEqual(v1['url'], v2['url'])
        st, body, r = self.get(v1['url'])
        etag = r.getheader('ETag')
        self.assertEqual((st, r.getheader('Cache-Control')), (200, 'private, no-cache'))
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('GET', v1['url'], headers={'If-None-Match': etag})
        r2 = c.getresponse(); self.assertEqual((r2.status, r2.read()), (304, b'')); c.close()
        page = W / 'site' / 'index.html'
        old = page.read_text()
        page.write_text(old + '<!-- changed -->')
        try:
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('GET', v1['url'], headers={'If-None-Match': etag})
            r3 = c.getresponse(); body3 = r3.read(); c.close()
            self.assertEqual(r3.status, 200)
            self.assertIn(b'changed', body3)
        finally:
            page.write_text(old)
        # 서버를 다시 켜도(열쇠 목록이 비어도) 다시 열면 같은 주소
        self.app._views.clear()
        v3 = json.loads(self.get(f'/api/files/{self.fid}/view', auth=True)[1])
        self.assertEqual(v3['url'], v1['url'])
        # 휴대폰용과 원본은 다른 주소(받아 둔 것이 섞이지 않게)
        v4 = json.loads(self.get(f'/api/files/{self.fid}/view?compact=1', auth=True)[1])
        self.assertNotEqual(v4['url'], v1['url'])
        self.assertEqual(v4['full_tab'], v1['tab'])
