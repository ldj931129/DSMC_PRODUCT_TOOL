"""Easy inspection mode (불량 검사): step logic without any Qt, so it can be tested headless.

The UI calls tick(ctx) on every refresh with the live context and renders the returned view; button presses
call the runner's methods. Anything the runner wants done (connect, enter, start CAN loopback, run the motor,
read feeders, restore, save) comes back as an action name in view['actions'] for the UI to carry out.
"""
import csv, datetime, pathlib, time

import lite_core as core

STEPS = [('connect', 'Pi 연결'), ('enter', '검사 시작'), ('auto', '기본 자동 점검'), ('sensors', '위치 센서'),
         ('motor', '모터 CW · CCW'), ('feeder', '급이기 통신'), ('result', '결과 확인')]
FEED_STEPS = [('connect', 'Pi 연결'), ('enter', '검사 시작'), ('feeder', '급이기 통신'), ('result', '결과 확인')]
CLONE_STEPS = [('connect', 'Pi 연결'), ('enter', '복제 준비'), ('clone', 'SD 복제'), ('result', '완료')]
# What is inspected. DEEPFEED boards carry the same CAN IC on both farms; only the bus speed / sample point differ.
#   dsmc   : DSMC board + Pi (its feeders = DEEPFEED 임신사, 500 kbps / 80 %)
#   feed_g : DEEPFEED 임신사 board alone (DSMC bus, 500 kbps / 80 %)
#   feed_f : DEEPFEED 분만사 board alone (GATEWAY bus, 250 kbps / 60 %)
#   clone  : no inspection, only copies the Pi's SD card (preset unused)
PRODUCTS = {
    'dsmc': dict(name='DSMC', tab='DSMC 보드', preset='DSMC · 임신사 500k / 80%', steps=STEPS, file='DSMC', unit='장비'),
    'feed_g': dict(name='DEEPFEED 임신사', tab='DEEPFEED 임신사', preset='DSMC · 임신사 500k / 80%', steps=FEED_STEPS,
                   file='DEEPFEED_임신사', unit='급이기'),
    'feed_f': dict(name='DEEPFEED 분만사', tab='DEEPFEED 분만사', preset='GATEWAY · 분만사 250k / 60%', steps=FEED_STEPS,
                   file='DEEPFEED_분만사', unit='급이기'),
    'clone': dict(name='SD 복제', tab='SD 복제', preset='DSMC · 임신사 500k / 80%', steps=CLONE_STEPS, file='SD_복제', unit='카드'),
}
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


def cut_short(msg):
    """모터가 끝난 뒤의 Pi 메시지에서 비정상 정지 이유만 꺼낸다. 정상 종료면 ''."""
    normal = ('STOP 요청', '마그네틱 센서 감지', 'MCU 자체 정지', 'encoder changed', '최대 전류', 'STOP logic confirmed', 'No command sent')
    odd = [p for p in (msg or '').split('|') if p.strip() and not p.strip().startswith(normal)]
    return core.stop_reason(msg)[0] if odd else ''


