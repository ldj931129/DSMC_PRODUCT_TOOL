"""DSMC PRODUCT TOOL core (PC side). No UI code here so it can be tested headless.

- Ssh: paramiko only (no Windows OpenSSH needed). Host keys kept in the app folder,
  new / changed keys need explicit user approval through ask_trust().
- Bench: HTTP client for the Pi bench server (dsmc_web.py, port 8080, token header).
- decode_state(): turns raw coils / registers into display values for PCB V1.8.
"""
import base64, concurrent.futures, hashlib, http.client, io, ipaddress, json, os, pathlib, re, shlex, socket, subprocess, sys, threading, time, urllib.error, urllib.request

APP_NAME = 'DSMC PRODUCT TOOL'
APP_VERSION = '1.9.15'
REVISION = 389                       # Pi server revision this PC tool expects
BOARDS = ('1.3', '1.8')
CAN_PROTOCOL = 'deepfeed-app-version-v1'
PI_USER = 'pi'
HTTP_PORT = 8080
PI_FILES = ('dsmc_web.py', 'dsmc_can.py', 'dsmc_test.py', 'motor_control.py', 'token_store.py', 'sd_clone.py', 'env_sensor.py',
            'service_control.py', 'service_entry.py', 'dsmc-bench.service', 'dsmc-service-ssh',
            'dsmc-service-control', 'install_pi.sh')


class UserCancelled(RuntimeError):
    pass


class KeyRejected(RuntimeError):
    """The Pi answered but refused this PC's service key."""


# Read-only: why did sshd refuse the key right after the install? (runs as root on the Pi)
KEY_DIAG = """getent passwd pi
ls -ld ~pi ~pi/.ssh ~pi/.ssh/authorized_keys
/usr/sbin/sshd -T -C user=pi,host=localhost,addr=127.0.0.1 | grep -Ei '^(pubkeyauthentication|authorizedkeysfile|authenticationmethods) '
journalctl -t sshd -t sshd-session --since -60s -n 8 --no-pager -o cat"""


def key_reject_reason(diag):
    """KEY_DIAG output -> one Korean line for the operator."""
    m = re.search(r'Authentication refused: (.+)', diag)
    if m:
        return 'Pi의 폴더 권한 때문에 거절됨 (' + m[1].strip() + ')'
    if re.search(r'^pubkeyauthentication no', diag, re.M | re.I):
        return 'Pi의 SSH 설정이 키 접속을 막음 (PubkeyAuthentication no)'
    m = re.search(r'^authorizedkeysfile (.+)', diag, re.M | re.I)
    if m and '.ssh/authorized_keys' not in m[1]:
        return 'Pi의 SSH가 다른 키 파일을 봄 (AuthorizedKeysFile ' + m[1].strip() + ')'
    m = re.search(r'^authenticationmethods (?!any)(.+)', diag, re.M | re.I)
    if m:
        return 'Pi의 SSH 설정이 접속 방법을 제한함 (AuthenticationMethods ' + m[1].strip() + ')'
    return '원인을 찾지 못했습니다. 아래 기록을 개발자에게 보내 주세요'


def app_dir():
    base = pathlib.Path(os.environ.get('LOCALAPPDATA') or pathlib.Path.home())
    d = base / 'M3SEN' / 'DSMC_Lite'
    d.mkdir(parents=True, exist_ok=True)
    return d


def payload_dir():
    if getattr(sys, 'frozen', False):
        return pathlib.Path(sys._MEIPASS) / 'pi'
    return pathlib.Path(__file__).resolve().parent / 'pi'


HOST_RE = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*$')


def check_ip(host):
    """IPv4, IPv6 (link-local with %scope, for 1:1 cable without DHCP) or a host name such as dsmcMP2.local."""
    h = str(host).strip().strip('[]')
    if '%' in h and not re.fullmatch(r'[0-9A-Fa-f:]+%[0-9A-Za-z_.-]+', h):
        raise ValueError('invalid IPv6 scope')
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        if HOST_RE.match(h) and not h.replace('.', '').isdigit():
            return h
        raise ValueError('invalid host')


def is_ipv4(h):
    try:
        ipaddress.IPv4Address(h)
        return True
    except ValueError:
        return False


def load_settings():
    try:
        s = json.loads((app_dir() / 'settings.json').read_text(encoding='utf-8'))
        return s if isinstance(s, dict) else {}
    except Exception:
        return {}


def seq_next(today=None, key='seq'):
    """Next inspection number of the day (1, 2, 3 ...), kept in the settings so it survives a restart."""
    import datetime
    today = today or datetime.date.today().strftime('%Y%m%d')
    q = load_settings().get(key) or {}
    return (int(q.get('n', 0)) if q.get('date') == today else 0) + 1


def seq_commit(n, today=None, key='seq'):
    import datetime
    today = today or datetime.date.today().strftime('%Y%m%d')
    q = load_settings().get(key) or {}
    if q.get('date') != today or int(q.get('n', 0)) < n:
        save_settings(**{key: dict(date=today, n=int(n))})


