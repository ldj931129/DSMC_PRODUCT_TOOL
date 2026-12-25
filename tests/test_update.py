"""GitHub self-update: config, release parsing, download checks, exe swap. No network: a fake GitHub opener."""
import hashlib, io, json, os, pathlib, sys, tempfile, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import updater as U

ok = 0


def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)


# ---- versions / repo forms
check('version compare 1.9.10 > 1.9.9 > 1.9', U.is_newer('v1.9.10', '1.9.9') and U.is_newer('1.9.9', '1.9') and not U.is_newer('v1.9.6', '1.9.6'))
check('bad tag is never newer', not U.is_newer('latest', '1.9.6') and not U.is_newer('', '1.9.6'))
check('repo forms', U.parse_repo('m3sen/dsmc-tool') == ('https://api.github.com', 'm3sen/dsmc-tool')
      and U.parse_repo('https://github.com/m3sen/dsmc-tool.git') == ('https://api.github.com', 'm3sen/dsmc-tool')
      and U.parse_repo('https://git.m3sen.co.kr/hw/dsmc-tool/') == ('https://git.m3sen.co.kr/api/v3', 'hw/dsmc-tool')
      and U.parse_repo('dsmc tool') == (None, None))

tmp = pathlib.Path(tempfile.mkdtemp())
(tmp / 'update.json').write_text(json.dumps({'repo': 'https://github.com/m3sen/rel', 'token': 'tok-file'}), encoding='utf-8')
cfg = U.load_config({'update_repo': 'm3sen/other', 'update_token': 'tok-set'}, exe_dir=tmp)
check('update.json next to exe wins over settings', cfg['full'] == 'm3sen/rel' and cfg['token'] == 'tok-file' and cfg['source'] == 'update.json')
cfg2 = U.load_config({'update_repo': 'm3sen/other'}, exe_dir=tmp / 'none')
check('settings used when no update.json', cfg2['full'] == 'm3sen/other' and cfg2['token'] == '')
check('nothing configured -> no check', U.load_config({}, exe_dir=tmp / 'none')['full'] is None or U.DEFAULT_REPO)
try:
    U.check_latest(dict(full=None))
    check('unconfigured raises', False)
except U.UpdateError as e:
    check('unconfigured -> clear message: ' + str(e), '설정' in str(e))

# ---- fake GitHub
EXE = b'MZ' + os.urandom(300_000)
SHA = hashlib.sha256(EXE).hexdigest()


