"""DSMC PRODUCT TOOL self-update from the company GitHub (Releases).

How it works
  1. check_latest(): GitHub API  GET /repos/<owner>/<repo>/releases/latest  -> newest tag (v1.9.7) + the .exe asset + its SHA256
  2. download():     the .exe goes next to the running exe as DSMC_PRODUCT_TOOL_update.exe, size + SHA256 + 'MZ' header checked
  3. start_finish(): the NEW exe is started with  --finish-update <old exe> <old pid>  and the old program quits
  4. finish_update() (runs inside the new exe): waits for the old program to end, copies itself over the old exe
     (old one kept as .bak), starts it, exits.  The restarted program deletes the leftover _update.exe.
  No batch file / PowerShell: paths with Korean names work, nothing for anti-virus to dislike.

Where to get repo / token (later ones override earlier ones, per field):
  DEFAULT_REPO below / update.json in the source folder (BUILD_EXE.cmd puts it INSIDE the exe)
  settings.json (LOCALAPPDATA)  update_repo / update_token   (developer mode -> [업데이트 설정])
  update.json next to the exe   {"repo": "owner/repo" or "https://github.example.com/owner/repo", "token": "..."}
  environment DSMC_UPDATE_TOKEN
  A public repo needs no token. A private repo needs a read-only token (fine-grained, this repo only, Contents: Read).
"""
import hashlib, http.client, json, os, pathlib, re, ssl, subprocess, sys, time, urllib.error, urllib.request

DEFAULT_REPO = 'ldj931129/DSMC_PRODUCT_TOOL'   # Public: no token needed. Private: put the read token in update.json (built into the exe)
ASSET_PREFIX = 'DSMC_PRODUCT_TOOL'
UPDATE_NAME = 'DSMC_PRODUCT_TOOL_update.exe'
UA = 'DSMC-PRODUCT-TOOL-updater'


class UpdateError(RuntimeError):
    pass


# ---------------------------------------------------------------- versions / config
def parse_version(s):
    m = re.search(r'(\d+(?:\.\d+)+)', str(s or ''))
    return tuple(int(x) for x in m.group(1).split('.')) if m else ()


def is_newer(remote, local):
    r, l = parse_version(remote), parse_version(local)
    return bool(r) and r > l


def parse_repo(text):
    """'owner/repo' | 'https://github.com/owner/repo(.git)' | 'https://ghe.company.com/owner/repo'
    -> (api_base, 'owner/repo') or (None, None)."""
    t = (text or '').strip().rstrip('/')
    if t.endswith('.git'):
        t = t[:-4]
    m = re.fullmatch(r'https?://([^/\s]+)/([\w.-]+)/([\w.-]+)', t)
    if m:
        host = m.group(1).lower()
        api = 'https://api.github.com' if host in ('github.com', 'www.github.com') else f'https://{host}/api/v3'   # GitHub Enterprise Server
        return api, f'{m.group(2)}/{m.group(3)}'
    if re.fullmatch(r'[\w.-]+/[\w.-]+', t):
        return 'https://api.github.com', t
    return None, None


def exe_path():
    return pathlib.Path(os.path.abspath(sys.executable)) if getattr(sys, 'frozen', False) else None   # abspath: keep Z:\ (no UNC)


def load_config(settings=None, exe_dir=None):
    settings = settings or {}
    cfg = dict(repo=DEFAULT_REPO, token='', source='기본값' if DEFAULT_REPO else '')
    bundled = pathlib.Path(getattr(sys, '_MEIPASS', '') or pathlib.Path(__file__).resolve().parent) / 'update.json'
    _merge_file(cfg, bundled, '내장')
    if settings.get('update_repo'):
        cfg.update(repo=settings['update_repo'], source='설정')
    if settings.get('update_token'):
        cfg['token'] = settings['update_token']
    exe_dir = exe_dir or (exe_path().parent if exe_path() else None)
    if exe_dir:
        _merge_file(cfg, pathlib.Path(exe_dir) / 'update.json', 'update.json')
    if os.environ.get('DSMC_UPDATE_TOKEN'):
        cfg['token'] = os.environ['DSMC_UPDATE_TOKEN']
    cfg['api'], cfg['full'] = parse_repo(cfg['repo'])
    return cfg