class Runner:
    def __init__(self, cfg=None, product='dsmc'):
        self.cfg = make_cfg(cfg)
        self.next_cfg = None
        self.product = product if product in PRODUCTS else 'dsmc'
        self.reset()

    # ---------------------------------------------------------------- what is inspected
    @property
    def steps(self):
        return PRODUCTS[self.product]['steps']

    def feed_only(self):
        """DEEPFEED board inspection: Pi connection + CAN broadcast search only."""
        return self.product.startswith('feed_')

    def clone_only(self):
        """SD 복제 tab: no inspection items, no CSV."""
        return self.product == 'clone'

    def bus(self):
        """(baud, sample %) this inspection always uses, whatever the developer-mode CAN fields say."""
        b, smp = core.CAN_PRESETS[PRODUCTS[self.product]['preset']]
        return str(b), str(smp)

    def bus_text(self):
        b, smp = self.bus()
        return f'{int(b) // 1000} kbps / {smp}%'

    def set_product(self, product):
        if product in PRODUCTS and product != self.product:
            self.product = product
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
        if self.feed_only():                # DEEPFEED: communication only (the IC has nothing else to check)
            return key == 'feeder'
        return self.cfg['items'].get(key, True)

    # ---------------------------------------------------------------- control
    def reset(self):
        if getattr(self, 'next_cfg', None):
            self.cfg, self.next_cfg = self.next_cfg, None
        turning = self.motor_active()   # [이 장비 다시 검사]를 모터가 도는 중에 눌러도 반드시 멈춘다
        self.idx = 0
        self.status = {k: 'pending' for k, _ in self.steps}
        self.items = {}                 # key -> (value, 'PASS' | 'FAIL' | 'WAIT' | 'INFO' | 'SKIP')
        self.local = {}
        self.pending_actions = ['motor_stop'] if turning else []
        self.saved_path = ''
        self.seq = None                 # inspection number of the day, given at the first save
        self.feeder_ids = []          # IDs found by the 1~255 search
        self.feeder_target = []       # IDs the next feeder_read / feeder_fasting goes to
        self.info = {}
        self.t_step = None

    def key(self):
        return self.steps[self.idx][0]

    def _start_step(self, now):
        self.local = {}
        self.t_step = now
        k = self.key()
        self.status[k] = 'running'
        for item in STEP_ITEMS.get(k, ()):
            self.items.pop(item, None)
        if k in STEP_ITEMS:                 # 다시 검사하면 앞서 저장한 결과는 옛것: 결과 화면에서 새로 판정하고 다시 저장한다
            self.saved_path = ''
            self.status['result'] = 'pending'

    def goto(self, i):
        self.idx = max(0, min(len(self.steps) - 1, i))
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
        return str(getattr(self, 'local', {}).get('phase', '')).startswith(('go_', 'run_', 'stop_'))     # only the motor step uses these names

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
                self.items[item] = ('응답 없음' if v.startswith('응답 없음') else '건너뜀', 'FAIL')     # '대기 중' 같은 진행 문구를 결과로 남기지 않는다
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
        elif k == 'feeder' and self.local.get('phase') == 'wait_rescan':
            self.local.update(phase='scan', manual=True)
            self.local.pop('scan_t', None)
        elif k == 'clone' and self.local.get('phase') == 'ready':
            self.local.update(phase='scan', msg='')
            self.pending_actions.append('clone_scan')
        elif k == 'result' and self.clone_only():
            self.reset()                                 # [다음 카드 복제 ▶] = same Pi, back to the copy step
        elif k == 'result' and self.feed_only():
            self.pending_actions.append('next_feeder')   # [다음 급이기 검사 ▶] = save, keep the Pi session, search again
        elif k == 'result':
            self.pending_actions.append('next_unit')     # [다음 장비 검사 ▶] = restore + save + disconnect, wait for the next board

    def press_alt(self):
        """The quiet second button under the big one (DEEPFEED result: finish = restore + save + disconnect)."""
        if self.key() == 'clone' and self.local.get('phase') == 'run':
            self.pending_actions.append('clone_cancel')
        elif self.key() == 'clone' or (self.key() == 'result' and (self.feed_only() or self.clone_only())):
            self.pending_actions.append('next_unit')

    # SD 복제: the UI reports back what the Pi answered
    def clone_waiting(self):
        return self.key() == 'clone' and self.local.get('phase') == 'scan'

    def clone_started(self):
        if self.clone_waiting():
            self.local['phase'] = 'run'

    def clone_stopped(self, msg=''):
        """No card / refused / answered [아니요]: back to the start button, with the reason."""
        if self.clone_waiting():
            self.local.update(phase='ready', msg=msg)

    def next_feeder(self):
        """DEEPFEED: same Pi, next board -> clear the results and go straight back to the broadcast search."""
        self.reset()

    def fasting(self, on):
        """[절식 ON] / [절식 OFF] on the feeder step: goes to the feeders that passed the communication check."""
        L = self.local
        if self.key() == 'feeder' and L.get('phase') in ('fasting', 'done') and L.get('ok_ids') and self.on('fasting') and not L.get('fast_lost'):
            L.update(phase='fast_run', fast_req='on' if on else 'off')
            L.pop('fast_t', None)
            self.status['feeder'] = 'running'        # 응답을 받기 전에는 다음 단계로 못 간다

    def save(self):
        self.pending_actions.append('save_csv')

    # ---------------------------------------------------------------- results
    def overall(self):
        sts = [st for _, st in self.items.values()]
        if any(st == 'FAIL' for st in sts):
            return 'FAIL'
        if 'WAIT' in sts:
            return 'RUN'
        if self.status['result'] in ('running', 'pass') and sts:
            return 'PASS'
        return 'RUN'

    def counts(self):
        sts = [st for _, st in self.items.values()]
        return sts.count('PASS'), sts.count('FAIL')

    def record(self, ctx):
        if self.feed_only():
            v, stt = self.items.get('feeder', ('', ''))
            return dict(순번=self.seq or '', 시각=datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 검사=PRODUCTS[self.product]['name'],
                        통신=self.bus_text(), 검사_Pi=self.info.get('host', ''), IP=ctx.get('ip', ''), 종합=self.overall(),
                        급이기_통신=f'{stt} {v}'.strip(), **{'급이기 CAN ID · FW': self.info.get('feeders', '')})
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
        view = dict(kicker=f'{self.idx + 1} / {len(self.steps)} 단계', title=self.steps[self.idx][1], say='', tiles=[], detail='', hint='', feeders=[], warn='', alt=None,
                    action='', action_on=False, next_on=self.status[k] in ('pass', 'fail', 'skip'), fail_on=False, prev_on=self.idx > 1)          # 1단계는 연결돼 있으면 바로 지나가므로 [처음으로]로만 간다
        idx0 = self.idx
        if k in STEP_ITEMS and self.status[k] == 'running' and ctx.get('connected') and not ctx.get('session') and not ctx.get('busy'):
            self.abort('중단됨 (검사 상태가 풀림)')     # Pi가 다시 켜졌거나 개발자 모드에서 [운영 복구]를 함: [검사 시작]부터 다시
            self.goto(1)
            self._start_step(now)
            k = self.key()
            view.update(kicker=f'{self.idx + 1} / {len(self.steps)} 단계', title=self.steps[self.idx][1])
            idx0 = self.idx
        if k in STEP_ITEMS and not any(self.on(i) for i in STEP_ITEMS[k]):
            self.status[k] = 'skip'
            view['say'] = '검사 설정에서 꺼 둔 단계입니다. [다음 단계 ▶]를 누르세요'
        else:
            getattr(self, '_tick_' + k)(ctx, now, view, dec, st)
        if self.idx != idx0 and ctx.get('_depth', 0) < 3:     # moved on by itself: show the new step right away
            return self.tick(dict(ctx, _depth=ctx.get('_depth', 0) + 1))
        view['actions'], self.pending_actions = self.pending_actions, []
        view['steps'] = [(name, self.status[key]) for key, name in self.steps]
        view['current'] = self.idx
        view['items'] = [(LABEL[key], self.items[key][0], self.items[key][1]) for key, _ in ITEM_ORDER if key in self.items]
        view['overall'] = self.overall()
        view['counts'] = self.counts()
        view['info'] = dict(self.info)
        view['product'] = self.product
        view['bus'] = self.bus_text()
        view['next_on'] = self.status[self.key()] in ('pass', 'fail', 'skip') and self.idx < len(self.steps) - 1
        # a finished step always shows ONE big centre button to go on (no small bottom [다음] in 검사 모드)
        self.local['press_next'] = bool(view['next_on'] and not view['action'])
        if self.local['press_next']:
            view.update(action='다음 단계 ▶', action_on=True)
        return view

    # 1 ---------------------------------------------------------------
    def _tick_connect(self, ctx, now, view, dec, st):
        if ctx.get('connected') and ctx.get('rev_ok') and not ctx.get('install_needed'):
            self.status['connect'] = 'pass'
            self.goto(self.idx + 1)
            return
        # install needed: an old version answers (connected, wrong rev) OR a brand-new Pi refuses the service key
        if ctx.get('install_needed') or (ctx.get('connected') and not ctx.get('rev_ok')):
            view['say'] = 'Pi 검사 프로그램을 업데이트해야 합니다'
            if ctx.get('session'):          # an old bench session blocks the install: restore first
                view['say'] = '이전 검사가 끝나지 않았습니다. 먼저 [운영 복구]를 누르세요'
                view['hint'] = '복구가 끝나면 이 자리에 [설치 / 업데이트] 버튼이 나옵니다.'
                view.update(action='운영 복구', action_on=not ctx.get('busy'))
                self.local['restore_first'] = True
            else:
                self.local.pop('restore_first', None)
                self.local['need_install'] = True
                if ctx.get('installing'):
                    view['say'] = 'Pi에 검사 프로그램을 설치하는 중… (약 1분)'
                    view['hint'] = '전원과 LAN 선을 빼지 마세요.\n끝나면 자동으로 다음 단계로 넘어갑니다.'
                elif ctx.get('install_error'):
                    view['say'] = '설치하지 못했습니다. [설치 / 업데이트]를 다시 누르세요'
                    view['hint'] = (f'{ctx["install_error"].split(chr(10) * 2)[0][:120]}\n'
                                    '비밀번호가 틀렸으면 다시 물어봅니다. 계속 안 되면 담당자를 부르세요.')
                elif ctx.get('pi_error'):       # 버전을 묻지 못한 것이지 새 Pi라는 뜻은 아니다
                    view['say'] = 'Pi 상태를 확인하지 못했습니다.\n30초 뒤에도 그대로면 [설치 / 업데이트]를 누르세요'
                    view['hint'] = core.ko_error(ctx['pi_error'])[:160]
                else:
                    view['say'] = '새 Pi입니다. [설치 / 업데이트]를 누르세요' if not ctx.get('connected') else 'Pi 프로그램이 예전 버전입니다. [설치 / 업데이트]를 누르세요'
                    view['hint'] = '설치는 약 1분 걸립니다. 처음 한 번은 Pi 비밀번호를 입력합니다.'
                view.update(action='설치 / 업데이트', action_on=not ctx.get('busy'))
            return
        self.local.pop('need_install', None)
        self.local.pop('restore_first', None)
        if ctx.get('searching'):
            view['say'] = '장비를 찾는 중…'
            view['hint'] = '1대면 바로 연결합니다. 여러 대면 목록에서 고르세요.'
            return
        if self.clone_only():
            view['say'] = '복제할 SD카드가 든 Pi를 켜고,\n1분 뒤 [장비 찾기 · 연결]을 누르세요'
            view['hint'] = 'Pi는 DSMC 보드에 연결되어 있어야 합니다.\n찾지 못하면 담당자를 부르세요.'
        elif self.feed_only():
            view['say'] = '검사용 Pi(시험 지그)를 켜고,\n1분 뒤 [장비 찾기 · 연결]을 누르세요'
            view['hint'] = ('Pi는 DSMC 보드에 연결되어 있어야 합니다.\n'
                            'Pi는 한 번만 연결하고, 급이기 보드만 바꿔 끼우세요.')
        else:
            view['say'] = '새 보드와 Pi를 연결하고 전원을 켜세요.\n1분 뒤 [장비 찾기 · 연결]을 누르세요'
            view['hint'] = ('이전 장비는 전원을 끈 뒤 분리하세요.\n'
                            '찾지 못하면 담당자를 부르세요.')
        view.update(action='장비 찾기 · 연결', action_on=not ctx.get('busy'))

    # 2 ---------------------------------------------------------------
    def _tick_enter(self, ctx, now, view, dec, st):
        if not ctx.get('connected') or (ctx.get('bench_error') and ctx.get('install_needed')):
            self.goto(0)
            return
        if ctx.get('session') and (ctx.get('live') or self.feed_only() or self.clone_only()):
            self.status['enter'] = 'pass'
            self.goto(self.idx + 1)
            return
        view['hint'] = ('운영 프로그램이 잠시 멈춥니다.\n모두 마치면 ' + ('[검사 끝내기 · 운영 복구]를 누르세요.' if self.feed_only() else
                        '[끝내기 · 운영 복구]를 누르세요.' if self.clone_only() else '마지막 화면의 [다음 장비 검사 ▶]를 누르세요.'))
        if not ctx.get('session'):
            word = '복제 준비' if self.clone_only() else '검사 시작'
            view['say'] = f'[{word}]{"를" if self.clone_only() else "을"} 누르세요'
            view.update(action=word, action_on=not ctx.get('busy'))
            self.local.pop('t_wait', None)
        else:
            self.local.setdefault('t_wait', now)
            view['say'] = '보드(STM32) 응답을 기다리는 중…'
            if now - self.local['t_wait'] > 10:
                view['say'] = '보드(STM32)가 응답하지 않습니다.\n보드 전원과 UART 케이블을 확인하세요'
                view['hint'] = '그래도 안 되면 [운영 복구]를 누르고 담당자를 부르세요.\n담당자: 개발자 모드에서 보드 1.3 / 1.8 선택도 확인하세요.'
                if ctx.get('bench_error'):          # 보드가 아니라 PC와 Pi 사이 문제다
                    view['say'], view['hint'] = ctx['bench_error'], '복구가 끝나면 이 자리에 [설치 / 업데이트] 버튼이 나옵니다.'
                view.update(action='운영 복구', action_on=not ctx.get('busy'))

    # 3 ---------------------------------------------------------------
    def _tick_auto(self, ctx, now, view, dec, st):
        view['say'] = '자동 점검 중입니다. 잠시 기다리세요'
        view['fail_on'] = True
        L = self.local
        waiting = False                     # an earlier CAN job must end first, and its result must not count as this test
        if self.on('loop') and not L.get('loop_req') and ctx.get('live'):
            waiting = True
            if not ctx.get('can_running'):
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
                self.items['env'] = ('Pi I2C가 꺼져 있어 확인 못 함', 'SKIP')
            elif e.get('ok'):
                okv = self.cfg['temp_min'] <= e['temp'] <= self.cfg['temp_max'] and 0 <= e['humi'] <= 100
                self.items['env'] = (core.env_text(e), 'PASS' if okv else 'FAIL')
            else:
                self.items['env'] = (core.ko_error(e.get('error') or '측정 대기')[:40], 'FAIL' if el > 8 else 'WAIT')
        rows = (ctx.get('can') or {}).get('rows') or []
        res = [] if L.get('loop_req', now) == now else [row[1] for row in rows if len(row) > 1 and str(row[1]).startswith('LOOPBACK')]
        err = '' if L.get('loop_req', now) == now or ctx.get('can_running') else core.can_job_error(ctx.get('can'), ctx.get('can_error'))
        if not self.on('loop'):
            pass
        elif res:
            self.items['loop'] = (('정상', 'PASS') if res[-1] == 'LOOPBACK PASS' else ('실패 (CAN 칩/SPI)', 'FAIL'))
        elif err:
            self.items['loop'] = ('시험 못 함: ' + err, 'FAIL')
        elif not waiting and now - L.get('loop_req', self.t_step) > 8:
            self.items['loop'] = ('응답 없음', 'FAIL')
        else:
            self.items['loop'] = ('시험 중…', 'WAIT')
        for k in STEP_ITEMS['auto']:
            if not self.on(k):
                self.items.pop(k, None)
        mine = [k for k in STEP_ITEMS['auto'] if k in self.items]
        if all(self.items[k][1] != 'WAIT' for k in mine):     # SKIP / INFO never fail the step
            self.status['auto'] = 'fail' if any(self.items[k][1] == 'FAIL' for k in mine) else 'pass'
            view['say'] = '자동 점검이 정상입니다. [다음 단계 ▶]를 누르세요' if self.status['auto'] == 'pass' else '불량 항목이 있습니다.\n빨간 ✗ 항목을 확인하고 [다음 단계 ▶]를 누르세요'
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
                view['say'] = '보드(STM32) 응답을 기다리는 중…'
                L['t'] = now                # the wait time only counts while the board answers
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
                view['say'] = f'{name}({ko}) 센서가 이미 감지 중입니다.\n자석을 뗐다가 다시 대세요'
                self.items[key] = ('감지된 채로 시작', 'WAIT')
            else:
                view['say'] = f'{name}({ko}) 센서에 자석을 대세요'
                self.items[key] = ('대기 중', 'WAIT')
            view['hint'] = f'남은 시간 {max(0, int(T - (now - L["t"])))}초. 감지되면 자동으로 다음 센서로 넘어갑니다.'
            break
        for i, (n, name, ko) in enumerate(SENS):
            v, s = self.items.get(name.lower(), ('', ''))
            kind = 'pass' if s == 'PASS' else 'fail' if s == 'FAIL' else ('now' if i == L['i'] else 'todo')
            sub = {'pass': '✓ PASS', 'fail': '✗ FAIL', 'now': '자석 대기 중…', 'todo': '다음'}[kind]
            view['tiles'].append((name, ko, sub, kind))
        if L['i'] >= len(SENS):
            self.status['sensors'] = 'fail' if any(self.items[n.lower()][1] == 'FAIL' for _, n, _ in SENS) else 'pass'
            view['say'] = '위치 센서 정상. [다음 단계 ▶]를 누르세요' if self.status['sensors'] == 'pass' else '빨간 센서가 불량입니다. [이 단계 다시] 또는 [다음 단계 ▶]'
            view['hint'] = ''
            view['fail_on'] = False

    # 5 ---------------------------------------------------------------
    def _tick_motor(self, ctx, now, view, dec, st):
        if self.status['motor'] not in ('pass', 'fail', 'skip'):
            view['warn'] = '⚠ 모터가 돕니다. 손과 공구를 치우세요. 멈추려면 Esc 키를 누르세요'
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
            self.items[d] = ('보드 응답이 끊겨 중단함', 'FAIL')
            if d == 'cw' and self.on('ccw'):
                self.items.setdefault('ccw', ('중단됨', 'FAIL'))
            L['phase'] = ph = 'done'
        if ph == 'ready':
            problems = []
            if not dec:
                problems.append('보드(STM32) 응답 없음')
            else:
                b = dec['bits']
                if not (b >> 12 & 1):
                    problems.append('모터 전원 OFF')
                if any(o for n, _l, o, _w, _t in dec['leds'] if n in (1, 2, 3)):
                    problems.append('위치 센서에서 자석을 치우세요')
                if m.get('fault'):
                    problems.append('모터가 잠김 (담당자를 부르세요)')
                if running and not m.get('fault'):
                    problems.append('모터가 멈추는 중')
                if ctx.get('can_running'):
                    problems.append('CAN 작업이 끝나기를 기다리는 중')
            L['can_start'] = not problems
            view['say'] = '모터 주변을 비우고 [모터 시험 시작]을 누르세요' if not problems else '시작 전 확인: ' + ', '.join(problems)
            names = [{'cw': '정방향(CW)', 'ccw': '역방향(CCW)'}[d] for d in dirs]
            view['hint'] = f'{", ".join(names)} 순서로 {RUN:g}초씩 자동으로 돕니다.' if len(names) > 1 else f'{names[0]}으로 {RUN:g}초 동안 자동으로 돕니다.'
            view.update(action='모터 시험 시작', action_on=L['can_start'])
        for d in ('cw', 'ccw'):
            if ph == f'go_{d}' and (d == 'cw' or (now - L.get('pause', 0) >= 1.0 and not running)):   # pause, and only once stopped
                L.update({f'{d}_enc0': enc, f'{d}_pmax': 0, f'{d}_peak': 0, f'{d}_t0': now, f'{d}_seen': None, 'msg0': m.get('message')})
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
                    if not running:                  # 아래 STOP이 Pi의 보호 정지 메시지를 덮어쓰기 전에 읽어 둔다
                        L[f'{d}_early'] = cut_short(m.get('message'))
                    self.pending_actions.append('motor_stop')
                    L['phase'] = ph = f'stop_{d}'
                    L[f'{d}_tstop'] = now
                elif L[f'{d}_seen'] is None and now - L[f'{d}_t0'] > 3.0:
                    self.pending_actions.append('motor_stop')
                    why = (core.ko_error(ctx['motor_error']) if ctx.get('motor_error') else      # 앞 구동의 메시지를 이유로 쓰지 않는다
                           core.stop_reason(m['message'])[0] if m.get('message') and m['message'] != L['msg0'] else '응답 없음')
                    self.items[d] = ('돌지 않음: ' + why[:60], 'FAIL')
                    L['phase'] = ph = 'go_ccw' if (d == 'cw' and self.on('ccw')) else 'done'
                    L['pause'] = now
                elif not running and L[f'{d}_seen'] is not None:      # stopped by itself (sensor, protection)
                    self.pending_actions.append('motor_stop')
                    L['phase'] = ph = f'stop_{d}'
                    L[f'{d}_tstop'] = now
                    msg = m.get('message') or ''        # 위치 센서 도달과 STM32 자체 정지만 정상 종료로 본다
                    L[f'{d}_early'] = cut_short(msg) or ('사용자 STOP' if 'STOP 요청' in msg else '')
            elif ph == f'stop_{d}':
                L[f'{d}_pmax'] = max(L[f'{d}_pmax'], abs(enc))
                if not running or now - L[f'{d}_tstop'] > 4.0:
                    pulses = L[f'{d}_pmax']
                    peak = L[f'{d}_peak']
                    bad = []
                    if running:
                        bad.append('정지 안 됨')
                    early = L.get(f'{d}_early') or ('' if running else cut_short(m.get('message')))     # 구동 시간이 끝나는 순간의 보호 정지도 놓치지 않는다
                    if early:                        # protection cut the run short: never a PASS
                        bad.append(f'도중에 멈춤: {early}')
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
            dname = '정방향(CW)' if ph.endswith('_cw') else '역방향(CCW)'
            view['say'] = f'모터를 멈추는 중… {dname}' if ph.startswith('stop_') else f'모터가 {dname}으로 도는 중…'
            view['hint'] = ''
        tiles = []
        for d, name in [x for x in (('cw', 'CW'), ('ccw', 'CCW')) if x[0] in dirs]:
            v, s = self.items.get(d, ('', ''))
            kind = 'pass' if s == 'PASS' else 'fail' if s == 'FAIL' else ('now' if ph.endswith(d) else 'todo')
            tiles.append((name, '정방향' if d == 'cw' else '역방향', {'pass': '✓ PASS', 'fail': '✗ FAIL', 'now': '시험 중…', 'todo': '대기'}[kind], kind))
        view['tiles'] = tiles
        view['detail'] = f'전류 {cur if cur is not None else "—"} mA   ·   엔코더 {enc}'
        if ph == 'done':
            self.status['motor'] = 'fail' if any(self.items.get(d, ('', 'FAIL'))[1] == 'FAIL' for d in dirs) else 'pass'
            view['say'] = '모터가 정상입니다. [다음 단계 ▶]를 누르세요' if self.status['motor'] == 'pass' else '모터가 불량입니다.\n오른쪽 빨간 항목을 확인하고 [다음 단계 ▶]를 누르세요'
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
            if not ctx.get('bench', True) and el <= 60:      # 끊긴 동안은 옛 결과로 판정하지 않는다
                return False
            return ((L.get(key + '_run') or el >= 1.5) and not ctx.get('can_running') and el > 0.8) or el > 60

        def start(key, action, ids):
            L[key + '_t'] = now
            L.pop(key + '_run', None)
            self.feeder_target = list(ids)
            self.pending_actions.append(action)

        def can_start(key, action, ids):
            """Start a CAN job, or wait: without the bench server or during another job it would be refused
            and the old rows would be read as this board's answer."""
            bench = ctx.get('bench', True)
            if ctx.get('can_running') or not bench:
                view['say'] = '앞선 CAN 작업이 끝나기를 기다리는 중…' if bench else '검사 서버 응답을 기다리는 중…'
                view['hint'] = '' if bench else 'Pi 전원과 LAN 선을 확인하세요.'
                return False
            start(key, action, ids)
            return True

        def job_error():
            if not ctx.get('bench', True) or ctx.get('can_running'):
                return '검사 서버 응답이 끊겼거나 CAN 작업이 끝나지 않습니다.'
            return core.can_job_error(can, ctx.get('can_error'))

        def cannot_test(item, why):
            """The CAN job itself did not run: not the feeder's fault, so say that."""
            self.items[item] = ('검사 못 함: ' + why, 'FAIL')
            if item == 'feeder':
                self.info['feeders'] = '검사 못 함: ' + why
                if self.on('fasting'):
                    self.items['fasting'] = ('안 보냄 (CAN 검사 못 함)', 'FAIL')
            else:
                L['fast_lost'] = True       # 토글이 갔는지 모른다: 상태를 다시 읽기 전에는 더 보내지 않는다
            L.update(phase='done', tool_error=True)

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
        L['tool_error'] = L.get('tool_error', False) and L['phase'] == 'done'
        if L['phase'] == 'scan' and ('scan_t' in L or can_start('scan', 'feeder_scan', [])):
            if L['scan_t'] == now:
                self.feeder_ids = []
                self.items['feeder'] = ('검색 중…', 'WAIT')
                if self.on('fasting'):
                    self.items['fasting'] = ('—', 'WAIT')
            n = L['tries']
            view['say'] = ('급이기를 찾는 중…' if not n else
                           f'응답이 없어 다시 찾는 중… ({n}/{self.AUTO_RETRIES})' if not L.get('manual') else '마지막으로 다시 찾는 중…')
            view['hint'] = 'CAN ID 1~255를 모두 확인합니다. 약 2초 걸립니다.' + (f'\n통신 속도: {self.bus_text()}' if self.feed_only() else '')
            if job_done('scan') and job_error():
                cannot_test('feeder', job_error())
            elif job_done('scan'):
                L['found'] = answered()
                L['fw'] = {i: d['fw'] for i, d in summary_rows(can.get('rows')).items() if i in L['found'] and d['fw'] not in ('', '—')}
                self.feeder_ids = list(L['found'])
                if not L['found'] and self.feed_only() and not L.get('manual'):
                    if L['tries'] < self.AUTO_RETRIES:      # nothing answered: search again (3x), then wait for [재시도]
                        L['tries'] += 1
                        L.pop('scan_t', None)
                    else:
                        L['phase'] = 'wait_rescan'
                elif not L['found']:
                    self.items['feeder'] = ('통신 실패', 'FAIL')
                    self.info['feeders'] = '응답한 급이기 없음 (1~255)'
                    if self.on('fasting'):
                        self.items['fasting'] = ('안 보냄 (찾은 급이기 없음)', 'FAIL')
                    L['phase'] = 'done'
                elif self.feed_only():                    # broadcast answer = communication OK
                    L['ok_ids'] = set(L['found'])
                    L['phase'] = 'judge'
                elif self.on('feeder') or self.on('fasting'):     # 절식도 지금 상태를 읽어야 ON / OFF를 맞게 보낸다
                    self.items['feeder'] = ('통신 확인 중…', 'WAIT')
                    L['phase'] = 'read'
                else:
                    L['ok_ids'] = set(L['found'])
                    L['phase'] = 'judge'
        # 2) communication (state read) with retries ---------------------
        if L['phase'] == 'read' and ('read_t' in L or can_start('read', 'feeder_read', bad_ids() if (L['tries'] or L.get('manual')) else L['found'])):
            if L['read_t'] == now:
                L['target'] = list(self.feeder_target)
                n = L['tries']
                self.items['feeder'] = ('통신 확인 중' + (' (수동 재시도)' if L.get('manual') else f' (재시도 {n}/{self.AUTO_RETRIES})' if n else '') + '…', 'WAIT')
            n = L['tries']
            view['say'] = (f'급이기 {core.ids_text(L["target"])}번을 마지막으로 확인하는 중…' if L.get('manual')
                           else f'급이기 {core.ids_text(L["target"])}번을 다시 확인하는 중… ({n}/{self.AUTO_RETRIES})' if n
                           else f'찾은 급이기 {len(L["found"])}대와 통신을 확인하는 중…')
            view['hint'] = '찾은 ID: ' + core.ids_text(L['found'])
            if job_done('read') and job_error():
                cannot_test('feeder', job_error())
            elif job_done('read'):
                got = set(answered())
                for i, d in summary_rows(can.get('rows')).items():
                    if i in got and d['fw'] not in ('', '—'):
                        L.setdefault('fw', {})[i] = d['fw']
                for i, d in summary_rows(can.get('rows')).items():
                    if d['state'] in ('절식 중', '해제'):
                        L.setdefault('fstate', {})[i] = d['state']
                L['ok_ids'] |= {i for i in L['target'] if i in got}
                if not self.on('feeder'):       # 절식만 검사: 찾은 급이기 모두에 보내고 응답으로 판정한다
                    L['ok_ids'] = set(L['found'])
                if not bad_ids() or L.get('manual'):
                    L['phase'] = 'judge'
                elif L['tries'] < self.AUTO_RETRIES:
                    L['tries'] += 1
                    L.pop('read_t', None)
                else:
                    L['phase'] = 'wait_retry'
        if L['phase'] == 'wait_rescan':
            self.items['feeder'] = ('응답 없음 (재시도 필요)', 'WAIT')
            view['say'] = '응답한 급이기가 없습니다.\n배선을 확인하고 [재시도]를 누르세요'
            view['hint'] = ('전원, CAN 선, 커넥터, 위쪽 탭(임신사 / 분만사)이 맞는지 확인하세요.\n'
                            '또 응답이 없으면 FAIL로 기록합니다.')
            view.update(action='재시도', action_on=True)
        if L['phase'] == 'wait_retry':
            bad = bad_ids()
            self.items['feeder'] = ('응답 없음 (재시도 필요)', 'WAIT')
            view['say'] = f'급이기 {core.ids_text(bad)}번이 응답하지 않습니다.\n배선을 확인하고 [재시도]를 누르세요'
            view['hint'] = '급이기 전원, CAN 선, 커넥터를 확인하세요.\n또 응답이 없으면 FAIL로 기록하고 넘어갑니다.'
            view.update(action='재시도', action_on=True)
        if L['phase'] == 'judge':
            bad = bad_ids()
            text = f'{len(L["found"])}대 찾음: {self._fw_groups(L["found"], L.get("fw", {}))}'
            if bad:
                text += f' · 통신 실패 {core.ids_text(bad)} (재시도 후에도 응답 없음. 급이기 또는 DSMC 불량)'
            if self.feed_only():
                text = f'{self.bus_text()} · ' + text
            self.info['feeders'] = text                     # full list (CAN ID · FW · failures) goes to the CSV
            if self.on('feeder'):
                self.items['feeder'] = ('통신 실패' if bad else '통신 성공', 'FAIL' if bad else 'PASS')
            if not self.on('fasting'):
                L['phase'] = 'done'
            elif not L['ok_ids']:
                self.items['fasting'] = ('안 보냄 (통신되는 급이기 없음)', 'FAIL')
                L['phase'] = 'done'
            else:
                self.items['fasting'] = ('버튼을 기다리는 중', 'WAIT')
                L['phase'] = 'fasting'
        # 3) fasting buttons -----------------------------------------------
        ok = sorted(L['ok_ids'])
        if L['phase'] == 'fasting':
            view['fasting'] = True
            view['say'] = '[절식 ON] 또는 [절식 OFF] 중 하나만 누르세요'
            bad = bad_ids()
            view['hint'] = (f'급이기 {len(ok)}대에 보냅니다. 응답이 오면 정상입니다.'
                            + (f'\n응답이 없던 {core.ids_text(bad)}번은 이미 FAIL로 기록했습니다.' if bad else ''))
        if L['phase'] == 'fast_run':
            # The real feeder toggles on every 0x02 command (value 0 is ignored), so ON / OFF = toggle only the
            # feeders whose last read state differs from the target. ACK back = OK.
            word = '절식 ON' if L['fast_req'] == 'on' else '절식 OFF'
            want = '절식 중' if L['fast_req'] == 'on' else '해제'
            fst = L.setdefault('fstate', {})
            if 'fast_t' not in L:
                L['send'] = [i for i in ok if fst.get(i) != want]
                L['already'] = [i for i in ok if fst.get(i) == want]
                if not L['send']:
                    L['fast_t'] = now
                elif can_start('fast', 'feeder_fasting', L['send']):
                    self.items['fasting'] = (f'{word} 보내는 중… ({len(L["send"])}대)', 'WAIT')
            view['fasting'] = False
            if 'fast_t' in L:
                view['say'] = f'급이기 {len(L["send"])}대에 {word} 보내는 중…'
                view['hint'] = '급이기 응답을 기다립니다. 몇 초 걸립니다.'
            if 'fast_t' not in L:
                pass
            elif L['send'] and job_done('fast') and job_error():
                cannot_test('fasting', job_error())
            elif not L['send'] or job_done('fast'):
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
                text = (f'{word} ACK {len(L["send"]) - len(fail)}/{len(L["send"])}대' if L['send'] else f'이미 모두 {want} (보내지 않음)')
                if L['send'] and L['already']:
                    text += f' · 이미 {want} {len(L["already"])}대'
                if fail:
                    text += f' · ACK 없음 {core.ids_text(fail)}'
                self.items['fasting'] = (text, 'FAIL' if fail else 'PASS')
                L['phase'] = 'done'
        if L['phase'] == 'done':
            view['fail_on'] = False
            if self.on('fasting') and ok and not L.get('fast_lost'):
                view['fasting'] = True       # can still send ON / OFF again (e.g. back to 해제)
            sts = [self.items[k][1] for k in ('feeder', 'fasting') if k in self.items]
            failed = 'FAIL' in sts
            self.status['feeder'] = 'fail' if failed else 'pass'
            what = '급이기 통신 · 절식' if self.on('fasting') else '급이기 통신'
            view['say'] = (f'{what} 정상입니다. [다음 단계 ▶]를 누르세요' if not failed else
                           '급이기를 검사하지 못했습니다.\n검사 장비를 확인하고 [이 단계 다시]를 누르세요' if L['tool_error'] else
                           '급이기가 불량입니다.\n오른쪽 빨간 항목을 확인하고 [다음 단계 ▶]를 누르세요')
            view['hint'] = ' / '.join(f'{LABEL[k]}: {self.items[k][0]}' for k in ('feeder', 'fasting') if k in self.items)
        if not self.on('feeder'):
            self.items.pop('feeder', None)      # 꺼 둔 항목은 결과에 넣지 않는다
        found = L.get('found') or []
        if found:
            fast = L.get('fast', {})
            judged = L['phase'] not in ('scan', 'read')

            def mark(i):
                return '✓' if i in L['ok_ids'] else ('✗' if judged else '·')
            fwm = L.get('fw', {})
            view['feeders'] = [dict(id=i, fw=fwm.get(i, '?'), st='ok' if i in L['ok_ids'] else ('bad' if judged else 'wait'),
                                    note=fast.get(i, '')) for i in found]

    # SD 복제 ----------------------------------------------------------
    def _tick_clone(self, ctx, now, view, dec, st):
        L = self.local
        L.setdefault('phase', 'ready')
        c = ctx.get('clone') or {}
        if c.get('running'):                # also a copy that was already running when we connected
            L['phase'] = 'run'
        elif L['phase'] == 'run' and c.get('done'):
            self.info['clone_warn'] = c.get('warn') or ''
            self.status['clone'] = 'pass'
            self.goto(self.idx + 1)
            return
        elif L['phase'] == 'run':
            L.update(phase='ready', msg=f'복제 {c.get("phase") or "중단됨"}: {core.ko_error(c.get("error")) if c.get("error") else "Pi가 다시 켜졌을 수 있습니다. 다시 복제하세요"}')
        if L['phase'] != 'run' and not (ctx.get('connected') and ctx.get('session')):
            self.goto(0)
            return
        if L['phase'] == 'run':
            gb = lambda b: f'{(b or 0) / 1e9:.1f}'
            view['say'] = f'복제 중… {c.get("pct") or 0:.0f}%'
            view['warn'] = '⚠ 끝날 때까지 새 카드와 전원을 빼지 마세요'
            view['detail'] = c.get('phase', '') + (f'   {gb(c.get("copied"))} / {gb(c.get("used"))} GB' if c.get('copied') else '')
            view['hint'] = 'Pi와 통신이 안 됩니다. Pi 전원과 LAN 선을 확인하세요.\n계속 안 되면 이 프로그램을 껐다 켜세요.' if ctx.get('clone_lost') else '끝나면 자동으로 다음 화면으로 넘어갑니다.'
            view['alt'] = '복제 중지'
        elif L['phase'] == 'scan':
            view['say'] = '새 카드를 확인하는 중…'
        else:
            view['say'] = '새 SD카드를 USB 리더에 넣어 Pi에 꽂고,\n[복제 시작]을 누르세요'
            view['hint'] = L.get('msg') or '새 카드는 1장만 꽂으세요.\n새 카드에 있던 내용은 모두 지워집니다.'
            view.update(action='복제 시작', action_on=not ctx.get('busy'), alt='끝내기 · 운영 복구')

    # 7 ---------------------------------------------------------------
    def _tick_result(self, ctx, now, view, dec, st):
        if self.clone_only():
            self.status['result'] = 'pass'
            warn = self.info.get('clone_warn')
            view['say'] = '✓ 복제가 끝났습니다. 지금 새 카드를 빼세요'
            view['warn'] = '⚠ 새 카드를 꽂은 채로 Pi를 다시 켜지 마세요'
            view['hint'] = '더 만들려면 [다음 카드 복제 ▶]를 누르세요.\n모두 끝났으면 [끝내기 · 운영 복구]를 누르세요.' + (f'\n참고: {warn}' if warn else '')
            view.update(action='다음 카드 복제 ▶', action_on=not ctx.get('busy'), alt='끝내기 · 운영 복구')
            return
        if self.status['result'] == 'pending' or self.status['result'] == 'running':
            self.status['result'] = 'running'
            if ctx.get('autosave') and not self.saved_path and not self.local.get('saved'):
                self.local['saved'] = True
                self.pending_actions.append('save_csv')
        ov = self.overall()
        p, f = self.counts()
        view['say'] = ('✓ 합격 (PASS)' if ov == 'PASS' else '✗ 불합격 (FAIL)') + f'   정상 {p}개, 불량 {f}개'
        bad = [f'{LABEL[k]} ({v})' if v not in ('', '—') else LABEL[k] for k, _ in ITEM_ORDER if k in self.items for v, stt in [self.items[k]] if stt == 'FAIL']
        if self.feed_only():
            view['hint'] = ('불합격 항목: ' + ', '.join(bad) + '\n' if bad else '') + ('✓ 결과를 저장했습니다.\n' if self.saved_path else '') + \
                '다음 급이기 보드로 바꿔 끼우고 [다음 급이기 검사 ▶]를 누르세요.\n모두 끝났으면 [검사 끝내기 · 운영 복구]를 누르세요.'
            view.update(action='다음 급이기 검사 ▶', action_on=not ctx.get('busy') and ctx.get('session'), alt='검사 끝내기 · 운영 복구')
            return
        view['hint'] = ('불합격 항목: ' + ', '.join(bad) + '\n' if bad else '') + ('✓ 결과를 저장했습니다.\n' if self.saved_path else '') + \
            '[다음 장비 검사 ▶]를 누르면 운영 프로그램을 되돌리고 연결을 끊습니다.'
        view.update(action='다음 장비 검사 ▶', action_on=not ctx.get('busy'))
        if not ctx.get('session'):
            self.status['result'] = 'pass' if ov == 'PASS' else 'fail'


def save_csv(record, folder=None, prefix='DSMC'):
    """Append one inspection to <Documents>/DSMC_검사결과/DSMC_검사결과_YYYYMMDD.csv (Excel-friendly UTF-8 BOM)."""
    folder = pathlib.Path(folder) if folder else pathlib.Path.home() / 'Documents' / 'DSMC_검사결과'
    folder.mkdir(parents=True, exist_ok=True)
    base = f'{prefix}_검사결과_{datetime.date.today():%Y%m%d}'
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
