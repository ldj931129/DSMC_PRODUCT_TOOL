"""Easy inspection mode logic (easy_flow.py) with a simulated board: every step, PASS and FAIL paths, CSV."""
import pathlib, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import lite_core as core
import easy_flow as ef

ok = 0


def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)


class Board:
    def __init__(self):
        self.coils = 1 | 0b1110 | 1 << 12        # READY, sensors idle (active low = 1), PWR DET
        self.regs = [0x4C52, 0x4001] + [0] * 30
        self.regs[18] = 3200                      # 8.07 V
        self.regs[19] = 5
        self.regs[20] = 0
        self.env = dict(ok=True, temp=24.3, humi=55.1)
        self.busy = False
        self.can = dict(running=False, rows=[])
        self.t = 0.0

    def state(self):
        return dict(ok=True, board='1.8', coils=self.coils, regs=list(self.regs), env=self.env, age=0.12,
                    motor=dict(busy=self.busy, fault=False, message=''))


B = Board()
R = ef.Runner()
CTX = dict(connected=False, rev_ok=True, session=False, live=False, ip='192.168.0.82', registered=[41, 42], hostname='dsmc-v18-01', autosave=False)


def tick(dt=0.2, **kw):
    B.t += dt
    st = B.state() if CTX.get('live') else None
    ctx = dict(CTX, now=B.t, state=st, dec=core.decode_state(st) if st else None, can=B.can, can_running=B.can['running'], **kw)
    v = R.tick(ctx)
    for a in v['actions']:
        ACTIONS.append(a)
        if a == 'can_loopback':
            B.can = dict(running=False, rows=[['0 (0x000)', 'LOOPBACK PASS', '', '', '', '', '']])
        if a in ('motor_cw', 'motor_ccw'):
            B.busy = True; B.coils |= 1 << 7; B.coils = (B.coils | 1 << 6) if a == 'motor_cw' else (B.coils & ~(1 << 6)); B.regs[20] = 420
            B.cnt = 0; B.dirn = 1 if a == 'motor_cw' else -1      # like goFW/goBW: TIM3->CNT = 0
        if a == 'motor_stop':
            B.busy = False; B.coils &= ~(1 << 7); B.regs[20] = 0
        if a == 'feeder_scan':          # only 41 and 63 answer on the bus
            B.can = dict(running=False, rows=[['41 (0x029)', 'APP PASS', '0x029', '', 1, '', '2.1.0.2'], ['63 (0x03F)', 'APP PASS', '0x03F', '', 1, '', '2.1.0.2']]
                         + [[f'{i} (0x{i:03X})', 'NO RESPONSE', '', '', '', '', '—'] for i in range(1, 256) if i not in (41, 63)]
                         + [['291 (0x123)', 'APP PASS', '0x123', '', 1, '', '—']])      # noise frame from a bad cable
        if a == 'feeder_read':          # FAIL_LEFT[id] = how many more reads that feeder misses
            READ_IDS.append(R.feeder_target[:])
            rows = []
            for i in R.feeder_target:
                miss = FAIL_LEFT.get(i, 0) > 0
                FAIL_LEFT[i] = FAIL_LEFT.get(i, 0) - 1
                rows.append([f'{i} (0x{i:03X})', 'F/W 버전', '', '', 0, '', '응답 없음' if miss else '2.1.0.2'])
                if not miss:
                    rows.append([f'{i} (0x{i:03X})', '절식 상태', '', '', 0, '', f'{FSTATE.get(i, 0)} (x)'])
            B.can = dict(running=False, rows=rows)
        if a == 'feeder_fasting':      # like the real feeder: toggles; NOACK feeders stay silent
            FAST_IDS.append((R.local['fast_req'], R.feeder_target[:]))
            rows = []
            for i in R.feeder_target:
                if i in NOACK:
                    rows.append([f'{i} (0x{i:03X})', 'NO RESPONSE', '', '', '', '', '응답 없음'])
                    continue
                FSTATE[i] = FSTATE.get(i, 0) ^ 1
                rows += [[f'{i} (0x{i:03X})', 'CMD ACK', '', '', 0, '', '절식 (토글) 응답 OK'], [f'{i} (0x{i:03X})', '절식 상태', '', '', 0, '', f'{FSTATE[i]} ({"절식 중" if FSTATE[i] else "급이 (절식 아님)"})']]
            B.can = dict(running=False, rows=rows)
    if B.busy:                      # turning: encoder runs (signed count, high word in R8)
        B.cnt = getattr(B, 'cnt', 0) + 30 * getattr(B, 'dirn', 1)
        u = B.cnt & 0xFFFFFFFF; B.regs[7] = u & 0xFFFF; B.regs[8] = u >> 16
    return v