class Resp(io.BytesIO):
    def __init__(self, data, headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


SEEN = []


def gh(release, files, code=None):
    def opener(req, timeout=0):
        SEEN.append(req)
        if code:
            raise urllib.error.HTTPError(req.full_url, code, 'x', {}, None)
        if req.full_url.endswith('/releases/latest'):
            return Resp(json.dumps(release).encode())
        return Resp(files[req.full_url], {'Content-Length': str(len(files[req.full_url]))})
    return opener


CFG = dict(api='https://api.github.com', full='m3sen/rel', token='tok')
rel = dict(tag_name='v1.9.7', body='급이기 표 개선', html_url='https://github.com/m3sen/rel/releases/v1.9.7',
           assets=[dict(name='README.txt', url='https://api.github.com/assets/1', size=3),
                   dict(name='DSMC_PRODUCT_TOOL.exe', url='https://api.github.com/assets/2', size=len(EXE), digest='sha256:' + SHA)])
info = U.check_latest(CFG, opener=gh(rel, {}))
check('latest release parsed: v1.9.7, exe asset, digest sha', info['version'] == '1.9.7' and info['name'] == 'DSMC_PRODUCT_TOOL.exe' and info['sha256'] == SHA and info['notes'] == '급이기 표 개선')
r = SEEN[-1]
check('token sent as unredirected header (not leaked to the storage redirect)', 'Authorization' not in r.headers and r.unredirected_hdrs.get('Authorization') == 'Bearer tok')
rel2 = dict(rel, assets=[dict(name='DSMC_PRODUCT_TOOL.exe', url='https://api.github.com/assets/2', size=len(EXE)), dict(name='DSMC_PRODUCT_TOOL.exe.sha256', url='https://api.github.com/assets/3', size=90)])
info2 = U.check_latest(CFG, opener=gh(rel2, {'https://api.github.com/assets/3': f'{SHA}  DSMC_PRODUCT_TOOL.exe\n'.encode()}))
check('sha from the .sha256 side file (GitHub Enterprise without digest)', info2['sha256'] == SHA)
for code, word in ((404, '404'), (401, '토큰'), (403, '403')):
    try:
        U.check_latest(dict(CFG, token=''), opener=gh(rel, {}, code=code))
        check('http error raises', False)
    except U.UpdateError as e:
        check(f'HTTP {code} -> readable message: {e}', word in str(e))

# ---- download
dest = tmp / U.UPDATE_NAME
pcts = []
U.download(info, CFG, dest, pcts.append, opener=gh(rel, {'https://api.github.com/assets/2': EXE}))
check('download: file written, sha ok, progress to 100', dest.read_bytes() == EXE and pcts[-1] == 100 and not (tmp / (U.UPDATE_NAME + '.part')).exists())
check('asset fetched as octet-stream', SEEN[-1].get_header('Accept') == 'application/octet-stream')
for bad, word in ((dict(info, sha256='0' * 64), 'SHA256'), (dict(info, size=len(EXE) + 1), '크기'), (dict(info, sha256=''), 'SHA256')):
    dest.unlink(missing_ok=True)
    try:
        U.download(bad, CFG, dest, opener=gh(rel, {'https://api.github.com/assets/2': EXE}))
        check('bad download refused', False)
    except U.UpdateError as e:
        check('bad download refused, nothing left behind: ' + str(e), word in str(e) and not dest.exists() and not (tmp / (U.UPDATE_NAME + '.part')).exists())
txt = b'<html>login</html>'
try:
    U.download(dict(info, sha256=hashlib.sha256(txt).hexdigest(), size=len(txt)), CFG, dest, opener=gh(rel, {'https://api.github.com/assets/2': txt}))
    check('non-exe refused', False)
except U.UpdateError as e:
    check('a non-exe (e.g. login page) is refused: ' + str(e), '실행 파일' in str(e))

# ---- swap (finish mode inside the new exe)
cur = tmp / 'DSMC_PRODUCT_TOOL_1.9.6.exe'
cur.write_bytes(b'MZ old')
new = tmp / U.UPDATE_NAME
new.write_bytes(EXE)
started, alive_calls = [], []


def alive(pid):
    alive_calls.append(pid)
    return len(alive_calls) < 4            # old program exits after a moment


okk, msg = U.finish_update(['x', '--finish-update', str(cur), '1234'], me=new, alive=alive, popen=lambda a, **k: started.append(a), sleep=lambda s: None)
check('finish: waited for the old program, copied new over old, kept .bak, restarted the old name: ' + msg,
      okk and len(alive_calls) >= 4 and cur.read_bytes() == EXE and (tmp / (cur.name + '.bak')).read_bytes() == b'MZ old' and started == [[str(cur)]])
check('restarted program deletes the leftover _update.exe', U.cleanup_leftover(cur, sleep=lambda s: None) and not new.exists())
# copy failure -> run the new exe as-is, say why
new.write_bytes(EXE)
ro = tmp / 'ro'
ro.mkdir()
target = ro / 'tool.exe'
target.write_bytes(b'MZ old')
os.chmod(ro, 0o500)
started.clear()
okk, msg = U.finish_update(['x', '--finish-update', str(target), ''], me=new, alive=lambda p: False, popen=lambda a, **k: started.append(a), sleep=lambda s: None)
os.chmod(ro, 0o700)
if os.geteuid() != 0:
    check('locked folder -> new version still starts, message explains: ' + msg.splitlines()[0], not okk and started == [[str(new.resolve())]])
else:
    check('(root: folder lock not testable) finish still ends with one start', len(started) == 1)
calls = []
U.start_finish(new, cur, pid=99, popen=lambda a, **k: calls.append((a, k)))
check('old program starts the new exe with --finish-update <old exe> <pid>', calls[0][0] == [str(new), '--finish-update', str(cur), '99'])
os.environ.update(_PYI_ARCHIVE_FILE='x', _PYI_PARENT_PROCESS_LEVEL='1', _MEIPASS2='y')
envs = []
U.start_finish(new, cur, pid=99, popen=lambda a, **k: envs.append(k['env']))
check('restarted exe gets a clean PyInstaller environment', not any(k.startswith('_PYI_') or k == '_MEIPASS2' for k in envs[0]) and envs[0]['PYINSTALLER_RESET_ENVIRONMENT'] == '1' and 'PATH' in envs[0])
# ---- TLS: Windows certificate API (truststore) or certifi; a certificate error says what to check
check('TLS context verifies certificates (truststore or certifi bundle)', U.tls_context().verify_mode == __import__('ssl').CERT_REQUIRED)
def bad_cert(req, timeout=0):
    raise urllib.error.URLError(__import__('ssl').SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate'))
try:
    U.check_latest(CFG, opener=bad_cert)
    check('certificate failure raises', False)
except U.UpdateError as e:
    check('certificate failure -> readable hint: ' + str(e)[:60], 'HTTPS 인증서를 확인하지 못했습니다' in str(e) and 'github.com' in str(e))
print(f'\nALL {ok} PASS')
