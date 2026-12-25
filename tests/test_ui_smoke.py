"""UI smoke test: fake PySide6 + fake SSH + real demo Pi server. Exercises dsmc_lite.pyw code paths
(connect -> status -> enter -> live state + graph -> motor run/stop -> frozen UI auto stop -> CAN -> restore -> close)."""
import importlib.machinery, importlib.util, os, pathlib, re, subprocess, sys, tempfile, time, types
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['LOCALAPPDATA'] = tempfile.mkdtemp()

TIMERS = []
asked = []


class Stub:
    def __init__(self, name='stub'): object.__setattr__(self, '_n', name)
    def __getattr__(self, k):
        if k.startswith('__'): raise AttributeError(k)
        v = Stub(k); object.__setattr__(self, k, v); return v
    def __call__(self, *a, **k): return Stub()
    def __or__(self, o): return self
    __ror__ = __or__


class Meta(type):
    def __getattr__(cls, k):
        if k.startswith('__'): raise AttributeError(k)
        v = Stub(k); setattr(cls, k, v); return v


class Sig:
    def __init__(self): self.fns = []
    def connect(self, fn): self.fns.append(fn)


class W(metaclass=Meta):
    def __init__(self, *a, **kw):
        self._text = next((x for x in a if isinstance(x, str)), '')
        self._enabled = True; self._props = {}; self._css = ''; self.items = []; self.rows = []; self.lines = []; self._cur = ''
        self.clicked = Sig(); self.returnPressed = Sig(); self.currentTextChanged = Sig()
    def __getattr__(self, k):
        if k.startswith('__'): raise AttributeError(k)
        return Stub(k)
    def setText(self, t): self._text = t
    def setToolTip(self, t): self._tip = t
    def toolTip(self): return getattr(self, '_tip', '')
    def text(self): return self._text
    def setEnabled(self, e): self._enabled = bool(e)
    def isEnabled(self): return self._enabled
    def setStyleSheet(self, c): self._css = c
    def setProperty(self, k, v): self._props[k] = v
    def property(self, k): return self._props.get(k)
    def addItems(self, items): self.items = list(items); self._cur = self._cur or self.items[0]
    def currentText(self): return self._cur
    def setCurrentText(self, t): self._cur = t
    def rowCount(self): return len(self.rows)
    def insertRow(self, r): self.rows.insert(r, [None] * 5)
    def setRowCount(self, n): self.rows = self.rows[:n]
    def setItem(self, r, c, it): self.rows[r][c] = it
    def appendPlainText(self, s): self.lines.append(s)
    def setVisible(self, v): self._vis = bool(v)
    def setChecked(self, v): self._chk = bool(v)
    def isChecked(self): return getattr(self, '_chk', False)
    def isVisible(self): return getattr(self, '_vis', True)
    def setValue(self, v): self._val = v
    def value(self): return getattr(self, '_val', 0)
    def setFormat(self, f): self._fmt = f
    def format(self): return getattr(self, '_fmt', '')
    def width(self): return 400
    def height(self): return 200


class QTimer(W):
    def __init__(self, *a):
        super().__init__(); self.timeout = Sig()
    def start(self, ms): TIMERS.append(self)


class QShortcut(W):
    def __init__(self, *a, **k):
        super().__init__(); self.activated = Sig()


class Flag:
    def __init__(self, n): self.n = n
    def __or__(self, o): return self


class QMessageBox(W):
    StandardButton = types.SimpleNamespace(Yes=Flag('Yes'), No=Flag('No'))
    @staticmethod
    def question(p, t, text, *a): asked.append(text); return QMessageBox.StandardButton.Yes
    @staticmethod
    def warning(p, t, text, *a):
        asked.append(text if a else 'WARN ' + text); return QMessageBox.StandardButton.Yes
    @staticmethod
    def critical(p, t, text, *a): asked.append('ERROR ' + text)
    @staticmethod
    def information(p, t, text, *a): asked.append('INFO ' + text)


class QInputDialog(W):
    @staticmethod
    def getText(*a): return '', False


core_m = types.ModuleType('PySide6.QtCore'); gui = types.ModuleType('PySide6.QtGui'); wid = types.ModuleType('PySide6.QtWidgets')
core_m.Qt = Stub('Qt'); core_m.QTimer = QTimer; core_m.QPointF = W; core_m.QPoint = W; core_m.QRect = W
for n in ('QColor', 'QFont', 'QKeySequence', 'QPainter', 'QPen', 'QPolygonF'): setattr(gui, n, W)
gui.QShortcut = QShortcut
for n in ('QAbstractItemView', 'QApplication', 'QScrollArea', 'QComboBox', 'QFileDialog', 'QDialog', 'QDialogButtonBox', 'QFrame', 'QGridLayout', 'QHBoxLayout', 'QHeaderView', 'QLabel', 'QLineEdit',
          'QMainWindow', 'QPlainTextEdit', 'QProgressBar', 'QPushButton', 'QSizePolicy', 'QTabWidget', 'QTableWidget', 'QTableWidgetItem', 'QVBoxLayout', 'QWidget'):
    setattr(wid, n, type(n, (W,), {}))
class QCheckBox(W):
    def __init__(self, *a, **k): super().__init__(*a, **k); self._chk = False; self.toggled = Sig()
    def setChecked(self, v): self._chk = bool(v)
    def isChecked(self): return self._chk
class QStackedWidget(W):
    def __init__(self, *a, **k): super().__init__(*a, **k); self._i = 0
    def currentIndex(self): return self._i
    def setCurrentIndex(self, i): self._i = i
wid.QStackedWidget = QStackedWidget; wid.QCheckBox = QCheckBox; wid.QToolTip = Stub('QToolTip'); wid.QMessageBox = QMessageBox; wid.QInputDialog = QInputDialog
pkg = types.ModuleType('PySide6'); pkg.QtCore, pkg.QtGui, pkg.QtWidgets = core_m, gui, wid
sys.modules.update({'PySide6': pkg, 'PySide6.QtCore': core_m, 'PySide6.QtGui': gui, 'PySide6.QtWidgets': wid})

spec = importlib.util.spec_from_loader('dsmc_lite', importlib.machinery.SourceFileLoader('dsmc_lite', str(ROOT / 'dsmc_lite.pyw')))
ui = importlib.util.module_from_spec(spec); spec.loader.exec_module(ui)
core = ui.core


def pump(seconds, skip=()):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for t in list(TIMERS):
            if t not in skip:
                for fn in t.timeout.fns: fn()
        time.sleep(.05)


ok = 0
def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)

