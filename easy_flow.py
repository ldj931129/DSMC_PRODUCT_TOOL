"""Easy inspection mode (불량 검사): step logic without any Qt, so it can be tested headless.

The UI calls tick(ctx) on every refresh with the live context and renders the returned view; button presses
call the runner's methods. Anything the runner wants done (connect, enter, start CAN loopback, run the motor,
read feeders, restore, save) comes back as an action name in view['actions'] for the UI to carry out.
"""
import csv, datetime, pathlib, time

import lite_core as core

STEPS = [('connect', 'Pi 연결'), ('enter', '검사 시작'), ('auto', '기본 자동 점검'), ('sensors', '위치 센서'),
         ('motor', '모터 CW · CCW'), ('feeder', '급이기 통신'), ('result', '결과 확인')]
SENSORS = [(1, 'ZP', '원점'), (2, 'SP', '시작 위치'), (3, 'EP', '끝 위치')]
ITEM_ORDER = [('stm', 'STM32 응답'), ('fw', 'FW 버전'), ('pwr', '모터 전원 감지'), ('prot', '보호 플래그'), ('loop', 'CAN 칩 (루프백)'),
              ('canid', 'CAN ID (DIP)'), ('env', '온습도 센서'), ('zp', 'ZP 센서'), ('sp', 'SP 센서'),
              ('ep', 'EP 센서'), ('cw', '모터 CW'), ('ccw', '모터 CCW'), ('feeder', '급이기 통신'), ('fasting', '급이기 절식')]
LABEL = dict(ITEM_ORDER)
STEP_ITEMS = {'auto': ('stm', 'fw', 'pwr', 'prot', 'loop', 'canid', 'env'), 'sensors': ('zp', 'sp', 'ep'),
              'motor': ('cw', 'ccw'), 'feeder': ('feeder', 'fasting')}
# Inspection settings (developer mode -> [검사 설정]). Numbers: (label, unit, min, max)
LIMITS = {'temp_min': ('온도 최소', '°C', -40, 125), 'temp_max': ('온도 최대', '°C', -40, 125),
          'sensor_timeout': ('센서 대기 시간', '초', 5, 300), 'motor_run_s': ('모터 구동 시간 (방향마다)', '초', 0.5, 10),
          'cur_min': ('모터 전류 최소', 'mA', 0, 1249), 'cur_max': ('모터 전류 최대 (미만)', 'mA', 1, 1250),
          'enc_min': ('회전 펄스 최소', '펄스', 1, 100000)}
DEFAULTS = dict(items={k: True for k, _ in ITEM_ORDER}, temp_min=-10.0, temp_max=60.0,
                sensor_timeout=30.0, motor_run_s=5.0, cur_min=30.0, cur_max=1250.0, enc_min=20.0)


def make_cfg(raw=None):
    """Saved / loaded settings -> complete, checked settings (unknown keys dropped, numbers clamped, STM32 always on)."""
    raw = raw if isinstance(raw, dict) else {}
    cfg = {k: v for k, v in DEFAULTS.items() if k != 'items'}
    items = dict(DEFAULTS['items'])
    for k, v in (raw.get('items') or {}).items():
        if k in items:
            items[k] = bool(v)
    items['stm'] = True                     # without the STM32 nothing else can be checked
    cfg['items'] = items
    for k, (_l, _u, lo, hi) in LIMITS.items():
        try:
            cfg[k] = min(hi, max(lo, float(raw.get(k, DEFAULTS[k]))))
        except (TypeError, ValueError):
            cfg[k] = DEFAULTS[k]
    if cfg['temp_min'] > cfg['temp_max']:
        cfg['temp_min'], cfg['temp_max'] = cfg['temp_max'], cfg['temp_min']
    if cfg['cur_min'] >= cfg['cur_max']:
        cfg['cur_min'] = max(0.0, cfg['cur_max'] - 1)
    return cfg


def save_cfg_file(cfg, path):
    import json
    pathlib.Path(path).write_text(json.dumps(dict(kind='DSMC 검사 설정', version=1, **make_cfg(cfg)), ensure_ascii=False, indent=2), encoding='utf-8')


