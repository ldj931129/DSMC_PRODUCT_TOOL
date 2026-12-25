"""V3.8 Pi-side regression (no hardware): PM2 discovery, enter/restore with optional programs,
foreign owner block, FW4 identity, C28 clear, remote overcurrent / F.G stop."""
import itertools, json, os, pathlib, sys, tempfile, threading, time
from unittest.mock import patch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'pi'))
import service_control as m
import motor_control as mc
from dsmc_test import Client, identity_ok

ROOT = pathlib.Path(__file__).resolve().parents[1]
FEED = m.NAMES['DSMCFeed'][0]; MAIN = m.NAMES['DSMC'][0]; PR = m.NAMES['DSMC'][1]
ok = 0


def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)


def rejected(f):
    try:
        f()
    except (RuntimeError, ValueError) as e:
        return str(e)
    raise AssertionError('unexpected acceptance')


def row(name, status='online', pid=101, path=None):
    return dict(name=name, pid=pid if status == 'online' else 0, pm2_env=dict(pm_exec_path=path or {'DSMC': MAIN, 'DSMCFeed': FEED}.get(name, '/x.js'), status=status))


# ---------------- processes() ----------------
def procs(daemons):
    with patch.object(m, 'pm2_daemons', return_value=[(u, '/h') for u in daemons]), \
         patch.object(m, 'pm2', side_effect=lambda user, *a: json.dumps(daemons[user])):
        return m.processes()

check('no PM2 daemon -> empty, not error', procs({}) == {})
check('DSMC only', set(procs({'root': [row('DSMC')]})) == {'DSMC'})
check('DSMCFeed only', set(procs({'root': [row('DSMCFeed')]})) == {'DSMCFeed'})
check('both + logrotate', set(procs({'root': [row('DSMC'), row('DSMCFeed', pid=102), row('pm2-logrotate', pid=9)]})) == {'DSMC', 'DSMCFeed'})
check('PM2 under pi account', procs({'pi': [row('DSMC')]})['DSMC']['user'] == 'pi')
check('pr-dsmc path accepted', procs({'root': [row('DSMC', path=PR)]})['DSMC']['path'] == PR)
check('unrelated programs only -> empty', procs({'root': [row('pm2-logrotate')]}) == {})
for rows in ([row('DSMC'), row('DSMC')], [row('DSMC', path='/other.js')], [row('renamed', path=FEED)]):
    rejected(lambda: procs({'root': rows}))
check('duplicate / wrong path / renamed rejected', True)


# ---------------- enter / restore ----------------
class Env:
    def __init__(self, orig, user='root', foreign=False):
        self.p = {n: dict(status=st, pid=(101 + i) if st == 'online' else 0) for i, (n, st) in enumerate(orig.items())}
        self.user = user; self.foreign = foreign
        self.u = dict(status='inactive', pid=0); self.calls = []

    def pm2(self, user, action, *a):
        assert user == self.user
        if action == 'jlist':
            return json.dumps([row(n, v['status'], v['pid']) for n, v in self.p.items()])
        self.calls.append((action, *a))
        for n in a:
            self.p[n] = dict(status='stopped', pid=0) if action == 'stop' else dict(status='online', pid=200 + list(self.p).index(n))

    def run(self, *a, **k):
        if a[:2] == ('systemctl', 'show'):
            return f"ActiveState={self.u['status']}\nMainPID={self.u['pid']}"
        if a[0] == 'systemctl':
            self.calls.append(a[1]); self.u.update(status='active' if a[1] == 'start' else 'inactive', pid=700 if a[1] == 'start' else 0)
        return ''

    def resources(self):
        uart = [(self.u['pid'], 'python3')] if self.u['status'] == 'active' else []
        uart += [(v['pid'], 'node') for n, v in self.p.items() if n == 'DSMC' and v['pid']]
        spi = [(v['pid'], 'node') for n, v in self.p.items() if n == 'DSMCFeed' and v['pid']]
        if self.foreign:
            uart.append((999, 'mbusd'))
        u, sp = m.ports()
        return {u: uart, sp: spi}

    def api(self, path, body=None):
        if path == '/api/state':
            return dict(ok=True, age=.1, demo=False, coils=0, motor=dict(busy=False, fault=False))
        if path == '/api/can/state':
            return dict(running=False)
        return dict(ok=True)