def save_settings(**kw):
    s = load_settings()
    s.update(kw)
    try:                                # 임시 파일에 다 쓴 뒤 바꿔치기: 저장 중 전원이 나가도 기존 설정이 남는다
        f = app_dir() / 'settings.json'
        tmp = f.with_suffix('.tmp')
        tmp.write_text(json.dumps(s, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, f)
    except OSError:
        pass


def fingerprint(key):
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')


def key_paths():
    """Reuse the V3.x service key if this PC already has one, otherwise use our own."""
    legacy = pathlib.Path(os.environ.get('LOCALAPPDATA') or pathlib.Path.home()) / 'M3SEN' / 'DSMC' / 'service_ed25519'
    if legacy.is_file() and pathlib.Path(str(legacy) + '.pub').is_file():
        return legacy, pathlib.Path(str(legacy) + '.pub')
    key = app_dir() / 'service_ed25519'
    return key, pathlib.Path(str(key) + '.pub')


def ensure_key():
    key, pub = key_paths()
    from cryptography.hazmat.primitives import serialization as S
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if key.is_file():   # never overwrite a private key that may already be authorised on boards
        try:
            k = S.load_ssh_private_key(key.read_bytes(), password=None)
        except (ValueError, TypeError):     # 저장 중 전원이 나가 깨진 파일: 옆으로 치우고 새로 만든다
            os.replace(key, str(key) + '.bad')
            return ensure_key()
        blob = k.public_key().public_bytes(S.Encoding.OpenSSH, S.PublicFormat.OpenSSH)
        # a .pub that belongs to another key would install fine and then be refused forever
        if not pub.is_file() or pub.read_bytes().split()[:2] != blob.split():
            pub.write_bytes(blob + b' M3SEN-DSMC-service\n')
        return key, pub
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(S.Encoding.PEM, S.PrivateFormat.OpenSSH, S.NoEncryption())
    line = k.public_key().public_bytes(S.Encoding.OpenSSH, S.PublicFormat.OpenSSH) + b' M3SEN-DSMC-service\n'
    fd = os.open(str(key), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(priv)
    pub.write_bytes(line)
    return key, pub


class Ssh:
    """One persistent key-auth connection for status / enter / restore (forced command on the Pi)."""

    def __init__(self, host, ask_trust):
        self.host = check_ip(host)
        self.ask_trust = ask_trust          # ask_trust(host, kind 'new'|'changed', new_fp, old_fp) -> bool
        self.client = None
        self.peer = ''                      # 실제로 접속된 주소 (이름으로 접속했을 때 검사 서버 주소를 고르는 데 씀)
        self.password = None                # Pi가 서비스 키를 거절할 때만 씀. 메모리에만 두고 저장하지 않는다
        self.auto_trusted = False

    # ---- connection ----
    def _new_client(self):
        import paramiko
        known = app_dir() / 'known_hosts'
        c = paramiko.SSHClient()
        if known.exists():
            try:
                c.load_host_keys(str(known))
            except OSError:
                pass
            except Exception:               # 깨진 줄 하나 때문에 모든 Pi 접속이 막히지 않게 치운다. 장비 승인은 다시 묻는다
                try:
                    os.replace(known, str(known) + '.bad')
                except OSError:
                    pass
        outer = self

        class Policy(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, client, hostname, key):
                hk = client.get_host_keys()
                approved = {k.asbytes() for h in hk.keys() for k in hk[h].values()}
                if key.asbytes() in approved:         # same SD image on another IP: this exact key was approved before
                    outer.auto_trusted = True
                elif not outer.ask_trust(outer.host, 'new', fingerprint(key), None):
                    raise UserCancelled('호스트 키를 승인하지 않아 연결을 중단했습니다.')
                client.get_host_keys().add(hostname, key.get_name(), key)
                try:
                    client.save_host_keys(str(known))
                except OSError:                       # 저장만 못 했을 뿐 승인은 받았다
                    pass

        c.set_missing_host_key_policy(Policy())
        return c

    def _replace_host_key(self, hostname, key):
        import paramiko
        known = app_dir() / 'known_hosts'
        names = {hostname, '[%s]:22' % hostname}
        if known.exists():   # drop every entry (all key types) for this host, keep everything else
            keep = [ln for ln in known.read_text(encoding='utf-8', errors='replace').splitlines()
                    if not (ln.split() and names & set(ln.split()[0].split(',')))]
            known.write_text(''.join(ln + '\n' for ln in keep), encoding='utf-8')
        hk = paramiko.HostKeys(str(known)) if known.exists() else paramiko.HostKeys()
        hk.add(hostname, key.get_name(), key)
        hk.save(str(known))

    def connect(self, password=None):
        import paramiko
        kw = dict(username=PI_USER, look_for_keys=False, allow_agent=False, timeout=8, banner_timeout=15, auth_timeout=15)
        if password is None:
            key, _ = key_paths()
            if not key.is_file():
                raise RuntimeError('이 PC에 서비스 키가 없습니다. [설치 / 업데이트]를 먼저 누르세요.')
            try:
                kw['pkey'] = paramiko.Ed25519Key.from_private_key_file(str(key))
            except Exception:
                raise KeyRejected('이 PC의 서비스 키 파일을 읽지 못했습니다. [설치 / 업데이트]를 누르세요.') from None
        else:
            kw['password'] = password
        replaced = False
        while True:
            c = self._new_client()
            try:
                c.connect(self.host, **kw)
                t = c.get_transport()
                t.set_keepalive(5)            # LAN 선이 빠진 연결을 계속 살아 있다고 믿지 않게
                a = t.getpeername()
                self.peer = a[0] + (f'%{a[3]}' if ':' in a[0] and '%' not in a[0] and len(a) > 3 and a[3] else '')
                return c
            except paramiko.BadHostKeyException as e:
                c.close()
                if replaced:
                    raise RuntimeError('호스트 키가 다시 불일치합니다. 장비를 확인하세요.') from None
                if not self.ask_trust(self.host, 'changed', fingerprint(e.key), fingerprint(e.expected_key)):
                    raise UserCancelled('변경된 호스트 키를 승인하지 않아 연결을 중단했습니다.') from None
                self._replace_host_key(self.host, e.key)
                replaced = True
            except paramiko.AuthenticationException as e:
                c.close()
                if re.search('timeout|transport|EOF', str(e)):      # 인증 도중 끊긴 것이지 키나 비밀번호가 틀린 것은 아니다
                    raise RuntimeError(f'SSH 연결 실패 ({self.host}:22): {type(e).__name__} {e}') from None
                if password is None:
                    raise KeyRejected('서비스 키 인증 실패: 이 Pi에 검사 프로그램이 아직 없습니다. [설치 / 업데이트]를 누르세요.') from None
                if isinstance(e, paramiko.BadAuthenticationType):
                    raise RuntimeError('Pi의 SSH 설정이 비밀번호 접속을 막아 설치할 수 없습니다. Pi에서 PasswordAuthentication을 yes로 바꾸세요.') from None
                if self.password is not None:       # 비밀번호로 쓰던 연결: 그사이 다른 Pi로 바뀌었다
                    self.password = None
                    raise KeyRejected('서비스 키 인증 실패: 이 Pi에 검사 프로그램이 아직 없습니다. [설치 / 업데이트]를 누르세요.') from None
                raise RuntimeError('Pi 비밀번호 인증 실패') from None
            except UserCancelled:
                c.close()
                raise
            except Exception as e:
                c.close()
                msg = str(e) if password is None else str(e).replace(password, '***')
                raise RuntimeError(f'SSH 연결 실패 ({self.host}:22): {type(e).__name__} {msg}') from None

    def close(self):
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
        self.client = None

    def _alive(self):
        """쓰던 연결이 정말 살아 있는지 물어본다. 선이 빠졌으면 명령을 보내기 전에 알아야 새로 연결할 수 있다."""
        t = self.client.get_transport() if self.client else None
        try:
            t.open_session(timeout=5).close()
            return True
        except Exception:
            return False

    # ---- forced-command service actions ----
    def service(self, action, timeout=None):
        timeout = timeout or (60 if action == 'status' or action.startswith('clone-') else 240)
        if action not in ('status', 'enter', 'enter-1.3', 'enter-1.8', 'restore', 'clone-scan', 'clone-status', 'clone-cancel') \
                and not re.fullmatch(r'clone-start-sd[a-d]', action):
            raise ValueError('invalid action')
        # Only 'status' is retried. enter/restore are never re-sent: a retry could collide with a run still in progress.
        for attempt in ((1, 2) if action in ('status', 'clone-scan', 'clone-status') else (1,)):
            if not self._alive():
                self.close()
                self.client = self.connect(self.password)
            # 비밀번호 접속에는 키의 고정 명령이 없으므로 설치 때 허용한 같은 명령을 직접 부른다
            command = action if self.password is None else 'sudo -n /usr/local/sbin/dsmc-service-control ' + action
            try:
                _, out, err = self.client.exec_command(command, timeout=timeout)
                text = out.read().decode('utf-8', 'replace').strip()
                etext = err.read().decode('utf-8', 'replace').strip()
                break
            except Exception as e:
                self.close()
                if action not in ('status', 'clone-scan', 'clone-status'):
                    raise RuntimeError(f'{action} 응답을 받지 못했습니다 ({type(e).__name__}). 실제로는 됐을 수 있으니 [연결]을 눌러 상태를 확인하세요.') from None
                if attempt == 2:
                    raise
        if not text:
            if re.search(r"not found|No such file|password is required|can't open file|ModuleNotFoundError", etext):
                raise KeyRejected('Pi의 검사 프로그램이 없거나 깨졌습니다. [설치 / 업데이트]를 누르세요. ' + etext[-200:])
            raise RuntimeError('Pi 응답 없음' + (': ' + etext[-300:] if etext else ''))
        try:
            return json.loads(text.splitlines()[-1])
        except ValueError:
            raise RuntimeError('Pi 응답 해석 실패: ' + (text + ' ' + etext)[-300:]) from None

    # ---- one-time install with password ----
    def install(self, password, progress):
        if not password or '\n' in password or '\r' in password:
            raise ValueError('Pi 비밀번호를 확인하세요.')
        progress(5, '서비스 키 준비')
        _, pub = ensure_key()
        progress(10, f'SSH 접속 {self.host} (비밀번호 인증)')
        old, self.password = self.password, None
        try:
            c = self.connect(password=password)
        finally:                            # 설치를 못 해도 쓰던 비밀번호 연결은 그대로 쓸 수 있게
            self.password = old
        key_note = ''
        stage = None

        def run(command, secret=None, timeout=90):
            stdin, out, err = c.exec_command(command, timeout=timeout)
            ch = out.channel
            if secret is not None:
                stdin.write(secret + '\n')
                stdin.flush()
            ch.shutdown_write()
            start = time.monotonic()
            buf, eb = bytearray(), bytearray()
            while True:
                if ch.recv_ready():
                    buf.extend(ch.recv(32768))
                if ch.recv_stderr_ready():
                    eb.extend(ch.recv_stderr(32768))
                if ch.exit_status_ready() and not ch.recv_ready() and not ch.recv_stderr_ready():
                    break
                if time.monotonic() - start > timeout:
                    ch.close()
                    raise RuntimeError('원격 명령 시간 초과')
                time.sleep(.02)
            return ch.recv_exit_status(), bytes(buf).decode('utf-8', 'replace').strip(), bytes(eb).decode('utf-8', 'replace').strip()

        try:
            progress(20, '검사 세션 여부 확인')
            code, _, _ = run('test ! -e /run/dsmc-bench-session.json && ! systemctl is-active --quiet dsmc-bench.service', timeout=10)
            if code:
                raise RuntimeError('이 Pi는 아직 검사 상태입니다. 먼저 [운영 복구]를 누르세요.')
            code, out, _ = run('mktemp -d /tmp/dsmc-lite-install.XXXXXXXX', timeout=10)
            if code or not re.fullmatch(r'/tmp/dsmc-lite-install\.[A-Za-z0-9]{8}', out):
                raise RuntimeError('설치 임시 폴더 생성 실패')
            stage = out
            files = list(PI_FILES) + ['service_key.pub']
            with c.open_sftp() as sftp:
                for i, f in enumerate(files):
                    src = pub if f == 'service_key.pub' else payload_dir() / f
                    data = src.read_bytes().replace(b'\r\n', b'\n')   # shell scripts must be LF on the Pi
                    sftp.putfo(io.BytesIO(data), stage + '/' + f)
                    progress(25 + int(45 * (i + 1) / len(files)), '전송: ' + f)
            progress(75, 'Pi 설치 (sudo)')
            code, out, err = run('sudo -S -p "" bash ' + shlex.quote(stage + '/install_pi.sh'), password)
            if code:
                raise RuntimeError('Pi 설치 실패: ' + (out + ' ' + err).replace(password, '***')[-500:])
            progress(90, '설치 확인 (서비스 키 인증)')
            self.close()
            self.password = None                # 키를 먼저 다시 써 본다
            for attempt in range(3):          # a status pass from another window may still hold the Pi lock
                try:
                    s = self.service('status')
                except KeyRejected:           # the password session is still open: ask the Pi why
                    try:
                        _, out, err = run('sudo -S -p "" sh -c ' + shlex.quote(KEY_DIAG), password, timeout=20)
                        diag = (out + '\n' + err).replace(password, '***').strip()
                    except Exception as e:
                        diag = f'Pi 기록 조회 실패 ({type(e).__name__})'
                    key_note = key_reject_reason(diag) + '\n\n' + diag[-900:]
                    self.password = password       # 비밀번호 접속은 되므로 이 연결은 비밀번호로 쓴다
                    try:
                        s = self.service('status')
                    except Exception as e:
                        self.password = None
                        raise RuntimeError('파일 설치는 됐지만 서비스 키 인증 실패: ' + key_note + '\n' + str(e)) from None
                if s.get('ok') or ('Resource temporarily' not in str(s.get('error')) and '진행 중' not in str(s.get('error'))):
                    break
                time.sleep(3)
        finally:
            if stage:
                try:
                    run('rm -rf -- ' + shlex.quote(stage), timeout=10)
                except Exception:
                    pass
            c.close()
        if not s.get('ok'):
            raise RuntimeError('설치 후 상태 확인 실패: ' + str(s.get('error')))
        if key_note:
            s['key_note'] = key_note
        progress(100, '설치 완료')
        return s


class BenchError(RuntimeError):
    pass


# Pi는 같은 랜에 있으므로 Windows 프록시 설정을 거치지 않고 바로 연결한다 (회사 프록시로 보내면 응답이 없다)
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Bench:
    """HTTP client for the Pi bench server. Stateless: safe to use from several threads."""

    def __init__(self, host, token, port=HTTP_PORT):
        self.host = check_ip(host)
        self.base = 'http://' + (f'[{self.host.replace("%", "%25")}]' if ':' in self.host else self.host) + f':{port}'
        self.token = token

    def _req(self, path, body=None, timeout=1.5):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers={'X-DSMC-Token': self.token or '', 'Content-Type': 'application/json'})
        try:
            with _DIRECT.open(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get('error') or str(e)
            except Exception:
                msg = str(e)
            raise BenchError(msg) from None
        except (OSError, http.client.HTTPException, ValueError) as e:      # URLError도 OSError
            raise BenchError('검사 서버 통신 실패: ' + str(getattr(e, 'reason', e))) from None

    def state(self):
        return self._req('/api/state')

    def motor(self, action, run_id=None):
        r = self._req('/api/motor', {'action': action, 'confirmed': True, 'run_id': run_id}, timeout=2.5)
        if not r.get('ok'):
            raise BenchError(r.get('error', 'motor command rejected'))
        return r

    def can_state(self):
        return self._req('/api/can/state')

    def can_start(self, params):
        # confirm_cmd / confirm_id for feeder writes are set by the UI only after the user confirmed that exact action
        p = dict(params, confirmed=True, protocol=CAN_PROTOCOL)
        r = self._req('/api/can/start', p, timeout=3)
        if not r.get('ok'):
            raise BenchError(r.get('error', 'CAN start rejected'))
        return r

    def can_stop(self):
        return self._req('/api/can/stop', {})

    def can_clear(self):
        return self._req('/api/can/clear', {})


# ---------------- display helpers ----------------
# (coil, 한글 이름, active_low, 설명)  active_low: 비트가 0일 때 ON으로 표시
LEDS_18 = [   # unused on this product (removed from the panel): C4 ESP end stopper, C11 DOCKING, C10 charger (docking removed)
    (0, 'READY', False, '준비 완료 (C0, FW 상태) · 액티브 HIGH, 평소 1 · STM32가 정상 동작 중'),
    (1, 'ZP', True, 'Zero Position · 원점 센서 (C1, PA4 입력) · 액티브 LOW: 0=자석 감지, 평소 1'),
    (2, 'SP', True, 'Start Position · 시작위치 센서 (C2, PA5 입력) · 액티브 LOW: 0=감지, 평소 1'),
    (3, 'EP', True, 'End Position · 끝위치 센서 (C3, PA6 입력) · 액티브 LOW: 0=감지, 평소 1'),
    (5, 'OCD', True, 'Over Current Detect · 과전류 신호 (C5, PB13 입력, 풀업·하강 인터럽트) · 액티브 LOW 추정: 0=과전류(빨강), 평소 1 · 구동 중 바뀌면 자동 정지'),
    (6, 'DIR CW', False, '회전 방향 (C6, PB8 출력) · 액티브 HIGH: 1=정방향 CW, 0=역방향 CCW'),
    (7, 'START', False, '모터 구동 (C7, PB7 출력) · 액티브 HIGH: 1=구동 중, 평소 0'),
    (8, 'PWR EN', False, 'Motor Power Enable (C8, PB6 출력) · 액티브 HIGH: 1=구동 출력(single scan, 자동 해제), 평소 0'),
    (12, 'PWR DET', False, 'Motor Power Detect (C12, PA8 입력) · 액티브 HIGH: 1=모터 24V 들어옴, 평소 1 · 0이면 START 불가/자동 정지'),
    (26, 'SOFT STOP', False, '감속 정지 (C26, FW 플래그) · 액티브 HIGH'),
    (27, 'AUTO', False, 'FW 모드 플래그 (C27) · STM32 전원 켜면 1\n검사 툴은 START 때 0(수동)으로 바꿈\n켜져 있어도 이상 아님 (파랑 = 정보)'),
    (28, 'OVERRUN', False, 'Overrun Stop (C28, FW 플래그) · 액티브 HIGH: 1=목표를 지나쳐 멈춤 · 시작 전에 자동 해제'),
    (30, 'PROTECT', False, '모터 보호 동작 (C30, FW 플래그) · 액티브 HIGH'),
    (31, 'OVER CURRENT', False, '과전류 보호 정지 (C31, FW 플래그) · 액티브 HIGH'),
    (32, 'FG FAULT', False, '회전 펄스 이상 (C32, FW 플래그) · 액티브 HIGH: 1=F.G 펄스 없음(구속/고장 의심)'),
]
# PCB V1.3 / FW 3.x
LEDS_13 = [
    (1, 'ZERO', True, '원점 센서 (C1, PA4) · 0=감지'),
    (2, 'START SNS', True, '시작 위치 센서 (C2, PA5) · 0=감지'),
    (3, 'END', True, '끝 위치 센서 (C3, PA6) · 0=감지'),
    (5, 'CURRENT SENSE', False, '전류 감지 입력 (C5, PB13) · 구동 중 바뀌면 자동 정지'),
    (6, 'DIR CW', False, '회전 방향 (C6, PB8) · 켜짐=정방향, 꺼짐=역방향'),
    (7, 'RUN', False, '모터 구동 중 (C7 ST_SP, PB7)'),
    (8, 'PWR EN', False, '모터 전원 스위치 켜짐 (C8, PB6)'),
    (12, 'PWR DET', False, '모터 전원 실제 감지 (C12, PA8)'),
    (10, 'CHARGE ON', True, '충전/도커 출력 (C10 DOCKER_ON_OFF, PB14) · 0일 때 켜짐'),
    (26, 'SOFT STOP', False, '감속 정지 명령 (C26)'),
    (27, 'AUTO', False, 'FW 모드 플래그 (C27) · 검사 툴은 START 때 0(수동)으로 바꿈 · 켜져 있어도 이상 아님'),
]
VALUE_TIPS = {
    'STM32 FW': 'STM32 펌웨어 버전 (R1). V1.8=4.x, V1.3=3.x',
    'CAN ID (DIP)': 'DSMC CAN ID = DIP 스위치 8개를 STM32가 읽은 값 (R19 DEEPSWITCH_ID, I2C 확장칩 PCF8574 0x4E)\nFW 4.0.0.0은 칩 주소가 틀려 항상 0 → FW 4.0.0.1 이상 필요',
    'DIP SW 1→8': '스위치별 상태, 왼쪽부터 SW1 ~ SW8 (■ = 1, □ = 0)\nSW1 = 최하위 비트 기준. 실제 ON/OFF가 반대로 보이면 FW 극성 확인',
    'Motor Current': '모터 전류 mA (R20), 괄호는 ADC 원시값 (R25) · 1250 mA가 0.25초 이어지면 자동 정지',
    'Speed': '속도 (R10) · 0.05초 동안 들어온 엔코더 펄스 수, 구동 중이면 rpm 환산값 같이 표시',
    'Encoder': '이동량 (R7/R8) · 누적 엔코더 펄스 수',
    'Duty': '모터 출력 PWM 비율 (R24), 괄호는 최소 R23 / 최대 R22',
    'Target Dist': '목표거리 (R13) · 검사 중 32767, STOP 후 원래 값 복구',
    '온습도': '보드 온습도 센서 SHT40 (Pi I2C, 주소 0x44) · 2초마다 · 운영 프로그램과 같은 센서·계산식\n"센서 없음"이면 센서 미장착·배선·I2C 확인',
    'Contact': '충전 접점 전압 측정값 (R4, ADC 원시값)',
    'Last Hall': '마지막으로 지나간 위치 센서 (R16) · 1 ZP, 2 SP, 3 EP',
    'Loop Time': 'STM32 메인 루프 주기 (R9) · 작고 일정하면 정상',
    'Tacho Delta': '회전 펄스 변화량 (R10, V1.3 FW)',
    'Tacho Count': '회전 펄스 누적 카운터 (R7, V1.3 FW)',
    'PWM Compare': 'PWM 타이머 비교값 = 모터 출력 (R24, V1.3 FW)',
    'ADC D': 'ADC 값 (R18, V1.3 FW, 0.01 V 단위 추정)',
    'ADC A': 'ADC 값 (R4, V1.3 FW, 0.01 V 단위 추정)',
    'Reset Cause': 'STM32 리셋 원인 플래그 (R26)',
}
LEDS = LEDS_18
MAX_LEDS = max(len(LEDS_18), len(LEDS_13))
WARN_BITS = {5, 28, 30, 31, 32}   # red when active (C5 OCD is active low on V1.8)
INFO_BITS = {27}                  # blue when on: mode flag, neither good nor bad
WARN_BITS_13 = set()              # V1.3: C5 CURRENT SENSE polarity unknown, never shown as a fault


def leds_for(board):
    return LEDS_13 if board == '1.3' else LEDS_18


def env_text(e):
    """Pi bench SHT40 reading -> '24.3 °C · 55.1 %'."""
    if not e:
        return '—'
    if e.get('ok'):
        return f"{e['temp']:.1f} °C · {e['humi']:.1f} %"
    if e.get('skip'):
        return 'Pi I2C 꺼짐 (확인 불가)'
    return '센서 없음: ' + str(e.get('error', ''))[:40]


def fw_text(v):
    return f'{v >> 12}.{(v >> 8) & 15}.{(v >> 4) & 15}.{v & 15}'


def decode_state(d):
    board = d.get('board') or '1.8'
    b = int(d.get('coils') or 0)
    r = list(d.get('regs') or [0] * 32)
    if len(r) < 32:
        r += [0] * (32 - len(r))
    bit = lambda n: bool(b >> n & 1)
    running = bit(7)
    rpm = r[10] * (r[22] - r[23]) * 60 / (480 * 1.5) if running else None
    leds = []
    for n, label, low, tip in leds_for(board):
        on = (not bit(n)) if low else bit(n)
        leds.append((n, label, on, n in (WARN_BITS if board != '1.3' else WARN_BITS_13) and on, tip))
    if board == '1.3':      # FW 3.x: no motor current register; meanings from the V1.3 tool
        values = [
            ('STM32 FW', fw_text(r[1]) + f'  (0x{r[1]:04X})'),
            ('Motor Current', '— (not on V1.3 FW 3.x)'),
            ('Tacho Delta', str(r[10])),
            ('Tacho Count', str(r[7])),
            ('PWM Compare', str(r[24])),
            ('Target Dist', str(r[13])),
            ('ADC D', str(r[18])),
            ('ADC A', str(r[4])),
            ('Reset Cause', f'0x{r[26]:04X}'),
            ('Loop Time', f'{r[9]}'),
            ('온습도', env_text(d.get('env'))),
        ]
        return {'leds': leds, 'values': values, 'running': running, 'cw': bit(6), 'power': bit(8),
                'current_ma': None, 'fw': r[1], 'bits': b, 'regs': r, 'board': board}
    values = [
        ('STM32 FW', fw_text(r[1]) + f'  (0x{r[1]:04X})'),
        ('CAN ID (DIP)', f'{r[19] & 0xFF}  (0x{r[19] & 0xFF:02X})'),
        ('DIP SW 1→8', ' '.join('■' if r[19] >> i & 1 else '□' for i in range(8))),
        ('Motor Current', f'{r[20]} mA   (ADC {r[25]})'),
        ('Speed', f'{r[10]} pulse/50ms' + (f'   ≈ {rpm:.1f} rpm' if rpm is not None else '')),
        ('Encoder', str(r[7] | r[8] << 16)),
        ('Duty', f'{r[24]}   (min {r[23]} / max {r[22]})'),
        ('Target Dist', str(r[13])),
        ('Last Hall', {0: '0 none yet', 1: '1 ZP', 2: '2 SP', 3: '3 EP', 4: '4 ESP'}.get(r[16], str(r[16]))),
        ('Loop Time', f'{r[9]}'),
        ('온습도', env_text(d.get('env'))),
    ]
    return {'leds': leds, 'values': values, 'running': running, 'cw': bit(6), 'power': bit(8),
            'current_ma': r[20], 'fw': r[1], 'bits': b, 'regs': r, 'board': board}


FEEDER_CMDS = {           # UI key -> (button text, needs value). 'fasting' asks ON or OFF and sends fasting_on / fasting_off
    'fasting': ('절식', False), 'feed': ('수동급이', True), 'eject': ('강제토출', True), 'read': ('상태 읽기', False),
}


def feeder_cards_html(feeders, groups=3, max_rows=255):
    """Inspection-mode feeder step: found feeders as a compact table (CAN ID | FW | 통신), Qt rich text.
    Sized for ~30 feeders: 3 column groups x 10 rows. feeders: [dict(id=41, fw='2.1.0.2', st='ok'|'bad'|'wait', note='')]"""
    if not feeders:
        return ''
    from collections import Counter
    fws = Counter(f['fw'] for f in feeders if f.get('fw') not in (None, '', '?', '—'))
    main = fws.most_common(1)[0][0] if fws else None
    ok = sum(f['st'] == 'ok' for f in feeders)
    bad = sum(f['st'] == 'bad' for f in feeders)
    head = (f'<span style="font-size:12pt; font-weight:bold; color:#17263c;">찾은 급이기 {len(feeders)}대</span>'
            + (f'&nbsp;&nbsp;<span style="font-size:11pt; font-weight:bold; color:#13803f;">통신 OK {ok}</span>' if ok else '')
            + (f'&nbsp;&nbsp;<span style="font-size:11pt; font-weight:bold; color:#c62828;">실패 {bad} ({ids_text([f["id"] for f in feeders if f["st"] == "bad"])})</span>' if bad else '')
            + '&nbsp;&nbsp;&nbsp;' + '&nbsp;&nbsp;'.join(
                f'<span style="font-size:10pt; font-weight:bold; color:{"#34465f" if v == main else "#a66a00"};">FW {v} × {n}{"" if v == main else " (다름 · 참고)"}</span>'
                for v, n in fws.most_common()))
    shown = feeders[:max_rows]
    per = -(-len(shown) // groups) if len(shown) > 8 else len(shown)
    if per > 12:                     # the box shows ~12 rows; tell the worker the rest is below
        head += '<br><span style="font-size:10.5pt; font-weight:bold; color:#2563eb;">▼ 아래로 내리면 나머지가 보입니다</span>'
    cols = [shown[k:k + per] for k in range(0, len(shown), per)]
    word = {'ok': ('OK', '#13803f'), 'bad': ('응답 없음', '#c62828'), 'wait': ('확인 중', '#6b7686')}
    th = 'style="background:#17263c; color:#ffffff; font-size:10pt; font-weight:bold;"'
    hdr = ''.join(f'<th {th}>CAN ID</th><th {th}>FW</th><th {th}>통신</th>' + ('<th width="10"></th>' if c < len(cols) - 1 else '')
                  for c in range(len(cols)))
    rows = ''
    for r in range(per):
        tds = ''
        for c, col in enumerate(cols):
            if r < len(col):
                f = col[r]
                w, fg = word.get(f['st'], word['wait'])
                fw = f.get('fw') or '?'
                odd = main is not None and fw != main
                bg = '#fde2e2' if f['st'] == 'bad' else ('#f4f6f9' if r % 2 else '#ffffff')
                tds += (f'<td bgcolor="{bg}" align="center" style="font-size:10.5pt; font-weight:bold; color:#17263c;">{f["id"]}</td>'
                        f'<td bgcolor="{bg}" align="center" style="font-size:10pt; color:{"#a66a00" if odd else "#34465f"}; font-weight:{"bold" if odd else "normal"};">{fw}{" ⚠" if odd else ""}</td>'
                        f'<td bgcolor="{bg}" align="center" style="font-size:10pt; font-weight:bold; color:{fg};">{w}{(" · " + f["note"]) if f.get("note") else ""}</td>')
            else:
                tds += '<td></td><td></td><td></td>'
            if c < len(cols) - 1:
                tds += '<td></td>'
        rows += f'<tr>{tds}</tr>'
    more = (f'<div style="font-size:10pt; color:#6b7686;">… 외 {len(feeders) - max_rows}대 (전체 목록은 결과 CSV)</div>'
            if len(feeders) > max_rows else '')
    return (f'<div>{head}</div><table cellspacing="0" cellpadding="2" width="100%" '
            f'style="border-collapse:collapse;"><tr>{hdr}</tr>{rows}</table>{more}')


def acked_ids(rows):
    """IDs that sent a CMD ACK back in these Pi CAN rows."""
    out = set()
    for r in rows or []:
        head = str(r[0]).split()[0] if r else ''
        if len(r) > 1 and r[1] == 'CMD ACK' and head.isdigit():
            out.add(int(head))
    return out


def _id_num(x):
    x = x.strip()
    return int(x, 16) if x.lower().startswith('0x') else int(x, 10)    # same as the Pi: '01' ok, '0x7F' ok


def parse_id_list(spec):
    """'1-30, 35' -> sorted IDs 1..255 (same rules as the Pi)."""
    ids = set()
    spec = re.sub(r'\s*-\s*', '-', str(spec))        # '1 - 30' -> '1-30'
    for part in spec.replace(';', ',').replace(' ', ',').split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part[1:]:
            a, b = (_id_num(x) for x in part.split('-', 1))
            if a > b:
                raise ValueError(f'ID 범위 {part}의 시작이 끝보다 큽니다')
            ids.update(range(a, b + 1))
        else:
            ids.add(_id_num(part))
    if not ids:
        raise ValueError('급이기 ID를 입력하세요')
    if any(not 1 <= i <= 255 for i in ids):
        raise ValueError('급이기 ID는 1~255 사이여야 합니다')
    return sorted(ids)


def ids_text(ids):
    out, i = [], 0
    while i < len(ids):
        j = i
        while j + 1 < len(ids) and ids[j + 1] == ids[j] + 1:
            j += 1
        out.append(str(ids[i]) if i == j else f'{ids[i]}-{ids[j]}')
        i = j + 1
    return ','.join(out)
FEEDER_VALUE_MAX = 1000

CAN_PRESETS = {
    'DSMC · 임신사 500k / 80%': (500000, 80),
    'GATEWAY · 분만사 250k / 60%': (250000, 60),
    '수동': None,
}


# ---------------- Pi discovery (LAN, mDNS, ARP, IPv6 link-local for a 1:1 cable) ----------------
PI_OUIS = ('b8:27:eb', 'dc:a6:32', 'e4:5f:01', 'd8:3a:dd', '28:cd:c1', '2c:cf:67', '3a:35:41',
           '88:a2:9e', '98:fe:54', 'f0:40:af:9', '8c:1f:64:34:a')   # Raspberry Pi Ltd / Foundation; the last two are shorter blocks of a shared prefix
KNOWN_NAMES = ('dsmcMP2.local', 'dsmc.local', 'dssnrMP2.local', 'dssnr.local', 'raspberrypi.local')
MAC_RE = r'([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})'


def norm_mac(m):
    return m.lower().replace('-', ':')


def is_pi_mac(m):
    return bool(m) and norm_mac(m).startswith(PI_OUIS)


def _cmd(args, timeout=6):
    kw = {}
    if os.name == 'nt':
        kw['creationflags'] = 0x08000000          # CREATE_NO_WINDOW: no console flash from the windowed EXE
    try:
        r = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, **kw)
    except (OSError, subprocess.SubprocessError):
        return ''
    enc = 'mbcs' if os.name == 'nt' else 'utf-8'
    return (r.stdout or b'').decode(enc, 'replace')


def parse_arp(text):
    """`arp -a` (Windows, any language) -> [(ip, mac)]."""
    return [(ip, norm_mac(mac)) for ip, mac in re.findall(r'(\d+\.\d+\.\d+\.\d+)\s+' + MAC_RE, text)
            if not ip.endswith('.255') and not ip.startswith(('224.', '239.', '255.'))]


def parse_ipv6_interfaces(text):
    """`netsh interface ipv6 show interfaces` -> interface indexes to ask. Unknown words (other languages) count as connected: asking a dead one costs nothing."""
    out = []
    for line in text.splitlines():
        m = re.match(r'^\s*(\d+)\s+\d+\s+\d+\s+(\S+)\s+(.+)$', line)
        if m and m.group(2).lower() != 'disconnected' and 'loopback' not in m.group(3).lower():
            out.append(int(m.group(1)))
    return out


def parse_ipv6_neighbors(text):
    """`netsh interface ipv6 show neighbors` -> [(fe80::x%idx, mac)]."""
    out, idx = [], None
    for line in text.splitlines():
        m = re.match(r'^\s*\S+\s+(\d+)\s*:', line)        # "Interface 12: Ethernet" / "인터페이스 12: 이더넷"
        if m:
            idx = int(m.group(1))
            continue
        m = re.match(r'^\s*(fe80::[0-9a-fA-F:]+)\s+' + MAC_RE, line)
        if m and idx is not None and not norm_mac(m.group(2)).startswith(('33:33', 'ff:ff')):
            out.append((f'{m.group(1)}%{idx}', norm_mac(m.group(2))))
    return out


def local_ipv4():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith('127.'))


def ssh_banner(host, timeout=.6):
    """SSH 첫 줄. 22번 포트가 닫혔으면 None, 열렸는데 대답이 늦으면 '' (바쁜 Pi를 놓치지 않는다)."""
    try:
        with socket.create_connection((host, 22), timeout=timeout) as sk:
            sk.settimeout(1.5)
            try:
                return sk.recv(80).decode('ascii', 'replace').strip()
            except OSError:
                return ''
    except OSError:
        return None


def resolve_names(names, timeout=3.0):
    found = {}

    def one(n):
        try:
            for info in socket.getaddrinfo(n, 22, socket.AF_INET, socket.SOCK_STREAM):
                found.setdefault(info[4][0], n)
        except OSError:
            pass
    ts = [threading.Thread(target=one, args=(n,), daemon=True) for n in names]
    for t in ts:
        t.start()
    end = time.monotonic() + timeout
    for t in ts:
        t.join(max(0, end - time.monotonic()))
    return dict(found)


def scan_hosts(hosts, timeout=.6, workers=96):
    """TCP 22 sweep -> {host: banner} for hosts that answer."""
    out = {}
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        for h, banner in zip(hosts, ex.map(lambda h: ssh_banner(h, timeout), hosts)):
            if banner is not None:
                out[h] = banner
    return out


def discover(progress=lambda pct, msg: None, names=KNOWN_NAMES, deep=True, cmd=_cmd, local=None):
    """Find Raspberry Pi candidates. Returns [dict(host, how[], mac, banner, name, pi)] best first."""
    found = {}

    def add(host, how, **kw):
        d = found.setdefault(host, dict(host=host, how=[], mac='', banner=None, name=''))
        if how not in d['how']:
            d['how'].append(how)
        for k, v in kw.items():
            if v and not d.get(k):
                d[k] = v

    progress(5, '이름(mDNS) 확인: ' + ', '.join(names[:3]) + '…')
    for ip, n in resolve_names(names).items():
        add(ip, '이름', name=n)
    win = os.name == 'nt'
    if win:
        progress(20, 'IPv6 링크로컬 이웃 찾기 (1:1 직결용)')
        with concurrent.futures.ThreadPoolExecutor(8) as ex:      # 두 번 물어 한 번 놓친 응답을 메운다
            list(ex.map(lambda idx: cmd(['ping', '-n', '2', '-w', '400', f'ff02::1%{idx}'], timeout=4),
                        parse_ipv6_interfaces(cmd(['netsh', 'interface', 'ipv6', 'show', 'interfaces']))))
        for addr, mac in parse_ipv6_neighbors(cmd(['netsh', 'interface', 'ipv6', 'show', 'neighbors'])):
            if is_pi_mac(mac):
                add(addr, 'IPv6(공유기 없이 가능)', mac=mac)
    local = local_ipv4() if local is None else local
    if deep:
        nets = sorted({'.'.join(ip.split('.')[:3]) for ip in local if not ip.startswith('169.254.')})
        hosts = [f'{n}.{i}' for n in nets for i in range(1, 255) if f'{n}.{i}' not in local]
        if hosts:
            progress(50, f'같은 네트워크 SSH 검색 ({", ".join(n + ".x" for n in nets)})')
            for h, banner in scan_hosts(hosts).items():
                add(h, 'SSH 검색', banner=banner)
    progress(80, 'ARP 표 확인')      # SSH 검색 뒤에 읽어야 방금 처음 만난 Pi의 MAC도 들어 있다
    for ip, mac in parse_arp(cmd(['arp', '-a'])):
        if is_pi_mac(mac) or ip.startswith('169.254.'):
            add(ip, 'ARP', mac=mac)
    progress(85, 'SSH 응답 확인')
    for h, banner in scan_hosts([d['host'] for d in found.values() if d['banner'] is None], timeout=1.5).items():
        found[h]['banner'] = banner
    # one line per device: an IPv6 link-local entry with the same MAC as an IPv4 entry is the same Pi
    by_mac = {d['mac']: d for d in found.values() if d['mac'] and ':' not in d['host'] and d['banner'] is not None}
    for d in list(found.values()):
        if ':' in d['host'] and d['mac'] in by_mac:
            v4 = by_mac[d['mac']]
            v4['how'].append('IPv6도 가능')
            v4['alt'] = d['host']
            del found[d['host']]
    out = [d for d in found.values() if d['banner'] is not None]
    for d in out:
        b = (d['banner'] or '').lower()
        d['pi'] = is_pi_mac(d['mac']) or 'raspbian' in b or bool(d['name'])
    out.sort(key=lambda d: (not d['pi'], ':' in d['host'], d['host']))
    progress(100, f'검색 완료: {len(out)}대')
    return out


def summarize_can_rows(rows):
    """Pi CAN rows -> one summary per ID: {id: dict(state, fw, result, level)} (level: ok / bad / '')."""
    out = {}
    for r in rows:
        ident, result, _rid, raw, ms, detail, fw = (list(r) + [''] * 7)[:7]
        key = str(ident).split()[0]
        d = out.setdefault(key, dict(id=str(ident), state='—', fw='—', result='', level=''))
        val = str(fw)
        if result.startswith('절식 상태'):
            if val in ('응답 없음', 'TX ERROR', 'CAN 오류로 중단'):
                if result != '절식 상태 (전)' or not d['result']:     # later rows may still overwrite a before-read miss
                    d['result'], d['level'] = val, 'bad'
                continue
            n = re.match(r'\s*(\d+)', val)
            d['state'] = ('절식 중' if int(n.group(1)) >= 1 else '해제') if n else val
            if '✓' in val:
                d['result'], d['level'] = '✓ ' + val.split('✓', 1)[1].strip(), 'ok'
            elif '⚠' in val:
                d['result'], d['level'] = '⚠ ' + val.split('⚠', 1)[1].strip(), 'bad'
        elif result == '설정값 사용 불가':          # feeder's own manual amount is 0 / out of range -> command not sent
            m = re.search(r'설정값 (\S+)', str(detail))
            d['result'], d['level'] = f'안 보냄: 급이기 설정량이 {m.group(1) if m else "?"}입니다. [직접 입력]을 쓰세요', 'bad'
        elif result == 'F/W 버전':
            if val not in ('응답 없음', 'TX ERROR', 'CAN 오류로 중단'):
                d['fw'] = val.split()[0]
        elif result == 'APP PASS':
            d['fw'], d['result'], d['level'] = val.replace('DEMO ', '').split()[0], 'FW 응답', 'ok'
        elif result in ('CMD ACK', 'CMD SENT', 'TX ERROR', 'CMD 상태 불명', 'NO RESPONSE', 'INVALID RESPONSE', 'RX OBSERVED', 'NOT OBSERVED', 'LOOPBACK PASS', 'LOOPBACK FAIL', 'STOPPED'):
            if not d['result'].startswith(('✓', '⚠')):
                d['result'] = {'CMD ACK': '명령 응답 OK', 'CMD SENT': '명령 보냄', 'NO RESPONSE': '응답 없음'}.get(result, result)
                amt = re.search(r'(설정값|값) (\d+)', val) if result in ('CMD ACK', 'CMD SENT') else None
                if amt:
                    d['result'] += f' (양 {amt.group(2)})'
                d['level'] = 'bad' if result in ('TX ERROR', 'CMD 상태 불명', 'NO RESPONSE', 'INVALID RESPONSE', 'LOOPBACK FAIL') else ('ok' if result in ('CMD ACK', 'RX OBSERVED', 'LOOPBACK PASS') else '')
        elif val in ('응답 없음', 'TX ERROR', 'CAN 오류로 중단') and not d['result']:
            d['result'], d['level'] = val, 'bad'
        elif not d['result'] and val:
            d['result'], d['level'] = '읽기 OK', 'ok'
    return out


def responded(d):
    """Summary row of a feeder that answered something (left table) vs. failed (right table)."""
    return d['fw'] != '—' or d['state'] != '—' or (d['level'] == 'ok')


CLONE_ROLE = {'source': '★ 원본 (지금 쓰는 카드)', 'ok': '✔ 복제 가능', 'small': '✖ 용량 부족',
              'in_use': '✖ 사용 중인 디스크', 'fixed': '✖ 고정 디스크 (USB SSD 등)', 'other': '✖ 대상 아님'}


def human_size(b):
    for unit, n in (('T', 1e12), ('G', 1e9), ('M', 1e6)):
        if b >= n:
            return f'{b / n:.1f}{unit}'
    return f'{b}B'


def card_condition(d):
    """What is on a USB card now, in plain words (shown next to its role)."""
    parts = d.get('parts') or []
    fs = {p.get('fstype') or '' for p in parts}
    if not parts:
        return '빈 카드 (복제할 때 자동 포맷)'
    if fs == {''}:
        return '포맷 안 된 카드 (복제할 때 자동 포맷)'
    if {'vfat', 'ext4'} <= fs:
        return '라즈베리 OS 있음 (지워집니다)'
    return '데이터 있음 (' + ', '.join(sorted(f for f in fs if f)) + ') (지워집니다)'


def disk_tree(disks):
    """Pi disks (from clone-scan) -> lsblk-style text with each disk's role for the clone."""
    rows = [('NAME', 'SIZE', '종류', '이름/모델', 'MOUNT', '역할')]
    for d in disks:
        role = CLONE_ROLE.get(d['role'], '')
        if d['role'] in ('ok', 'small', 'in_use'):
            role += '  ·  ' + card_condition(d)
        rows.append((d['name'], human_size(d['size']), (d.get('tran') or '').upper(), d.get('model') or '', '', role))
        parts = d.get('parts') or []
        for i, p in enumerate(parts):
            rows.append((('└─' if i == len(parts) - 1 else '├─') + p['name'], human_size(p['size']), p.get('fstype') or '', p.get('label') or '', p.get('mounted') or '', ''))
    w = [max(len(r[k]) for r in rows) for k in range(5)]
    return '\n'.join('  '.join(r[k].ljust(w[k]) for k in range(5)) + '  ' + r[5] for r in rows).rstrip()


def describe_candidate(d):
    tags = [', '.join(d['how'])]
    if d.get('name'):
        tags.append(d['name'])
    if is_pi_mac(d.get('mac')):
        tags.append('Raspberry Pi')
    if d.get('banner'):
        tags.append(d['banner'][:32])
    return f"{d['host']}   ·   " + ' · '.join(tags)


def pick_bench_host(ssh_host, pi_ipv4, local=None):
    """Bench HTTP is IPv4 only: use the SSH host if it is IPv4, else the Pi address sharing a PC subnet."""
    if is_ipv4(ssh_host):
        return ssh_host
    local = local_ipv4() if local is None else local
    nets = []
    for ip in local:
        try:
            nets.append(ipaddress.ip_network(ip + ('/16' if ip.startswith('169.254.') else '/24'), strict=False))
        except ValueError:
            pass
    addrs = [a['ip'] for a in (pi_ipv4 or []) if a.get('ip')]
    for a in addrs:
        if any(ipaddress.ip_address(a) in n for n in nets):
            return a
    return addrs[0] if addrs else None


def find_bench_host(ssh_host, peer, pi_ipv4, port=HTTP_PORT):
    """검사 서버 주소. SSH가 IPv4로 붙었으면 그 주소, 아니면 PC에서 실제로 열리는 주소 (Pi에 IPv4가 없으면 IPv6). 없으면 None."""
    for h in (peer, ssh_host):
        if h and is_ipv4(h):
            return h
    hosts = [pick_bench_host(ssh_host, pi_ipv4)] + [a.get('ip') for a in (pi_ipv4 or [])] + [h for h in (peer, ssh_host) if h.lower().startswith('fe80:')]   # 서버는 링크로컬 IPv6만 받는다
    for h in dict.fromkeys(h for h in hosts if h):
        try:
            socket.create_connection((h, port), timeout=1).close()
            return h
        except OSError:
            pass
    return None


# ---------------- motor status in plain words ----------------
SENSOR_KO = {'ZERO': '원점', 'START': '시작위치', 'END': '끝위치'}
REASONS = [   # (pattern in Pi message, title, level)  level: info / stop / alarm
    ('STOP UNVERIFIED', '⚠ 모터가 멈췄는지 확인하지 못했습니다. 모터 전원을 직접 끄세요', 'alarm'),
    ('R13 복구 실패', '⚠ 모터는 멈췄지만 목표거리를 되돌리지 못했습니다. 담당자를 부르세요', 'alarm'),
    ('GUI 연결 유지 신호 없음', '화면/통신 끊김 2초로 자동 정지', 'stop'),
    ('마그네틱 센서 감지', '위치 센서가 감지되어 정지', 'stop'),
    ('MOTOR POWER DET LOW', '모터 전원이 꺼져 정지 (전원·퓨즈·커넥터 확인)', 'stop'),
    ('CURRENT SENSE 상태 변화', '과전류(OCD) 신호가 바뀌어 정지', 'stop'),
    ('과전류 자동 정지', '과전류 자동 정지', 'stop'),
    ('F.G 펄스 없음', '회전 신호가 없어 자동 정지 (모터 걸림·엔코더 확인)', 'stop'),
    ('MCU 보호 플래그', 'STM32 보호 기능이 동작해 정지', 'stop'),
    ('보드 선택', '고른 보드와 펌웨어가 달라 시작하지 않음', 'stop'),
    ('보드 식별 불일치', 'STM32를 확인하지 못해 시작하지 않음', 'stop'),
    ('START 피드백 없음', 'STM32가 구동 신호를 켜지 않아 정지', 'stop'),
    ('방향 / 구동 전원 피드백 불일치', '방향 또는 전원 신호가 맞지 않아 정지', 'stop'),
    ('OVERRUN STOP(C28) 해제 실패', '오버런 정지가 풀리지 않아 시작하지 않음', 'stop'),
    ('Motor not idle', '모터가 이미 돌고 있어 정지시킴', 'stop'),
    ('MCU 자체 정지', 'STM32가 스스로 정지 (목표거리 도달 등)', 'info'),
    ('STOP 요청', '사용자 STOP', 'info'),
    ('CHARGE logic confirmed', '충전 명령 확인됨', 'info'),
]


# Pi(rev 389)가 영어로 보내는 오류 -> 작업자가 읽을 문장. Pi를 다시 설치하지 않아도 되도록 PC에서 바꾼다. 원문은 [로그]에 남는다.
CALL = '담당자를 부르세요.'
KO_ERRORS = [(re.compile(p, re.I), ko) for p, ko in (
    # 검사 시작 / 운영 복구
    (r'Maintenance session already exists[^\n]*', '이미 검사 상태입니다. 새로 시작하려면 먼저 [운영 복구]를 누르세요.'),
    (r'Bench service already running', '검사 서버가 이미 켜져 있습니다. ' + CALL),
    (r'No saved maintenance session[^\n]*', '복구할 검사 기록이 없습니다. Pi가 다시 켜졌다면 운영 프로그램이 돌고 있는지 확인하세요.'),
    (r'Legacy maintenance session[^\n]*', '예전 버전으로 시작한 검사라 복구할 수 없습니다. ' + CALL),
    (r'Motor or CAN busy / STOP not confirmed; stop tests first', '모터가 멈췄는지 확인하지 못했거나 CAN 작업 중입니다. 모두 멈춘 뒤 다시 누르고, 계속 안 되면 모터 전원을 끄고 담당자를 부르세요.'),
    (r'Bench quiesce rejected[^\n]*', '검사 서버를 끌 수 없습니다. 모터와 CAN 작업이 멈췄는지 확인하고 다시 누르세요.'),
    (r'Bench ended unexpectedly[^\n]*', '검사 서버가 도중에 꺼졌습니다. 모터 전원을 끄고 담당자를 부르세요.'),
    (r'PM2 (target set )?changed during[^\n]*', '검사하는 동안 운영 프로그램 구성이 바뀌었습니다. ' + CALL),
    (r'(Unexpected PM2 name for|Ambiguous/unexpected PM2 process:)[^\n]*', '운영 프로그램 등록 상태가 평소와 다릅니다. ' + CALL),
    (r'(Unexpected UART/SPI owner during restore|Originally stopped service changed:|Unexpected restore status)[^\n]*', '운영 프로그램을 되돌리는 중 예상과 다른 상태를 발견했습니다. ' + CALL),
    (r'State verification timeout(?:: ([^;\n]+))?; check status before retry', '확인 시간이 초과됐습니다. 상태를 확인하고 다시 누르세요.'),
    (r'Missing device (\S+)', r'Pi에서 장치 \1을(를) 찾지 못했습니다. 보드 종류와 Pi 설정을 확인하세요.'),
    (r'Cannot inspect all owners for (\S+)', r'장치 \1을(를) 쓰는 프로그램을 확인하지 못했습니다. ' + CALL),
    # 설치
    (r'Active maintenance session: restore first|Stop and restore existing bench first', '이 Pi는 아직 검사 상태입니다. 먼저 [운영 복구]를 누르세요.'),
    (r'PM2 daemon running but pm2 binary not found', '운영 프로그램 관리 도구(PM2)를 찾지 못했습니다. ' + CALL),
    # CAN / 모터
    (r'CAN job already running|Stop CAN job before (clear|motor test)', 'CAN 작업이 아직 진행 중입니다. 끝난 뒤 다시 누르세요.'),
    (r'Server quiesced / motor busy or stop unverified', '모터가 돌고 있거나 멈췄는지 확인하지 못했습니다.'),
    (r'Server stopping / quiesced', '검사 서버를 끄는 중입니다.'),
    (r'Busy or unverified STOP: physical power cut / check required', '모터가 돌고 있거나 멈췄는지 확인하지 못했습니다. 안 멈추면 모터 전원을 끄세요.'),
    (r'CAN error threshold; stopped', 'CAN 선에서 응답이 없습니다. 급이기 전원과 CAN 선을 확인하세요.'),
    (r'SPI busy or owner check incomplete[^\n]*', 'Pi의 다른 프로그램이 CAN 칩을 쓰고 있습니다.'),
    (r'TX buffer busy|TX timeout', 'CAN 신호를 보내지 못했습니다. CAN 선 합선과 종단저항, 급이기 전원을 확인하세요.'),
    (r'SPI register readback failed|MCP2515 mode change failed', 'Pi가 CAN 칩과 통신하지 못합니다. 보드의 CAN 칩과 SPI 연결을 확인하세요.'),
    (r'Update (PC tool and Pi server|Windows GUI and Pi server[^\n]*)', 'PC와 Pi의 프로그램 버전이 다릅니다. [설치 / 업데이트]를 누르세요.'),
    (r'START > END', 'ID 시작이 끝보다 큽니다.'),
    (r'Specify at least one ID|DeepFeed APP ID: 1\.\.255 only|Standard ID must be 0\.\.2047', 'ID를 1~255 사이로 넣으세요.'),
    (r'Duration 1\.\.60 s / timeout 50\.\.2000 ms / repeat 1\.\.20', '관찰 시간은 1~60초, 응답대기는 50~2000 ms, 반복은 1~20 사이로 넣으세요.'),
    (r'timeout 50\.\.2000 ms', '응답대기는 50~2000 ms 사이로 넣으세요.'),
    (r'Max 2048 requests per run', '한 번에 너무 많이 보냅니다. ID 범위나 반복 횟수를 줄이세요.'),
    (r'invalid literal for int[^\n]*', 'CAN 설정 칸에는 숫자만 넣으세요.'),
    # 연결
    (r'SSH 연결 실패 \((\S+?):22\): [^\n]*', r'Pi(\1)에 연결하지 못했습니다. Pi 전원과 LAN 선, IP를 확인하세요.'),
    (r'(?<=검사 서버 통신 실패: )(timed out|\[(WinError|Errno) \d+\][^\n]*)', 'Pi에서 응답이 없습니다. Pi 전원과 LAN 선을 확인하세요.'),
    (r'\[설치/업데이트\]( 다시)? 실행', r'[설치 / 업데이트]를\1 누르세요'),
)]


def ko_error(msg):
    """Pi / 통신 오류 문장을 작업자용 한국어로. 모르는 문장은 그대로 둔다."""
    msg = str(msg)
    for pat, ko in KO_ERRORS:
        msg = pat.sub(ko, msg)
    return msg


def error_detail(msg):
    """알림 창용: 쉬운 문장 + (바뀌었으면) 담당자가 볼 원문."""
    ko = ko_error(msg)
    return ko if ko == str(msg) else f'{ko}\n\n담당자용 원문: {msg}'


CAN_STATUS = {'Ready': '대기', 'Starting': '시작하는 중', 'MCP2515 SPI OK': '진행 중', 'DEMO': '진행 중 (모의)', 'Done': '완료', 'Stopped': '중지됨'}


def can_status_text(status):
    s = str(status or '')
    return '오류: ' + ko_error(s[6:].strip()) if s.startswith('ERROR:') else CAN_STATUS.get(s, s)


def can_job_error(can, start_error=''):
    """CAN 작업이 아예 돌지 못했으면 그 이유, 아니면 ''.
    'error threshold'(ACK 없음)와 TX 오류는 검사 대상의 전원이나 배선 때문에도 나오므로 급이기 무응답으로 보고 재시도한다."""
    if start_error:
        return ko_error(start_error)
    s = str((can or {}).get('status') or '')
    return ko_error(s[6:].strip()) if s.startswith('ERROR:') and not re.search('threshold|TX timeout|TX buffer busy', s) else ''


def stop_reason(message):
    """Pi motor message -> (title, detail, level)."""
    m = message or ''
    for pat, title, level in REASONS:
        if pat in m:
            detail = m
            if pat == '마그네틱 센서 감지':
                names = re.findall(r'(ZERO|START|END)', m.split('|')[0])
                title = '위치 센서(' + ', '.join(SENSOR_KO[n] for n in names) + ')가 감지되어 정지'
            return title, detail, level
    if not m or m.startswith('Queued'):
        return ('대기' if not m else '명령 처리 중'), m, 'info'
    return m.split('|')[0].strip(), m, 'info'


def start_checks(state, direction, can_running):
    """Live list of what START needs -> [(ok, text)]. Mirrors the Pi interlock (sensors, PWR DET, faults)."""
    if not state or not state.get('ok'):
        return [(False, '검사 서버나 STM32가 응답하지 않음')]
    d = decode_state(state)
    b, board = d['bits'], d['board']
    bit = lambda n: bool(b >> n & 1)
    m = state.get('motor') or {}
    detected = [ko for n, ko in ((1, '원점'), (2, '시작위치'), (3, '끝위치')) if not bit(n)]
    checks = [
        (direction is not None, '방향 선택 (CW / CCW)'),
        (not detected, '위치 센서 미감지' if not detected else f'위치 센서 감지: {", ".join(detected)}'),
        (bit(12), '모터 전원 ON' if bit(12) else '모터 전원 OFF'),
        (not m.get('fault'), '모터 이상 없음' if not m.get('fault') else '모터 잠김 (정지를 확인하지 못함)'),
        (not can_running, 'CAN 작업 없음' if not can_running else 'CAN 작업 중'),
    ]
    if board != '1.3':
        checks.append((not (bit(31) or bit(32)), '보호 플래그 없음' if not (bit(31) or bit(32)) else '보호 플래그 켜짐 (과전류·회전 이상)'))
    return checks


def run_watch(state):
    """While running: what is being watched right now -> [(ok, text)]."""
    d = decode_state(state)
    b = d['bits']
    bit = lambda n: bool(b >> n & 1)
    out = [(all(bit(n) for n in (1, 2, 3)), '위치 센서: ' + (', '.join(ko for n, ko in ((1, '원점'), (2, '시작위치'), (3, '끝위치')) if not bit(n)) + ' 감지' if not all(bit(n) for n in (1, 2, 3)) else '미감지')),
           (bit(12), '모터 전원 ' + ('ON' if bit(12) else 'OFF'))]
    if d['current_ma'] is not None:
        out.append((d['current_ma'] < 1250, f'전류 {d["current_ma"]} / 1250 mA'))
    out.append((True, '연결 유지 OK'))
    return out
