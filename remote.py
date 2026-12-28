"""다른 기기(MacBook) 터미널의 대화 기록: mapping.py·transcripts.py 를 그 기기의 python3 에서 그대로 돌린다.

`hc exec -i --on <기기> python3 -I -` 로 스크립트를 넘긴다. 인자는 스크립트 안의 JSON 문자열로만 들어가고,
읽기만 한다(기록 파일·DB 를 쓰지 않음). 실측: 왕복 약 0.2초.
"""
import base64
import json
import os
import subprocess

import hc_client
from hc_client import HcError

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT_S = 25

RUNNER = '''
import json, sys, types
def _load(name, src):
    m = types.ModuleType(name)
    sys.modules[name] = m
    exec(compile(src, name + ".py", "exec"), m.__dict__)
    return m
mapping = _load("mapping", SRC["mapping"])
transcripts = _load("transcripts", SRC["transcripts"])
filescan = _load("filescan", SRC["filescan"])
import base64
CHUNK = 2900000  # 한 번에 보내는 양: base64 로 부풀어도 hc 출력 한도(4MB) 안에 들게

def resolve_all(facts_by_addr):
    out = {}
    for addr, facts in facts_by_addr.items():
        try:
            out[addr] = mapping.resolve(facts)
        except Exception:
            out[addr] = None
    return out

def messages(kind, path, before, limit):
    msgs, cursor = transcripts.read_messages(kind, path, before=before, limit=limit)
    return {"messages": msgs, "cursor": cursor, "mtime": transcripts.last_change(path)}

def mtimes(paths):
    out = {}
    for p in paths:
        try:
            out[p] = transcripts.last_change(p)
        except Exception:
            out[p] = None
    return out

def files(kind, path, cwd):
    msgs = []
    if kind and path:
        try:
            msgs, _ = transcripts.read_messages(kind, path, limit=500)
        except Exception:
            msgs = []
    return filescan.list_files(list(reversed(msgs)), cwd)

def _send_file(real, exts, offset):
    # 큰 파일은 서버가 offset 을 늘려 가며 여러 번 받는다. 매번 처음부터 검사한다.
    try:
        data, ext = filescan.read_file(real, set(exts) if exts else None)
    except filescan.FileError as e:
        return {"error": e.code, "message": e.message, "status": e.status}
    return {"data": base64.b64encode(data[offset:offset + CHUNK]).decode(), "ext": ext, "size": len(data)}

def read(path, exts=None, offset=0):
    return _send_file(path, exts, offset)

def view(page, rel, offset=0):
    try:
        real = filescan.view_path(page, rel)
    except filescan.FileError as e:
        return {"error": e.code, "message": e.message, "status": e.status}
    return _send_file(real, filescan.VIEW_EXT, offset)

def weight(page):
    total, light = filescan.page_weight(page)
    return {"total": total, "light": light}

OPS = {"weight": weight, "resolve_all": resolve_all, "messages": messages, "mtimes": mtimes, "files": files, "read": read, "view": view}
sys.stdout.write(json.dumps(OPS[OP](**ARGS), ensure_ascii=False))
'''


def _source():
    src = {}
    for name in ('mapping', 'transcripts', 'filescan'):
        with open(os.path.join(HERE, name + '.py'), encoding='utf-8') as f:
            src[name] = f.read()
    return src


def fetch(machine, op, **args):
    """read·view 를 조각으로 나눠 받아 (내용, 확장자) 또는 오류 dict 를 돌려준다."""
    parts, offset = [], 0
    while True:
        got = call(machine, op, offset=offset, **args)
        if got.get('error'):
            return got
        chunk = base64.b64decode(got['data'])
        parts.append(chunk)
        offset += len(chunk)
        if not chunk or offset >= got['size']:
            return {'data': b''.join(parts), 'ext': got['ext']}


def call(machine, op, **args):
    if not isinstance(machine, str) or not hc_client.MACHINE.fullmatch(machine):
        raise HcError('invalid_machine', '기기 이름 형식이 올바르지 않습니다.', 400)
    # 값은 모두 JSON 문자열 리터럴로만 넣는다(코드로 해석되지 않음).
    script = (f'SRC = json.loads({json.dumps(json.dumps(_source()))})\n'
              f'OP = {json.dumps(op)}\n'
              f'ARGS = json.loads({json.dumps(json.dumps(args))})\n' + RUNNER)
    script = 'import json\n' + script
    try:
        r = subprocess.run([hc_client.binary(), 'exec', '-i', '--on', machine, '--timeout', str(TIMEOUT_S),
                            'python3', '-I', '-'], input=script.encode(), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=TIMEOUT_S + 5, check=False, env=hc_client._env())
    except subprocess.TimeoutExpired:
        raise HcError('hc_timeout', '다른 기기 응답이 늦습니다.') from None
    except OSError:
        raise HcError('hc_unavailable', 'hc 를 실행할 수 없습니다.') from None
    if r.returncode or len(r.stdout) > hc_client.MAX_OUTPUT:
        raise HcError('remote_failed', '다른 기기에서 읽지 못했습니다.')
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise HcError('remote_failed', '다른 기기에서 기록을 읽지 못했습니다.') from None