def cycle(orig, board=None, detected=('1.8', 'test config'), **kw):
    e = Env(orig, **kw)
    m._board = None
    with tempfile.TemporaryDirectory() as d, \
         patch.object(m, 'SESSION', pathlib.Path(d) / 's.json'), patch.object(m, 'ENV', pathlib.Path(d) / 'env'), \
         patch.object(m, 'detect_board', return_value=detected), \
         patch.object(m, 'pm2_daemons', return_value=[(e.user, '/h')] if orig else []), \
         patch.object(m, 'pm2', e.pm2), patch.object(m, 'run', e.run), patch.object(m, 'resources', e.resources), \
         patch.object(m, 'api', e.api), patch.object(m, 'server_token', return_value='ab' * 12), patch.object(m.time, 'sleep'):
        m.enter(board)
        s = m.state()
        assert s['token'] and s['session'] and s['service_revision'] == 389, s
        e.env = m.ENV.read_text(); e.state = s
        mid = {n: v['status'] for n, v in e.p.items()}
        m.restore()
        assert not m.SESSION.exists() and not m.ENV.exists()
        return e, mid

e, mid = cycle({'DSMC': 'online', 'DSMCFeed': 'online'})
check('both online: stop both, restore both', all(v == 'stopped' for v in mid.values()) and all(v['status'] == 'online' for v in e.p.values()))
check('faster: one pm2 stop and one pm2 restart for both programs', e.calls.count(('stop', 'DSMC', 'DSMCFeed')) == 1 and e.calls.count(('restart', 'DSMC', 'DSMCFeed')) == 1)
e, mid = cycle({'DSMC': 'online'})
check('DSMCFeed missing: cycle OK', e.p['DSMC']['status'] == 'online' and ('restart', 'DSMC') in e.calls)
e, mid = cycle({'DSMCFeed': 'online'})
check('DSMC missing: cycle OK', e.p['DSMCFeed']['status'] == 'online')
e, mid = cycle({})
check('no production program: cycle OK', e.calls == ['start', 'stop'])
e, mid = cycle({'DSMC': 'online', 'DSMCFeed': 'stopped'})
check('originally stopped stays stopped', e.p['DSMCFeed']['status'] == 'stopped' and ('restart', 'DSMCFeed') not in e.calls)
e, mid = cycle({'DSMC': 'errored', 'DSMCFeed': 'online'})
check('errored program stopped for bench and left stopped', ('stop', 'DSMC', 'DSMCFeed') in e.calls and e.p['DSMC']['status'] == 'stopped' and e.p['DSMCFeed']['status'] == 'online')
e, mid = cycle({'DSMC': 'online'}, user='pi')
check('PM2 as pi user driven as pi', e.p['DSMC']['status'] == 'online')
msg = rejected(lambda: cycle({'DSMC': 'online'}, foreign=True))
check('foreign UART owner blocks with name: ' + msg[:60], 'mbusd' in msg)
check('auto: env file has 1.8 / serial0', 'DSMC_BOARD=1.8' in e.env and 'DSMC_PORT=/dev/serial0' in e.env and e.state['board'] == '1.8')
e, mid = cycle({'DSMC': 'online'}, board='1.3')
check('manual 1.3: env ttyAMA1, state shows board 1.3 and port', 'DSMC_PORT=/dev/ttyAMA1' in e.env and e.state['board'] == '1.3' and e.state['ports'][0] == '/dev/ttyAMA1')
msg = rejected(lambda: cycle({'DSMC': 'online'}, detected=(None, 'no config')))
check('auto with unknown board refuses: ' + msg[:40], '직접 선택' in msg)
msg = rejected(lambda: cycle({'DSMC': 'online'}, board='2.0'))
check('unknown board rejected', 'Unknown board' in msg)
check('service unit takes board and port from env file', 'EnvironmentFile=/run/dsmc-bench.env' in (ROOT / 'pi' / 'dsmc-bench.service').read_text() and '--board ${DSMC_BOARD} --port ${DSMC_PORT}' in (ROOT / 'pi' / 'dsmc-bench.service').read_text())
sudo_line = [l for l in (ROOT / 'pi' / 'install_pi.sh').read_text().splitlines() if 'sudoers' in l and 'NOPASSWD' in l][0]
check('sudoers allows every forced-command action', all(f'/usr/local/sbin/dsmc-service-control {a},' in sudo_line + ',' or f'/usr/local/sbin/dsmc-service-control {a}\'' in sudo_line for a in ('status', 'enter', 'enter-1.3', 'enter-1.8', 'restore')))
import tempfile as _t
_d = _t.mkdtemp(); _orig = m.PROD_DIRS; m.PROD_DIRS = (_d,)
for text, want in [("x={hardwareRevision:'1.8', uartChannel:0}", '1.3'), ("x={mcuSerialPort:'/dev/ttyS0', mcuUartChannel:2}", None),
                   ("x={ //mcuSerialPort: '/dev/serial0',\n mcuUartChannel: 1 }", '1.3'), ("x={url:'http://a//b', mcuSerialPort:'/dev/serial0'}", '1.8')]:
    (pathlib.Path(_d) / 'config.js').write_text(text)
    assert m.detect_board()[0] == want, (text, m.detect_board())
