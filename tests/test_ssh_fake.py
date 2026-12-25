"""lite_core.Ssh against a fake paramiko: host-key trust, key change, auth errors, status JSON, install steps."""
import io, json, os, pathlib, sys, tempfile, types
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['LOCALAPPDATA'] = tempfile.mkdtemp()

SERVER = dict(hostkey=b'KEY-A', password='pw', key_ok=True, commands=[], status={'ok': True, 'service_revision': 380, 'pm2': {}}, puts=[])


class Key:
    def __init__(self, raw): self.raw = raw
    def asbytes(self): return self.raw
    def get_name(self): return 'ssh-ed25519'
    def values(self): return [self]
    def __eq__(self, o): return isinstance(o, Key) and o.raw == self.raw


class HostKeys(dict):
    def __init__(self, filename=None):
        super().__init__()
        if filename and pathlib.Path(filename).exists():   # known_hosts text: "host type key"
            for ln in pathlib.Path(filename).read_text().splitlines():
                if ln.split():
                    h, t, v = ln.split()
                    self[h] = Key(v.encode())
    def add(self, h, t, k): self[h] = k
    def save(self, filename): pathlib.Path(filename).write_text(''.join(f'{h} ssh-ed25519 {k.raw.decode()}\n' for h, k in self.items()))


class BadHostKeyException(Exception):
    def __init__(self, h, key, expected): super().__init__('bad key'); self.key, self.expected_key = key, expected
class AuthenticationException(Exception): pass
class BadAuthenticationType(AuthenticationException): pass
class MissingHostKeyPolicy: pass
class Ed25519Key:
    @staticmethod
    def from_private_key_file(p): return 'PKEY'


class Chan:
    def __init__(self, data, code): self.data, self.code, self.sent = data, code, False
    def recv_ready(self): return not self.sent
    def recv(self, n): self.sent = True; return self.data
    def recv_stderr_ready(self): return False
    def exit_status_ready(self): return True
    def recv_exit_status(self): return self.code
    def shutdown_write(self): pass
    def close(self): pass


class Out(io.BytesIO):
    def __init__(self, data, code=0): super().__init__(data); self.channel = Chan(data, code)


class Stdin:
    def write(self, s): SERVER['stdin'] = s
    def flush(self): pass


class Sftp:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def putfo(self, fo, dst):
        data = fo.read(); assert data and b'\r\n' not in data, dst; SERVER['puts'].append(dst)


class Transport:
    def open_session(self, timeout=None):
        if SERVER.pop('half_dead', None): raise EOFError()
        return Chan(b'', 0)
    def set_keepalive(self, s): SERVER['keepalive'] = s
    def getpeername(self): return SERVER.get('peer', ('192.168.0.82', 22))
    def is_active(self): return True


class SSHClient:
    def __init__(self): self.keys = HostKeys(); self.policy = None; self.up = False
    def load_host_keys(self, f): self.keys = HostKeys(f)
    def get_host_keys(self): return self.keys
    def save_host_keys(self, f): self.keys.save(f)
    def set_missing_host_key_policy(self, p): self.policy = p
    def connect(self, host, **kw):
        if SERVER.get('auth_error'): raise SERVER['auth_error']
        k = Key(SERVER['hostkey'])
        if host not in self.keys:
            self.policy.missing_host_key(self, host, k)
        elif self.keys[host] != k:
            raise BadHostKeyException(host, k, self.keys[host])
        if 'password' in kw and kw['password'] != SERVER['password']: raise AuthenticationException()
        if 'pkey' in kw and not SERVER['key_ok']: raise AuthenticationException()
        self.up = True
    def get_transport(self): return Transport() if self.up else None
    def close(self): self.up = False
    def open_sftp(self): return Sftp()
    def exec_command(self, cmd, timeout=None):
        SERVER['commands'].append(cmd)
        if cmd.startswith('sudo -n') and SERVER.get('sudo_n'):
            return Stdin(), Out(json.dumps(SERVER['status']).encode()), Out(b'')
        if cmd == 'status' and SERVER.get('stderr'):
            return Stdin(), Out(b''), Out(SERVER['stderr'])
        if cmd in ('status', 'enter', 'restore'):
            if SERVER.get('drop') and SERVER['drop'] > 0:
                SERVER['drop'] -= 1; raise EOFError('connection dropped')
            return Stdin(), Out(json.dumps(SERVER['status']).encode()), Out(b'')
        if 'sshd -T' in cmd:
            return Stdin(), Out(SERVER['diag']), Out(b'')
        if cmd.startswith('mktemp'):
            return Stdin(), Out(b'/tmp/dsmc-lite-install.AbCd1234'), Out(b'')
        return Stdin(), Out(b''), Out(b'')