def load_cfg_file(path):
    import json
    d = json.loads(pathlib.Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(d, dict) or d.get('kind') != 'DSMC 검사 설정':
        raise ValueError('DSMC 검사 설정 파일이 아닙니다')
    return make_cfg(d)


class Runner:
    def __init__(self, cfg=None):
        self.cfg = make_cfg(cfg)
        self.next_cfg = None
        self.reset()

    def set_cfg(self, cfg):
        """New settings apply now if nothing was checked yet, otherwise from the next [처음부터]."""
        cfg = make_cfg(cfg)
        if not self.items:
            self.cfg, self.next_cfg = cfg, None
            return True
        self.next_cfg = cfg
        return False

    def on(self, key):
        return self.cfg['items'].get(key, True)

    # ---------------------------------------------------------------- control
    def reset(self):
        if getattr(self, 'next_cfg', None):
            self.cfg, self.next_cfg = self.next_cfg, None
        self.idx = 0
        self.status = {k: 'pending' for k, _ in STEPS}
        self.items = {}                 # key -> (value, 'PASS' | 'FAIL' | 'WAIT' | 'INFO' | 'SKIP')
        self.local = {}
        self.pending_actions = []
        self.saved_path = ''
        self.seq = None                 # inspection number of the day, given at the first save
        self.feeder_ids = []          # IDs found by the 1~255 search
        self.feeder_target = []       # IDs the next feeder_read / feeder_fasting goes to
        self.info = {}
        self.t_step = None

    def key(self):
        return STEPS[self.idx][0]

    def _start_step(self, now):
        self.local = {}
        self.t_step = now
        k = self.key()
        self.status[k] = 'running'
        for item in STEP_ITEMS.get(k, ()):
            self.items.pop(item, None)

    def goto(self, i):
        self.idx = max(0, min(len(STEPS) - 1, i))
        self.t_step = None

    def next(self):
        if self.status[self.key()] in ('pass', 'fail', 'skip'):
            self.goto(self.idx + 1)

    def prev(self):
        if self.key() == 'motor':
            self.pending_actions.append('motor_stop')
        if self.idx > 0:
            self.goto(self.idx - 1)

    def motor_active(self):
        return self.key() == 'motor' and str(self.local.get('phase', '')).startswith(('go_', 'run_', 'stop_'))

    def abort(self, why='중단됨 (Esc)'):
        """Esc / leaving the screen: stop the motor and do NOT go on to the next direction."""
        if self.key() != 'motor':
            return
        self.pending_actions.append('motor_stop')
        if self.motor_active():
            for d in ('cw', 'ccw'):
                if self.on(d) and self.items.get(d, ('', 'WAIT'))[1] == 'WAIT':
                    self.items[d] = (why, 'FAIL')
            self.local['phase'] = 'done'

    def retry(self):
        if self.key() == 'motor':
            self.pending_actions.append('motor_stop')     # never restart with the motor still turning
        self.t_step = None                  # tick() restarts the step

    def fail_and_next(self):
        k = self.key()
        for item, (v, st) in list(self.items.items()):
            if st == 'WAIT':
                self.items[item] = (v if v not in ('', '—') else '건너뜀', 'FAIL')
        for item in STEP_ITEMS.get(k, ()):
            if self.on(item) and item not in ('canid',):
                self.items.setdefault(item, ('건너뜀', 'FAIL'))
        if k == 'motor':
            self.pending_actions.append('motor_stop')
        self.status[k] = 'fail'
        self.goto(self.idx + 1)

    def press(self):
        """The big action button of the current step."""
        k = self.key()
        if self.local.get('press_next'):
            self.next()
            return
        if k == 'connect':
            self.pending_actions.append('restore' if self.local.get('restore_first') else 'install' if self.local.get('need_install') else 'find')
        elif k == 'enter':
            self.pending_actions.append('restore' if self.local.get('t_wait') else 'enter')
        elif k == 'motor' and self.local.get('phase') == 'ready' and self.local.get('can_start'):
            self.local['phase'] = 'go_cw' if self.on('cw') else 'go_ccw'
        elif k == 'feeder' and self.local.get('phase') == 'wait_retry':
            self.local.update(phase='read', manual=True)
            self.local.pop('read_t', None)
        elif k == 'result':
            self.pending_actions.append('next_unit')     # [다음 장비 검사 ▶] = restore + save + disconnect, wait for the next board

    def fasting(self, on):
        """[절식 ON] / [절식 OFF] on the feeder step: goes to the feeders that passed the communication check."""
        L = self.local
        if self.key() == 'feeder' and L.get('phase') in ('fasting', 'done') and L.get('ok_ids') and self.on('fasting'):
            L.update(phase='fast_run', fast_req='on' if on else 'off')
            L.pop('fast_t', None)

    def save(self):
        self.pending_actions.append('save_csv')

    # ---------------------------------------------------------------- results
    def overall(self):
        sts = [st for _, st in self.items.values()]
        if any(st == 'FAIL' for st in sts):
            return 'FAIL'
        if self.status['result'] in ('running', 'pass') and sts:
            return 'PASS'
        return 'RUN'

    def counts(self):
        sts = [st for _, st in self.items.values()]
        return sts.count('PASS'), sts.count('FAIL')

    def record(self, ctx):
        row = dict(순번=self.seq or '', 시각=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 호스트네임=self.info.get('host', ''),
                   IP=ctx.get('ip', ''), PCB=self.info.get('pcb', ''), FW=self.info.get('fw', ''), CAN_ID=self.info.get('canid', ''),
                   종합=self.overall())
        for k, label in ITEM_ORDER:
            v, st = self.items.get(k, ('', ''))
            row[label] = f'{st} {v}'.strip()
        row['급이기 CAN ID · FW'] = self.info.get('feeders', '')
        return row

    # ---------------------------------------------------------------- tick
    def tick(self, ctx):
        now = ctx.get('now', time.monotonic())
        if self.t_step is None:
            self._start_step(now)
        k = self.key()
        dec = ctx.get('dec')
        st = ctx.get('state') or {}
        if dec:
            r = dec['regs']
            self.info.update(pcb=f'V{dec.get("board") or "?"}', fw=core.fw_text(dec['fw']) if dec.get('fw') else '', canid=str(r[19] & 0xFF))
        if ctx.get('hostname'):
            self.info['host'] = ctx['hostname']
        view = dict(kicker=f'{self.idx + 1} / {len(STEPS)} 단계', title=STEPS[self.idx][1], say='', tiles=[], detail='', hint='', feeders=[], warn='',
                    action='', action_on=False, next_on=self.status[k] in ('pass', 'fail', 'skip'), fail_on=False, prev_on=self.idx > 0)
        idx0 = self.idx
        if k in STEP_ITEMS and not any(self.on(i) for i in STEP_ITEMS[k]):
            self.status[k] = 'skip'
            view['say'] = '검사 설정에서 꺼진 단계입니다 — 아래 [다음 단계 ▶]'
        else:
            getattr(self, '_tick_' + k)(ctx, now, view, dec, st)
        if self.idx != idx0 and ctx.get('_depth', 0) < 3:     # moved on by itself: show the new step right away
            return self.tick(dict(ctx, _depth=ctx.get('_depth', 0) + 1))
        view['actions'], self.pending_actions = self.pending_actions, []
        view['steps'] = [(name, self.status[key]) for key, name in STEPS]
        view['current'] = self.idx
        view['items'] = [(LABEL[key], self.items[key][0], self.items[key][1]) for key, _ in ITEM_ORDER if key in self.items]
        view['overall'] = self.overall()
        view['counts'] = self.counts()
        view['info'] = dict(self.info)
        view['next_on'] = self.status[self.key()] in ('pass', 'fail', 'skip') and self.idx < len(STEPS) - 1
        # a finished step always shows ONE big centre button to go on (no small bottom [다음] in 검사 모드)
        self.local['press_next'] = bool(view['next_on'] and not view['action'])
        if self.local['press_next']:
            view.update(action='다음 단계 ▶', action_on=True)
        return view

    # 1 ---------------------------------------------------------------
    def _tick_connect(self, ctx, now, view, dec, st):
        if ctx.get('connected') and ctx.get('rev_ok'):
            self.status['connect'] = 'pass'
            self.goto(self.idx + 1)
            return
        if ctx.get('connected') and not ctx.get('rev_ok'):
            view['say'] = 'Pi 프로그램 업데이트가 필요합니다'
            if ctx.get('session'):          # an old bench session blocks the install: restore first
                view['say'] = '이전 검사가 끝나지 않았습니다 → 먼저 [운영 복구]'
                view['hint'] = '이전 검사 세션이 Pi에 남아 있어 설치가 막혀 있습니다. [운영 복구]를 누른 뒤 위 [설치 / 업데이트]를 누르세요.'
                view.update(action='운영 복구', action_on=not ctx.get('busy'))
                self.local['restore_first'] = True
            else:
                self.local.pop('restore_first', None)
                self.local['need_install'] = True
                view['say'] = '새 Pi입니다 — [설치 / 업데이트]를 누르세요'
                view['hint'] = '검사 프로그램을 Pi에 설치합니다 (약 1분).\n비밀번호 창이 뜨면 담당자에게 문의 — 한 번 "기억"하면 다음 장비부터 자동입니다.'
                view.update(action='설치 / 업데이트', action_on=not ctx.get('busy'))
            return
        self.local.pop('need_install', None)
        self.local.pop('restore_first', None)
        if ctx.get('searching'):
            view['say'] = '장비를 찾는 중… (공유기 · PC 직결)'
            view['hint'] = 'Pi가 1대만 보이면 바로 연결합니다. 여러 대면 고르는 창이 뜹니다 — 지금 검사할 장비를 고르세요.'
            return
        view['say'] = '새 보드 + Pi 연결 · 전원 ON → 1분 뒤 아래 [장비 찾기 · 연결]'
        view['hint'] = ('① 이전 장비 전원 OFF · 분리   ② 새 보드 + Pi 연결 · 전원 ON   ③ 약 1분 기다린 뒤 아래 파란 버튼\n'
                        'IP는 자동으로 찾습니다. 못 찾으면 담당자에게 문의 (개발자 모드에서 IP 직접 입력).')
        view.update(action='장비 찾기 · 연결', action_on=not ctx.get('busy'))

    # 2 ---------------------------------------------------------------
    def _tick_enter(self, ctx, now, view, dec, st):
        if not ctx.get('connected'):
            self.goto(0)
            return
        if ctx.get('session') and ctx.get('live'):
            self.status['enter'] = 'pass'
            self.goto(self.idx + 1)
            return
        view['hint'] = '운영 프로그램을 잠시 멈추고 검사 상태로 바꿉니다. 원래대로 되돌리기는 마지막 [다음 장비 검사 ▶]가 자동으로 합니다.'
        if not ctx.get('session'):
            view['say'] = '[검사 시작]을 누르세요'
            view.update(action='검사 시작', action_on=not ctx.get('busy'))
            self.local.pop('t_wait', None)
        else:
            self.local.setdefault('t_wait', now)
            view['say'] = 'STM32 응답을 기다리는 중…'
            if now - self.local['t_wait'] > 10:
                view['say'] = 'STM32 응답 없음 — 보드 전원·UART 배선·보드 선택(1.3/1.8)을 확인하세요'
                view['hint'] = '확인할 수 없으면 [운영 복구]로 운영 프로그램을 되돌리세요.'
                view.update(action='운영 복구', action_on=not ctx.get('busy'))

    # 3 ---------------------------------------------------------------
    def _tick_auto(self, ctx, now, view, dec, st):
        view['say'] = '자동으로 점검합니다. 잠시 기다리세요'
        view['fail_on'] = True
        L = self.local
        if self.on('loop') and not L.get('loop_req') and ctx.get('live'):
            L['loop_req'] = now
            self.pending_actions.append('can_loopback')
        el = now - self.t_step
        if not ctx.get('live') or not dec:
            self.items['stm'] = ('응답 없음', 'FAIL' if el > 5 else 'WAIT')
        else:
            b, r, board = dec['bits'], dec['regs'], dec['board']
            bit = lambda n: bool(b >> n & 1)
            self.items['stm'] = (f'{(st.get("age") or 0) * 1000:.0f} ms', 'PASS')
            want = 3 if board == '1.3' else 4
            self.items['fw'] = (core.fw_text(dec['fw']), 'PASS' if dec['fw'] >> 12 == want else 'FAIL')
            self.items['pwr'] = (('ON', 'PASS') if bit(12) else ('OFF', 'FAIL'))
            if board != '1.3':
                self.items['prot'] = (('없음', 'PASS') if not (bit(31) or bit(32)) else ('켜짐 (과전류/FG)', 'FAIL'))
            self.items['canid'] = ('V1.3 해당 없음', 'INFO') if board == '1.3' else (str(r[19] & 0xFF), 'INFO')
            e = st.get('env') or {}
            if e.get('skip'):
                self.items['env'] = ('Pi I2C 꺼짐 — 확인 불가', 'SKIP')
            elif e.get('ok'):
                okv = self.cfg['temp_min'] <= e['temp'] <= self.cfg['temp_max'] and 0 <= e['humi'] <= 100
                self.items['env'] = (core.env_text(e), 'PASS' if okv else 'FAIL')
            else:
                self.items['env'] = (str(e.get('error') or '측정 대기')[:30], 'FAIL' if el > 8 else 'WAIT')
        rows = (ctx.get('can') or {}).get('rows') or []
        res = [row[1] for row in rows if len(row) > 1 and str(row[1]).startswith('LOOPBACK')]
        if not self.on('loop'):
            pass
        elif res:
            self.items['loop'] = (('정상', 'PASS') if res[-1] == 'LOOPBACK PASS' else ('실패 (CAN 칩/SPI)', 'FAIL'))
        else:
            self.items['loop'] = ('시험 중…', 'FAIL' if el > 8 else 'WAIT')
        for k in STEP_ITEMS['auto']:
            if not self.on(k):
                self.items.pop(k, None)
        mine = [k for k in STEP_ITEMS['auto'] if k in self.items]
        if all(self.items[k][1] != 'WAIT' for k in mine):     # SKIP / INFO never fail the step
            self.status['auto'] = 'fail' if any(self.items[k][1] == 'FAIL' for k in mine) else 'pass'
            view['say'] = '자동 점검 정상 — 아래 [다음 단계 ▶]' if self.status['auto'] == 'pass' else '빨간 ✗ 항목이 불량입니다 — [이 단계 다시] 또는 [다음 단계 ▶]'
            view['fail_on'] = False
        view['detail'] = '\n'.join(f'{"✓" if self.items[k][1] == "PASS" else "✗" if self.items[k][1] == "FAIL" else "ⓘ" if self.items[k][1] == "INFO" else "…"}  {LABEL[k]}   {self.items[k][0]}'
                                   for k in mine)

    # 4 ---------------------------------------------------------------
    def _tick_sensors(self, ctx, now, view, dec, st):
        L = self.local
        SENS = [x for x in SENSORS if self.on(x[1].lower())]
        T = self.cfg['sensor_timeout']
        L.setdefault('i', 0)
        L.setdefault('t', now)
        view['fail_on'] = True
        on = {}
        if dec:
            for n, _label, o, _w, _tip in dec['leds']:
                on[n] = o
        while L['i'] < len(SENS):
            n, name, ko = SENS[L['i']]
            key = name.lower()
            if key in self.items and self.items[key][1] in ('PASS', 'FAIL'):
                L['i'] += 1
                L['t'] = now
                L.pop('seen_clear', None)
                continue
            if not dec:
                view['say'] = 'STM32 응답을 기다리는 중…'
                break
            if not on.get(n):
                L['seen_clear'] = True
            if on.get(n) and L.get('seen_clear'):
                self.items[key] = ('감지', 'PASS')
                continue
            if now - L['t'] > T:
                self.items[key] = (f'{int(T)}초 동안 감지 안 됨', 'FAIL')
                continue
            if on.get(n) and not L.get('seen_clear'):
                view['say'] = f'{name}({ko})이 이미 감지 중입니다 — 자석을 치웠다가 다시 대세요'
                self.items[key] = ('감지된 채로 시작', 'WAIT')
            else:
                view['say'] = f'{name}({ko}) 센서에 자석을 대세요'
                self.items[key] = ('대기 중', 'WAIT')
            view['hint'] = f'자석을 대면 자동으로 PASS가 되고 다음 센서로 넘어갑니다. {int(T)}초 안에 감지되지 않으면 FAIL — 센서 배선·커넥터·자석 위치를 확인하세요.  (남은 시간 {max(0, int(T - (now - L["t"])))}초)'
            break
        for i, (n, name, ko) in enumerate(SENS):
            v, s = self.items.get(name.lower(), ('', ''))
            kind = 'pass' if s == 'PASS' else 'fail' if s == 'FAIL' else ('now' if i == L['i'] else 'todo')
            sub = {'pass': '✓ PASS', 'fail': '✗ FAIL', 'now': '자석 대기 중…', 'todo': '다음'}[kind]
            view['tiles'].append((name, ko, sub, kind))
        if L['i'] >= len(SENS):
            self.status['sensors'] = 'fail' if any(self.items[n.lower()][1] == 'FAIL' for _, n, _ in SENS) else 'pass'
            view['say'] = '위치 센서 정상 — 아래 [다음 단계 ▶]' if self.status['sensors'] == 'pass' else '빨간 센서가 불량입니다 — [이 단계 다시] 또는 [다음 단계 ▶]'
            view['hint'] = ''
            view['fail_on'] = False

    # 5 ---------------------------------------------------------------
    def _tick_motor(self, ctx, now, view, dec, st):
        if self.status['motor'] not in ('pass', 'fail', 'skip'):
            view['warn'] = '⚠ 모터가 돕니다 — 손 · 공구를 치우세요.   멈추려면 Esc 키'
        L = self.local
        L.setdefault('phase', 'ready')
        m = st.get('motor') or {}
        view['fail_on'] = L['phase'] == 'ready'
        RUN, ENC, CMIN, CMAX = self.cfg['motor_run_s'], self.cfg['enc_min'], self.cfg['cur_min'], self.cfg['cur_max']
        dirs = [d for d in ('cw', 'ccw') if self.on(d)]
        enc = (dec['regs'][7] | dec['regs'][8] << 16) if dec else 0
        if enc >= 1 << 31:                  # FW keeps a signed 32-bit count (negative when running backwards)
            enc -= 1 << 32
        cur = dec.get('current_ma') if dec else None
        running = bool(dec and dec['running']) or bool(m.get('busy'))
        ph = L['phase']
        if ph.startswith(('run_', 'stop_')) and not dec:          # STM32 gone mid-run: stop and do not go on
            self.pending_actions.append('motor_stop')
            d = ph.split('_')[1]
            self.items[d] = ('STM32 응답 끊김 — 중단', 'FAIL')
            if d == 'cw' and self.on('ccw'):
                self.items.setdefault('ccw', ('중단됨', 'FAIL'))
            L['phase'] = ph = 'done'
        if ph == 'ready':
            problems = []
            if not dec:
                problems.append('STM32 응답 없음')
            else:
                b = dec['bits']
                if not (b >> 12 & 1):
                    problems.append('모터 전원 OFF')
                if any(o for n, _l, o, _w, _t in dec['leds'] if n in (1, 2, 3)):
                    problems.append('위치 센서가 감지 중 (자석 치우기)')
                if m.get('fault'):
                    problems.append('모터 잠김 → 개발자 모드에서 확인')
                if ctx.get('can_running'):
                    problems.append('CAN 작업 중')
            L['can_start'] = not problems
            view['say'] = '모터 주변을 비우고 [모터 시험 시작]을 누르세요' if not problems else '시작 전 확인: ' + ', '.join(problems)
            plan = ' → '.join(f'{"CW(정방향)" if d == "cw" else "CCW(역방향)"} {RUN:g}초 → 정지' for d in dirs)
            view['hint'] = f'{plan} 순서로 자동 진행합니다. 회전 펄스 · 전류 · 정지를 확인합니다.'
            view.update(action='모터 시험 시작', action_on=L['can_start'])
        for d in ('cw', 'ccw'):
            if ph == f'go_{d}' and (d == 'cw' or (now - L.get('pause', 0) >= 1.0 and not running)):   # pause, and only once stopped
                L.update({f'{d}_enc0': enc, f'{d}_pmax': 0, f'{d}_peak': 0, f'{d}_t0': now, f'{d}_seen': None})
                self.pending_actions.append(f'motor_{d}')
                L['phase'] = ph = f'run_{d}'
                self.items[d] = ('구동 중…', 'WAIT')
            elif ph == f'run_{d}':
                if cur is not None:
                    L[f'{d}_peak'] = max(L[f'{d}_peak'], cur)
                if L[f'{d}_seen'] is not None:      # FW resets the count to 0 when a motion starts: count from there
                    L[f'{d}_pmax'] = max(L[f'{d}_pmax'], abs(enc))
                if running and L[f'{d}_seen'] is None:
                    L[f'{d}_seen'] = now
                if L[f'{d}_seen'] is not None and now - L[f'{d}_seen'] >= RUN:
                    self.pending_actions.append('motor_stop')
                    L['phase'] = ph = f'stop_{d}'
                    L[f'{d}_tstop'] = now
                elif L[f'{d}_seen'] is None and now - L[f'{d}_t0'] > 3.0:
                    self.pending_actions.append('motor_stop')
                    self.items[d] = ('구동 안 됨: ' + (m.get('message') or '응답 없음')[:40], 'FAIL')
                    L['phase'] = ph = 'go_ccw' if (d == 'cw' and self.on('ccw')) else 'done'
                    L['pause'] = now
                elif not running and L[f'{d}_seen'] is not None:      # stopped by itself (sensor, protection)
                    self.pending_actions.append('motor_stop')
                    L['phase'] = ph = f'stop_{d}'
                    L[f'{d}_tstop'] = now
            elif ph == f'stop_{d}':
                L[f'{d}_pmax'] = max(L[f'{d}_pmax'], abs(enc))
                if not running or now - L[f'{d}_tstop'] > 4.0:
                    pulses = L[f'{d}_pmax']
                    peak = L[f'{d}_peak']
                    bad = []
                    if running:
                        bad.append('정지 안 됨')
                    if pulses < ENC:
                        bad.append('회전 펄스 없음')
                    if cur is not None and not (CMIN <= peak < CMAX):
                        bad.append(f'전류 {peak} mA')
                    if m.get('fault'):
                        bad.append('모터 이상')
                    val = f'펄스 {pulses}' + (f' · 최대 {peak} mA' if cur is not None else '')
                    self.items[d] = (val + ('' if not bad else ' · ' + ', '.join(bad)), 'FAIL' if bad else 'PASS')
                    if running:                 # did not stop: stop again and end the test here
                        self.pending_actions.append('motor_stop')
                        if d == 'cw':
                            if self.on('ccw'):
                                self.items['ccw'] = ('CW가 멈추지 않아 시험 안 함', 'FAIL')
                        L['phase'] = ph = 'done'
                    else:
                        L['phase'] = ph = 'go_ccw' if (d == 'cw' and self.on('ccw')) else 'done'
                    L['pause'] = now
        if ph.startswith(('run_', 'stop_')):
            dname = 'CW (정방향)' if ph.endswith('_cw') else 'CCW (역방향)'
            view['say'] = f'{dname} 시험 중… ' + ('정지 중' if ph.startswith('stop_') else '구동')
            view['hint'] = '멈춰야 하면 Esc 키를 누르세요.'
        tiles = []
        for d, name in [x for x in (('cw', 'CW'), ('ccw', 'CCW')) if x[0] in dirs]:
            v, s = self.items.get(d, ('', ''))
            kind = 'pass' if s == 'PASS' else 'fail' if s == 'FAIL' else ('now' if ph.endswith(d) else 'todo')
            tiles.append((name, '정방향' if d == 'cw' else '역방향', {'pass': '✓ PASS', 'fail': '✗ FAIL', 'now': '시험 중…', 'todo': '대기'}[kind], kind))
        view['tiles'] = tiles
        view['detail'] = f'전류 {cur if cur is not None else "—"} mA   ·   엔코더 {enc}'
        if ph == 'done':
            self.status['motor'] = 'fail' if any(self.items.get(d, ('', 'FAIL'))[1] == 'FAIL' for d in dirs) else 'pass'
            view['say'] = '모터 정상 — 아래 [다음 단계 ▶]' if self.status['motor'] == 'pass' else '모터 불량 — 오른쪽 빨간 항목 확인 후 [이 단계 다시] 또는 [다음 단계 ▶]'
            view['hint'] = ''
            view['fail_on'] = False

    # 6 ---------------------------------------------------------------
    AUTO_RETRIES = 3

    @staticmethod
    def _fw_groups(ids, fw):
        """[41, 63, 70] + {41: '2.1.0.2', ...} -> '41,63 (FW 2.1.0.2) / 70 (FW 2.0.9)'  (IDs grouped by firmware)"""
        groups = {}
        for i in ids:
            groups.setdefault(fw.get(i, '?'), []).append(i)
        return ' / '.join(f'{core.ids_text(v)} (FW {k})' for k, v in groups.items())

    def _tick_feeder(self, ctx, now, view, dec, st):
        """1) search CAN IDs 1-255 and show the ones that answered  2) state read of each (failed ones retried 3x
        automatically, then once more on [재시도])  3) [절식 ON] / [절식 OFF] buttons: ACK back = OK."""
        L = self.local
        can = ctx.get('can') or {}
        view['fail_on'] = True
        view['fasting'] = None              # None: no fasting buttons; True/False: shown, enabled or not
        L.setdefault('phase', 'scan')
        L.setdefault('ok_ids', set())
        L.setdefault('tries', 0)

        def job_done(key):
            if ctx.get('can_running'):
                L[key + '_run'] = True
            el = now - L[key + '_t']
            return ((L.get(key + '_run') or el >= 1.5) and not ctx.get('can_running') and el > 0.8) or el > 60

        def start(key, action, ids):
            L[key + '_t'] = now
            L.pop(key + '_run', None)
            self.feeder_target = list(ids)
            self.pending_actions.append(action)

        def answered():
            summ = core.summarize_can_rows(can.get('rows') or [])
            ids = (int(d['id'].split()[0]) for d in summ.values() if core.responded(d) and d['id'].split()[0].isdigit())
            return sorted(i for i in ids if 1 <= i <= 255)      # a frame outside 1~255 (e.g. 291 from a bad cable) is not a feeder

        def summary_rows(rows):
            out = {}
            for d in core.summarize_can_rows(rows or []).values():
                head = d['id'].split()[0]
                if head.isdigit() and 1 <= int(head) <= 255:
                    out[int(head)] = d
            return out

        def bad_ids():
            return [i for i in L.get('found', []) if i not in L['ok_ids']]

        # 1) search ---------------------------------------------------
        if L['phase'] == 'scan':
            if 'scan_t' not in L:
                start('scan', 'feeder_scan', [])
                self.feeder_ids = []
                self.items['feeder'] = ('검색 중…', 'WAIT')
                if self.on('fasting'):
                    self.items['fasting'] = ('—', 'WAIT')
            view['say'] = 'CAN ID 1~255에서 급이기를 찾는 중…'
            view['hint'] = '모든 ID에 F/W 버전을 물어봅니다. 대답한 급이기만 화면에 표시하고 다음 확인을 합니다. (약 2초)'
            if job_done('scan'):
                L['found'] = answered()
                L['fw'] = {i: d['fw'] for i, d in summary_rows(can.get('rows')).items() if i in L['found'] and d['fw'] not in ('', '—')}
                self.feeder_ids = list(L['found'])
                if not L['found']:
                    self.items['feeder'] = ('통신 실패', 'FAIL')
                    self.info['feeders'] = '응답한 급이기 없음 (1~255)'
                    if self.on('fasting'):
                        self.items['fasting'] = ('안 보냄 (찾은 급이기 없음)', 'FAIL')
                    L['phase'] = 'done'
                elif self.on('feeder'):
                    self.items['feeder'] = ('통신 확인 중…', 'WAIT')
                    L['phase'] = 'read'
                else:
                    L['ok_ids'] = set(L['found'])
                    L['phase'] = 'judge'
        # 2) communication (state read) with retries ---------------------
        if L['phase'] == 'read':
            if 'read_t' not in L:
                target = bad_ids() if (L['tries'] or L.get('manual')) else L['found']
                start('read', 'feeder_read', target)
                L['target'] = target
                n = L['tries']
                self.items['feeder'] = ('통신 확인 중' + (' (수동 재시도)' if L.get('manual') else f' (재시도 {n}/{self.AUTO_RETRIES})' if n else '') + '…', 'WAIT')
            n = L['tries']
            view['say'] = (f'통신 실패 {core.ids_text(L["target"])} 마지막 재시도 중…' if L.get('manual')
                           else f'통신 실패 {core.ids_text(L["target"])} 재시도 중… ({n}/{self.AUTO_RETRIES})' if n
                           else f'찾은 급이기 {len(L["found"])}대와 통신(상태 읽기) 확인 중…')
            view['hint'] = '찾은 ID: ' + core.ids_text(L['found'])
            if job_done('read'):
                got = set(answered())
                for i, d in summary_rows(can.get('rows')).items():
                    if i in got and d['fw'] not in ('', '—'):
                        L.setdefault('fw', {})[i] = d['fw']
                for i, d in summary_rows(can.get('rows')).items():
                    if d['state'] in ('절식 중', '해제'):
                        L.setdefault('fstate', {})[i] = d['state']
                L['ok_ids'] |= {i for i in L['target'] if i in got}
                if not bad_ids() or L.get('manual'):
                    L['phase'] = 'judge'
                elif L['tries'] < self.AUTO_RETRIES:
                    L['tries'] += 1
                    L.pop('read_t', None)
                else:
                    L['phase'] = 'wait_retry'
        if L['phase'] == 'wait_retry':
            bad = bad_ids()
            self.items['feeder'] = ('응답 없음 — 재시도 필요', 'WAIT')
            view['say'] = f'급이기 {core.ids_text(bad)}번 응답 없음 — 배선 확인 후 [재시도]'
            view['hint'] = f'자동으로 {self.AUTO_RETRIES}번 다시 해 봤지만 응답이 없습니다. 급이기 전원 · CAN 선 · 커넥터를 확인하고 [재시도].\n또 실패하면 FAIL로 기록하고 절식 확인으로 넘어갑니다.'
            view.update(action='재시도', action_on=True)
        if L['phase'] == 'judge':
            bad = bad_ids()
            text = f'{len(L["found"])}대 찾음 — {self._fw_groups(L["found"], L.get("fw", {}))}'
            if bad:
                text += f' · 통신 실패 {core.ids_text(bad)} (재시도 후에도 실패 → 급이기 불량 또는 DSMC 불량 가능)'
            self.info['feeders'] = text                     # full list (CAN ID · FW · failures) goes to the CSV
            if self.on('feeder'):
                self.items['feeder'] = ('통신 실패' if bad else '통신 성공', 'FAIL' if bad else 'PASS')
            if not self.on('fasting'):
                L['phase'] = 'done'
            elif not L['ok_ids']:
                self.items['fasting'] = ('안 보냄 (통신되는 급이기 없음)', 'FAIL')
                L['phase'] = 'done'
            else:
                self.items['fasting'] = ('버튼 누르기 기다림', 'WAIT')
                L['phase'] = 'fasting'
        # 3) fasting buttons -----------------------------------------------
        ok = sorted(L['ok_ids'])
        if L['phase'] == 'fasting':
            view['fasting'] = True
            view['say'] = '[절식 ON] 또는 [절식 OFF] 중 하나만 누르세요'
            bad = bad_ids()
            view['hint'] = (f'절식 = 급이기 급식 정지 명령. 통신된 급이기 {len(ok)}대에 보내고, 응답(ACK)이 오면 정상입니다.'
                            + (f'\n통신 실패 {core.ids_text(bad)}번은 이미 FAIL로 기록됐습니다 — 그대로 진행하세요.' if bad else ''))
        if L['phase'] == 'fast_run':
            # The real feeder toggles on every 0x02 command (value 0 is ignored), so ON / OFF = toggle only the
            # feeders whose last read state differs from the target. ACK back = OK.
            word = '절식 ON' if L['fast_req'] == 'on' else '절식 OFF'
            want = '절식 중' if L['fast_req'] == 'on' else '해제'
            fst = L.setdefault('fstate', {})
            if 'fast_t' not in L:
                L['send'] = [i for i in ok if fst.get(i) != want]
                L['already'] = [i for i in ok if fst.get(i) == want]
                if L['send']:
                    start('fast', 'feeder_fasting', L['send'])
                    self.items['fasting'] = (f'{word} 보내는 중… ({len(L["send"])}대)', 'WAIT')
                else:
                    L['fast_t'] = now
            view['fasting'] = False
            view['say'] = f'{word} 보내는 중… ({len(L["send"])}대)'
            view['hint'] = '급이기 응답(ACK)을 기다립니다. 몇 초 걸립니다.'
            if not L['send'] or job_done('fast'):
                acks = core.acked_ids(can.get('rows')) if L['send'] else set()
                fail = [i for i in L['send'] if i not in acks]
                for i, d in summary_rows(can.get('rows') if L['send'] else []).items():
                    if d['state'] in ('절식 중', '해제'):
                        fst[i] = d['state']
                fast = dict(L.get('fast', {}))
                for i in L['send']:
                    fast[i] = f'{word} ACK' if i in acks else f'{word} ACK 없음'
                for i in L['already']:
                    fast[i] = f'이미 {want}'
                L['fast'] = fast
                text = (f'{word} ACK {len(L["send"]) - len(fail)}/{len(L["send"])}대' if L['send'] else f'이미 모두 {want} — 안 보냄')
                if L['send'] and L['already']:
                    text += f' · 이미 {want} {len(L["already"])}대'
                if fail:
                    text += f' · ACK 없음 {core.ids_text(fail)}'
                self.items['fasting'] = (text, 'FAIL' if fail else 'PASS')
                L['phase'] = 'done'
        if L['phase'] == 'done':
            view['fail_on'] = False
            if self.on('fasting') and ok:
                view['fasting'] = True       # can still send ON / OFF again (e.g. back to 해제)
            sts = [self.items[k][1] for k in ('feeder', 'fasting') if k in self.items]
            failed = 'FAIL' in sts
            self.status['feeder'] = 'fail' if failed else 'pass'
            view['say'] = '급이기 통신 · 절식 정상 — 아래 [다음 단계 ▶]' if not failed else '급이기 불량 — 오른쪽 빨간 항목 확인 후 [다음 단계 ▶]'
            view['hint'] = ' / '.join(f'{LABEL[k]}: {self.items[k][0]}' for k in ('feeder', 'fasting') if k in self.items)
        found = L.get('found') or []
        if found:
            fast = L.get('fast', {})
            judged = L['phase'] not in ('scan', 'read')

            def mark(i):
                return '✓' if i in L['ok_ids'] else ('✗' if judged else '·')
            fwm = L.get('fw', {})
            view['feeders'] = [dict(id=i, fw=fwm.get(i, '?'), st='ok' if i in L['ok_ids'] else ('bad' if judged else 'wait'),
                                    note=fast.get(i, '')) for i in found]

    # 7 ---------------------------------------------------------------
    def _tick_result(self, ctx, now, view, dec, st):
        if self.status['result'] == 'pending' or self.status['result'] == 'running':
            self.status['result'] = 'running'
            if ctx.get('autosave') and not self.saved_path and not self.local.get('saved'):
                self.local['saved'] = True
                self.pending_actions.append('save_csv')
        ov = self.overall()
        p, f = self.counts()
        view['say'] = ('✓ 합격 (PASS)' if ov == 'PASS' else '✗ 불합격 (FAIL)') + f'  —  PASS {p} · FAIL {f}'
        bad = [f'{LABEL[k]} ({v})' if v not in ('', '—') else LABEL[k] for k, _ in ITEM_ORDER if k in self.items for v, stt in [self.items[k]] if stt == 'FAIL']
        view['hint'] = ('불합격 항목: ' + ', '.join(bad) + '\n' if bad else '') + ('✓ 결과 CSV 저장됨\n' if self.saved_path else '') + \
            '이 장비 끝. 아래 [다음 장비 검사 ▶]를 누르면 저장 · 정리 · 연결 끊기 후 1단계로 돌아갑니다.'
        view.update(action='다음 장비 검사 ▶', action_on=not ctx.get('busy'))
        if not ctx.get('session'):
            self.status['result'] = 'pass' if ov == 'PASS' else 'fail'


def save_csv(record, folder=None):
    """Append one inspection to <Documents>/DSMC_검사결과/DSMC_검사결과_YYYYMMDD.csv (Excel-friendly UTF-8 BOM)."""
    folder = pathlib.Path(folder) if folder else pathlib.Path.home() / 'Documents' / 'DSMC_검사결과'
    folder.mkdir(parents=True, exist_ok=True)
    base = f'DSMC_검사결과_{datetime.date.today():%Y%m%d}'
    for n in range(1, 100):          # an existing file with other columns, or re-saved by Excel (no UTF-8 BOM) -> next file
        path = folder / (base + ('' if n == 1 else f'_{n}') + '.csv')
        if not path.exists():
            break
        head = path.read_bytes()[:4096]
        if head.startswith(b'\xef\xbb\xbf') and head[3:].decode('utf-8', 'replace').split('\r\n')[0].split('\n')[0].strip() == ','.join(record):
            break
    new = not path.exists()
    with open(path, 'a', newline='', encoding='utf-8-sig' if new else 'utf-8') as f:
        w = csv.DictWriter(f, fieldnames=list(record))
        if new:
            w.writeheader()
        w.writerow(record)
    return str(path)
