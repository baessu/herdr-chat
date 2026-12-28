"""결과물 파일: 대화·작업 폴더에서 보여 줄 파일을 고르고, 검사한 뒤 읽는다.

이 Mac 에서는 server.py 가, 다른 Mac에서는 remote.py 가 이 파일을 그대로 돌린다.
그래서 표준 라이브러리만 쓰고 Python 3.9 에서 돈다. 파일을 쓰지 않는다.
"""
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit

FILES_ROOT = os.environ.get('HERDR_CHAT_FILES_ROOT') or str(Path.home())  # 결과물은 이 폴더 아래만 연다
# 결과물 보기: 허용 확장자 → 종류. 그 밖의 확장자는 목록에도 안 넣고 열지도 않는다.
FILE_KINDS = {'md': 'md', 'markdown': 'md', 'txt': 'text', 'log': 'text', 'json': 'text', 'csv': 'csv', 'tsv': 'csv',
              'html': 'html', 'htm': 'html', 'png': 'image', 'jpg': 'image', 'jpeg': 'image', 'gif': 'image',
              'webp': 'image', 'svg': 'image', 'pdf': 'pdf'}
# HTML 이 같은 폴더에서 불러오는 것(그림·CSS·JS·글꼴·소리·영상). 목록에는 안 나오고 HTML 보기 주소로만 열린다.
VIEW_EXT = set(FILE_KINDS) | {'css', 'js', 'mjs', 'woff', 'woff2', 'ttf', 'otf', 'avif', 'ico', 'bmp',
                              'mp3', 'wav', 'ogg', 'm4a', 'mp4', 'webm', 'mov', 'xml', 'geojson'}
TEXT_EXT = {'md', 'markdown', 'txt', 'log', 'json', 'csv', 'tsv', 'html', 'htm', 'svg', 'css', 'js', 'mjs', 'xml',
            'geojson'}
# 앱이 직접 그리는 글자 파일(마크다운·표·글)만 2MB. HTML·SVG·CSS·JS 는 그림이 박힌 발표 자료가 많아 그림과 같은 한도.
INLINE_TEXT = {'md', 'markdown', 'txt', 'log', 'json', 'csv', 'tsv'}
MAX_TEXT_FILE = 2 * 1024 * 1024
MAX_BIN_FILE = 30 * 1024 * 1024
SECRET_NAME = re.compile(r'key|secret|token|credential|password|\.pem|\.p12|id_rsa', re.I)
SKIP_DIRS = {'.git', 'node_modules', '.venv', '__pycache__'}
# 대화 속 경로: [x](/abs) 링크, 그리고 공백·따옴표·괄호로 끝나는 /abs·~/ 경로
PATH_RE = re.compile(r'\]\((~?/[^)\s]+)\)|(?<![\w/.~:-])(~?/[^\s`\'"<>()\[\]{},;|*]+)')
URL_RE = re.compile(r'https?://[^\s<>"\'`()\[\]{}]+')


class FileError(Exception):
    def __init__(self, code, message, status):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def home():
    return os.path.realpath(FILES_ROOT)


def safe_file(path, exts=None):
    """보여 줘도 되는 결과물이면 (실제 경로, 확장자) 아니면 None. 목록을 만들 때와 열 때 둘 다 거친다."""
    root = home()
    real = os.path.realpath(os.path.expanduser(path))
    if not real.startswith(root + os.sep):
        return None
    parts = Path(real).relative_to(root).parts
    # 숨김(.ssh·.config·.claude·.env…)과 비밀 같은 이름은 경로 어느 칸에 있어도 막는다.
    if any(p.startswith('.') or SECRET_NAME.search(p) for p in parts):
        return None
    ext = Path(real).suffix.lower().lstrip('.')
    if ext not in (exts or FILE_KINDS) or not os.path.isfile(real):
        return None
    return real, ext


def mentioned_links(msgs, limit=50):
    """에이전트 답(최신이 먼저)에 나온 http(s) 링크. 도구 호출·사용자 글은 빼서 잡음을 줄인다."""
    out, seen = [], set()
    for m in msgs:
        if m.get('role') != 'assistant':
            continue
        for u in URL_RE.findall(m.get('text') or ''):
            u = u.rstrip('.,:;!?*_')
            if u in seen or len(u) > 2000:
                continue
            seen.add(u)
            out.append({'url': u, 'host': urlsplit(u).hostname or '', 'ts_ms': m.get('ts_ms')})
            if len(out) >= limit:
                return out
    return out


def mentioned_paths(texts):
    """메시지 글자들(최신이 먼저)에서 실제 있는 파일 경로를 뽑는다."""
    for text in texts:
        for m in PATH_RE.finditer(text or ''):
            cand = re.sub(r':\d+(:\d+)?$', '', (m.group(1) or m.group(2)).rstrip('.,:;!?)'))
            # 경로 뒤에 붙은 조사('…/a.md를')는 끝 글자를 몇 개 떼어 보며 실제 파일을 찾는다.
            for k in range(4):
                c = cand[:len(cand) - k] if k else cand
                if os.path.isfile(os.path.expanduser(c)):
                    yield c
                    break