ACTIONS = []
READ_IDS = []
FAST_IDS = []
FAIL_LEFT = {}
NOACK = set()
FSTATE = {}
v = tick()
check('1 connect: tells to plug in the new board + Pi, button [장비 찾기 · 연결]', v['title'] == 'Pi 연결' and v['action'] == '장비 찾기 · 연결' and v['action_on'] and '새 보드' in v['say'])
R.press(); v = tick()
check('[장비 찾기 · 연결] -> find action (IP auto search)', 'find' in ACTIONS)
v = tick(searching=True)
check('while searching: says so, no button', '찾는 중' in v['say'] and not v['action'])
v = tick(install_needed=True)
check('brand-new Pi (service key refused, not connected) -> [설치 / 업데이트] in step 1', v['action'] == '설치 / 업데이트' and v['action_on'] and '새 Pi' in v['say'] and '비밀번호' in v['hint'])
R.press(); tick(install_needed=True)
check('new Pi: button sends install (not find)', ACTIONS[-1] == 'install')
v = tick(install_needed=True, installing=True, busy=True)
check('while installing: says so, button off', '설치하는 중' in v['say'] and not v['action_on'])
v = tick(install_needed=True, install_error='Pi 비밀번호 인증 실패')
check('install failed -> says so, offers the button again', '설치하지 못했습니다' in v['say'] and v['action'] == '설치 / 업데이트' and v['action_on'] and '비밀번호' in v['hint'])
v = tick()
check('install no longer needed -> back to [장비 찾기 · 연결]', v['action'] == '장비 찾기 · 연결')
CTX.update(connected=True, rev_ok=False); v = tick()
check('new / old Pi server -> [설치 / 업데이트] button in the step', '설치 / 업데이트' in v['say'] and v['action'] == '설치 / 업데이트')
CTX.update(session=True); v = tick()
check('old Pi + leftover session -> [운영 복구] first (install is blocked)', '운영 복구' in v['say'] and v['action'] == '운영 복구' and v['action_on'])
R.press(); tick()
check('button sends restore', 'restore' in ACTIONS)
CTX.update(session=False); v = tick()
check('after restore -> [설치 / 업데이트] button', v['action'] == '설치 / 업데이트' and v['action_on'])
R.press(); tick()
check('button sends install', 'install' in ACTIONS)
CTX.update(rev_ok=True); v = tick()
check('connected -> step 2 검사 시작 automatically', v['title'] == '검사 시작' and v['steps'][0][1] == 'pass')
R.press(); tick()
check('[검사 시작] -> enter action', 'enter' in ACTIONS)
CTX.update(session=True, live=True); v = tick(); v = tick()
check('session + STM32 live -> step 3 자동 점검 started, loopback requested', v['title'] == '기본 자동 점검' and 'can_loopback' in ACTIONS)
for _ in range(3):
    v = tick()
items = {a: (b, c) for a, b, c in v['items']}
check('auto checks all PASS: ' + str({k: s for k, (x, s) in items.items()}), all(items[k][1] == 'PASS' for k in ('STM32 응답', 'FW 버전', '모터 전원 감지', '보호 플래그', 'CAN 칩 (루프백)', '온습도 센서')) and items['CAN ID (DIP)'] == ('5', 'INFO'))
check('battery not checked any more, env shown', not any('배터리' in k for k in items) and items['온습도 센서'][0] == '24.3 °C · 55.1 %')
check('[다음] enabled after auto check', v['next_on'])
R.next(); v = tick()
check('4 sensors: asks ZP first', v['title'] == '위치 센서' and 'ZP(원점) 센서에 자석을 대세요' == v['say'] and [t[3] for t in v['tiles']] == ['now', 'todo', 'todo'])
B.coils &= ~(1 << 1); v = tick()          # magnet on ZP (active low)
check('ZP detected -> PASS, now SP', v['tiles'][0][3] == 'pass' and 'SP(시작 위치)' in v['say'])
B.coils |= 1 << 1
B.coils &= ~(1 << 2); v = tick(); B.coils |= 1 << 2
B.coils &= ~(1 << 3); v = tick(); B.coils |= 1 << 3; v = tick()
check('SP, EP detected -> sensors PASS', v['steps'][3][1] == 'pass' and all(t[3] == 'pass' for t in v['tiles']))
# stuck sensor on retry: already detected at start must not pass
R.retry(); B.coils &= ~(1 << 1); v = tick(); v = tick()
check('sensor stuck "detected" at start -> not PASS, asks to remove magnet', '이미 감지 중' in v['say'] and v['tiles'][0][3] == 'now')
B.coils |= 1 << 1; tick(); B.coils &= ~(1 << 1); tick(); B.coils |= 1 << 1
for n in (2, 3):
    B.coils &= ~(1 << n); tick(); B.coils |= 1 << n
v = tick()
R.next(); v = tick()
check('5 motor: needs a press, shows plan', v['title'] == '모터 CW · CCW' and v['action'] == '모터 시험 시작' and v['action_on'])
R.press()
for _ in range(120):
    v = tick()
    if R.status['motor'] in ('pass', 'fail'):
        break