m.PROD_DIRS = _orig
check('detect_board priority matches production hardware_config.js', True)
_fc = (ROOT / 'pi' / 'dsmc-service-ssh').read_text(); _su = (ROOT / 'pi' / 'install_pi.sh').read_text()
_acts = ['status', 'enter', 'enter-1.3', 'enter-1.8', 'restore', 'clone-scan', 'clone-status', 'clone-cancel'] + [f'clone-start-sd{x}' for x in 'abcd']
check('SSH forced command, sudoers and helper allow exactly the same actions (no wildcard)', '|'.join(_acts) + ')' in _fc and all(f'dsmc-service-control {x},' in _su or f'dsmc-service-control {x}\'' in _su for x in _acts) and '*' not in _su.split('NOPASSWD:')[1].split("'")[0] and set(m.CLONE_ACTIONS) == set(_acts[5:]))

if os.name == 'posix':      # run the key lines of install_pi.sh on a temp home folder
    import shutil, subprocess
    _h = pathlib.Path(_t.mkdtemp()); (_h / '.ssh').mkdir(); (_h / '.ssh' / 'authorized_keys').write_text('# old key without newline')
    _h.chmod(0o777)
    _keys = _su[_su.index('chmod go-w'):_su.index('systemctl daemon-reload')].replace('sudo -u pi ', '')
    for _ in range(2):
        subprocess.run(['bash', '-euo', 'pipefail', '-c', f'type=ssh-ed25519; key=AAAA; home={_h}\n' + _keys], check=True)
    _ls = (_h / '.ssh' / 'authorized_keys').read_text().splitlines()
    check('install: home not writable by others (sshd would refuse the key)', _h.stat().st_mode & 0o022 == 0)
    check('install: key on its own line, added once', len(_ls) == 2 and _ls[0] == '# old key without newline' and _ls[1].startswith('restrict,command='))
    check('install: home folder comes from passwd, not a fixed /home/pi', 'home=$(getent passwd pi' in _su and '/home/pi/.ssh' not in _su)
    shutil.rmtree(_h)


# ---------------- motor (BenchDemo) ----------------
check('identity FW 4.0.0.0 accepted', identity_ok([0x4C52, 0x4000]))
check('identity FW 3.x accepted', identity_ok([0x4C52, 0x3000]))
check('identity FW 5.x / other RTU rejected', not identity_ok([0x4C52, 0x5000]) and not identity_ok([0x1234, 0x4000]))


def run_motor(setup=None, stop_after=1.6, board='1.8', fw=0x4000):
    link = mc.BenchDemo(fw); logs = []
    c = Client(link, 1, lambda *a: logs.append(a), 32 if board == '1.3' else 64)
    motor = mc.Motor(True, True, board=board)
    sample = lambda: (c.coils(), c.registers())
    if setup:
        setup(link)
    rid = 'a' * 32
    motor.submit('start_cw', True, rid)
    stop = threading.Event()

    def heartbeat():
        end = time.monotonic() + stop_after
        while time.monotonic() < end:
            try:
                motor.submit('heartbeat', run_id=rid)
            except ValueError:
                return
            time.sleep(.3)
        motor.submit('stop')
    t = threading.Thread(target=heartbeat); t.start()
    motor.execute(c, motor.take(), sample, stop)
    t.join()
    return motor.snapshot(), logs, link


snap, logs, link = run_motor()
writes = [a[2] for a in logs if a[0] == 'CONTROL' and a[1] == 'ACK']
check('normal CW run then STOP verified: ' + snap['message'][:70], not snap['fault'] and 'STOP logic confirmed' in snap['message'])
check('C28 overrun cleared before motion', 'C28=0' in writes and writes.index('C28=0') < writes.index('C20=65280'))
check('R13 restored after stop', writes[-1] == 'R13=0')
snap, logs, link = run_motor(lambda l: setattr(l, 'current_ma', 1400), stop_after=4)
check('overcurrent auto stop: ' + snap['message'][:60], '과전류 자동 정지' in snap['message'] and not snap['fault'])
snap, logs, link = run_motor(lambda l: setattr(l, 'current_ma', 1400), stop_after=.6)
check('overcurrent ignored during 1 s start blanking', '과전류' not in snap['message'])
snap, logs, link = run_motor(lambda l: setattr(l, 'stall', True), stop_after=4)
check('F.G missing auto stop: ' + snap['message'][:60], 'F.G 펄스 없음' in snap['message'])