def recent_files(cwd, now, limit=50, max_scan=5000, budget=1.0):
    """cwd 아래 24시간 안에 바뀐 파일, 최신순. 숨김·의존성 폴더는 건너뛰고 5000개·1초에서 멈춘다."""
    found, scanned, deadline = [], 0, time.monotonic() + budget
    for root, dirs, files in os.walk(cwd):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith('.')]
        for name in files:
            scanned += 1
            if scanned > max_scan or time.monotonic() > deadline:
                break
            p = os.path.join(root, name)
            try:
                m = os.lstat(p).st_mtime
            except OSError:
                continue
            if now - m < 86400 and Path(name).suffix.lower().lstrip('.') in FILE_KINDS:
                found.append((m, p))
        else:
            continue
        break
    return [p for _, p in sorted(found, reverse=True)[:limit]]


def list_files(msgs, cwd, limit=150):
    """대화(최신이 먼저)에 나온 파일과 작업 폴더의 최근 파일. 항목마다 실제 경로(real)가 들어 있다."""
    texts = [m.get('text', '') + ' ' + ((m.get('tool') or {}).get('summary') or '') for m in msgs]
    picked = [(p, 'mentioned') for p in mentioned_paths(texts)]
    if cwd and os.path.isdir(cwd):
        picked += [(p, 'recent') for p in recent_files(cwd, time.time())]
    out, seen = [], set()
    base = os.path.realpath(cwd) if cwd else ''
    for p, source in picked:
        ok = safe_file(p)
        if not ok or ok[0] in seen or len(out) >= limit:
            continue
        real, ext = ok
        seen.add(real)
        st = os.stat(real)
        rel = os.path.relpath(real, base) if base and real.startswith(base + os.sep) \
            else '~/' + os.path.relpath(real, home())
        out.append({'real': real, 'name': os.path.basename(real), 'rel': rel, 'kind': FILE_KINDS[ext],
                    'size': st.st_size, 'mtime_ms': int(st.st_mtime * 1000), 'source': source})
    return {'files': out, 'links': mentioned_links(msgs)}


def read_file(real, exts=None, max_bin=MAX_BIN_FILE):
    """검사를 다시 거쳐 읽는다. 목록을 만든 뒤 링크로 바꿔치기했으면 실제 경로가 달라져 막힌다."""
    ok = safe_file(real, exts)
    if not ok or ok[0] != real:
        raise FileError('file_not_allowed', '열 수 없는 파일입니다.', 403)
    ext = ok[1]
    limit = MAX_TEXT_FILE if ext in INLINE_TEXT else max_bin
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise FileError('file_not_found', '파일이 없습니다.', 404) from None
    except OSError:
        raise FileError('file_not_allowed', '열 수 없는 파일입니다.', 403) from None
    with os.fdopen(fd, 'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise FileError('file_not_allowed', '열 수 없는 파일입니다.', 403)
        data = f.read(limit + 1)
    if len(data) > limit:
        raise FileError('file_too_large', '%dMB 보다 큰 파일은 열 수 없습니다.' % max(1, limit // (1024 * 1024)), 413)
    return data, ext


def view_path(page, rel):
    """HTML 보기 주소 안의 상대 경로(rel)를 실제 경로로. 그 HTML 이 있는 폴더 아래만 허용한다.

    HTML 이 홈 폴더 바로 아래에 있으면 홈 전체가 열리지 않게 그 HTML 자신만 연다.
    """
    folder = os.path.dirname(page)
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if not parts or '..' in parts or '\\' in rel or '\x00' in rel:
        raise FileError('file_not_allowed', '열 수 없는 파일입니다.', 403)
    real = os.path.realpath(os.path.join(folder, *parts))
    if real != page and (folder == home() or not real.startswith(folder + os.sep)):
        raise FileError('file_not_allowed', '열 수 없는 파일입니다.', 403)
    return real


REF_RE = re.compile(r'''(?:src|href|poster)\s*=\s*["']([^"'#?]+)|url\(\s*["']?([^"')#?]+)''', re.I)


# 휴대폰용으로 줄여 보내는 그림. 줄이면 한 장이 대개 수십 KB 라, 받을 양 짐작에는 장당 LIGHT_IMAGE 로 센다.
SHRINK_EXT = {'png', 'jpg', 'jpeg', 'webp', 'bmp'}
LIGHT_IMAGE = 50000  # 실측 평균 약 39KB(2026-12-07 웨비나 그림 33장)


def page_weight(page, max_refs=500):
    """(원본 합, 휴대폰용 짐작 합) 바이트: HTML 과 같은 폴더에서 불러오는 파일들. 받는 중 표시·크기 안내용."""
    try:
        total = light = os.path.getsize(page)
        with open(page, 'rb') as f:
            text = f.read(MAX_BIN_FILE).decode('utf-8', 'replace')
    except OSError:
        return None, None
    # 휴대폰용은 박힌 글꼴을 쓰인 글자만 남겨 보내므로(대개 1/10 아래) 그 몫을 뺀다.
    fonts = sum(len(m.group(1)) for m in re.finditer(r'data:(?:font|application)/[\w.+-]+;base64,([A-Za-z0-9+/=]+)', text))
    light -= int(fonts * 0.9 * 3 / 4)
    seen = set()
    for m in REF_RE.finditer(text):
        ref = (m.group(1) or m.group(2) or '').strip()
        if not ref or ref.startswith(('http:', 'https:', 'data:', 'blob:', 'mailto:', 'javascript:', '//', '/')):
            continue
        try:
            real = view_path(page, ref.replace('%20', ' '))
        except FileError:
            continue
        if real in seen or real == page or not safe_file(real, VIEW_EXT):
            continue
        seen.add(real)
        size = os.path.getsize(real)
        total += size
        light += min(size, LIGHT_IMAGE) if Path(real).suffix.lower().lstrip('.') in SHRINK_EXT else size
        if len(seen) >= max_refs:
            break
    return total, light