items = {a: (b, c) for a, b, c in v['items']}
check('CW then CCW ran and stopped, both counted from 0 (CCW counts down): ' + items['모터 CW'][0] + ' / ' + items['모터 CCW'][0], items['모터 CCW'][0].startswith('펄스 ') and int(items['모터 CCW'][0].split()[1]) > 100 and ACTIONS.count('motor_cw') == 1 and ACTIONS.count('motor_ccw') == 1 and ACTIONS.count('motor_stop') >= 2 and items['모터 CW'][1] == 'PASS' and items['모터 CCW'][1] == 'PASS')
check('CCW starts only after CW stopped (pause between)', ACTIONS.index('motor_ccw') > ACTIONS.index('motor_stop'))
R.next()
for _ in range(10): v = tick(dt=1.0)
items = {a: (b, c) for a, b, c in v['items']}
check('6 feeder: scan 1~255 first, then talk only to the found 41,63: ' + items['급이기 통신'][0], ACTIONS.index('feeder_scan') < ACTIONS.index('feeder_read') and READ_IDS[-1] == [41, 63])
check('feeder table: only 41,63 (291 from a bad cable ignored), with ID, FW and result', [ (f['id'], f['fw'], f['st']) for f in v['feeders']] == [(41, '2.1.0.2', 'ok'), (63, '2.1.0.2', 'ok')] and 'FW 2.1.0.2 × 2' in core.feeder_cards_html(v['feeders']))
check('registered list ignored: 41,63 both talk -> 통신 PASS, IDs + FW shown: ' + items['급이기 통신'][0], items['급이기 통신'][1] == 'PASS' and items['급이기 통신'][0] == '통신 성공' and R.info['feeders'] == '2대 찾음: 41,63 (FW 2.1.0.2)')
check('fasting is NOT sent by itself: ON/OFF buttons wait', v['fasting'] is True and not FAST_IDS and items['급이기 절식'][1] == 'WAIT' and not v['next_on'])
NOACK = {63}
R.fasting(True)
for _ in range(5): v = tick(dt=1.0)
items = {a: (b, c) for a, b, c in v['items']}
check('[절식 ON] -> toggle to 41,63 (both 해제); 63 no ACK -> FAIL naming it: ' + items['급이기 절식'][0], FAST_IDS[-1] == ('on', [41, 63]) and items['급이기 절식'][1] == 'FAIL' and 'ACK 없음 63' in items['급이기 절식'][0])
NOACK = set()
R.fasting(False)
for _ in range(5): v = tick(dt=1.0)
items = {a: (b, c) for a, b, c in v['items']}
check('[절식 OFF] -> only 41 is 절식 now, so only 41 toggled; 63 already 해제: ' + items['급이기 절식'][0], FAST_IDS[-1] == ('off', [41]) and items['급이기 절식'] == ('절식 OFF ACK 1/1대 · 이미 해제 1대', 'PASS') and v['steps'][5][1] == 'pass' and FSTATE == {41: 0})
R.fasting(False)
for _ in range(5): v = tick(dt=1.0)
check('[절식 OFF] again: all already 해제 -> nothing sent, PASS', len(FAST_IDS) == 2 and {a: (b, c) for a, b, c in v['items']}['급이기 절식'] == ('이미 모두 해제 (보내지 않음)', 'PASS'))
NOACK = {63}; R.fasting(True)
for _ in range(5): v = tick(dt=1.0)
NOACK = set()
R.next(); v = tick()
check('7 result: overall FAIL (feeder), one big [다음 장비 검사 ▶]', v['overall'] == 'FAIL' and v['action'] == '다음 장비 검사 ▶' and v['action_on'] and '불합격' in v['say'])
check('result names the failed items: ' + v['hint'].splitlines()[0], v['hint'].startswith('불합격 항목: ') and '급이기 절식' in v['hint'].splitlines()[0])
tmp = tempfile.mkdtemp()
path = ef.save_csv(R.record(dict(ip='192.168.0.82')), tmp)
path = ef.save_csv(R.record(dict(ip='192.168.0.82')), tmp)
text = pathlib.Path(path).read_text(encoding='utf-8-sig')
check('CSV: one header + one row per save, hostname/CAN ID/FW in it', text.count('시각') == 1 and text.count('dsmc-v18-01') == 2 and ',5,' in text and '4.0.0.1' in text and 'FAIL' in text)
R.press(); v = tick()
check('[다음 장비 검사 ▶] -> next_unit action (restore + save + disconnect in the UI)', 'next_unit' in ACTIONS)

# second run: things fail
B2 = Board(); B.__dict__.update(B2.__dict__); B.regs[18] = 0; B.env = dict(ok=False, error='온습도 센서(0x44) 응답 없음'); B.coils &= ~(1 << 12)
R.reset(); ACTIONS.clear(); CTX.update(session=True, live=True)
B.can = dict(running=False, rows=[])
for _ in range(60):
    v = tick()
items = {a: (b, c) for a, b, c in v['items']}
check('auto: no sensor, PWR OFF, no loopback answer -> those FAIL', items['온습도 센서'][1] == 'FAIL' and items['모터 전원 감지'] == ('OFF', 'FAIL') and v['steps'][2][1] == 'fail')
check('finished step (auto, failed) shows ONE big centre [다음 단계 ▶]', v['action'] == '다음 단계 ▶' and v['action_on'] and '다음 단계' in v['say'])
R.press(); v = tick(); t0 = B.t
check('centre [다음 단계 ▶] moves on to the sensor step', v['title'] == '위치 센서' and v['action'] != '다음 단계 ▶')
for _ in range(170):
    v = tick()