def _merge_file(cfg, f, name):
    try:
        d = json.loads(pathlib.Path(f).read_text(encoding='utf-8-sig'))
        if d.get('repo'):
            cfg.update(repo=d['repo'], source=name)
        if d.get('token'):
            cfg['token'] = d['token']
    except (OSError, ValueError, AttributeError, TypeError):
        pass


# ---------------------------------------------------------------- TLS
_CTX = None


def tls_context():
    """Certificate check the way Windows itself does it.
    Plain Python inside the exe only sees the root certificates Windows has already downloaded; on a fresh PC
    (or behind a company firewall that re-signs HTTPS) that gives CERTIFICATE_VERIFY_FAILED.
    1) truststore: verify with the Windows certificate API (fetches missing roots, sees company certificates)
    2) else the system store + the certifi bundle shipped in the exe"""
    global _CTX
    if _CTX is not None:
        return _CTX
    try:
        import truststore
        _CTX = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        return _CTX
    except Exception:
        pass
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    _CTX = ctx
    return _CTX


def urlopen(req, timeout=8):
    return urllib.request.urlopen(req, timeout=timeout, context=tls_context())


def _tls_hint(e):
    t = str(getattr(e, 'reason', e))
    if 'CERTIFICATE_VERIFY_FAILED' in t:
        return ('\nHTTPS 인증서를 확인하지 못했습니다. 이 PC의 브라우저로 https://github.com 이 열리는지 확인하세요.'
                '\n회사 방화벽을 쓰면 담당자에게 인증서 등록을 문의하세요.')
    return ''


# ---------------------------------------------------------------- GitHub
def _request(url, token, accept='application/vnd.github+json'):
    r = urllib.request.Request(url, headers={'Accept': accept, 'User-Agent': UA, 'X-GitHub-Api-Version': '2022-11-28'})
    if token:
        # unredirected: the asset download redirects to a storage URL that must NOT get our token (it rejects two auths)
        r.add_unredirected_header('Authorization', f'Bearer {token}')
    return r


def _http_error_text(e, cfg):
    code = getattr(e, 'code', None)
    if code == 404:
        return ('저장소나 릴리스를 찾지 못했습니다 (404). 저장소 이름을 확인하세요.'
                + ('' if cfg.get('token') else ' 비공개 저장소면 읽기 토큰이 필요합니다.') + f'  [{cfg.get("full")}]')
    if code == 401:
        return '토큰이 틀렸거나 만료됐습니다 (401). 새 읽기 토큰을 넣으세요.'
    if code == 403:
        return 'GitHub가 요청을 거절했습니다 (403). 잠시 뒤 다시 누르세요. 계속되면 토큰 권한(Contents: Read)을 확인하세요.'
    return f'GitHub 오류 {code}'