p = subprocess.Popen([sys.executable, str(ROOT / 'pi' / 'dsmc_web.py'), '--demo', '--enable-motor', '--enable-aux', '--listen', '127.0.0.1',
                      '--http-port', '18083', '--log-dir', tempfile.mkdtemp()], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    token = None
    for _ in range(50):
        line = p.stdout.readline()
        mt = re.search(r'token \(GUI\): ([0-9a-f]+)', line)
        if mt: token = mt.group(1)
        if 'http://' in line: break
    Orig = core.Bench
    core.Bench = lambda h, t: Orig(h, t, port=18083)

    class FakeSsh:
        host = '127.0.0.1'
        peer = ''
        password = None
        session = False
        actions = []
        board = '1.8'
        clone = {}
        def service(self, action):
            FakeSsh.actions.append(action)
            if action == 'clone-scan':
                return dict(ok=True, source=dict(disk='mmcblk0', size=32e9, used=4e9, need=4.9e9), boot_select_usb=False, clone=FakeSsh.clone,
                            targets=[dict(name='sda', model='Generic SD Reader', size=16e9, fits=True, in_use=[], parts=[dict(name='sda1', size=15e9, fstype='exfat', label='PHOTOS', mounted='/media/pi/PHOTOS')])],
                            disks=[dict(name='mmcblk0', size=32e9, tran='', model='', role='source', parts=[dict(name='mmcblk0p1', size=268e6, fstype='vfat', label='boot', mounted='/boot'), dict(name='mmcblk0p2', size=31.7e9, fstype='ext4', label='rootfs', mounted='/')]),
                                   dict(name='sda', size=16e9, tran='usb', model='Generic SD Reader', role='ok', parts=[dict(name='sda1', size=15e9, fstype='exfat', label='PHOTOS', mounted='/media/pi/PHOTOS')])])
            if action.startswith('clone-start-'):
                FakeSsh.clone = dict(running=True, dev=action[-3:], phase='파일 복사', pct=10, copied=1e9, used=4e9, polls=0)
                return dict(ok=True, clone=FakeSsh.clone)
            if action == 'clone-status':
                c = FakeSsh.clone
                if c.get('running'):
                    c['polls'] += 1; c['pct'] = min(100, c['pct'] + 40)
                    if c['polls'] >= 3: c.update(running=False, done=True, phase='완료', pct=100)
                return dict(ok=True, clone=dict(c))
            if action == 'clone-cancel':
                FakeSsh.clone.update(running=False, done=False, phase='중지됨', error='사용자가 중지함')
                return dict(ok=True, clone=dict(FakeSsh.clone))
            if action.startswith('enter'): FakeSsh.session = True
            if action.startswith('enter-'): FakeSsh.board = action[6:]
            if action == 'restore': FakeSsh.session = False
            s = dict(ok=True, hostname='dsmc-v18-01', service_revision=core.REVISION, feeder_cfg={'feeders': {'1-4-2': 41, '1-4-3': 42}, 'canid': 107}, ipv4=[{'if': 'eth0', 'ip': '127.0.0.1', 'prefix': 8}], detected_board='1.8', detect_source='config.js: mcuSerialPort /dev/serial0', board=FakeSsh.board, pm2={'DSMC': dict(status='stopped' if self.session else 'online', pid=0 if self.session else 11)},
                     absent=['DSMCFeed'], service=dict(status='active' if self.session else 'inactive', pid=700 if self.session else 0), session=self.session)
            if self.session: s['token'] = token
            return s
        def close(self): pass

    ui.updater.DEFAULT_REPO = ""          # no real GitHub call from the test
    app = ui.App()
    check('Esc shortcut wired to STOP', app.esc.activated.fns == [app.esc_stop])
    check('preset locks baud/sample', not app.baud.isEnabled() and app.baud.currentText() == '500000')
    app.ssh = FakeSsh(); app.svc_q.put('status')
    pump(.8)
    c = app.svc_cards
    check('banner: connected and ready: ' + app.banner.text()[:40], '연결됨' in app.banner.text() and '[검사 시작]' in app.banner.toolTip())
    check('status shown: DSMC ONLINE, DSMCFeed skipped', c['DSMC'].text() == '실행 중' and '없음' in c['DSMCFeed'].text())
    check('검사 시작 enabled, 운영 복구 disabled', app.b_enter.isEnabled() and not app.b_restore.isEnabled())
    check('motor disabled before session', not app.b_start.isEnabled())

    app.enter(); pump(1.5)
    check('safety confirmation asked once', any('검사를 시작합니다' in a for a in asked))
    check('session live: STM32 OK card', c['stm'].text().startswith('정상'))
    check('banner: 검사 중 + STM32 OK: ' + app.banner.text()[:30], '검사 중' in app.banner.text() and 'STM32 정상' in app.banner.text())
    check('auto enter sends plain enter', FakeSsh.actions[-1] == 'enter')
    check('FW value shown', app.val_rows[0][1].text().startswith('4.0.0.0'))
    check('1.8 LED labels incl. OCD', any(t.text() == 'OCD' for _, _, t in app.led_cells))
    check('board selector locked during session', not app.board.isEnabled())
    check('subtitle shows PCB V1.8', app.subtitle.text().startswith('PCB V1.8'))
    check('START disabled until direction picked', not app.b_start.isEnabled())
    app.pick('cw'); pump(.4)
    check('START enabled, CW highlighted', app.b_start.isEnabled() and app.b_cw.property('selected') == 'true')
    check('idle panel lists START conditions: ' + app.motor_checks.text()[:60], 'START 가능' in app.motor_checks.text() and '위치 센서 미감지' in app.motor_checks.text())
    app.motor_start(); pump(1.6)
    check('running shown: ' + app.big_state.text(), app.big_state.text() == 'RUN CW' and app.big_current.text() == '420 mA')
    check('running panel shows what is watched', '구동 중' in app.motor_reason.text() and '전류 420 / 1250 mA' in app.motor_checks.text())
    check('graph collecting current samples', len(app.graph.points) >= 5 and app.graph.points[-1][1] == 420)
    app.graph.paintEvent(None)
    check('graph paint code runs', True)
    check('CAN buttons disabled while motor busy', not app.b_can_active.isEnabled())
    pump(1.0)
    check('heartbeat keeps run alive past 2 s lease', app.big_state.text() == 'RUN CW')
    app.motor_stop(); pump(1.2)
    check('stopped: ' + app.motor_msg.text()[:40], app.big_state.text() == 'STOP' and 'STOP logic confirmed' in app.motor_msg.text())

    app.pick('ccw'); pump(.3); app.motor_start(); pump(1.0)
    check('second run started', app.big_state.text() == 'RUN CCW')
    pump(3.5, skip={app.t_refresh})     # window stops refreshing (frozen)
    pump(.6)
    check('frozen UI -> heartbeat stopped -> Pi auto stop: ' + app.motor_msg.text()[:30], app.big_state.text() == 'STOP' and '연결 유지' in app.motor_msg.text())
    check('stop reason in plain words: ' + app.motor_reason.text(), '화면/통신 끊김 2초' in app.motor_reason.text())
    # ---- easy inspection mode against the real demo bench
    check('starts in easy mode, [개발자 모드] switches', app.stack.currentIndex() == 0 and app.b_mode.text() == '개발자 모드')
    _csv_dir = tempfile.mkdtemp(); _orig_save = ui.easy_flow.save_csv
    ui.easy_flow.save_csv = lambda rec, folder=None, prefix='DSMC': _orig_save(rec, _csv_dir, prefix)
    app.easy.reset()
    for _ in range(40):
        pump(.25)
        if app.easy.status['auto'] in ('pass', 'fail'): break
    v = app.easy.tick(app._easy_ctx()); items = {n: (x, st) for n, x, st in v['items']}
    check('easy: connect + 검사 시작 passed by themselves, auto check done: ' + str({k: st for k, (x, st) in items.items()}),
          v['steps'][0][1] == 'pass' and v['steps'][1][1] == 'pass' and items['STM32 응답'][1] == 'PASS' and items['CAN 칩 (루프백)'][1] == 'PASS' and items['온습도 센서'][1] == 'PASS' and not any('배터리' in k for k in items))
    check('easy: right panel lists results, device info shows hostname', '온습도 센서' in app.e_items.text() and 'dsmc-v18-01' in app.e_info.text())
    check('easy: line worker sees no developer header buttons (IP / 연결 / IP 검색 / 설치 / SD 복제), no small bottom [다음]',
          not any(w.isVisible() for w in app.dev_head) and not app.e_next.isVisible() and app.b_mode.isVisible())
    check('easy: header tool row + board selector hidden, step progress shown: ' + app.e_prog_text.text(),
          not app.tool_row.isVisible() and not app.board.isVisible() and app.e_prog_text.text().endswith('단계 완료') and app.conn_text.text() != '')
    check('easy: finished auto step -> big centre [다음 단계 ▶], [결과 저장] off until 결과 확인', app.e_action.isVisible() and app.e_action.text() == '다음 단계 ▶' and not app.e_save.isEnabled())
    app.e_action.clicked.fns[0](); pump(.3)
    check('easy: sensor step asks for ZP with big tiles', app.e_title.text() == '위치 센서' and 'ZP' in app.e_say.text() and app.e_tiles[0].isVisible())
    n_ask = len(asked); app.e_fail.clicked.fns[0](); pump(.3)
    check('easy: [불량 처리하고 넘기기] asks first, then FAILs the step', len(asked) == n_ask + 1 and '불량(FAIL)' in asked[-1] and app.easy.status['sensors'] == 'fail')
    check('easy: motor step shows the yellow safety line (Esc)', app.e_warn.isVisible() and 'Esc' in app.e_warn.text())
    check('easy: motor step waits for the button', app.e_title.text() == '모터 CW · CCW' and app.e_action.text() == '모터 시험 시작')
    app.easy.press()
    for _ in range(80):
        pump(.25)
        if app.easy.status['motor'] in ('pass', 'fail'): break
    v = app.easy.tick(app._easy_ctx()); items = {n: (x, st) for n, x, st in v['items']}
    check('easy: motor CW+CCW ran on the bench and stopped: ' + items.get('모터 CW', ('', ''))[0] + ' / ' + items.get('모터 CCW', ('', ''))[0],
          app.easy.status['motor'] in ('pass', 'fail') and '모터 CW' in items and '모터 CCW' in items and not (app.state or {}).get('motor', {}).get('busy'))
    # leaving easy mode mid motor test stops the motor
    app.easy.retry(); pump(.6); app.easy.press()
    for _ in range(20):
        pump(.25)
        if (app.state or {}).get('motor', {}).get('busy'): break
    app.toggle_mode(); pump(1.2)
    check('developer mode shows the header tools again', all(w.isVisible() for w in app.dev_head))
    check('switch to developer mode mid motor test -> motor stopped, test ended', not (app.state or {}).get('motor', {}).get('busy') and app.easy.status['motor'] == 'running' and app.easy.local.get('phase') == 'done')
    app.toggle_mode(); pump(.3)
    app.easy.next()
    for _ in range(240):
        pump(.25)
        if app.easy.local.get('phase') in ('fasting', 'done', 'wait_retry'): break
    pump(.3)
    v = app.easy.tick(app._easy_ctx()); items = {n: (x, st) for n, x, st in v['items']}
    check('easy: feeder search 1~255 found the demo feeders and talked to them: ' + items['급이기 통신'][0],
          items['급이기 통신'] == ('통신 성공', 'PASS') and '255대 찾음' in app.easy.info.get('feeders', '') and app.easy.feeder_ids[:2] == [1, 2])
    check('easy: [절식 ON] / [절식 OFF] buttons shown and enabled, nothing sent yet', app.e_fast_on.isVisible() and app.e_fast_off.isVisible() and app.e_fast_on.isEnabled() and items['급이기 절식'][1] == 'WAIT')
    for btn, word in ((app.e_fast_on, '절식 ON'), (app.e_fast_off, '절식 OFF')):
        assert btn.isEnabled(); [fn() for fn in btn.clicked.fns]
        for _ in range(80):
            pump(.25)
            if app.easy.local.get('phase') == 'done': break
        v = app.easy.tick(app._easy_ctx()); items = {n: (x, st) for n, x, st in v['items']}
        check(f'easy: [{word}] -> ACK from the demo feeders = PASS: ' + items['급이기 절식'][0], items['급이기 절식'] == (f'{word} ACK 255/255대', 'PASS') and app.easy.local['fstate'].get(3) == ('절식 중' if word == '절식 ON' else '해제') and app.easy.status['feeder'] == 'pass')
    check('CAN ID range defaults to 1~255, easy feeder step left it alone', app.id_start.text() == '1' and app.id_end.text() == '255')
    app.easy.next(); pump(.6)
    check('easy: result step auto-saved CSV, one big [다음 장비 검사 ▶], no separate big button', app.easy.saved_path.startswith(_csv_dir) and app.e_action.text() == '다음 장비 검사 ▶' and app.e_title.text() == '결과 확인' and not app.e_new_pi.isVisible())
    # ---- DEEPFEED tabs (demo Pi, same session): broadcast at the tab's bus speed, next board keeps the session
    _seen = []
    _orig_cs = app.bench.can_start
    app.bench.can_start = lambda params: (_seen.append(dict(params)), _orig_cs(params))[1]
    app.e_tabs['feed_f'].clicked.fns[0]()                       # unsaved? the result above is saved -> no question
    pump(.3)
    check('DEEPFEED 분만사 tab: 4 steps shown, bus label 250 kbps / 60%', app.easy.product == 'feed_f' and app.e_tabs['feed_f'].isChecked()
          and not app.e_tabs['dsmc'].isChecked() and sum(lb.isVisible() for lb in app.e_steps) == 4 and '250 kbps / 60%' in app.e_bus.text())
    for _ in range(120):
        pump(.25)
        if app.easy.status['feeder'] in ('pass', 'fail'): break
    v = app.easy.tick(app._easy_ctx()); items = {n: (x, st) for n, x, st in v['items']}
    check('DEEPFEED 분만사: broadcast sent at 250000 / 60 (developer fields untouched), feeders found: ' + str(items.get('급이기 통신')),
          _seen and _seen[-1]['baud'] == '250000' and _seen[-1]['sample'] == '60' and app.baud.currentText() == '500000'
          and items.get('급이기 통신') == ('통신 성공', 'PASS') and '급이기 절식' not in items)
    app.easy.next(); pump(.6)
    check('DEEPFEED result: [다음 급이기 검사 ▶] + quiet [검사 끝내기 · 운영 복구], saved to DEEPFEED_분만사 file',
          app.e_action.text() == '다음 급이기 검사 ▶' and app.e_alt.isVisible() and 'DEEPFEED_분만사_검사결과_' in app.easy.saved_path)
    _n = len(_seen)
    app.e_action.clicked.fns[0](); pump(1.0)
    check('[다음 급이기 검사 ▶]: session kept, back on the feeder step searching again', app.svc.get('session') and app.easy.key() == 'feeder' and len(_seen) > _n)
    for _ in range(120):
        pump(.25)
        if app.easy.status['feeder'] in ('pass', 'fail'): break
    app.e_tabs['dsmc'].clicked.fns[0](); pump(.3)
    check('back to the DSMC tab: 7 steps, DSMC feeder step will use 500 kbps / 80%', app.easy.product == 'dsmc' and sum(lb.isVisible() for lb in app.e_steps) == 7 and app.easy.bus() == ('500000', '80'))
    app.bench.can_start = _orig_cs
    app.easy.goto(len(app.easy.steps) - 1); pump(.3)          # DSMC result screen again for the production-line test
    # ---- production line: [다음 장비 ▶] = restore -> save -> disconnect -> IP search -> auto connect
    _orig_disc, _orig_ssh = ui.core.discover, ui.core.Ssh
    ui.core.discover = lambda progress=None, **kw: [dict(host='127.0.0.1', pi=True, mac='', name='dsmc-v18-01', banner='raspbian')]
    ui.core.Ssh = lambda *a, **k: FakeSsh()
    seq0 = core.seq_next(); saved_before = app.easy.saved_path
    acts0 = len(FakeSsh.actions) if hasattr(FakeSsh, 'actions') else 0
    app.e_action.clicked.fns[0]()
    for _ in range(40):
        pump(.25)
        if app.next_flow is None: break
    check('[다음 장비 ▶] restores + saves + disconnects, then WAITS for the new board (no search yet): ' + app.e_say.text() if hasattr(app, 'e_say') else '',
          not FakeSsh.session and app.ssh is None and app.easy.idx == 0 and not getattr(app, 'searching', False) and app.e_action.text() == '장비 찾기 · 연결')
    app.e_action.clicked.fns[0]()
    for _ in range(40):
        pump(.25)
        if app.next_flow is None and app.svc and app.easy.idx >= 1: break
    check('[다음 장비 ▶]: restored the Pi, saved, back to step 1, found the next Pi and connected: ' + app.conn_text.text(),
          not FakeSsh.session and app.next_flow is None and '연결됨' in app.conn_text.text() and app.easy.idx <= 1 and app.easy.seq is None)
    check('sequence number counted: next is ' + str(core.seq_next()), core.seq_next() >= 2)
    check('result card shows the number of the day: ' + app.e_info.text()[:40], app.e_info.text().startswith('순번'))
    ui.core.discover, ui.core.Ssh = _orig_disc, _orig_ssh
    # ---- GitHub self-update (updater stubbed: no network, no real exe swap)
    import pathlib as _pl, tempfile as _tf
    _U = {k: getattr(ui.updater, k) for k in ('load_config', 'check_latest', 'exe_path', 'download', 'start_finish')}
    _started, _closed, _udir = [], [], _pl.Path(_tf.mkdtemp())
    check('no update configured -> 검사 모드 shows no update button', app.upd['auto_done'] and not app.b_update.isVisible())
    ui.updater.load_config = lambda st: dict(repo='m3sen/rel', full='m3sen/rel', api='https://api.github.com', token='', source='설정')
    ui.updater.check_latest = lambda cfg: dict(version='9.9.9', tag='v9.9.9', notes='테스트 릴리스', name='DSMC_PRODUCT_TOOL.exe', url='u', size=1, sha256='a' * 64, html='')
    ui.updater.exe_path = lambda: _udir / 'DSMC_PRODUCT_TOOL.exe'
    ui.updater.download = lambda info, cfg, dest, prog: (prog(100), dest)[1]
    ui.updater.start_finish = lambda new, exe: _started.append((new, exe))
    _orig_close = app.close
    app.close = lambda: _closed.append(1)
    app._exit_later = lambda after=10: _closed.append('exit-timer')
    FakeSsh.session = True; app.svc_q.put('status'); pump(1.0)
    n_ask = len(asked); app.check_update(auto=True); pump(.6)
    check('update found while a board is in 검사 상태: no popup, amber [⬆ 새 버전 9.9.9] shown in 검사 모드',
          app.upd['state'] == 'found' and len(asked) == n_ask and app.b_update.isVisible() and '9.9.9' in app.b_update.text())
    app.b_update.clicked.fns[0](); pump(.3)
    check('clicking it during 검사 상태 is refused with the reason', '검사 중' in str(asked[-1]) and not _started and app.upd['state'] == 'found')
    FakeSsh.session = False; app.svc_q.put('status'); pump(1.0)
    app.b_update.clicked.fns[0](); pump(.6)
    check('idle -> asks (shows the release notes), downloads next to the exe, starts the new exe, closes',
          '테스트 릴리스' in str(asked[-1]) and _started == [(_udir / ui.updater.UPDATE_NAME, _udir / 'DSMC_PRODUCT_TOOL.exe')] and _closed == ['exit-timer', 1] and app.upd['state'] == 'restarting')
    for k, v in _U.items():
        setattr(ui.updater, k, v)
    app.close = _orig_close
    del app._exit_later
    app.upd.update(state='idle', info=None); app._upd_button()
    FakeSsh.session = True; app.svc_q.put('status'); pump(1.0)      # back in 검사 상태 for the tests below
    ui.easy_flow.save_csv = _orig_save
    # ---- 검사 모드: brand-new Pi refuses the service key -> [설치 / 업데이트] + password
    class NewPiSsh(FakeSsh):
        host = '10.0.0.77'
        pw_ok = 'raspberry'
        installed = False
        tried = []
        def service(self, action):
            if not NewPiSsh.installed:
                raise RuntimeError('서비스 키 인증 실패: 이 보드에 아직 설치되지 않았습니다. [설치/업데이트]를 실행하세요.')
            return FakeSsh.service(self, action)
        def install(self, pw, progress):
            NewPiSsh.tried.append(pw)
            if pw != NewPiSsh.pw_ok:
                raise RuntimeError('Pi 비밀번호 인증 실패')
            progress(50, '복사'); NewPiSsh.installed = True
            return FakeSsh.service(self, 'status')
    _sess = FakeSsh.session; FakeSsh.session = False
    app.easy.reset(); app.easy.goto(0)
    _pw = []
    ui.QInputDialog.getText = staticmethod(lambda p, t, label, *a: (_pw.append(label), (_pw_answer[0], True))[1])
    _pw_answer = ['wrong']
    app.saved_pw = ''
    app.ssh = NewPiSsh(); app.svc = {}; app.svc_error = ''; app.install_err = ''
    app.svc_q.put('status'); pump(.8)
    v = app.easy.tick(app._easy_ctx())
    check('검사 모드 new Pi: step 1 shows [설치 / 업데이트] (was missing): ' + v['say'], v['action'] == '설치 / 업데이트' and v['action_on'])
    app._update_banner()
    check('banner tells to press the button: ' + app.banner.text(), '새 Pi' in app.banner.text() and '설치 / 업데이트' in app.banner.text())
    n = len(asked)
    app.ask = lambda *a: (asked.append(a[0]), False)[1]
    app.easy.press()
    check('press queues install', 'install' in app.easy.pending_actions)
    for a_ in list(app.easy.pending_actions):
        app.easy.pending_actions.remove(a_); app._easy_do(a_, app._easy_ctx())
    pump(.8)
    check('press -> password dialog for the found Pi: ' + (_pw[-1].splitlines()[0] if _pw else ''), _pw and '10.0.0.77' in _pw[-1] and '비밀번호' in _pw[-1])
    check('wrong password -> install tried, error kept, remembered pw cleared', NewPiSsh.tried == ['wrong'] and '비밀번호' in app.install_err and app.saved_pw == '')
    v = app.easy.tick(app._easy_ctx())
    check('after failure: button again: ' + v['say'], v['action'] == '설치 / 업데이트' and '설치하지 못했습니다' in v['say'])
    _pw_answer[0] = 'raspberry'
    app.install(auto=True); pump(1.0)
    check('second press asks again, right password installs', len(_pw) == 2 and NewPiSsh.tried[-1] == 'raspberry' and NewPiSsh.installed and not app.install_err and not app.svc_error)
    v = app.easy.tick(app._easy_ctx())
    check('installed -> step 1 passes to 검사 시작: ' + v['title'], app.easy.status.get('connect') == 'pass')
    del app.ask
    FakeSsh.session = _sess
    app.ssh = FakeSsh(); app.svc_q.put('status'); pump(1.0)
    QInputDialog.getText = staticmethod(lambda *a: ('', False)); ui.QInputDialog.getText = QInputDialog.getText
    app.easy.reset(); app.toggle_mode()
    check('mode switch -> developer screen', app.stack.currentIndex() == 1 and app.b_mode.text() == '검사 모드')
    check('[검사 설정] only in developer mode', app.b_icfg._props.get('visible', True) is not False)
    _new = ui.easy_flow.make_cfg({'items': {'env': False}, 'temp_max': 50.0})
    app._inspect_dialog = lambda cfg: _new
    app.inspect_settings()
    check('settings saved to the PC and applied (temp/humidity off)', core.load_settings().get('inspect', {}).get('items', {}).get('env') is False and app.easy.cfg['items']['env'] is False)
    app2_cfg = ui.easy_flow.Runner(core.load_settings().get('inspect')).cfg
    check('saved settings are loaded at next start', app2_cfg['items']['env'] is False and app2_cfg['temp_max'] == 50.0)
    # ---- SD clone
    app._clone_dialog = lambda head, tree, labels: (asked.append('DIALOG ' + tree + ' | ' + ' / '.join(labels)), (0, 'sda'))[1]
    n = len(asked)
    app.clone_click(); pump(.6)
    dl = next((a for a in asked[n:] if a.startswith('DIALOG')), '')
    check('clone: lsblk-like disk list with roles, card listed with size', '★ 원본' in dl and '✔ 복제 가능' in dl and '└─sda1' in dl and 'Generic SD Reader · 16.0 GB' in dl)
    check('clone started: sda', 'clone-start-sda' in FakeSsh.actions)
    pump(.4)
    check('banner shows clone progress: ' + app.banner.text()[:40], '복제 중' in app.banner.text() and app.b_clone.text() == '복제 중지')
    check('clone progress bar shown with % and phase: ' + app.clone_bar.format(), app.clone_bar.isVisible() and app.clone_bar.value() >= 100 and '%' in app.clone_bar.format() and '파일 복사' in app.clone_bar.format())
    app.restore(); pump(.2)
    check('운영 복구 blocked while cloning', any('SD 복제 중' in a for a in asked[n:]) and 'restore' not in FakeSsh.actions[-3:])
    pump(5.5)
    check('clone done -> info with "remove the card before reboot"', any('재부팅하기 전에' in a for a in asked[n:]) and app.b_clone.text() == 'SD 복제')
    check('clone bar hidden when done', not app.clone_bar.isVisible())
    app._clone_dialog = lambda head, tree, labels: (0, 'sdb')
    n2 = len(FakeSsh.actions); n3 = len(asked); app.clone_click(); pump(.6)
    check('wrong device name typed -> warning, nothing started', not any(x.startswith('clone-start') for x in FakeSsh.actions[n2:]) and any('장치 이름이 선택과 다릅니다' in a for a in asked[n3:]))

    # ---- SD clone from 검사 모드 (SD 복제 tab): no list, no typing
    app.toggle_mode(); FakeSsh.clone = {}; app.clone = {}
    app.e_tabs['clone'].clicked.fns[0](); pump(.6)
    check('SD 복제 tab: 4 steps, result card hidden, ready: ' + app.e_say.text(), sum(lb.isVisible() for lb in app.e_steps) == 4 and not app.e_result_card.isVisible() and app.e_action.text() == '복제 시작')
    _scan = FakeSsh.service
    def _cards(*cards):
        def service(self, action):
            r = _scan(self, action)
            return dict(r, targets=list(cards)) if action == 'clone-scan' else r
        FakeSsh.service = service
    def _start_count(): return sum(x.startswith('clone-start') for x in FakeSsh.actions)
    _t = lambda n, **k: dict(dict(name=n, model='Reader', size=16e9, fits=True, in_use=[], parts=[]), **k)
    n = len(asked); n2 = _start_count()
    for cards, word in (((), '찾지 못했습니다'), ((_t('sda'), _t('sdb')), '2장'), ((_t('sda', size=2e9, fits=False),), '용량이 작습니다'), ((_t('sda', in_use=['/data'], fits=False),), '사용 중')):
        _cards(*cards); app.e_action.clicked.fns[0](); pump(.7)
        check(f'clone tab refuses without a popup: {word}', word in app.e_hint.text() and app.e_action.text() == '복제 시작' and len(asked) == n and _start_count() == n2)
    _ask = app.ask
    _cards(_t('sdb', parts=[dict(name='sdb1', fstype='vfat'), dict(name='sdb2', fstype='ext4')]), _t('sdc', size=0, fits=False))
    app.ask = lambda text, warn=False: (asked.append(text), False)[1]
    app.e_action.clicked.fns[0](); pump(.7)
    check('one card (empty slot ignored), Pi OS on it -> warned; [No] starts nothing', '라즈베리 OS' in asked[-1] and '/dev/sdb' in asked[-1] and _start_count() == n2 and app.e_action.text() == '복제 시작')
    app.ask = lambda text, warn=False: (asked.append(text), True)[1]
    app.e_action.clicked.fns[0](); pump(.7)
    check('[Yes] -> copies to that card', FakeSsh.actions[-1] in ('clone-start-sdb', 'clone-status', 'status') and _start_count() == n2 + 1 and app.e_alt.text() == '복제 중지')
    n = len(asked); app.e_tabs['dsmc'].clicked.fns[0](); pump(.2)
    check('other tabs locked while copying', app.easy.product == 'clone' and 'SD 복제 중' in asked[-1])
    n = len(asked); pump(5.5)
    check('done -> 완료 step, no popup: ' + app.e_say.text(), app.easy.key() == 'result' and app.e_action.text() == '다음 카드 복제 ▶' and len(asked) == n)
    app.e_action.clicked.fns[0](); pump(.5); app.e_action.clicked.fns[0](); pump(.7); app.e_alt.clicked.fns[0](); pump(.7)
    check('[복제 중지] -> stopped, reason shown: ' + app.e_hint.text(), 'clone-cancel' in FakeSsh.actions and '중지' in app.e_hint.text() and app.e_action.text() == '복제 시작')
    _svc2 = FakeSsh.service; _lost = [2]
    def _flaky(self, action):              # the Pi starts copying, but the start reply and the next status are lost
        r = _svc2(self, action)
        if action.startswith('clone-start') or (action == 'clone-status' and _lost[0] > 0 and FakeSsh.clone.get('running')):
            _lost[0] -= 1
            raise RuntimeError('timed out')
        return r
    FakeSsh.service = _flaky
    app.e_action.clicked.fns[0]()
    for _ in range(20):
        pump(.25)
        if app.e_alt.text() == '복제 중지': break
    check('start reply lost but the Pi copies -> found again and followed: ' + app.e_say.text(), app.clone.get('running') and app.e_alt.text() == '복제 중지')
    FakeSsh.service = _svc2; pump(5.5)
    app.easy.reset(); pump(.5)
    FakeSsh.service = lambda self, action: dict(ok=False, session=True, service_revision=core.REVISION, error='SD 복제 중') if action == 'restore' else _svc2(self, action)
    app.e_alt.clicked.fns[0](); pump(1.0)
    check('restore refused by the Pi -> not stuck, connection kept', app.next_flow is None and app.ssh is not None)
    FakeSsh.service = _svc2; app.svc_q.put('status'); pump(.6)
    FakeSsh.service = _scan; app.ask = _ask; del app.ask
    app.e_tabs['dsmc'].clicked.fns[0](); app.toggle_mode(); pump(.3)

    app.duration.setText('1'); app.can_start('listen'); pump(2.5)
    app.can_start('loopback'); pump(1.5)
    bus = '\n'.join(app.bus_log.lines)
    check('listen/loopback go to their own box, not the feeder tables: ' + bus[-80:].replace('\n', ' | '),
          '관찰 끝' in bus and '루프백' in bus and app.fail_table.rowCount() == 0 and app.table.rowCount() == 0
          and not any('NOT OBSERVED' in ln for ln in app.log.lines))
    _rows = [['1 (0x001)', '수동 급이량 (설정값)', '0x001', '29 40 00 00 00 00', 0, '요청', '0'],
             ['1 (0x001)', '설정값 사용 불가', '', '', '', '수동 급이량 설정값 0 — 1..1000 밖이거나 읽기 실패: 보내지 않음', '보내지 않음'],
             ['127 (0x07F)', '수동 급이량 (설정값)', '0x07F', '', 0, '요청', '500'],
             ['127 (0x07F)', 'CMD ACK', '0x07F', '', 0, 'TX', '수동 급이 설정값 500 응답 OK']]
    _sm = core.summarize_can_rows(_rows)
    check('feeder with manual amount 0 -> right table, says why: ' + _sm['1']['result'], not core.responded(_sm['1']) and '설정량이 0' in _sm['1']['result'])
    check('sent amount shown: ' + _sm['127']['result'], core.responded(_sm['127']) and '양 500' in _sm['127']['result'])
    app.id_end.setText('30'); app.can_start('active'); pump(2.5)
    check(f'CAN search: one row per ID: {app.table.rowCount()}', app.table.rowCount() == 30 and app.table.rows[0][4].text() == 'FW 응답' and app.table.rows[0][3].text() == '2.1.0.2')
    check('CAN details went to the log', any(ln.split(' ', 1)[1].startswith('CAN ') for ln in app.log.lines))
    app.use_responded_ids()
    check('responded IDs (left list) -> ID field 1-30', app.feeder_id.text() == '1-30' and app.ok_title.text().startswith('응답 30'))
    app.feeder_id.setText('3'); n = len(asked)
    app.feeder_cmd('fasting'); pump(2.0)
    check('one [절식] toggle button, confirmation explains toggle', app.feeder_btns['fasting'].text() == '절식' and any('누를 때마다' in a for a in asked[n:]))
    row = app.table.rows[0]
    check('one row: ID / 절식 중 / FW / ✓ 해제 → 절식: ' + ' | '.join(x.text() for x in row if x), app.table.rowCount() == 1 and row[2].text() == '절식 중' and row[3].text() == '2.1.0.2' and '해제 → 절식' in row[4].text())
    app.feeder_id.setText('1-3, 7')
    app.feeder_cmd('fasting'); pump(2.5)
    ids = {r[0].text().split()[0] for r in app.table.rows}
    check('batch 1-3,7 toggled -> 4 rows, all ✓', ids == {'1', '2', '3', '7'} and app.table.rowCount() == 4 and all(r[4].text().startswith('✓') for r in app.table.rows))
    app.feeder_id.setText('3')
    app.feeder_id.setText('41'); n = len(asked)
    app.feeder_cmd('feed'); pump(1.5)
    check('feed uses the feeder setting by default (asks with 급이기 설정값)', any('급이기 설정값' in a for a in asked[n:]) and app.table.rowCount() == 1 and app.table.rows[0][1].text() == '★')
    app.value_src.setCurrentText('직접 입력'); app.feeder_value.setText('5000'); n = len(asked)
    app.feeder_cmd('eject'); pump(.3)
    check('eject value out of range refused before sending', any('1~1000' in a for a in asked[n:]))
    n = len(asked); app.feeder_cmd('read'); pump(1.5)
    check('state read needs no confirmation, one row', not any('명령을 보냅니다' in a for a in asked[n:]) and app.table.rowCount() == 1)
    check('feeder FW shown dotted: ' + app.table.rows[0][3].text(), app.table.rows[0][3].text() == '2.1.0.2')
    check('LED labels English, ESP/DOCKING/CHARGE removed, sensors not in the small grid', any(t.text() == 'READY' for _, _, t in app.led_cells) and not any(t.text() in ('ESP', 'DOCKING', 'CHARGE ON', 'ZP', 'SP', 'EP') for _, _, t in app.led_cells))
    pills = [pl.text() for _, pl in app.sensor_pills]
    check('big ZP/SP/EP boxes show detected / not: ' + ' | '.join(x.replace(chr(10), ' ') for x in pills), [x.split()[0] for x in pills] == ['ZP', 'SP', 'EP'] and all(('감지' in x) for x in pills))
    check('registered feeder IDs shown: ' + app.feeder_cfg.text(), '41-42' in app.feeder_cfg.text() and 'ID 41 = 칸 1-4-2' in app.feeder_cfg.toolTip() and 'CAN ID: 107' in app.feeder_cfg.toolTip())
    app.use_registered_ids()
    check('use registered IDs fills 41-42', app.feeder_id.text() == '41-42')
    app.feeder_id.setText('3')
    found = [dict(host='169.254.33.7', how=['ARP'], mac='dc:a6:32:01:02:03', banner='SSH-2.0-OpenSSH_8.4p1 Raspbian', name='', pi=True)]
    core.discover = lambda progress, **k: (progress(50, 'x'), found)[1]
    picked = []
    QInputDialog.getText = staticmethod(lambda *a: ('', False))
    ui.QInputDialog.getItem = staticmethod(lambda p, t, label, items, *a: (picked.append(items), (items[0], True))[1])
    app.restore(); pump(1.0)
    app.search_pi(); pump(.6)
    check('IP search lists candidate and fills IP: ' + (picked[0][0] if picked else ''), picked and 'Raspberry Pi' in picked[0][0] and app.ip.text() == '169.254.33.7')
    app.ip.setText('127.0.0.1'); app.ssh = FakeSsh(); app.svc_q.put('status'); pump(.8)
    check('restored: bench closed, DSMC ONLINE again', app.bench is None and c['DSMC'].text() == '실행 중')
    check('motor disabled after restore', not app.b_start.isEnabled())
    app.board.setCurrentText('1.3'); pump(.3)
    n = len(asked)
    app.enter(); pump(.5)
    check('manual 1.3 vs detected 1.8 -> confirmation asked', any('Pi 설정은 1.8' in a for a in asked[n:]))
    check('manual board sends enter-1.3', FakeSsh.actions[-1] == 'enter-1.3')
    app.svc_q.put('restore'); pump(1.0)
    app.board.setCurrentText('자동 감지')
    app.ssh = FakeSsh(); app.connect_pi(); app.busy_svc = 'enter'; s0 = app.ssh; app.connect_pi()
    app._update_banner()
    check('banner while entering shows steps: ' + app.banner.text()[:30], '검사 시작 중' in app.banner.text() and '기다리세요' in app.banner.toolTip())
    check('connect ignored while enter/restore runs', app.ssh is s0)
    app.busy_svc = None
    check('charge ON/OFF buttons removed', 'b_chg_on' not in vars(app) and all(l[1] != 'CHARGE ON' for l in core.leds_for('1.8')))
    n0 = len(ui.INFO_LOG)
    for b, _get in ui.MINIS:
        for fn in b.clicked.fns: fn()
    for lb in ui.INFO_LABELS:
        lb.mousePressEvent(None)
    shown = ui.INFO_LOG[n0:]
    shown = [x for x in shown if x]
    long = [x[:30] for x in shown if len(x) > 420 or len(x.strip()) < 8]
    check(f'every item has its own short (i) bubble: {len(shown)} items, too long/empty: {long}', len(shown) >= 45 and len(ui.MINIS) <= 8 and not long
          and any(x.startswith('AUTO') for x in shown) and any('[루프백]' in x for x in shown) and any(x.startswith('응답대기 ms') for x in shown))
    errors = [a for a in asked if str(a).startswith(('ERROR', 'WARN')) and '1~1000' not in str(a) and 'SD 복제 중' not in str(a) and '장치 이름이 선택과 다릅니다' not in str(a) and '업데이트할 수 없습니다' not in str(a) and '비밀번호 인증 실패' not in str(a)]
    check('no error dialogs: ' + str(errors), not errors)
    app.show_log()
    check('log opens in its own window from [로그]', 'b_log' not in vars(app) and app.b_logwin.text() == '로그' and app.log.lines)
    internal = [ln for ln in app.log.lines if '오류' in ln]
    check('no internal UI errors in log: ' + str(internal[:2]), not internal)
    # ---- 1.9.15 점검에서 찾은 오류 (가짜 검사 서버로 화면 쪽만 확인)
    pump(.5)
    class FakeBench:
        token = 't'; host = '127.0.0.1'; sent = []; fail = False; can_fail = None
        def __init__(self): self.busy = False; self.age = 0.1
        def state(self): return dict(app_state, age=self.age, motor=dict(busy=self.busy, fault=False, message=''))
        def can_state(self): return dict(running=False, rows=[], status='Ready')
        def motor(self, action, rid=None):
            if self.fail: raise core.BenchError('timed out')
            FakeBench.sent.append(action)
            if action.startswith('start'): self.busy = True
            if action == 'stop': self.busy = False
        def can_start(self, params):
            FakeBench.sent.append(params)
            if self.can_fail: raise core.BenchError(self.can_fail)
        def can_stop(self): FakeBench.sent.append('can_stop')
    app_state = dict(ok=True, board='1.8', coils=1 | 0b1110 | 1 << 12, regs=[0x4C52, 0x4001] + [0] * 30, seq=1)
    def link(**svc):
        """연결된 상태를 직접 만든다. 상태 확인(SSH)은 끊어 둔다."""
        app.ssh = types.SimpleNamespace(host='127.0.0.1', close=lambda: None, service=lambda a: (_ for _ in ()).throw(RuntimeError('x')))
        app.svc = dict(ok=True, service_revision=core.REVISION, session=True, board='1.8', detected_board='1.8', **svc)
        app.svc_error = '!'; app.busy_svc = None; app.next_flow = None; app.connecting = False; app.clone = {}; app.clone_checked = app.ssh
        app.bench = FakeBench(); app.can = {}; app.can_err = ''; app.can_starting = False; FakeBench.sent.clear(); pump(.5)
        return app.bench
    fb = link()
    check('live with a fresh STM32 value', app.live())
    fb.age = 9.0; pump(.5)
    check('STM32 value older than 3 s is not live (Pi worker stuck)', not app.live() and app.live(need_stm=False))
    fb.age = 0.1; pump(.5)

    # 같은 버튼을 두 번 눌러도 한 번만
    _q = app.svc_q; app.svc_q = queue_stub = types.SimpleNamespace(items=[], put=lambda x: queue_stub.items.append(x), get=lambda timeout=0: _q.get(timeout=timeout))
    app.svc['session'] = False; app.safety_ok = True; app.board.setCurrentText('자동 감지'); app.enter(); app.enter(); app.restore()
    check('[검사 시작] twice + [운영 복구] while it runs -> one request', queue_stub.items == ['enter'] and app.busy_svc == 'enter')
    app.busy_svc = None; app.svc['session'] = True

    # 다음 장비: 모터가 도는 동안은 복구를 보내지 않는다
    if app.stack.currentIndex() != 0: app.toggle_mode()
    app.easy.reset(); queue_stub.items.clear(); fb.busy = True; pump(.5); fb.motor = lambda a, r=None: FakeBench.sent.append(a)
    app._easy_new_pi(); pump(.4)
    check('next unit while the motor still turns -> restore waits', app.next_flow == 'wait' and not queue_stub.items)
    fb.busy = False; pump(.6)
    check('motor stopped -> restore sent once', queue_stub.items == ['restore'] and app.next_flow == 'restore')
    n = len(asked); app._on_svc(app.ssh, 'restore', None, RuntimeError('State verification timeout: DSMC; check status before retry')); app.busy_svc = None; pump(.4)
    check('restore failed -> one Korean dialog, buttons back', app.next_flow is None and len(asked) == n + 1 and '확인 시간이 초과' in asked[-1] and '담당자용 원문' in asked[-1])

    # 모드 전환 / 방향 / CAN 값
    fb = link(); app.toggle_mode(); app.pick('cw'); app.motor_start(); pump(.6)
    check('developer mode: motor turning', fb.busy)
    app.toggle_mode(); pump(.4)
    check('to 검사 모드 while the motor turns -> STOP', 'stop' in FakeBench.sent and not fb.busy)
    fb.busy = True; pump(.4); app.direction = 'cw'; FakeBench.sent.clear(); app._easy_do('motor_ccw', app._easy_ctx()); pump(.3)
    check('검사 모드 CCW starts CCW even if the last state still said busy', 'start_ccw' in FakeBench.sent)
    app.motor_stop(); pump(.3); fb.busy = False; pump(.4)
    app.timeout.setText('9999'); app.repeat.setText('20'); FakeBench.sent.clear(); app._easy_do('feeder_scan', app._easy_ctx()); pump(.3)
    sent = [x for x in FakeBench.sent if isinstance(x, dict)][-1]
    check('검사 모드 CAN search ignores the developer fields', sent['timeout'] == '100' and sent['repeat'] == '1')
    app.timeout.setText('100'); app.repeat.setText('1')
    fb.can_fail = 'CAN job already running'; app.toggle_mode(); app.can_start('active'); pump(.5)
    check('CAN start refused -> reason on the screen, in Korean: ' + app.can_status.text(), '시작하지 못했습니다' in app.can_status.text() and '이미' not in app.can_status.text() and 'already' not in app.can_status.text())
    fb.can_fail = None; app.can_start('active')
    check('new CAN job clears the old error', app.can_err == '')

    # 정지 명령을 못 보냄 -> 바로 알림
    fb = link(); fb.busy = True; pump(.4); fb.fail = True; n = len(asked); app.motor_stop(); pump(1.2)
    check('STOP could not be sent while turning -> told to cut the motor power', len(asked) == n + 1 and '모터 전원을 직접 끄세요' in asked[-1])
    fb.fail = False; fb.busy = False

    # 끊긴 뒤 남은 옛 상태
    fb = link(); fb.busy = True; pump(.4); app.can = dict(running=True); app.bench = None; app.state_t -= 10; queue_stub.items.clear(); app.restore()
    check('bench lost: old "busy" does not block [운영 복구]', queue_stub.items == ['restore'])
    app.busy_svc = None

    # Pi 오류 답 = 새 Pi가 아니다
    fb = link(); app.svc = dict(ok=False, error='boom'); app.svc_error = ''; app._update_banner()
    check('Pi answered with an error -> not called an old version: ' + app.banner.text(), '확인하지 못했습니다' in app.banner.text() and app._pi_error() == 'boom')

    # 다른 장비로 연결 / 종료
    fb = link(); app.ip.setText('10.0.0.9'); _ask = app.ask; app.ask = lambda text, warn=False: (asked.append(text), False)[1]
    old = app.ssh; app.connect_pi()
    check('connecting to another Pi in 검사 상태 asks first; [아니요] keeps this one', app.ssh is old and '운영 프로그램이 멈춘 채로' in asked[-1])
    app.busy_svc = 'install'; ev = types.SimpleNamespace(accept=lambda: None, ignore=lambda: asked.append('IGNORED')); app.closeEvent(ev)
    check('closing while installing asks first', asked[-1] == 'IGNORED' and '설치하는 중' in asked[-2])
    app.busy_svc = None; app.clone = dict(running=True); app.closeEvent(ev)
    check('closing while cloning asks first', asked[-1] == 'IGNORED' and 'SD 복제 중' in asked[-2])
    app.ask = _ask; del app.ask; app.clone = {}

    # 복제 남은 시간은 Pi 시계와 무관
    app.busy_svc = None; app.clone = dict(running=True, pct=20, started=0, phase='복사'); app._update_banner()
    app.clone_t0 = (app.clone_t0[0] - 60, 20); app.clone['pct'] = 50; app._update_banner()
    check('clone time left from this PC clock: ' + app.clone_bar.format(), '약 1분 4' in app.clone_bar.format() or '약 1분 5' in app.clone_bar.format() or '약 1분 3' in app.clone_bar.format() or '약 1분 40초' in app.clone_bar.format())
    app.clone = {}

    # 엑셀이 결과 파일을 잡고 있음
    _save = ui.easy_flow.save_csv; ui.easy_flow.save_csv = lambda *a, **k: (_ for _ in ()).throw(PermissionError('denied'))
    app._easy_do('save_csv', app._easy_ctx()); ui.easy_flow.save_csv = _save
    check('result file open in Excel -> says to close it', '엑셀' in asked[-1])
    check('SD 복제 tab: green band says ready, not 검사 중', (lambda: (link(), setattr(app, 'svc_error', ''), app.stack.setCurrentIndex(0), app.easy.set_product('clone'), app._update_banner(), 'SD 복제 준비됨' in app.banner.text())[-1])())
    # 별도 검토에서 찾은 경우
    fb = link(); app.svc_error = ''; app.run_id = 'r'; app._on_svc(app.ssh, 'status', dict(ok=False, error='Cannot inspect all owners for /dev/ttyAMA0'), None)
    check('one failed status reply: STOP and 운영 복구 stay available', app.bench is fb and app.svc.get('session'))
    fb = link(); app.stack.setCurrentIndex(0); app.easy.set_product('dsmc'); app.easy.reset(); app.easy.goto(4); fb.busy = True; pump(.4); app.easy.local.update(phase='run_cw', cw_t0=time.monotonic(), cw_seen=time.monotonic(), cw_pmax=0, cw_peak=0, cw_enc0=0)
    FakeBench.sent.clear(); app.ask = lambda *a, **k: (pump(1.8), False)[1]
    app.closeEvent(types.SimpleNamespace(accept=lambda: None, ignore=lambda: None))
    check('close question open: motor stopped, next direction never starts', 'stop' in FakeBench.sent and not any(str(x).startswith('start') for x in FakeBench.sent) and app.easy.items['cw'][1] == 'FAIL')
    fb = link(); fb.busy = True; pump(.4); app.ip.setText('10.0.0.9'); FakeBench.sent.clear(); app.connect_pi()
    check('connect to another Pi: motor stopped before the question', FakeBench.sent[:1] == ['stop'] and not fb.busy)
    del app.ask
    # 연결: 비밀번호로 붙은 Pi, 검사 서버 주소
    b0 = link(); app.ip.setText(app.ssh.host); app.ssh.password = 'pw'; app.connect_pi()
    check('reconnect to the same Pi keeps the password login', app.ssh.password == 'pw')
    app.busy_svc = None; app.ip.setText('10.0.0.10'); app.ask = lambda *a, **k: True; app.connect_pi(); del app.ask
    check('another Pi never gets the old password', app.ssh.host == '10.0.0.10' and app.ssh.password is None)
    up = dict(ok=True, session=True, token='a' * 48, service_revision=core.REVISION)
    app._on_svc(app.ssh, 'status', dict(up, bench_host=None), None)
    check('Pi reached but not its test server -> says so', app.bench is None and '검사 서버' in app._easy_ctx()['bench_error'])
    app._on_svc(app.ssh, 'status', dict(up, bench_host='fe80::7%12'), None)
    check('test server found over IPv6', app.bench is not None and app.bench.host == 'fe80::7%12' and not app.bench_err)
    # 다음 장비는 반드시 Pi 연결부터
    lost = RuntimeError('SSH 연결 실패 (127.0.0.1:22): TimeoutError')
    def at(i, session=True, **kw):
        link(**kw); app.svc['session'] = session; app.svc_error = ''; app.stack.setCurrentIndex(0); app.easy.set_product('dsmc'); app.easy.reset(); app.easy.goto(i); app.easy.t_step = 0; asked.clear()
    first = lambda: app.ssh is None and app.easy.key() == 'connect' and app.e_action.text() == '장비 찾기 · 연결'
    at(1, session=False); app._easy_refresh()
    check('[처음으로] usable once connected, 이전 단계 no dead end', app.e_first.isEnabled() and not app.e_prev.isEnabled())
    app.e_first.clicked.fns[0](); pump(.4)
    check('[처음으로] before the inspection started -> Pi 연결', first() and not asked)
    check('... and off while nothing is connected', not app.e_first.isEnabled())
    at(1, session=False); app.svc_fails = 0; app.svc_error = '!'; app._on_svc(app.ssh, 'status', None, lost); one = app.next_flow; app._on_svc(app.ssh, 'status', None, lost); pump(.4)
    check('Pi switched off at 검사 시작 -> Pi 연결 (not after one glitch)', first() and one is None)
    at(6); app._on_svc(app.ssh, 'status', None, lost); pump(.3)
    check('short network loss during an inspection -> waits', app.ssh is not None and app.easy.idx == 6)
    app._on_svc(app.ssh, 'status', dict(ok=True, session=False, service_revision=core.REVISION), None); pump(.4)
    check('board and Pi swapped without pressing the button -> Pi 연결, said so', first() and '다른 Pi' in asked[-1])
    at(6); app._on_svc(app.ssh, 'status', None, RuntimeError('서비스 키 인증 실패: x')); pump(.4)
    check('swapped for a new Pi that refuses the key -> Pi 연결, 운영 복구 warning', first() and '운영 복구를 하지 못했습니다' in asked[-1])
    at(4); fb = app.bench; fb.busy = True; pump(.3); app.easy.local.update(phase='run_cw', cw_t0=time.monotonic(), cw_seen=time.monotonic(), cw_pmax=0, cw_peak=0, cw_enc0=0); app.easy.items['cw'] = ('', 'WAIT')
    FakeBench.sent.clear(); app.ask = lambda *a, **k: (asked.append(tuple(FakeBench.sent)), False)[1]; app.e_first.setEnabled(True); app.e_first.clicked.fns[0](); pump(.5); del app.ask
    check('[처음으로] while the motor turns: stopped first, also when answered No', 'stop' in FakeBench.sent and not app.easy.motor_active() and app.ssh is not None)
    at(6); q0 = list(queue_stub.items); app.svc_error = str(lost); app.state_t = 0; app.bench = None
    app.ask = lambda t, **k: (asked.append(t), True)[1]; app._easy_new_pi(); pump(.4); del app.ask
    check('Pi already off at the result: may go on without 운영 복구', first() and '복구하지 않고' in asked[0] and queue_stub.items == q0)
    link()
    app.next_flow = 'restore'; app._easy_refresh()
    check('restore running: 이전/다시/다시 검사 off', not app.e_prev.isEnabled() and not app.e_retry.isEnabled() and not app.e_restart.isEnabled()); app.next_flow = None
    app.svc_q = _q; app.svc = {}; app.ssh = None; app.bench = None; app.run_id = None
    app.svc_error = ''; ev = types.SimpleNamespace(accepted=None, accept=lambda: setattr(ev, 'accepted', True), ignore=lambda: setattr(ev, 'accepted', False))
    app.closeEvent(ev)
    check('closed cleanly', ev.accepted is True and app.alive is False)
finally:
    p.terminate(); p.wait(10)
print(f'\nALL {ok} PASS')