sys.modules['paramiko'] = types.SimpleNamespace(SSHClient=SSHClient, HostKeys=HostKeys, BadHostKeyException=BadHostKeyException,
                                                AuthenticationException=AuthenticationException, BadAuthenticationType=BadAuthenticationType, MissingHostKeyPolicy=MissingHostKeyPolicy, Ed25519Key=Ed25519Key)
import lite_core as core

ok = 0
def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)

asked = []
def trust(answer):
    def f(host, kind, new, old):
        asked.append((kind, new, old)); return answer
    return f

# no key yet -> clear message
try:
    core.Ssh('192.168.0.82', trust(True)).service('status'); msg = ''
except RuntimeError as e:
    msg = str(e)
check('no service key -> install hint', '설치' in msg)

# install: new host prompt, password auth, files sent, sudo with password on stdin, status verified
progress = []
s = core.Ssh('192.168.0.82', trust(True))
res = s.install('pw', lambda pct, m: progress.append(pct))
check('new host asked once with SHA256 fingerprint', asked[-1][0] == 'new' and asked[-1][1].startswith('SHA256:'))
check('all Pi files + public key uploaded', len(SERVER['puts']) == len(core.PI_FILES) + 1)
check('sudo install uses stdin password', any(c.startswith('sudo -S') for c in SERVER['commands']) and SERVER['stdin'] == 'pw\n')
check('temp folder removed', any(c.startswith('rm -rf -- /tmp/dsmc-lite-install') for c in SERVER['commands']))
check('status after install ok, progress reaches 100', res['ok'] and progress[-1] == 100)
key, pub = core.key_paths()
check('ed25519 key generated in OpenSSH format', pub.read_text().startswith('ssh-ed25519 ') and b'OPENSSH PRIVATE KEY' in key.read_bytes())

# known host persisted -> no second prompt
n = len(asked)
core.Ssh('192.168.0.82', trust(True)).service('status')
check('known host: no prompt on reconnect', len(asked) == n)

# host key changed: reject -> cancelled ; accept -> replaced and works
SERVER['hostkey'] = b'KEY-B'
try:
    core.Ssh('192.168.0.82', trust(False)).service('status'); cancelled = False
except core.UserCancelled:
    cancelled = True
check('changed key rejected -> cancelled', cancelled and asked[-1][0] == 'changed' and asked[-1][2] is not None)
r = core.Ssh('192.168.0.82', trust(True)).service('status')
check('changed key approved -> replaced, status ok', r['ok'])

# wrong password / key not installed
try:
    core.Ssh('192.168.0.82', trust(True)).install('nope', lambda *a: None); m2 = ''
except RuntimeError as e:
    m2 = str(e)
check('wrong password message', '비밀번호' in m2 and 'nope' not in m2)
SERVER['key_ok'] = False
try:
    core.Ssh('192.168.0.82', trust(True)).service('status'); m3 = ''
except RuntimeError as e:
    m3 = str(e)
check('key not authorized -> install hint', '설치' in m3)

# install finished but the Pi refuses the key: the message names the reason instead of "not installed yet"
def install_error(diag):
    SERVER['diag'] = diag
    try:
        core.Ssh('192.168.0.82', trust(True)).install('pw', lambda *a: None)
    except RuntimeError as e:
        return str(e)
    return ''
m5 = install_error(b'Authentication refused: bad ownership or modes for directory /home/pi\nsecret pw here')
check('refused after install: folder permission named', '폴더 권한' in m5 and '/home/pi' in m5 and '아직 없습니다' not in m5)
check('refused after install: still an install-needed error, password hidden', '서비스 키' in m5 and '비밀번호' not in m5 and 'pw' not in m5)
check('refused after install: sshd setting named', 'PubkeyAuthentication no' in install_error(b'pubkeyauthentication no\nauthorizedkeysfile .ssh/authorized_keys'))
check('refused after install: other key file named', '/etc/ssh/keys' in install_error(b'pubkeyauthentication yes\nauthorizedkeysfile /etc/ssh/keys/%u'))
check('refused after install: unknown reason says so', '찾지 못했습니다' in install_error(b'pubkeyauthentication yes\nauthorizedkeysfile .ssh/authorized_keys'))
check('refused after install: AuthenticationMethods named', 'publickey,password' in install_error(b'authenticationmethods publickey,password'))
check('AuthenticationMethods any is not a reason', '찾지 못했습니다' in install_error(b'authenticationmethods any'))

