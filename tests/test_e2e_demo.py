"""End-to-end: real dsmc_web.py (--demo) <-> lite_core.Bench over HTTP. No hardware."""
import pathlib, re, subprocess, sys, tempfile, threading, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import lite_core as core

ok = 0
def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)

logdir = tempfile.mkdtemp()
p = subprocess.Popen([sys.executable, str(ROOT / 'pi' / 'dsmc_web.py'), '--demo', '--enable-motor', '--enable-aux',
                      '--listen', '127.0.0.1', '--http-port', '18080', '--log-dir', logdir],
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    token = None
    for _ in range(50):
        line = p.stdout.readline()
        mt = re.search(r'token \(GUI\): ([0-9a-f]+)', line)
        if mt:
            token = mt.group(1)
        if 'http://' in line:
            break
    check('server started with token', token)
    b = core.Bench('127.0.0.1', token, port=18080)
    time.sleep(.5)
    s = b.state()
    _env = core.decode_state(dict(s, env=b.state().get('env')))
    check('temperature/humidity in live state: ' + dict(_env['values']).get('온습도', ''), dict(_env['values']).get('온습도') == '24.3 °C · 55.1 %')
    d = core.decode_state(s)
    check('state ok, revision 381, board 1.8', s['ok'] and s['server_revision'] == 381 and s['board'] == '1.8')
    check('FW decoded 4.0.0.0', d['values'][0][1].startswith('4.0.0.0'))
    check('64 coils read (C32 present in names)', 32 in {int(k) for k in s['bitNames']})

    # motor run with heartbeat, then stop
    rid = 'b' * 32
    b.motor('start_cw', rid)
    hb_stop = threading.Event()
    def hb():
        while not hb_stop.is_set():
            try:
                b.motor('heartbeat', rid)
            except core.BenchError:
                return
            time.sleep(.5)
    threading.Thread(target=hb, daemon=True).start()
    time.sleep(1.5)
    s = b.state(); d = core.decode_state(s)
    check('running CW with current shown', d['running'] and d['cw'] and d['current_ma'] == 420 and s['motor']['busy'])
    b.motor('stop'); hb_stop.set()
    for _ in range(40):
        s = b.state()
        if not s['motor']['busy']:
            break
        time.sleep(.1)
    check('stopped and verified: ' + s['motor']['message'][:50], not s['motor']['busy'] and not core.decode_state(s)['running'] and 'STOP logic confirmed' in s['motor']['message'])

    # lease expiry: no heartbeat -> Pi stops by itself
    rid = 'c' * 32
    b.motor('start_ccw', rid)
    time.sleep(3.2)
    s = b.state()
    check('no heartbeat -> auto stop: ' + s['motor']['message'][:40], not s['motor']['busy'] and '연결 유지' in s['motor']['message'])

    # charge
    b.motor('charge_on')
    time.sleep(.8)
    check('charge ON confirmed', 'CHARGE logic confirmed' in b.state()['motor']['message'])

    # CAN active (demo) and blocking rules
    b.can_start(dict(mode='active', baud='500000', sample='80', start='1', end='5', timeout='300', repeat='1', duration='10', extra=''))
    try:
        b.motor('start_cw', 'd' * 32); blocked = False
    except core.BenchError:
        blocked = True
    check('motor blocked while CAN runs', blocked)
    for _ in range(50):
        c = b.can_state()
        if not c['running']:
            break
        time.sleep(.1)
    check('CAN demo search: 5 APP PASS rows', len(c['rows']) == 5 and all('APP PASS' in r[1] for r in c['rows']))
    b.can_clear()
    b.can_start(dict(mode='loopback', baud='250000', sample='60', start='', end='', timeout='300', repeat='1', duration='10', extra=''))
    time.sleep(.5)
    check('CAN loopback demo done', not b.can_state()['running'])
    try:
        b.can_start(dict(mode='active', baud='999', sample='80', start='1', end='2', timeout='300', repeat='1', duration='10'))
        bad = False
    except core.BenchError as e:
        bad = 'Invalid' in str(e)
    check('invalid CAN params rejected with message', bad)
    b.can_clear()
    b.can_start(dict(mode='command', baud='500000', sample='80', id='7', cmd='fasting_on', value=1, timeout='300', confirm_cmd='fasting_on', confirm_id='7'))
    for _ in range(50):
        c = b.can_state()
        if not c['running']: break
        time.sleep(.1)
    st = [r for r in c['rows'] if r[1] == '절식 상태 (후)']
    check('feeder fasting ON over HTTP: ACK + after-read 절식 중', any(r[1] == 'CMD ACK' for r in c['rows']) and st and '절식 중' in st[0][6])
    wrong = core.Bench('127.0.0.1', 'f' * 48, port=18080)
    try:
        wrong.motor('stop'); denied = False
    except core.BenchError:
        denied = True
    check('wrong token denied', denied)
finally:
    p.terminate()
    p.wait(10)

# ---- same client against a PCB V1.3 (FW 3.0) demo server ----
p = subprocess.Popen([sys.executable, str(ROOT / 'pi' / 'dsmc_web.py'), '--demo', '--board', '1.3', '--enable-motor', '--enable-aux',
                      '--listen', '127.0.0.1', '--http-port', '18084', '--log-dir', logdir], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    token = None
    for _ in range(50):
        line = p.stdout.readline()
        mt = re.search(r'token \(GUI\): ([0-9a-f]+)', line)
        if mt: token = mt.group(1)
        if 'http://' in line: break
    b = core.Bench('127.0.0.1', token, port=18084)
    time.sleep(.5)
    s = b.state(); d = core.decode_state(s)
    check('1.3 server: board 1.3, port ttyAMA1, FW 3.0, 1.3 labels', s['board'] == '1.3' and s['port'] == '/dev/ttyAMA1' and d['values'][0][1].startswith('3.0.0.0') and d['current_ma'] is None and d['leds'][0][1] == 'ZERO' and d['leds'][3][1] == 'CURRENT SENSE')
    rid = 'e' * 32
    b.motor('start_cw', rid)
    for _ in range(4):
        time.sleep(.4); b.motor('heartbeat', rid)
    check('1.3 motor runs', core.decode_state(b.state())['running'])
    b.motor('stop')
    for _ in range(40):
        s = b.state()
        if not s['motor']['busy']: break
        time.sleep(.1)
    check('1.3 stop verified: ' + s['motor']['message'][:40], 'STOP logic confirmed' in s['motor']['message'])
finally:
    p.terminate()
    p.wait(10)

# ---- default address: IPv4 clients must get in whether or not the Pi has IPv6 ----
sys.path.insert(0, str(ROOT / 'pi'))
import dsmc_web as web
from http.server import BaseHTTPRequestHandler
class Hi(BaseHTTPRequestHandler):
    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
    def log_message(self, *a): pass
srv = web.make_server('::', 0, Hi)
import threading
threading.Thread(target=srv.serve_forever, daemon=True).start()
check('default listen address answers on 127.0.0.1 (' + type(srv).__name__ + ')', core.Bench('127.0.0.1', '', port=srv.server_address[1]).state() == {})
srv.shutdown(); srv.server_close()
allow = lambda a: web.Server6.verify_request(None, None, (a, 1, 0, 0))
check('IPv6 server: cable / IPv4 clients only, no global IPv6', all(map(allow, ('::ffff:127.0.0.1', '::ffff:192.168.0.5', 'fe80::1%eth0', '::1'))) and not allow('2001:db8::1'))
print(f'\nALL {ok} PASS')