def wrong_fw(l):
    orig = l.exchange
    def ex(tx):
        rx = orig(tx)
        if tx[1] == 3:
            body = bytearray(rx[:-2]); body[5:7] = (0x50, 0x00)
            from dsmc_test import frame
            return frame(bytes(body))
        return rx
    l.exchange = ex
snap, logs, link = run_motor(wrong_fw)
check('unknown FW blocks START with readable reason', '보드 식별 불일치' in snap['message'] and 'SW=0x5000' in snap['message'])
snap, logs, link = run_motor(board='1.3', fw=0x3000)
writes = [a[2] for a in logs if a[0] == 'CONTROL' and a[1] == 'ACK']
check('1.3 / FW3 run OK without C28 write: ' + snap['message'][:40], not snap['fault'] and 'STOP logic confirmed' in snap['message'] and 'C28=0' not in writes)
snap, logs, link = run_motor(board='1.8', fw=0x3000)
check('board 1.8 selected but FW 3.x -> START blocked', '보드 선택 1.8' in snap['message'] and not any(a[2] == 'C20=65280' for a in logs if a[0] == 'CONTROL'))
snap, logs, link = run_motor(board='1.3', fw=0x4000)
check('board 1.3 selected but FW 4.x -> START blocked', '보드 선택 1.3' in snap['message'])
snap, logs, link = run_motor(lambda l: setattr(l, 'b', l.b | 1 << 31), board='1.3', fw=0x3000)
check('FW3: C31 (no protection meaning) does not block', 'STOP logic confirmed' in snap['message'])
import dsmc_test
seen = []
class Spy(mc.BenchDemo):
    def exchange(self, tx):
        if tx[1] == 1: seen.append(int.from_bytes(tx[4:6], 'big'))
        return super().exchange(tx)
dsmc_test.Client(Spy(0x3000), 1, lambda *a: None, 32).coils(); dsmc_test.Client(Spy(), 1, lambda *a: None, 64).coils()
check('coil read count 32 for 1.3, 64 for 1.8', seen == [32, 64])
def latched(l):
    l.b |= 1 << 31
snap, logs, link = run_motor(latched)
check('latched C31 blocks START with clear reason', 'MCU 보호 플래그가 이미' in snap['message'] and not any(a[2] == 'C20=65280' for a in logs if a[0] == 'CONTROL'))
with patch.object(m, 'pm2_bin', return_value=''), patch.object(m.pathlib.Path, 'exists', return_value=True):
    check('PM2 daemon without pm2 binary -> error, not silently empty', 'pm2' in rejected(m.processes))
# ---------------- CAN feeder control ----------------
import dsmc_can as dc
check('fasting ON frame = 02 08 00000001 + CRC (DSMCFeed format)', dc.feeder_frame(0x02, 0x08, 1).hex() == '0208000000' + '01' + format(dc.crc16_ccitt(bytes.fromhex('020800000001')), '04x'))
check('state request frame equals existing FW query format', dc.feeder_frame(0x10, 0x80, 0) == dc.app_version_request())
base = dict(mode='command', baud=500000, sample=80, id='5', cmd='fasting_on', confirmed=True, protocol=dc.PROTOCOL, timeout=300)
wc = lambda cmd, **k: dict(base, cmd=cmd, confirm_cmd=cmd, confirm_id='5', **k)
for bad, why in [(dict(confirmed=False), 'confirm'), (dict(id='0'), 'id'), (dict(id='300'), 'id'), (dict(cmd='rm'), 'cmd'),
                 (dict(cmd='eject', value=0), 'value'), (dict(cmd='feed', value=5000), 'value'), (dict(protocol='x'), 'protocol'),
                 (dict(cmd='eject', value=True), 'bool'), (dict(cmd='eject', value=1.9), 'float'),
                 (dict(confirm_cmd='fasting_off'), 'confirm_cmd mismatch'), (dict(confirm_id='6'), 'confirm_id mismatch')]:
    try:
        dc.profile(dict(wc('fasting_on'), **bad) if 'confirm' in why else dict(wc(bad.get('cmd', 'fasting_on')), **bad)); accepted = True
    except ValueError:
        accepted = False
    assert not accepted, why
check('command profile rejects unconfirmed / bad ID / bad cmd / bad value / confirm mismatch', True)
try:
    dc.profile(dict(base, cmd='eject', value=3)); no_confirm = True
except ValueError:
    no_confirm = False