check('sensor never seen for 30 s -> FAIL and moves on', {a: c for a, b, c in v['items']}['ZP 센서'] == 'FAIL')
R.fail_and_next(); v = tick()
check('[FAIL 처리하고 다음] -> remaining sensors FAIL, now motor step', v['title'] == '모터 CW · CCW' and {a: c for a, b, c in v['items']}['EP 센서'] == 'FAIL')
check('motor refuses to start with PWR OFF', not v['action_on'] and '모터 전원 OFF' in v['say'])
CTX['registered'] = []
R.fail_and_next()
for _ in range(10): v = tick(dt=1.0)
R.fasting(True)
for _ in range(5): v = tick(dt=1.0)
check('second run: scan finds 41,63, both answer, fasting ON ACK -> PASS', v['steps'][5][1] == 'pass' and {a: c for a, b, c in v['items']}['급이기 통신'] == 'PASS')
# ---- feeder retries: 63 misses 2 reads -> auto retry gets it
def feeder_step_again(n=40):
    R.goto(5); READ_IDS.clear(); FAST_IDS.clear(); FSTATE.clear()
    for _ in range(n):
        v = tick(dt=1.0)
        if R.local.get('phase') in ('done', 'wait_retry', 'fasting'):
            break
    return v
FAIL_LEFT.clear(); FAIL_LEFT[63] = 2
v = feeder_step_again()
it = {a: (b, c) for a, b, c in v['items']}
check('63 misses twice -> retried only 63 automatically, then PASS: ' + str(READ_IDS), READ_IDS == [[41, 63], [63], [63]] and it['급이기 통신'][1] == 'PASS')
FAIL_LEFT.clear(); FAIL_LEFT[63] = 99
v = feeder_step_again()
check('after 3 automatic retries it stops and asks for [재시도]: ' + v['say'], len(READ_IDS) == 4 and v['action'] == '재시도' and v['action_on'] and R.local['phase'] == 'wait_retry' and v['fasting'] is None)
R.press()
for _ in range(10):
    v = tick(dt=1.0)
    if R.local.get('phase') in ('done', 'fasting'): break
it = {a: (b, c) for a, b, c in v['items']}
check('[재시도] fails again -> FAIL, says feeder or DSMC may be bad: ' + it['급이기 통신'][0], READ_IDS[-1] == [63] and len(READ_IDS) == 5 and it['급이기 통신'][1] == 'FAIL' and it['급이기 통신'][0] == '통신 실패' and '급이기 또는 DSMC 불량' in R.info['feeders'])
R.fasting(True)
for _ in range(5): v = tick(dt=1.0)
check('fasting goes only to the one that communicated (41); step stays FAIL', FAST_IDS[-1] == ('on', [41]) and v['steps'][5][1] == 'fail')
FAIL_LEFT.clear(); FAIL_LEFT[63] = 4
v = feeder_step_again(); R.press()
for _ in range(10):
    v = tick(dt=1.0)
    if R.local.get('phase') in ('done', 'fasting'): break
it = {a: (b, c) for a, b, c in v['items']}
check('[재시도] works -> 통신 PASS', it['급이기 통신'][1] == 'PASS' and R.local['ok_ids'] == {41, 63})
FAIL_LEFT.clear()

# ---- motor safety
def motor_run_until(cond, n=80):
    for _ in range(n):
        v = tick()
        if cond(): return v
    return v

def fresh_motor_step():
    B.__dict__.update(Board().__dict__); CTX.update(session=True, live=True, registered=[41])
    R.reset(); R.goto(4); R.status.update(connect='pass', enter='pass', auto='pass', sensors='pass'); ACTIONS.clear()
    v = tick(); R.press(); return v

fresh_motor_step()
motor_run_until(lambda: B.busy)
R.abort('중단됨 (Esc)'); tick(); ACTIONS_after = list(ACTIONS)
for _ in range(30): tick()
check('Esc during CW: motor stopped, CCW never started, both FAIL "중단됨"', 'motor_stop' in ACTIONS and 'motor_ccw' not in ACTIONS and R.items['cw'][1] == 'FAIL' and '중단' in R.items['ccw'][0] and R.status['motor'] == 'fail')

fresh_motor_step()
motor_run_until(lambda: B.busy)
CTX['live'] = False
for _ in range(5): tick()
CTX['live'] = True
for _ in range(20): tick()
check('STM32 drops out mid-run: stop sent, FAIL "응답 끊김", no CCW', 'motor_stop' in ACTIONS and 'motor_ccw' not in ACTIONS and '끊겨' in R.items['cw'][0])

class Stuck(Board):
    pass
fresh_motor_step()
_stop = ACTIONS.count('motor_stop')
motor_run_until(lambda: B.busy)
# motor ignores STOP: keep it running
orig_tick = tick
def stuck_tick(dt=0.2, **kw):
    v = orig_tick(dt, **kw); B.busy = True; B.coils |= 1 << 7; return v