# the Pi refuses the key but the password works: this connection goes on with the password
SERVER['sudo_n'] = True; SERVER['diag'] = b'pubkeyauthentication no'
s = core.Ssh('192.168.0.82', trust(True))
res = s.install('pw', lambda *a: None)
check('key refused: install succeeds over the password, reason kept', res['ok'] and 'PubkeyAuthentication no' in res['key_note'] and 'pw' not in res['key_note'])
try:
    s.install('typo', lambda *a: None); m7 = ''
except RuntimeError as e:
    m7 = str(e)
check('key refused, reinstall with a typo: says password, working login kept', '비밀번호 인증 실패' in m7 and s.password == 'pw')
s.close(); s.service('enter')
check('key refused: later actions use the same fixed sudo command, also after a reconnect', SERVER['commands'][-1] == 'sudo -n /usr/local/sbin/dsmc-service-control enter')
SERVER['password'] = 'other'; s.close()
try:
    s.service('status'); m6 = ''
except core.KeyRejected as e:
    m6 = str(e)
check('another Pi behind the same address -> install needed, old password forgotten', '설치' in m6 and s.password is None)
SERVER['password'] = 'pw'; SERVER['sudo_n'] = False
SERVER['key_ok'] = True

def status_error(password=None):
    try:
        x = core.Ssh('192.168.0.82', trust(True))
        x.install(password, lambda *a: None) if password else x.service('status')
    except RuntimeError as e:
        return e
for text in ('Authentication timeout.', 'Authentication failed: transport shut down or saw EOF'):
    SERVER['auth_error'] = AuthenticationException(text)
    e1, e2 = status_error(), status_error('pw')
    check('dropped during login is a connection error, not a bad key / password: ' + text, not isinstance(e1, core.KeyRejected) and '연결하지 못했습니다' in core.ko_error(e1) and '비밀번호' not in str(e2))
SERVER['auth_error'] = BadAuthenticationType('Bad authentication type')
check('Pi without password login says so', 'PasswordAuthentication' in str(status_error('pw')))
SERVER['auth_error'] = None
SERVER['stderr'] = b'sudo: /usr/local/sbin/dsmc-service-control: command not found'
check('Pi program missing -> install needed', isinstance(status_error(), core.KeyRejected))
SERVER['stderr'] = b''
check('idle connection is kept alive (a pulled cable is noticed)', SERVER['keepalive'] > 0)
s = core.Ssh('192.168.0.82', trust(True)); s.service('status'); SERVER['half_dead'] = True; n0 = SERVER['commands'].count('enter')
check('dead connection found before sending: enter goes out once on a new one', s.service('enter')['ok'] and SERVER['commands'].count('enter') == n0 + 1)
SERVER['peer'] = ('fe80::7', 22, 0, 12)
s = core.Ssh('dsmcMP2.local', trust(True)); s.service('status')
check('name connected over IPv6 link-local: peer keeps its scope', s.peer == 'fe80::7%12')
SERVER.pop('peer')
SERVER['drop'] = 1; n0 = SERVER['commands'].count('status')
r = core.Ssh('192.168.0.82', trust(True)).service('status')
check('status retried once after a dropped connection', r['ok'] and SERVER['commands'].count('status') == n0 + 2)
SERVER['drop'] = 1; n0 = SERVER['commands'].count('enter')
try:
    core.Ssh('192.168.0.82', trust(True)).service('enter'); m4 = ''
except RuntimeError as e:
    m4 = str(e)
check('enter NOT re-sent after drop, asks to re-check status', SERVER['commands'].count('enter') == n0 + 1 and '상태' in m4)
priv = key.read_bytes(); pub.unlink()
core.ensure_key()
check('missing .pub regenerated without touching private key', key.read_bytes() == priv and pub.read_text().startswith('ssh-ed25519 '))
good = pub.read_text(); pub.write_text('ssh-ed25519 AAAAother M3SEN-DSMC-service\n')
core.ensure_key()
check('.pub of another key replaced by the matching one', key.read_bytes() == priv and pub.read_text() == good)
known = core.app_dir() / 'known_hosts'
known.write_text(known.read_text() + '10.0.0.9 ssh-ed25519 OTHER\n')
SERVER['hostkey'] = b'KEY-C'
core.Ssh('192.168.0.82', trust(True)).service('status')
check('key replacement keeps other hosts', '10.0.0.9' in known.read_text() and 'KEY-C' in known.read_text() and '192.168.0.82 ssh-ed25519 KEY-B' not in known.read_text())
key.write_bytes(b'')
core.ensure_key()
check('damaged key file set aside and made again', key.read_bytes().startswith(b'-----BEGIN OPENSSH') and pathlib.Path(str(key) + '.bad').exists())
try:
    core.check_ip('192.168.0.300'); badip = False
except ValueError:
    badip = True
check('invalid IP raises', badip)
print(f'\nALL {ok} PASS')