check('write without confirm_cmd/confirm_id refused server-side', not no_confirm and dc.profile(dict(base, cmd='read'))['data'] == b'')
cfg = dc.profile(wc('eject', value='3'))
check('eject value carried in frame', dc.parse_feeder(cfg['data']) == (0x03, 0x08, 3))


class FakeMCP:
    # real-path test: frames go through send()/recv() like the MCP2515 class
    def __init__(self, feeder, silent=False, ack=True):
        self.f = feeder; self.q = []; self.sent = []; self.silent = silent; self.ack = ack
    def send(self, cid, data):
        self.sent.append((cid, data))
        r = None if self.silent else self.f.reply(data)
        if r and (self.ack or not data[1] & 0x08):
            self.q.append((cid, False, False, r))
        return True
    def recv(self):
        out, self.q = self.q, []
        return out
    def errors(self): return dict(tec=0, rec=0, eflg=0)


def run_cmd(cmd, value=1, **kw):
    j = dc.Jobs(); bus = FakeMCP(j.feeder, **kw)
    j.command(bus, dc.profile(wc(cmd, value=value) if cmd != 'read' else dict(base, cmd='read')))
    return j.snapshot()['rows'], bus, j

rows, bus, j = run_cmd('fasting_on')
byname = {r[1]: r[6] for r in rows}
check('fasting ON: before read, CMD ACK, after read 절식 중', [r[1] for r in rows][:3] == ['절식 상태 (전)', 'CMD ACK', '절식 상태 (후)'] and '절식 중' in byname['절식 상태 (후)'] and '⚠' not in byname['절식 상태 (후)'] and bus.sent[0][0] == 5)
rows, bus, j2 = run_cmd('fasting_off')
check('fasting OFF: after read 절식 아님', '절식 아님' in {r[1]: r[6] for r in rows}['절식 상태 (후)'])
rows, bus, j = run_cmd('read')
check('read only: no command frame, 6 reads, F/W shown 2.1.0.2', all(d[1] == 0x80 for _, d in bus.sent) and len(rows) == 6 and rows[-1][6].startswith('2.1.0.2'))
check('FW hex digits: 0x2102 (8450) -> 2.1.0.2, 0x2106 -> 2.1.0.6', dc.fw_dotted(8450) == '2.1.0.2' and dc.fw_dotted(0x2106) == '2.1.0.6')
rows, bus, j = run_cmd('feed', 7, ack=False)
check('no command ACK -> CMD SENT + reads still shown (manual amount 7)', rows[0][1] == 'CMD SENT' and [r for r in rows if r[1] == '수동 급이량'][0][6] == '7')
rows, bus, j = run_cmd('fasting_on', silent=True)
check('silent feeder -> before-read 응답 없음 and command still sent once', rows[0][6] == '응답 없음' and any(r[1] == 'CMD SENT' for r in rows) and sum(d[1] == 0x08 for _, d in bus.sent) == 1)


class Stubborn(dc.DemoFeeder):
    # like the real feeder 127: command not acknowledged and fasting stays 1
    def __init__(self): super().__init__(); self.fasting = 1
    def reply(self, raw, cid=None):
        if raw[1] & 0x08: return None
        return super().reply(raw)
j = dc.Jobs(); j.feeder = Stubborn(); bus = FakeMCP(j.feeder)
j.command(bus, dc.profile(wc('fasting_off')))
after = {r[1]: r[6] for r in j.snapshot()['rows']}['절식 상태 (후)']
check('fasting OFF not applied -> after-read flagged ⚠: ' + after, '⚠' in after and '1 (절식 중)' in after)
# batch
rows, bus, j = None, None, dc.Jobs()
bm = FakeMCP(j.feeder)
cfg = dc.profile(dict(base, id='3-5, 9', cmd='fasting_on', confirm_cmd='fasting_on', confirm_id='3-5,9'))
j.command(bm, cfg)
rows = j.snapshot()['rows']
check('batch 3-5,9: 4 feeders x (before, cmd, after) rows, short read set', cfg['ids'] == [3, 4, 5, 9] and len(rows) == 12 and {r[0].split()[0] for r in rows} == {'3', '4', '5', '9'})
check('batch progress total matches', j.state['progress'] == 12)
for spec, conf, good in [('3-5,9', '3,4,5,9', False), ('1-255', '1-255', True), ('5-1', '5-1', False), ('0-3', '0-3', False)]:
    try:
        dc.profile(dict(base, id=spec, cmd='fasting_on', confirm_cmd='fasting_on', confirm_id=conf)); acc = True
    except ValueError:
        acc = False
    assert acc == good, (spec, conf)