for _ in range(60): stuck_tick()
check('motor does not stop: STOP re-sent, test ends, CCW never started', ACTIONS.count('motor_stop') >= 2 and 'motor_ccw' not in ACTIONS and R.status['motor'] == 'fail' and '멈추지 않아' in R.items['ccw'][0])
B.busy = False; B.coils &= ~(1 << 7)

fresh_motor_step()
motor_run_until(lambda: B.busy)
R.retry(); tick()
check('[다시] during the run sends STOP first', 'motor_stop' in ACTIONS)

# ---- inspection settings
cfg = ef.make_cfg({'items': {'env': False, 'zp': False, 'sp': False, 'ep': False, 'ccw': False, 'stm': False, 'bogus': True},
                   'temp_min': 'x', 'temp_max': 999, 'sensor_timeout': 1, 'cur_min': 2000})
check('settings sanitised: STM32 forced on, bad numbers -> default/clamped', cfg['items']['stm'] and 'bogus' not in cfg['items'] and cfg['temp_min'] == -10.0 and cfg['temp_max'] == 125 and cfg['sensor_timeout'] == 5 and cfg['cur_min'] < cfg['cur_max'])
B.__dict__.update(Board().__dict__); B.env = dict(ok=False, error='없음'); CTX.update(session=True, live=True, registered=[41])
cfg = ef.make_cfg({'items': {'env': False, 'zp': False, 'sp': False, 'ep': False, 'ccw': False}})
R = ef.Runner(cfg); ACTIONS.clear()
for _ in range(20):
    v = tick()
items = {a: c for a, b, c in v['items']}
check('temp/humidity check off -> not checked at all (no FAIL without sensor)', '온습도 센서' not in items and v['steps'][2][1] == 'pass')
R.next(); v = tick()
check('all three sensors off -> step skipped', v['steps'][3][1] == 'skip' and '꺼 둔 단계' in v['say'])
R.next(); v = tick(); R.press()
for _ in range(60):
    v = tick()
    if R.status['motor'] in ('pass', 'fail'): break
check('CCW off -> only CW runs, motor PASS', ACTIONS.count('motor_cw') == 1 and 'motor_ccw' not in ACTIONS and R.status['motor'] == 'pass' and '모터 CCW' not in {a for a, b, c in v['items']})
c2 = ef.make_cfg({'temp_min': 25.0, 'temp_max': 60.0})
R2 = ef.Runner(c2); B.env = dict(ok=True, temp=24.3, humi=55.1); R = R2; ACTIONS.clear()
for _ in range(15):
    v = tick()
check('temperature limit 25~60 °C: 24.3 °C FAIL', {a: c for a, b, c in v['items']}['온습도 센서'] == 'FAIL')
check('settings change mid-inspection waits for [처음부터]', R2.set_cfg(cfg) is False and R2.cfg['temp_min'] == 25.0 and (R2.reset() or R2.cfg['items']['env'] is False))
fp = pathlib.Path(tempfile.mkdtemp()) / 'dsmc_inspect.json'
ef.save_cfg_file(cfg, fp)
check('settings file save -> load gives the same settings', ef.load_cfg_file(fp) == cfg)
bad = fp.with_name('other.json'); bad.write_text('{"a": 1}', encoding='utf-8')
try:
    ef.load_cfg_file(bad); refused = False
except ValueError:
    refused = True
check('a random JSON file is refused', refused)
# ---- DEEPFEED tabs: same IC, different bus; broadcast search only, same Pi for many boards
check('products: DSMC tab = 500k/80, DEEPFEED 임신사 = 500k/80, 분만사 = 250k/60',
      ef.Runner().bus() == ('500000', '80') and ef.Runner(product='feed_g').bus() == ('500000', '80') and ef.Runner(product='feed_f').bus() == ('250000', '60'))
B.__dict__.update(Board().__dict__); ACTIONS.clear()
CTX.update(connected=True, rev_ok=True, session=False, live=False)
R = ef.Runner(cfg, product='feed_f')
v = tick()
check('DEEPFEED 분만사: 4 steps, connected Pi -> straight to [검사 시작]: ' + v['say'], [n for n, _ in v['steps']] == ['Pi 연결', '검사 시작', '급이기 통신', '결과 확인'] and v['action'] == '검사 시작' and v['bus'] == '250 kbps / 60%')
CTX.update(session=True, live=False)            # no STM32 needed for a feeder board
for _ in range(20):
    v = tick()
    if R.status['feeder'] in ('pass', 'fail'):
        break
items = {a: (b, c) for a, b, c in v['items']}
check('DEEPFEED: session without STM32 -> broadcast search, no per-ID read, no fasting: ' + str(items),
      'feeder_scan' in ACTIONS and 'feeder_read' not in ACTIONS and items.get('급이기 통신') == ('통신 성공', 'PASS') and '급이기 절식' not in items and v['steps'][2][1] == 'pass')