def check_latest(cfg, opener=None, timeout=8):
    """-> dict(version, tag, notes, name, url, size, sha256, html) of the newest release, or raises UpdateError."""
    opener = opener or urlopen
    if not cfg.get('full'):
        raise UpdateError('업데이트 저장소가 정해지지 않았습니다. 개발자 모드의 [업데이트 설정]에서 넣으세요.')
    url = f'{cfg["api"]}/repos/{cfg["full"]}/releases/latest'
    try:
        with opener(_request(url, cfg.get('token')), timeout=timeout) as f:
            d = json.loads(f.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raise UpdateError(_http_error_text(e, cfg)) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise UpdateError(f'GitHub에 연결하지 못했습니다. 인터넷과 방화벽을 확인하세요. ({getattr(e, "reason", e)})' + _tls_hint(e)) from None
    except ValueError:
        raise UpdateError('GitHub 응답을 읽지 못했습니다. 회사 프록시나 로그인 페이지가 막고 있을 수 있습니다.') from None
    assets = d.get('assets') or []
    exes = [a for a in assets if str(a.get('name', '')).lower().endswith('.exe')]
    exes.sort(key=lambda a: not str(a.get('name', '')).startswith(ASSET_PREFIX))
    if not exes:
        raise UpdateError(f'릴리스 {d.get("tag_name")}에 .exe 파일이 없습니다.')
    a = exes[0]
    sha = ''
    dg = str(a.get('digest') or '')
    if dg.lower().startswith('sha256:'):
        sha = dg.split(':', 1)[1].strip().lower()
    if not sha:
        side = [x for x in assets if str(x.get('name', '')).lower() in (a['name'].lower() + '.sha256', 'sha256.txt', 'sha256sums.txt')]
        if side:
            try:
                with opener(_request(side[0]['url'], cfg.get('token'), 'application/octet-stream'), timeout=timeout) as f:
                    txt = f.read().decode('utf-8', 'replace')
                m = re.search(r'\b([0-9a-fA-F]{64})\b(?=[^\n]*' + re.escape(a['name']) + r')', txt) or re.search(r'\b([0-9a-fA-F]{64})\b', txt)
                sha = m.group(1).lower() if m else ''
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
                sha = ''
    if not sha:
        m = re.search(r'sha256[:\s]*([0-9a-fA-F]{64})', d.get('body') or '', re.I)
        sha = m.group(1).lower() if m else ''
    return dict(version='.'.join(map(str, parse_version(d.get('tag_name') or d.get('name')))) or '?', tag=d.get('tag_name', ''),
                notes=(d.get('body') or '').strip()[:1500], name=a['name'], url=a.get('url') or a.get('browser_download_url'),
                size=int(a.get('size') or 0), sha256=sha, html=d.get('html_url', ''))


def download(info, cfg, dest, progress=lambda pct: None, opener=None, timeout=30):
    """Download the release exe to dest, checking size, SHA256 and the 'MZ' exe header. -> dest path."""
    opener = opener or urlopen
    if not info.get('sha256'):
        raise UpdateError('릴리스에 SHA256이 없어 받지 않았습니다. (RELEASE.ps1로 올리면 자동으로 들어갑니다)')
    dest = pathlib.Path(dest)
    part = dest.with_name(dest.name + '.part')
    try:
        part.unlink()
    except OSError:
        pass
    h, n = hashlib.sha256(), 0
    try:
        with opener(_request(info['url'], cfg.get('token'), 'application/octet-stream'), timeout=timeout) as f, open(part, 'wb') as out:
            total = info.get('size') or int(f.headers.get('Content-Length') or 0)
            last = -1
            while True:
                b = f.read(256 * 1024)
                if not b:
                    break
                out.write(b)
                h.update(b)
                n += len(b)
                pct = int(n * 100 / total) if total else 0
                if pct != last:
                    last = pct
                    progress(min(pct, 100))
    except urllib.error.HTTPError as e:
        raise UpdateError(_http_error_text(e, cfg)) from None
    except PermissionError:
        raise UpdateError(f'이 폴더에는 저장할 수 없습니다. 프로그램을 바탕화면이나 문서 폴더로 옮기세요: {dest.parent}') from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        try:
            part.unlink()
        except OSError:
            pass
        raise UpdateError(f'새 버전을 받지 못했습니다. ({getattr(e, "reason", e)})' + _tls_hint(e)) from None
    problem = ''
    if info.get('size') and n != info['size']:
        problem = f'파일 크기가 다릅니다 ({n} / {info["size"]} bytes)'
    elif h.hexdigest() != info['sha256'].lower():
        problem = 'SHA256이 다릅니다 (파일 손상 또는 변조)'
    else:
        with open(part, 'rb') as f:
            if f.read(2) != b'MZ':
                problem = 'Windows 실행 파일이 아닙니다'
    if problem:
        try:
            part.unlink()
        except OSError:
            pass
        raise UpdateError('받은 파일을 쓸 수 없습니다: ' + problem)
    os.replace(part, dest)
    return dest


# ---------------------------------------------------------------- swap the exe
def clean_env():
    """Environment for starting another frozen exe as an independent program: drop PyInstaller onefile's internal
    variables, or the child may treat itself as our sub-process and use our (soon deleted) temp folder."""
    env = {k: v for k, v in os.environ.items() if not (k.startswith('_PYI_') or k in ('_MEIPASS2', '_PYI_SPLASH_IPC'))}
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'      # PyInstaller >= 6.9: start fresh
    return env


def start_finish(new_exe, cur_exe, pid=None, popen=subprocess.Popen):
    """Old program: start the downloaded exe in finish mode; the caller then quits."""
    flags = 0
    if os.name == 'nt':
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    return popen([str(new_exe), '--finish-update', str(cur_exe), str(pid or os.getpid())], close_fds=True, creationflags=flags,
                 cwd=str(pathlib.Path(cur_exe).parent), env=clean_env())


def _pid_alive(pid):
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k.OpenProcess(0x00100000, False, int(pid))    # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102   # WAIT_TIMEOUT -> still running
        finally:
            k.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def finish_update(argv, me=None, alive=_pid_alive, popen=subprocess.Popen, sleep=time.sleep, wait_s=60, log=None):
    """New exe started with --finish-update <old exe> <pid>: wait, copy myself over the old exe, start it. -> (ok, message)."""
    import shutil
    i = argv.index('--finish-update')
    cur = pathlib.Path(argv[i + 1])
    pid = argv[i + 2] if len(argv) > i + 2 else None
    me = pathlib.Path(os.path.abspath(me or sys.executable))
    t = 0.0
    while pid and alive(pid) and t < wait_s:
        sleep(.3)
        t += .3
    sleep(.5)                                   # let Windows release the file
    bak = cur.with_name(cur.name + '.bak')
    tmp = cur.with_name(cur.name + '.new')
    bak_ok = not cur.exists()
    err = None
    for _ in range(40):                         # anti-virus scans can hold the file for a few seconds
        try:
            if not bak_ok:                      # back up the good old exe ONCE (never a half-written one)
                shutil.copy2(cur, bak)
                bak_ok = True
            shutil.copy2(me, tmp)               # full copy first, then one atomic replace
            os.replace(tmp, cur)
            err = None
            break
        except OSError as e:
            err = e
            try:
                tmp.unlink()
            except OSError:
                pass
            sleep(.5)
    if err is not None:
        msg = f'기존 파일을 새 버전으로 바꾸지 못했습니다: {err}\n새 버전을 이 위치에서 실행합니다: {me}'
        if log:
            log(msg)
        popen([str(me)], close_fds=True, cwd=str(me.parent), env=clean_env())
        return False, msg
    try:
        popen([str(cur)], close_fds=True, cwd=str(cur.parent), env=clean_env())
    except OSError as e:
        return False, f'업데이트는 끝났지만 다시 켜지 못했습니다. 백신이 막았을 수 있습니다: {e}\n이 파일을 직접 실행하세요: {cur}'
    return True, f'{cur.name} 업데이트 완료'


def cleanup_leftover(exe=None, tries=20, sleep=time.sleep):
    """Restarted program: delete the _update.exe it was copied from (it may still be exiting)."""
    exe = exe or exe_path()
    if not exe:
        return False
    left = pathlib.Path(exe).parent / UPDATE_NAME
    if os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(exe)):
        return False
    for _ in range(tries):
        try:
            if left.exists():
                left.unlink()
            return True
        except OSError:
            sleep(.5)
    return False