check('batch confirm must be canonical ID text; ranges validated', True)
j = dc.Jobs(); bm = FakeMCP(j.feeder)
cfg = dc.profile(dict(base, id='1-50', cmd='read'))
threading.Timer(.05, j.stop.set).start(); j.command(bm, cfg)
check('stop during batch halts before the end', len({r[0] for r in j.snapshot()['rows']}) < 50)
class DeadBus(FakeMCP):
    def send(self, cid, data): self.sent.append((cid, data)); return False
j = dc.Jobs(); bus = DeadBus(j.feeder); j.command(bus, dc.profile(wc('fasting_on')))
check('dead bus: before-read gets no CAN ACK -> write never sent', bus.sent and all(d[1] == 0x80 for _, d in bus.sent) and j.snapshot()['rows'][0][6] == 'TX ERROR')
j = dc.Jobs(); bus = FakeMCP(j.feeder); j.stop.set(); j.command(bus, dc.profile(wc('eject', value=1)))
check('stop before send -> nothing transmitted', bus.sent == [])
class ErrBus(FakeMCP):
    def errors(self): return dict(tec=120, rec=0, eflg=0)
j = dc.Jobs(); bus = ErrBus(j.feeder)
try:
    j.command(bus, dc.profile(wc('fasting_on'))); raised = False
except RuntimeError:
    raised = True
check('bus error on before-read -> stopped with row, write never sent', raised and j.snapshot()['rows'][0][6] == 'CAN 오류로 중단' and not any(d[1] == 0x08 for _, d in bus.sent))
# ---------------- enter failure -> automatic rollback; restore without STM32 answers ----------------
class DeadUart(Env):
    def api(self, path, body=None):
        if path == '/api/state':
            return dict(ok=False, error='No response from STM32', age=5, port='/dev/serial0', demo=False, coils=0, motor=dict(busy=False, fault=False, message=''))
        if path == '/api/can/state':
            return dict(running=False)
        raise RuntimeError('HTTP Error 400: Bad Request')   # quiesce refused like the old server did
e = DeadUart({'DSMC': 'online', 'DSMCFeed': 'online'}); m._board = None
with tempfile.TemporaryDirectory() as d, patch.object(m, 'SESSION', pathlib.Path(d) / 's.json'), patch.object(m, 'ENV', pathlib.Path(d) / 'env'), \
     patch.object(m, 'detect_board', return_value=('1.8', 't')), patch.object(m, 'pm2_daemons', return_value=[('root', '/h')]), \
     patch.object(m, 'pm2', e.pm2), patch.object(m, 'run', e.run), patch.object(m, 'resources', e.resources), patch.object(m, 'api', e.api), \
     patch.object(m, 'server_token', return_value='ab' * 12), patch.object(m.time, 'sleep'), patch.object(m.time, 'monotonic', side_effect=itertools.count(0, 1.0).__next__):
    msg = rejected(m.enter)
    rolled = not m.SESSION.exists() and all(v['status'] == 'online' for v in e.p.values()) and e.u['status'] == 'inactive'
check('enter: STM32 silent -> clear reason: ' + msg[:70], 'STM32 응답 없음' in msg and '/dev/serial0' in msg)
check('enter failure rolls back even though quiesce is refused (STM32 silent)', rolled and '자동 복구했습니다' in msg)
class CrashEnv(Env):
    # bench unit dies right after start (Restart=no -> inactive/failed); HTTP unreachable
    def run(self, *a, **k):
        if a[:2] == ('systemctl', 'start'):
            self.calls.append('start'); self.u.update(status='failed', pid=0); return ''
        return super().run(*a, **k)
    def api(self, path, body=None):
        raise OSError('connection refused')
e = CrashEnv({'DSMC': 'online', 'DSMCFeed': 'online'}); m._board = None
with tempfile.TemporaryDirectory() as d, patch.object(m, 'SESSION', pathlib.Path(d) / 's.json'), patch.object(m, 'ENV', pathlib.Path(d) / 'env'), \
     patch.object(m, 'detect_board', return_value=('1.8', 't')), patch.object(m, 'pm2_daemons', return_value=[('root', '/h')]), \
     patch.object(m, 'pm2', e.pm2), patch.object(m, 'run', e.run), patch.object(m, 'resources', e.resources), patch.object(m, 'api', e.api), \
     patch.object(m, 'server_token', return_value='ab' * 12), patch.object(m.time, 'sleep'), patch.object(m.time, 'monotonic', side_effect=itertools.count(0, 1.0).__next__):
    msg = rejected(m.enter)
    rolled = not m.SESSION.exists() and all(v['status'] == 'online' for v in e.p.values())