check('DEEPFEED: found 41,63 listed with FW, CSV text carries the bus', [f['id'] for f in v['feeders']] == [41, 63] and R.info['feeders'].startswith('250 kbps / 60% · 2대 찾음'))
R.next(); v = tick()
check('DEEPFEED result: [다음 급이기 검사 ▶] + quiet [검사 끝내기 · 운영 복구]', v['action'] == '다음 급이기 검사 ▶' and v['alt'] == '검사 끝내기 · 운영 복구' and v['overall'] == 'PASS')
rec = R.record(dict(ip='10.0.0.5'))
check('DEEPFEED CSV row: kind, bus, verdict, feeder list (no DSMC columns)', rec['검사'] == 'DEEPFEED 분만사' and rec['통신'] == '250 kbps / 60%' and rec['급이기_통신'] == 'PASS 통신 성공' and 'STM32 응답' not in rec)
R.press(); v = tick()
check('[다음 급이기 검사 ▶] -> next_feeder action (UI saves, keeps the Pi session)', 'next_feeder' in v['actions'] or 'next_feeder' in ACTIONS)
R.press_alt(); v = tick()
check('[검사 끝내기 · 운영 복구] -> next_unit (restore + save + disconnect)', 'next_unit' in ACTIONS)
R.next_feeder(); ACTIONS.clear(); v = tick(); v = tick()
check('next board: results cleared, same Pi -> searching again right away', 'feeder_scan' in ACTIONS and R.key() == 'feeder' and not any(st == 'PASS' for _, _, st in v['items']))
# nothing answers (wrong tab / no feeder): auto re-search 3x, then [재시도], then FAIL
orig = B.__class__
def silent_scan():
    B.can = dict(running=False, rows=[[f'{i} (0x{i:03X})', 'NO RESPONSE', '', '', '', '', '—'] for i in range(1, 256)])
R = ef.Runner(cfg, product='feed_g'); ACTIONS.clear()
for _ in range(80):
    v = tick()
    if ACTIONS and ACTIONS[-1] == 'feeder_scan':
        silent_scan(); ACTIONS.append('scanned')
    if v['action'] == '재시도':
        break
check('DEEPFEED: no answer -> searched 4 times, then [재시도]: ' + v['say'], ACTIONS.count('feeder_scan') == 1 + R.AUTO_RETRIES and v['action'] == '재시도' and '임신사 / 분만사' in v['hint'])
R.press()
for _ in range(20):
    v = tick()
    if ACTIONS[-1] == 'feeder_scan':
        silent_scan(); ACTIONS.append('scanned')
    if R.status['feeder'] in ('pass', 'fail'):
        break
check('[재시도] still nothing -> 급이기 통신 FAIL', R.status['feeder'] == 'fail' and {a: c for a, b, c in v['items']}['급이기 통신'] == 'FAIL')
p2 = pathlib.Path(ef.save_csv(R.record(dict(ip='x')), tempfile.mkdtemp(), ef.PRODUCTS['feed_g']['file']))
check('DEEPFEED CSV goes to its own daily file: ' + p2.name, p2.name.startswith('DEEPFEED_임신사_검사결과_'))
# ---- SD 복제 tab: no inspection, only copies the card
R = ef.Runner(cfg, product='clone'); ACTIONS.clear()
CTX.update(connected=True, rev_ok=True, session=False, live=False, clone=dict(done=True, phase='완료'))      # an old finished copy
v = tick()
check('SD 복제: 4 steps, [복제 준비]: ' + v['say'], [n for n, _ in v['steps']] == ['Pi 연결', '복제 준비', 'SD 복제', '완료'] and v['action'] == '복제 준비')
CTX.update(session=True); v = tick()
check('ready: [복제 시작] + quiet finish; the old finished copy is not taken for this one', v['action'] == '복제 시작' and v['alt'] == '끝내기 · 운영 복구' and R.key() == 'clone')
R.press(); v = tick(); R.press(); v = tick()
check('press -> card check once, no second start', ACTIONS.count('clone_scan') == 1 and not v['action'])
R.clone_stopped('카드 없음'); v = tick()
check('no card -> reason shown, button back', v['hint'] == '카드 없음' and v['action'] == '복제 시작')
R.press(); tick(); CTX['clone'] = dict(running=True, pct=45, phase='파일 복사', copied=2e9, used=4e9); R.clone_started(); v = tick()
check('copying: %, warning, only [복제 중지]: ' + v['say'], '45%' in v['say'] and v['warn'] and not v['action'] and v['alt'] == '복제 중지')
CTX.update(connected=False); v = tick(clone_lost=True)
check('Pi lost while copying -> stays here and says so', R.key() == 'clone' and '통신' in v['hint'])
CTX.update(connected=True); R.press_alt(); tick()
check('[복제 중지] -> clone_cancel, never restore', ACTIONS[-1] == 'clone_cancel' and 'next_unit' not in ACTIONS)
CTX['clone'] = dict(running=False, done=False, phase='실패', error='e2fsck'); v = tick()
check('failed copy -> not 완료, reason + try again', R.key() == 'clone' and '실패: e2fsck' in v['hint'] and v['action'] == '복제 시작')
CTX['clone'] = dict(running=True, pct=1); tick(); CTX['clone'] = dict(running=False, done=True, phase='완료', warn='rsync 23'); v = tick()
check('done -> 완료: take the card out, warning passed on, nothing to save', R.key() == 'result' and '새 카드를 빼세요' in v['say'] and 'rsync 23' in v['hint'] and not R.items and 'save_csv' not in ACTIONS)
R.press(); v = tick(); v = tick()
check('[다음 카드 복제] -> same Pi, ready again', R.key() == 'clone' and v['action'] == '복제 시작')
R.press_alt(); tick()
check('[끝내기 · 운영 복구] -> next_unit', ACTIONS[-1] == 'next_unit')
# ---- 1.9.15 점검에서 찾은 오류
CTX.pop('clone', None); CTX.update(connected=True, session=True, live=True); R = ef.Runner(); tick()
fresh_motor_step(); motor_run_until(lambda: B.busy); n = ACTIONS.count('motor_stop')
R.reset(); tick()
check('[이 장비 다시 검사] while the motor turns -> STOP sent', ACTIONS.count('motor_stop') == n + 1 and not B.busy)
fresh_motor_step(); motor_run_until(lambda: B.busy); n = ACTIONS.count('motor_stop')
R.set_product('clone'); tick()
check('changing the tab while the motor turns -> STOP sent', ACTIONS.count('motor_stop') == n + 1)
R.set_product('dsmc')