check('bench crashed at start -> reason + production restored: ' + msg[:50], rolled and '실행되지 않음' in msg and '자동 복구했습니다' in msg)
class MovingEnv(Env):
    # production left a movement running: C7 stays on until the bench STOP arrives
    stops = 0
    def api(self, path, body=None):
        if path == '/api/motor':
            assert body == {'action': 'stop', 'confirmed': True}
            MovingEnv.stops += 1; return dict(ok=True)
        if path == '/api/state':
            return dict(ok=True, age=.1, demo=False, coils=0 if MovingEnv.stops else 0x80, motor=dict(busy=False, fault=False))
        return super().api(path, body)
e = MovingEnv({'DSMC': 'online', 'DSMCFeed': 'online'}); m._board = None
with tempfile.TemporaryDirectory() as d, patch.object(m, 'SESSION', pathlib.Path(d) / 's.json'), patch.object(m, 'ENV', pathlib.Path(d) / 'env'), \
     patch.object(m, 'detect_board', return_value=('1.8', 't')), patch.object(m, 'pm2_daemons', return_value=[('root', '/h')]), \
     patch.object(m, 'pm2', e.pm2), patch.object(m, 'run', e.run), patch.object(m, 'resources', e.resources), patch.object(m, 'api', e.api), \
     patch.object(m, 'server_token', return_value='ab' * 12), patch.object(m.time, 'sleep'):
    m.enter(); st = m.state()
check('motor left running by production -> one verified STOP, start succeeds', MovingEnv.stops == 1 and st.get('token') and st.get('auto_stopped'))
import time as _t


class SlowFeeders(FakeMCP):
    # only some IDs exist and they answer after ~20 ms, like the real feeder 127
    def __init__(self, feeder, present):
        super().__init__(feeder); self.present = present; self.later = []
    def send(self, cid, data):
        self.sent.append((cid, data))
        if cid in self.present:
            r = self.f.reply(data) if data[0] != 0x10 else dc.demo_response()
            if r: self.later.append((_t.monotonic() + .02, (cid, False, False, r)))
        return True
    def recv(self):
        now = _t.monotonic(); due = [x for t, x in self.later if t <= now]
        self.later = [(t, x) for t, x in self.later if t > now]
        return due
j = dc.Jobs(); bus = SlowFeeders(j.feeder, {41, 63, 127}); cfg = dc.profile(dict(mode='active', baud=500000, sample=80, start='1', end='255', timeout=300, repeat=1, confirmed=True, protocol=dc.PROTOCOL))
t0 = _t.monotonic(); j.state['running'] = True
j.run.__func__  # keep API
j.update(status='x')
res = j.pipeline_retry(bus, [(cid, cfg['data'], lambda f: f[0] == 0x10 and f[1] & 0x40) for cid in cfg['ids']], .3)
el = _t.monotonic() - t0
found = sorted(cid for (cid, _d, _w), r in zip([(c, 0, 0) for c in cfg['ids']], res) if r and r[1])
check(f'255-ID FW scan pipelined in {el:.1f} s (was ~77 s one by one), found {found}', el < 4 and found == [41, 63, 127])
j = dc.Jobs(); bus = SlowFeeders(j.feeder, {41, 63, 127}); t0 = _t.monotonic()
j.command(bus, dc.profile(dict(base, id='1-255', cmd='fasting', confirm_cmd='fasting', confirm_id='1-255')))
el = _t.monotonic() - t0
ok_ids = {r[0].split()[0] for r in j.snapshot()['rows'] if '✓' in r[6]}
check(f'batch fasting toggle on 255 IDs in {el:.1f} s, toggled {sorted(ok_ids)}', el < 8 and ok_ids == {'41', '63', '127'})
j = dc.Jobs(); j.feeder.manual = 500; bus = FakeMCP(j.feeder)
j.command(bus, dc.profile(dict(base, id='5', cmd='feed', value_from='feeder', confirm_cmd='feed', confirm_id='5')))
sent_cmd = [d for _, d in bus.sent if d[1] == 0x08]
check('feed with feeder setting: reads 0x29 (500) and sends 01 08 000001F4', len(sent_cmd) == 1 and sent_cmd[0][:6] == bytes.fromhex('0108000001F4'))
j = dc.Jobs(); j.feeder.manual = 0; bus = FakeMCP(j.feeder)
j.command(bus, dc.profile(dict(base, id='5', cmd='eject', value_from='feeder', confirm_cmd='eject', confirm_id='5')))
check('feeder setting 0 / out of range -> nothing sent', not any(d[1] == 0x08 for _, d in bus.sent) and j.snapshot()['rows'][-1][6] == '보내지 않음' or any(r[6] == '보내지 않음' for r in j.snapshot()['rows']))
class PartialDevice(SlowFeeders):
    # ID 1 is some other device: it answers only 0x29, like the real 'ID 1' on the bench; 127 is a real feeder
    def send(self, cid, data):
        if cid == 1 and data[0] != 0x29:
            self.sent.append((cid, data)); return True
        return super().send(cid, data)