def motor_ends_itself(msg):
    """CW runs 4 s with good pulses / current, then stops by itself with this Pi message."""
    fresh_motor_step(); motor_run_until(lambda: B.busy)
    for _ in range(18): tick()
    B.busy = False; B.coils &= ~(1 << 7); B.regs[20] = 0
    real = B.state; B.state = lambda: dict(real(), motor=dict(busy=False, fault=False, message=msg))
    tick(); tick(); del B.state
    return R.items['cw']


check('current / FG protection cut the run short -> FAIL, never PASS: ' + motor_ends_itself('과전류 자동 정지 | STOP logic confirmed')[0], R.items['cw'][1] == 'FAIL' and '도중에 멈춤' in R.items['cw'][0])
check('reached a position sensor -> still a normal end: ' + motor_ends_itself('마그네틱 센서 감지: END | STOP logic confirmed')[0], R.items['cw'][1] == 'PASS')


def feeder_with(can_after, **ctx):
    """Feeder step whose CAN job never really runs (can_after = what the Pi reports)."""
    global tick
    B.__dict__.update(Board().__dict__); CTX.update(session=True, live=True); R.reset(); R.goto(5); ACTIONS.clear(); t = B.t
    for _ in range(12):
        B.can = can_after; B.t += 1.0; st = B.state()
        v = R.tick(dict(CTX, now=B.t, state=st, dec=core.decode_state(st), can=B.can, can_running=B.can['running'], **ctx)); ACTIONS.extend(v['actions'])
    return v


OLD = [['41 (0x029)', 'APP PASS', '0x029', '', 1, '', '2.1.0.2']]
v = feeder_with(dict(running=False, rows=OLD, status='Done'), can_error='CAN busy')
check('CAN job refused -> old rows are not taken as this board: ' + R.items['feeder'][0], R.items['feeder'][1] == 'FAIL' and '검사 못 함' in R.items['feeder'][0] and '검사하지 못했습니다' in v['say'])
v = feeder_with(dict(running=False, rows=[], status='ERROR: MCP2515 mode change failed'))
check('CAN chip error -> says the test could not run, not "feeder bad"', '검사 못 함' in R.items['feeder'][0] and ACTIONS.count('feeder_scan') == 1)
v = feeder_with(dict(running=True, rows=OLD))
check('another CAN job running -> waits, starts nothing', not ACTIONS and '기다리는 중' in v['say'])
v = feeder_with(dict(running=False, rows=OLD), bench=False)
check('no bench server -> waits, starts nothing', not ACTIONS and R.status['feeder'] == 'running')
R = ef.Runner(ef.make_cfg({'items': {'feeder': False}})); FAST_IDS.clear(); FSTATE.clear(); FSTATE[41] = 1; READ_IDS.clear()
B.__dict__.update(Board().__dict__); R.goto(5)
for _ in range(10): v = tick(dt=1.0)
R.fasting(True)
for _ in range(6): v = tick(dt=1.0)
check('only 절식 on: state is read first, a feeder already 절식 중 is not toggled off', FAST_IDS == [('on', [63])] and FSTATE == {41: 1, 63: 1} and R.items['fasting'][1] == 'PASS' and 'feeder' not in R.items)
R = ef.Runner(); R.reset(); B.can = dict(running=True, rows=[['0', 'LOOPBACK PASS', '', '', '', '', '']]); ACTIONS.clear()
v = tick(); v = tick()
check('auto step: earlier CAN job running -> loopback waits, old result not used', 'can_loopback' not in ACTIONS and R.items['loop'][1] == 'WAIT')
R.goto(3); tick(); CTX['live'] = False
for _ in range(60): tick(dt=1.0)
CTX['live'] = True; tick()
check('sensor time only counts while the board answers', R.items['zp'][1] == 'WAIT')
R.goto(6); tick(); R.saved_path = 'x.csv'; R.goto(3); tick()
check('retest after the result -> judged and saved again', R.saved_path == '' and R.status['result'] == 'pending')
v = R.tick(dict(connected=False, install_needed=True, pi_error='timed out', now=B.t)) if not R.goto(0) else None
check('Pi state unknown is not called a new Pi: ' + v['say'], '새 Pi' not in v['say'] and v['action'] == '설치 / 업데이트')
# ---- 별도 검토에서 찾은 경우
fresh_motor_step(); motor_run_until(lambda: B.busy)
while R.local['phase'] == 'run_cw': tick()
_real = B.state; B.state = lambda: dict(_real(), motor=dict(busy=False, fault=False, message='MOTOR POWER DET LOW | STOP logic confirmed'))
tick(); tick(); del B.state
check('protection stop right at the end of the run time -> FAIL too: ' + R.items['cw'][0], R.items['cw'][1] == 'FAIL')
check('normal ends are not "cut short"', not any(ef.cut_short(x) for x in ('', 'STOP 요청 | STOP logic confirmed', 'STOP logic confirmed', 'MCU 자체 정지 (거리 / 내부 조건 미확정) | encoder changed=True | 최대 전류 420 mA | STOP logic confirmed')))
fresh_motor_step(); R.reset(); R.goto(5); FSTATE.clear(); NOACK.clear()
for _ in range(10): tick(dt=1.0)
R.fasting(True); tick(dt=1.0); tick(dt=1.0); tick(dt=1.0)
assert R.status['feeder'] == 'pass', R.items
R.fasting(False)
check('절식 sent again: cannot go on before the answer', R.status['feeder'] == 'running')
v = feeder_with(dict(running=False, rows=[], status='ERROR: TX timeout'))
check('TX timeout (short on the board under test) -> retried like no answer, not blamed on the equipment', '검사 못 함' not in R.items['feeder'][0])
R.reset(); R.goto(5); ACTIONS.clear()
def scan_tick(dt, **ctx):
    B.t += dt; st = B.state()
    return R.tick(dict(CTX, now=B.t, state=st, dec=core.decode_state(st), can=dict(running=True, rows=[]), can_running='scan_t' in R.local, **ctx))
scan_tick(1); scan_tick(1)
for _ in range(20): scan_tick(1, bench=False)
check('LAN lost during the search -> waits', R.items['feeder'][1] == 'WAIT')
for _ in range(45): scan_tick(1, bench=False)
check('... and in the end says the test could not run, not a bad feeder: ' + R.items['feeder'][0], '검사 못 함' in R.items['feeder'][0])
fresh_motor_step(); motor_run_until(lambda: R.local.get('cw_seen') is not None)
for _ in range(20): tick()
B.busy = False; B.coils &= ~(1 << 7); B.t = R.local['cw_seen'] + R.cfg['motor_run_s'] - .2     # protection stop in the very last poll
_real = B.state; B.state = lambda: dict(_real(), motor=dict(busy=False, fault=False, message='F.G 펄스 없음 자동 정지 | STOP logic confirmed'))
tick(); assert R.local['phase'] == 'stop_cw'
B.state = lambda: dict(_real(), motor=dict(busy=False, fault=False, message='STOP logic confirmed')); tick(); del B.state
check('our own STOP erased the protection message -> still FAIL: ' + R.items['cw'][0], R.items['cw'][1] == 'FAIL' and '도중에 멈춤' in R.items['cw'][0])
R.reset(); R.goto(5); FSTATE.clear()
for _ in range(10): tick(dt=1.0)
R.fasting(True); tick(dt=1.0, can_error='CAN busy'); tick(dt=1.0, can_error='CAN busy'); v = tick(dt=1.0, can_error='CAN busy'); n = len(FAST_IDS); R.fasting(False); v = tick(dt=1.0, can_error='CAN busy')
check('절식 result unknown -> FAIL, no more ON / OFF until read again', R.items['fasting'][1] == 'FAIL' and v['fasting'] is None and len(FAST_IDS) == n and R.local['phase'] == 'done')
R.reset(); R.goto(1)
R.tick(dict(CTX, now=0.0, live=False, state=None, dec=None, session=True, bench_error='X')); v = R.tick(dict(CTX, now=11.0, live=False, state=None, dec=None, session=True, bench_error='X'))
check('검사 서버에 닿지 못하면 보드 탓으로 안내하지 않음', v['say'] == 'X' and v['action'] == '운영 복구')
R.tick(dict(CTX, now=12.0, live=False, state=None, dec=None, session=False, bench_error='X', install_needed=True)); v = R.tick(dict(CTX, now=13.0, live=False, state=None, dec=None, session=False, bench_error='X', install_needed=True))
check('... 복구한 뒤에는 [설치 / 업데이트]가 나옴', v['action'] == '설치 / 업데이트' and v['action_on'])
print(f'\nALL {ok} PASS')