j = dc.Jobs(); bus = PartialDevice(j.feeder, {1, 127}); t0 = _t.monotonic()
j.command(bus, dc.profile(dict(base, id='1,127', cmd='read')))
el = _t.monotonic() - t0
rows = j.snapshot()['rows']
check(f'state read 1,127 with a partial device in {el:.2f} s (was ~1.5 s with 300 ms phases)', el < .8 and any(r[0].startswith('127') and r[1] == 'F/W 버전' and r[6].startswith('2.1.0.2') for r in rows))
class LoseFirst(FakeMCP):
    # first transmission to each ID loses arbitration (one-shot mode -> send False), second goes through
    def __init__(self, feeder): super().__init__(feeder); self.tried = set()
    def send(self, cid, data):
        if (cid, data[0], data[1]) not in self.tried:
            self.tried.add((cid, data[0], data[1])); self.sent.append((cid, data)); return False
        return super().send(cid, data)
j = dc.Jobs(); bus = LoseFirst(j.feeder)
j.command(bus, dc.profile(dict(base, id='3', cmd='fasting', confirm_cmd='fasting', confirm_id='3')))
rows = j.snapshot()['rows']
check('lost arbitration is retried: write resent, feeder toggled ✓', sum(d[1] == 0x08 for _, d in bus.sent) == 2 and any('✓' in r[6] for r in rows) and not any(r[1] == 'TX ERROR' for r in rows))
class DieAfterWrite(FakeMCP):
    def __init__(self, feeder): super().__init__(feeder); self.writes = 0
    def send(self, cid, data):
        if data[1] == 0x08: self.writes += 1
        return super().send(cid, data)
    def errors(self): return dict(tec=120 if self.writes else 0, rec=0, eflg=0)
j = dc.Jobs(); bus = DieAfterWrite(j.feeder)
try:
    j.command(bus, dc.profile(dict(base, id='3-4', cmd='fasting', confirm_cmd='fasting', confirm_id='3-4'))); raised = False
except RuntimeError:
    raised = True
check('bus error after writes -> rows say the write may have gone out', raised and sum(r[1] == 'CMD 상태 불명' for r in j.snapshot()['rows']) == 2)
import dsmc_can as dc2
check('ID list tolerates spaces around dash and leading zeros', dc2.parse_id_list('1 - 3, 07') == [1, 2, 3, 7])
check('why_not_ready: C7/C8 set', 'C7(구동)=1' in m.why_not_ready({'service': {'status': 'active'}, 'bench': {'ok': True, 'age': .1, 'coils': 0x180}}))

import sd_clone as _sc, io as _io, contextlib as _cl
_old = _sc.running
_sc.running = lambda: True
try:
    m.restore(); _err = ''
except RuntimeError as e:
    _err = str(e)
_sc.running = _old
check('restore refused while SD clone runs: ' + _err[:30], 'SD 복제 중' in _err)
_sc.read_state = lambda: {'running': True, 'pct': 42}
_buf = _io.StringIO()
with _cl.redirect_stdout(_buf):
    m.clone_main('clone-status')
check('clone-status answers JSON without the PM2 state machine', json.loads(_buf.getvalue())['clone']['pct'] == 42)
import env_sensor as _es
_raw = bytes([0x66, 0x66, _es.crc8(b'\x66\x66'), 0x80, 0x00, _es.crc8(b'\x80\x00')])
check('SHT40 CRC (datasheet 0xBEEF -> 0x92) and decode 0x6666 -> 25.0 C', _es.crc8(b'\xbe\xef') == 0x92 and _es.decode(_raw) == (25.0, 56.5))
try:
    _es.decode(_raw[:5] + b'\x00'); _bad = False
except ValueError:
    _bad = True
check('SHT40 bad CRC rejected (no wrong numbers shown)', _bad)
_s = _es.EnvSensor(); _es.DEV = '/nonexistent/i2c-1'
_r = _s.read()
check('no /dev/i2c-1 -> skipped with reason, system untouched (no dtparam/modprobe in code)', _r['ok'] is False and _r.get('skip') and 'I2C 꺼짐' in _r['error'] and 'dtparam' not in (ROOT / 'pi' / 'env_sensor.py').read_text().split('"""', 2)[2])
print(f'\nALL {ok} PASS')
