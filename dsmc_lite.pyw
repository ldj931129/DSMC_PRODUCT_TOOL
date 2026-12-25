"""DSMC PRODUCT TOOL (PySide6) - PCB V1.3 / V1.8 bench tool. One window: service (PM2) / live status / motor + current graph / CAN.
Network work runs in background threads that only put results on a queue; a 100 ms QTimer drains it in the UI thread.
"""
import collections, queue, sys, threading, time, uuid
from PySide6.QtCore import Qt, QTimer, QPoint, QPointF, QRect
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QToolTip,
                               QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
import lite_core as core
import easy_flow
import updater

BUS_RESULTS = ('RX OBSERVED', 'NOT OBSERVED', 'LOOPBACK PASS', 'LOOPBACK FAIL')
INK = '#17263c'; MUTED = '#6b7686'; GREEN = '#1f9d55'; RED = '#d64545'; AMBER = '#d98a00'; BLUE = '#2563eb'; OFF = '#c9cfd8'
SVC_POLL_S = 5.0          # PM2 / bench service check (SSH)
STATE_POLL_S = 0.2        # live STM32 state (HTTP)
HEARTBEAT_S = 0.5         # motor run lease is 2 s on the Pi
GRAPH_SECONDS = 30
OC_LIMIT = 1250

QSS = """
QMainWindow, #body { background: #f3f5f8; }
QWidget { font-family: 'Malgun Gothic'; font-size: 10pt; color: #17263c; }
#header { background: #17263c; }
#header QLabel { color: #cfd9e6; }
#header QLabel#title { color: #ffffff; font-size: 16pt; font-weight: bold; }
#header QLabel#ver { color: #8fa3bf; font-size: 9.5pt; }
#header QLabel#chip { background: #24364f; color: #e6edf6; border-radius: 11px; padding: 4px 12px; font-weight: bold; }
#toolrow { background: #1e2f47; border-top: 1px solid #2c4060; }
#vsep { background: #3a4f6f; }
#sep { background: #e6eaf1; max-height: 1px; min-height: 1px; }
#card { background: #ffffff; border: 1px solid #e1e6ee; border-radius: 12px; }
#cardTitle { font-size: 12.5pt; font-weight: bold; }
QPushButton#mini { min-width: 16px; max-width: 16px; min-height: 16px; max-height: 16px; padding: 0; border-radius: 8px; border: 1px solid #a9b3c1; background: #ffffff; color: #2563eb; font-size: 8pt; font-weight: bold; }
QPushButton#mini:hover { background: #e8efff; border-color: #2563eb; }
QLabel[info="true"]:hover, #muted[info="true"]:hover { color: #2563eb; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: #eef1f5; color: #4a5566; padding: 4px 12px; margin-right: 4px; border-radius: 5px; font-size: 9pt; font-weight: bold; }
QTabBar::tab:selected { background: #2563eb; color: #ffffff; }
#muted { color: #5b6678; font-size: 9.5pt; }
QToolTip { background: #17263c; color: #ffffff; border: 1px solid #0d1726; border-radius: 6px; padding: 6px 8px; font-size: 10pt; }
#value { font-size: 12pt; font-weight: bold; }
#mono { font-family: Consolas, 'Malgun Gothic'; font-weight: bold; }
QLineEdit, QComboBox { background: #ffffff; border: 1px solid #c9cfd8; border-radius: 6px; padding: 2px 6px; min-height: 22px; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #2563eb; }
QComboBox:hover, QLineEdit:hover { border-color: #9fb3d9; }
QPushButton { background: #e8ecf2; border: none; border-radius: 7px; padding: 7px 14px; font-weight: bold; min-height: 18px; }
QPushButton:hover { background: #dde3ec; }
QPushButton:pressed { background: #cfd7e3; }
QPushButton:focus { outline: none; }
QPushButton:default { border: 2px solid #9db8f2; }
QPushButton:disabled { background: #eef1f5; color: #a3abb7; }
QPushButton[kind="blue"] { background: #2563eb; color: white; }
QPushButton[kind="blue"]:hover { background: #1d4fd8; }
QPushButton[kind="blue"]:pressed { background: #1a43b8; }
QPushButton[kind="green"] { background: #1f9d55; color: white; }
QPushButton[kind="green"]:hover { background: #1a8a4a; }
QPushButton[kind="green"]:pressed { background: #16773f; }
QPushButton[kind="amber"] { background: #d98a00; color: white; }
QPushButton[kind="amber"]:hover { background: #c27b00; }
QPushButton[kind="amber"]:pressed { background: #a86b00; }
QPushButton[kind="red"] { background: #d64545; color: white; }
QPushButton[kind="red"]:hover { background: #c23b3b; }
QPushButton[kind="red"]:pressed { background: #a83232; }
#header QPushButton { background: #24364f; color: #e6edf6; border: 1px solid #33496a; }
#header QPushButton:hover { background: #2e4565; }
#header QPushButton:pressed { background: #1c2b40; }
#header QPushButton:disabled { background: #1f2f45; color: #6f819a; border-color: #2a3c56; }
#header QPushButton[kind="blue"] { background: #2563eb; color: white; border-color: #2563eb; }
#header QPushButton[kind="blue"]:hover { background: #1d4fd8; }
#header QPushButton[kind="amber"] { background: #d98a00; color: white; border-color: #d98a00; }
#header QPushButton[kind="amber"]:hover { background: #c27b00; }
#header QPushButton[kind="green"] { background: #1f9d55; color: white; border-color: #1f9d55; }
#header QPushButton[kind="red"] { background: #d64545; color: white; border-color: #d64545; }
#header QPushButton[kind="blue"]:disabled, #header QPushButton[kind="amber"]:disabled, #header QPushButton[kind="green"]:disabled, #header QPushButton[kind="red"]:disabled { background: #1f2f45; color: #6f819a; border-color: #2a3c56; }
QPushButton[kind="blue"]:disabled, QPushButton[kind="green"]:disabled, QPushButton[kind="amber"]:disabled { background: #b9c2cf; color: #eef1f5; }
QPushButton[kind="red"]:disabled { background: #e6b3b3; color: #ffffff; }
QPushButton[selected="true"] { background: #2563eb; color: white; }
QPushButton#big { font-size: 14pt; padding: 12px; }
QPushButton#hero { font-size: 17pt; padding: 16px; border-radius: 10px; }
QPushButton#tab { background: #ffffff; border: 1px solid #c9cfd8; color: #34465f; padding: 8px 18px; font-size: 11.5pt; }
QPushButton#tab:hover { border-color: #2563eb; }
QPushButton#tab:checked { background: #2563eb; border-color: #2563eb; color: #ffffff; }
QPushButton#quiet { background: #ffffff; border: 1px solid #c9cfd8; color: #34465f; }
QPushButton#quiet:hover { background: #f3f5f8; border-color: #9fb3d9; }
QPushButton#quiet:disabled { background: #ffffff; border-color: #e1e6ee; color: #b3bac6; }
QPushButton#warnline { background: #ffffff; border: 1px solid #d98a00; color: #9a6200; }
QPushButton#warnline:hover { background: #fff4dc; }
QTableWidget { background: #ffffff; border: 1px solid #e1e6ee; border-radius: 6px; gridline-color: #eef1f5; font-size: 10pt;
  alternate-background-color: #f7f9fc; selection-background-color: #dbe6ff; selection-color: #17263c; }
QHeaderView::section { background: #f3f5f8; border: none; border-bottom: 1px solid #e1e6ee; padding: 5px; font-weight: bold; font-size: 9pt; }
QCheckBox { spacing: 8px; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #c3cad5; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #9aa6b6; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #c3cad5; border-radius: 4px; min-width: 30px; }
QScrollBar::handle:horizontal:hover { background: #9aa6b6; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QPlainTextEdit { background: #ffffff; border: 1px solid #e1e6ee; border-radius: 8px; padding: 4px; font-size: 9pt; }
QProgressBar { border: none; background: #eef1f5; border-radius: 3px; max-height: 6px; }
QProgressBar#clone { max-height: 26px; min-height: 26px; border-radius: 0; background: #dbe6ff; color: #17263c; font-weight: bold; font-size: 11pt; text-align: center; }
QProgressBar#clone::chunk { background: #1f9d55; }
QProgressBar::chunk { background: #2563eb; border-radius: 3px; }
"""


def pen(color, width=1, dash=False):
    pn = QPen(QColor(color))
    pn.setWidth(width)
    if dash:
        pn.setStyle(Qt.PenStyle.DashLine)
    return pn


class CurrentGraph(QWidget):
    """Motor current (R20, mA) over the last 30 s with the 1250 mA auto-stop line."""

    def __init__(self):
        super().__init__()
        self.points = collections.deque()
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def add(self, t, ma):
        self.points.append((t, ma))
        while self.points and t - self.points[0][0] > GRAPH_SECONDS:
            self.points.popleft()
        self.update()

    def clear(self):
        self.points.clear()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        left, right, top, bottom = 44, 8, 8, 18
        pw, ph = max(1, w - left - right), max(1, h - top - bottom)
        p.fillRect(0, 0, w, h, QColor('#ffffff'))
        top_ma = max([1500] + [m * 1.15 for _, m in self.points])
        y = lambda ma: top + ph - ph * min(ma, top_ma) / top_ma
        p.setFont(QFont('Malgun Gothic', 8))
        for ma in range(0, int(top_ma) + 1, 500):
            yy = int(y(ma))
            p.setPen(pen('#eef1f5'))
            p.drawLine(left, yy, w - right, yy)
            p.setPen(QColor(MUTED))
            p.drawText(2, yy + 4, f'{ma}')
        p.setPen(pen(RED, 1, dash=True))
        p.drawLine(left, int(y(OC_LIMIT)), w - right, int(y(OC_LIMIT)))
        p.drawText(w - right - 92, int(y(OC_LIMIT)) - 3, '자동 정지 1250')
        p.setPen(QColor(MUTED))
        p.drawText(left, h - 4, f'{GRAPH_SECONDS}초 전')
        p.drawText(w - right - 26, h - 4, '지금')
        if len(self.points) >= 2:
            now = self.points[-1][0]
            poly = QPolygonF([QPointF(left + pw * (1 - (now - t) / GRAPH_SECONDS), y(ma)) for t, ma in self.points])
            peak = max(m for _, m in self.points)
            p.setPen(pen(RED if peak >= OC_LIMIT else BLUE, 2))
            p.drawPolyline(poly)
        p.end()


MINIS = []          # every (i) button with its text source (used by the tests)
INFO_LABELS = []
INFO_LOG = []


def show_info(anchor, text):
    """Explanation bubble next to the (i) that was clicked. Qt tooltip: closes by itself when the mouse
    moves away from the (i), on any click or key, or after 15 s."""
    INFO_LOG.append(text)
    QToolTip.showText(anchor.mapToGlobal(QPoint(anchor.width() + 4, 0)), text, anchor,
                      QRect(-30, -30, anchor.width() + 60, anchor.height() + 60), 15000)


def mini(text):
    """Small (i): click -> explanation of just this item. text may be a function (read at click time)."""
    b = QPushButton('i')
    b.setObjectName('mini')
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    get = text if callable(text) else (lambda: text)
    b.clicked.connect(lambda _c=False: show_info(b, get()))
    MINIS.append((b, get))
    return b


class InfoLabel(QLabel):
    """A name that explains itself: click it -> bubble with its explanation (hand cursor, blue on hover)."""
    def __init__(self, text='', tip='', name=None):
        super().__init__(text)
        self.tip = tip
        self.setProperty('info', 'true')
        if name:
            self.setObjectName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        INFO_LABELS.append(self)

    def mousePressEvent(self, ev):
        t = self.tip() if callable(self.tip) else self.tip
        if t:
            show_info(self, t)


def with_info(widget, text, stretch=False):
    """widget + its own (i) in one cell."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(3)
    row.addWidget(widget, 1 if stretch else 0)
    row.addWidget(mini(text))
    if not stretch:
        row.addStretch(1)
    return box


def title_row(text, info=None, parent=None, name='cardTitle'):
    row = QHBoxLayout()
    t = QLabel(text)
    t.setObjectName(name)
    row.addWidget(t)
    if info is not None:
        row.addWidget(mini(info))
    row.addStretch(1)
    return row


def card(title=None, info=None):
    f = QFrame()
    f.setObjectName('card')
    lay = QVBoxLayout(f)
    lay.setContentsMargins(14, 10, 14, 10)
    lay.setSpacing(6)
    if title:
        lay.addLayout(title_row(title, info, f))
    return f, lay


def button(text, kind=None, big=False):
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        b.setProperty('kind', kind)
    if big:
        b.setObjectName('big')
    return b


def label(text='', name=None, wrap=False):
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    if wrap:
        lb.setWordWrap(True)
    return lb


class App(QMainWindow):
    def __init__(self):
        super().__init__()
        self.q = queue.Queue()
        self.svc_q = queue.Queue()
        self.alive = True
        self.ssh = None
        self.bench = None
        self.svc = {}
        self.svc_error = ''
        self.svc_fails = 0             # 상태 확인이 잇달아 실패한 횟수
        self.bench_err = ''            # SSH는 되는데 검사 서버(HTTP)에 닿지 못한 이유
        self.install_err = ''          # last failed install (inspection mode shows it on step 1 and offers the button again)
        self.last_err = ''
        self.state = None
        self.state_t = 0.0
        self.last_seq = None
        self.can = None
        self.can_t = 0.0
        self.clone = {}                # last SD clone state from the Pi
        self.next_flow = None          # [다음 장비 ▶]: 'restore' -> 'save' -> 'search' -> 'connect'
        self.next_flow_t = 0.0
        self.saved_pw = ''             # pi password, memory only, if the user asked to keep it for this run
        self.clone_poll_t = 0.0
        self.clone_easy = False        # the pending scan / start was asked from the 검사 모드 SD 복제 tab
        self.clone_lost = False        # the last clone-status call failed
        self.clone_checked = None      # ssh object the clone state was last checked for
        self.clone_t0 = None           # (이 PC 시계, %) 복제를 처음 본 때: 남은 시간 계산용
        self.can_watch_until = 0.0     # poll CAN results fast right after a job is started
        self.can_starting = False
        self.start_err = ''            # 마지막 START를 보내지 못한 이유
        self.can_err = ''              # 마지막 CAN 작업을 시작하지 못한 이유
        self.can_started_t = 0.0
        self.busy_svc = None
        self.run_id = None
        self.direction = None
        self.safety_ok = False
        self.trust_lock = threading.Lock()
        self.ui_tick = time.monotonic()
        self.searching = False
        self.connecting = False
        self.busy_since = 0.0
        self.progress_text = ''
        self.tree_rows = 0
        self.table_index = {}
        self.responded = []
        self._styles = {}

        self.upd = dict(state='idle', info=None, pct=0, err='', t0=time.monotonic(), auto_done=False, cfg=None)   # GitHub self-update
        self.setWindowTitle(f'{core.APP_NAME} {core.APP_VERSION} · DSMC PCB V1.3 / V1.8')
        self.resize(1320, 820)
        self.setMinimumSize(1150, 720)
        self.setStyleSheet(QSS)
        self._build()
        self._upd_button()
        self.esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.esc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.esc.activated.connect(self.esc_stop)
        threading.Thread(target=self._svc_worker, daemon=True).start()
        threading.Thread(target=self._poll_worker, daemon=True).start()
        self.t_drain = QTimer(self)
        self.t_drain.timeout.connect(self._drain)
        self.t_drain.start(100)
        self.t_refresh = QTimer(self)
        self.t_refresh.timeout.connect(self._refresh)
        self.t_refresh.start(200)

    # ------------------------------------------------------------------ layout
    def _build(self):
        root = QWidget()
        root.setObjectName('body')
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QFrame()
        head.setObjectName('header')
        hv = QVBoxLayout(head)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(0)
        # top row (both modes): name · board | connection · update · log · mode switch (always far right)
        hl = QHBoxLayout()
        hl.setContentsMargins(16, 10, 16, 10)
        hl.setSpacing(8)
        hv.addLayout(hl)
        hl.addWidget(label(core.APP_NAME, 'title'))
        hl.addWidget(label(f'v{core.APP_VERSION}', 'ver'))
        hl.addSpacing(10)
        self.subtitle = label('PCB —', 'chip')
        hl.addWidget(self.subtitle)
        hl.addStretch(1)
        self.conn_text = label('연결 안 됨', 'chip')
        hl.addWidget(self.conn_text)
        hl.addSpacing(6)
        # tool row (developer mode only): board | Pi connection | Pi tools ... settings
        self.tool_row = QFrame()
        self.tool_row.setObjectName('toolrow')
        tl = QHBoxLayout(self.tool_row)
        tl.setContentsMargins(16, 7, 16, 7)
        tl.setSpacing(8)
        hv.addWidget(self.tool_row)

        def vsep():
            ln = QFrame()
            ln.setObjectName('vsep')
            ln.setFixedWidth(1)
            ln.setFixedHeight(22)
            return ln
        self.board_label = label('보드')
        tl.addWidget(self.board_label)
        self.board = QComboBox()
        self.board.addItems(['자동 감지', '1.3', '1.8'])
        saved = core.load_settings().get('board', '자동 감지')
        self.board.setCurrentText(saved if saved in ('자동 감지', '1.3', '1.8') else '자동 감지')
        self.board.currentTextChanged.connect(lambda t: core.save_settings(board=t))
        self.board.setToolTip('DSMC 보드 버전입니다. 보통은 [자동 감지] 그대로 두세요')
        tl.addWidget(self.board)
        self.detected = label('')
        tl.addWidget(self.detected)
        self.sep1 = vsep()
        tl.addWidget(self.sep1)
        self.ip_label = label('Pi IP')
        tl.addWidget(self.ip_label)
        self.ip = QLineEdit(core.load_settings().get('ip', '192.168.0.82'))
        self.ip.setFixedWidth(150)
        self.ip.returnPressed.connect(self.connect_pi)
        tl.addWidget(self.ip)
        self.b_connect = button('연결', 'blue')
        self.b_connect.clicked.connect(self.connect_pi)
        tl.addWidget(self.b_connect)
        self.b_search = button('IP 검색')
        self.b_search.setToolTip('Pi의 IP를 자동으로 찾습니다\n공유기 연결과 PC 직접 연결을 모두 찾습니다')
        self.b_search.clicked.connect(self.search_pi)
        tl.addWidget(self.b_search)
        self.sep2 = vsep()
        tl.addWidget(self.sep2)
        self.b_install = button('Pi 설치 / 업데이트')
        self.b_install.setToolTip('Pi에 검사 프로그램을 설치하거나 최신으로 바꿉니다 (약 1분)')
        self.b_install.clicked.connect(self.install)
        tl.addWidget(self.b_install)
        self.b_clone = button('SD 복제')
        self.b_clone.setToolTip('이 Pi의 SD카드를 새 카드로 복제합니다. 장비 이름은 그대로입니다\n새 카드를 USB 리더로 Pi에 꽂고, [검사 시작]을 누른 뒤 사용하세요')
        self.b_clone.clicked.connect(self.clone_click)
        tl.addWidget(self.b_clone)
        tl.addStretch(1)
        self.b_icfg = button('검사 설정')
        self.b_icfg.setToolTip('검사 모드에서 검사할 항목과 판정 기준을 정합니다')
        self.b_icfg.clicked.connect(self.inspect_settings)
        tl.addWidget(self.b_icfg)
        self.b_upd_cfg = button('업데이트 설정')
        self.b_upd_cfg.setToolTip('프로그램 업데이트를 받을 GitHub 저장소와 읽기 토큰을 정합니다')
        self.b_upd_cfg.clicked.connect(self.update_settings)
        tl.addWidget(self.b_upd_cfg)

        self.log_win = QWidget()                  # log: its own window, opened with [로그]
        self.log_win.setWindowTitle(f'{core.APP_NAME} 작업 로그')
        self.log_win.resize(860, 420)
        lv = QVBoxLayout(self.log_win)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        lv.addWidget(self.log)
        self.b_update = button('업데이트 확인')
        self.b_update.setToolTip('프로그램의 새 버전을 확인합니다\n설치하면 프로그램이 다시 켜집니다')
        self.b_update.clicked.connect(self.update_click)
        hl.addWidget(self.b_update)
        self.b_logwin = button('로그')
        self.b_logwin.setToolTip('연결, 검사, 모터, CAN 작업 기록을 봅니다')
        self.b_logwin.clicked.connect(self.show_log)
        hl.addWidget(self.b_logwin)
        self.b_mode = button('개발자 모드')
        self.b_mode.setToolTip('검사 모드와 개발자 모드(상세 화면)를 바꿉니다')
        self.b_mode.clicked.connect(self.toggle_mode)
        hl.addWidget(self.b_mode)
        outer.addWidget(head)
        # developer-only controls; 검사 모드 starts first, so line workers only see the centre buttons
        self.dev_head = (self.tool_row, self.board_label, self.board, self.detected, self.sep1, self.ip_label, self.ip, self.b_connect, self.b_search,
                         self.sep2, self.b_install, self.b_clone, self.b_icfg, self.b_upd_cfg)
        for w in self.dev_head:
            w.setVisible(False)
        self.banner = QLabel('연결된 장비 없음  ·  아래 [장비 찾기 · 연결]을 누르세요')
        self.banner.setStyleSheet('font-size:12.5pt; font-weight:bold; padding:9px 18px; background:#e8ecf2; color:#17263c;')
        outer.addWidget(self.banner)
        self.clone_bar = QProgressBar()          # SD clone progress (only while a clone runs)
        self.clone_bar.setObjectName('clone')
        self.clone_bar.setRange(0, 1000)
        self.clone_bar.setTextVisible(True)
        self.clone_bar.setVisible(False)
        outer.addWidget(self.clone_bar)

        self.stack = QStackedWidget()           # page 0: easy inspection, page 1: developer screen
        outer.addWidget(self.stack, 1)
        self.easy = easy_flow.Runner(core.load_settings().get('inspect'), core.load_settings().get('inspect_product', 'dsmc'))
        self.stack.addWidget(self._build_easy())
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(8)
        self.stack.addWidget(body)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.svc_cards = {}
        for key, text in [('DSMC', 'DSMC 운영'), ('DSMCFeed', 'DSMCFeed 운영'), ('service', '검사 서버'), ('stm', 'STM32 응답')]:
            f = QFrame()
            f.setObjectName('card')
            hl2 = QHBoxLayout(f)
            hl2.setContentsMargins(12, 6, 12, 6)
            hl2.addWidget(label(text, 'muted'))
            hl2.addStretch(1)
            v = label('—', 'value')
            hl2.addWidget(v)
            self.svc_cards[key] = v
            row.addWidget(f, 1)
        self.b_enter = button('검사 시작', 'green')
        self.b_enter.clicked.connect(self.enter)
        self.b_restore = button('운영 복구', 'amber')
        self.b_restore.clicked.connect(self.restore)
        row.addWidget(self.b_enter)
        row.addWidget(self.b_restore)
        bl.addLayout(row)

        cols = QHBoxLayout()
        cols.setSpacing(8)
        bl.addLayout(cols, 1)

        # status column — click any name for its explanation
        f, lay = card('실시간 상태', '0.2초마다 새로 고칩니다.\n초록: 켜짐\n회색: 꺼짐\n빨강: 이상\n파랑: 정보\n이름을 누르면 설명이 나옵니다.')
        pills = QHBoxLayout()              # position sensors: big, impossible to miss
        pills.setSpacing(6)
        self.sensor_pills = []
        self.sensor_tips = {}
        for n in (1, 2, 3):
            pl = InfoLabel('', None)
            pl.tip = lambda n=n: self.sensor_tips.get(n, '')
            pl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pl.setMinimumHeight(54)
            pills.addWidget(pl, 1)
            self.sensor_pills.append((n, pl))
        lay.addLayout(pills)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        self.led_cells = []          # (container, dot, text) — labels change with the board
        self.led_tips = {}
        for i in range(core.MAX_LEDS):
            box = QWidget()
            cell = QHBoxLayout(box)
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(5)
            dot = label('●')
            dot.setStyleSheet(f'color:{OFF}; font-size:12pt;')
            txt = InfoLabel('', lambda i=i: f'{self.led_cells[i][2].text()}\n{self.led_tips.get(i, "")}' if self.led_cells[i][2].text() else '')
            cell.addWidget(dot)
            cell.addWidget(txt)
            cell.addStretch(1)
            grid.addWidget(box, i // 3, i % 3)
            self.led_cells.append((box, dot, txt))
        lay.addLayout(grid)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet('color:#dde2ea;')
        lay.addWidget(line)
        vg = QGridLayout()
        vg.setVerticalSpacing(3)
        vg.setHorizontalSpacing(12)
        self.val_rows = []
        self.val_boxes = []
        for i, (k, _) in enumerate(core.decode_state({})['values']):
            kl = InfoLabel(k, None, 'muted')
            kl.tip = lambda kl=kl: f'{kl.text()}\n{core.VALUE_TIPS.get(kl.text(), "")}'
            kl.setToolTip(core.VALUE_TIPS.get(k, ''))
            v = label('—', 'mono')
            v.setToolTip(core.VALUE_TIPS.get(k, ''))
            vg.addWidget(kl, i, 0)
            vg.addWidget(v, i, 1)
            self.val_boxes.append(kl)
            self.val_rows.append((kl, v))
        vg.setColumnStretch(1, 1)
        lay.addLayout(vg)
        lay.addStretch(1)
        cols.addWidget(f, 3)

        # motor column
        f, lay = card('모터', '1. [검사 시작]을 누르세요.\n2. CW 또는 CCW를 고르세요.\n3. 모두 ✓이면 [START]를 누르세요.\n멈출 때: [STOP] 또는 Esc 키\n\n'
                             '✗가 있을 때\n· 위치 센서 감지: 손으로 살짝 옮기세요.\n· 모터 전원 꺼짐: 24V, 퓨즈, 커넥터를 확인하세요.\n'
                             '· 모터 잠김: 모터 전원을 끄고 담당자를 부르세요.\n· 보호 동작: STM32를 리셋하세요.\n· CAN 작업 중: CAN [중지]를 누르세요.')
        top = QHBoxLayout()
        self.big_state = label('STOP')
        self.big_state.setStyleSheet(f'font-size:24pt; font-weight:bold; color:{MUTED};')
        self.big_current = label('— mA', 'mono')
        self.big_current.setStyleSheet('font-size:18pt;')
        top.addWidget(self.big_state)
        top.addStretch(1)
        top.addWidget(self.big_current)
        lay.addLayout(top)
        fit = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)   # text never takes the graph's space
        self.motor_reason = label('[검사 시작]을 누르면 쓸 수 있습니다', wrap=True)
        self.motor_reason.setStyleSheet('font-size:11pt; font-weight:bold;')
        self.motor_reason.setSizePolicy(fit)
        lay.addWidget(self.motor_reason)
        self.motor_checks = label('', wrap=True)
        self.motor_checks.setTextFormat(Qt.TextFormat.RichText)
        self.motor_checks.setSizePolicy(fit)
        lay.addWidget(self.motor_checks)
        lay.addWidget(InfoLabel('모터 전류 (최근 30초)', '최근 30초 동안의 모터 전류(mA)입니다.\n빨간 점선: 자동 정지 기준 1250 mA\n시작 직후 1초는 기동 전류라서 판정하지 않습니다.', 'muted'))
        self.graph = CurrentGraph()
        lay.addWidget(self.graph, 1)          # graph takes all free space
        d = QHBoxLayout()
        self.b_cw = button('CW  (정방향)')
        self.b_cw.clicked.connect(lambda: self.pick('cw'))
        self.b_ccw = button('CCW (역방향)')
        self.b_ccw.clicked.connect(lambda: self.pick('ccw'))
        d.addWidget(self.b_cw)
        d.addWidget(self.b_ccw)
        lay.addLayout(d)
        sr = QHBoxLayout()
        self.b_start = button('START', 'green', big=True)
        self.b_start.clicked.connect(self.motor_start)
        self.b_stop = button('STOP  (Esc)', 'red', big=True)
        self.b_stop.clicked.connect(self.motor_stop)
        sr.addWidget(self.b_start, 1)
        sr.addWidget(self.b_stop, 1)
        lay.addLayout(sr)
        self.motor_msg = label('', 'muted', wrap=True)
        self.motor_msg.setToolTip('담당자용: Pi가 보낸 원문')
        self.motor_msg.setSizePolicy(fit)
        lay.addWidget(self.motor_msg)
        self.prot_text = InfoLabel('🛡 자동 정지 조건', lambda: self._prot_tip(), 'muted')
        lay.addWidget(self.prot_text)
        cols.addWidget(f, 4)

        # CAN column
        f, lay = card('CAN 급이기', 'Pi의 CAN 칩(MCP2515)으로 급이기와 통신합니다.\n검사 중에는 운영 프로그램(DSMCFeed)이 멈춰 있습니다.')
        f.setToolTip('Pi CAN 칩: MCP2515, 크리스탈 20 MHz (회로도 Y3)')
        form = QGridLayout()
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(6)
        self.preset = QComboBox()
        self.preset.addItems(list(core.CAN_PRESETS))
        self.preset.currentTextChanged.connect(lambda _t: self._apply_preset())
        self.baud = QComboBox()
        self.baud.addItems(['125000', '250000', '500000'])
        self.sample = QComboBox()
        self.sample.addItems(['60', '80'])
        self.id_start = QLineEdit('1')
        self.id_end = QLineEdit('255')     # always 1~255 (whole CAN feeder ID range)
        self.timeout = QLineEdit('100')
        self.repeat = QLineEdit('1')
        self.duration = QLineEdit('10')
        self.can_tips = tips = {
            '프리셋': '축사에 맞는 속도와 Sample을 한 번에 고릅니다.\n임신사(DSMC): 500 kbps / 80%\n분만사(GATEWAY): 250 kbps / 60%\n검사 모드에서는 위쪽 탭이 정한 값을 씁니다.',
            '속도': 'CAN 통신 속도입니다. 급이기와 같아야 합니다.\n500000 = 500 kbps',
            'ID 시작': '[급이기 검색]에서 찾을 첫 번째 ID입니다 (1~255).',
            'Sample %': '한 비트 안에서 값을 읽는 위치입니다. 급이기와 같아야 합니다.\n프리셋을 고르면 자동으로 맞춰집니다.',
            'ID 끝': '[급이기 검색]에서 찾을 마지막 ID입니다 (1~255).',
            '응답대기 ms': '급이기의 답을 기다리는 최대 시간입니다. 100이면 충분합니다.\n(실제 급이기는 약 20 ms에 답합니다)',
            '반복': '같은 검색을 몇 번 할지 정합니다. 통신이 가끔 끊기는지 볼 때 늘리세요.',
            '관찰 시간 s': '[수신 관찰]을 몇 초 동안 할지 정합니다.',
        }
        for i, (text, w) in enumerate([('프리셋', self.preset), ('속도', self.baud), ('ID 시작', self.id_start), ('Sample %', self.sample),
                                       ('ID 끝', self.id_end), ('응답대기 ms', self.timeout), ('반복', self.repeat), ('관찰 시간 s', self.duration)]):
            lb = InfoLabel(text, f'{text}\n{tips[text]}', 'muted')
            lb.setToolTip(tips[text])
            w.setToolTip(tips[text])
            form.addWidget(lb, i // 2, (i % 2) * 2)
            form.addWidget(w, i // 2, (i % 2) * 2 + 1)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        lay.addLayout(form)
        self._apply_preset()
        bt = QHBoxLayout()
        self.b_can_active = button('급이기 검색', 'blue')
        self.b_can_active.clicked.connect(lambda: self.can_start('active'))
        self.b_can_listen = button('수신 관찰')
        self.b_can_listen.clicked.connect(lambda: self.can_start('listen'))
        self.b_can_loop = button('루프백')
        self.b_can_loop.clicked.connect(lambda: self.can_start('loopback'))
        self.b_can_stop = button('중지')
        self.b_can_stop.clicked.connect(self.can_stop)
        self.b_can_clear = button('지우기')
        self.b_can_clear.clicked.connect(self.can_clear)
        self.b_can_active.setToolTip('범위 안의 급이기를 찾아 F/W 버전을 보여 줍니다. 255개 ID도 약 2초 걸립니다.')
        self.b_can_listen.setToolTip('아무것도 보내지 않고 듣기만 합니다. 어떤 ID가 신호를 보내는지 봅니다.')
        self.b_can_loop.setToolTip('CAN 칩을 스스로 점검합니다. 케이블과 급이기는 확인하지 않습니다.')
        self.b_can_stop.setToolTip('진행 중인 CAN 작업을 멈춥니다.')
        self.b_can_clear.setToolTip('결과 표를 지웁니다.')
        for b in (self.b_can_active, self.b_can_listen, self.b_can_loop, self.b_can_stop, self.b_can_clear):
            bt.addWidget(b, 1)
        can_btns = (self.b_can_active, self.b_can_listen, self.b_can_loop, self.b_can_stop, self.b_can_clear)
        bt.addWidget(mini(lambda: '\n'.join(f'[{b.text()}] {b.toolTip()}' for b in can_btns)))
        lay.addLayout(bt)
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet('color:#dde2ea;')
        lay.addWidget(sep)
        lay.addLayout(title_row('급이기 제어', '여러 대에 한 번에 보낼 수 있습니다.\n응답 없는 ID는 자동으로 건너뜁니다.', f))
        fr = QHBoxLayout()
        fr.addWidget(InfoLabel('급이기 ID', '급이기 ID\n한 대: 127\n여러 대: 1-30, 35 (최대 255대)', 'muted'))
        self.feeder_id = QLineEdit(core.load_settings().get('feeder_id', '1'))
        self.feeder_id.setPlaceholderText('예: 127  또는  1-30, 35')
        self.feeder_id.setToolTip('한 대: 127\n여러 대: 1-30, 35 (최대 255대)')
        self.feeder_id.setMinimumWidth(130)
        fr.addWidget(self.feeder_id)
        amt = InfoLabel('급이·토출량', '[수동급이]와 [강제토출]에 보낼 양입니다.\n· 급이기 설정값(권장): 급이기마다 저장된 수동 급이량을 보냅니다.\n· 직접 입력: 오른쪽 칸의 값을 모든 급이기에 보냅니다.', 'muted')
        amt.setToolTip('[수동급이]와 [강제토출]에 보낼 양')
        fr.addWidget(amt)
        self.value_src = QComboBox()
        self.value_src.addItems(['급이기 설정값', '직접 입력'])
        self.value_src.setMinimumWidth(124)
        self.value_src.setToolTip('급이기 설정값: 급이기마다 저장된 수동 급이량을 보냅니다\n직접 입력: 오른쪽 칸의 값을 모든 급이기에 보냅니다')
        self.value_src.currentTextChanged.connect(lambda t: self.feeder_value.setEnabled(t == '직접 입력'))
        fr.addWidget(self.value_src)
        self.feeder_value = QLineEdit('1')
        self.feeder_value.setEnabled(False)
        self.feeder_value.setFixedWidth(60)
        self.feeder_value.setToolTip(f'[직접 입력]을 골랐을 때 보낼 값 (1~{core.FEEDER_VALUE_MAX})\n단위는 급이기 F/W 기준입니다 (g으로 추정)')
        fr.addWidget(self.feeder_value)
        fr.addStretch(1)
        lay.addLayout(fr)
        rr = QHBoxLayout()
        self.feeder_cfg = InfoLabel('등록 ID: —', None, 'muted')
        self.feeder_cfg.tip = lambda: self.feeder_cfg.toolTip() or '이 DSMC 운영 설정에 등록된 급이기 ID'
        self.feeder_cfg.setToolTip('이 DSMC 운영 설정에 등록된 급이기 ID')
        rr.addWidget(self.feeder_cfg, 1)
        self.b_use_cfg = button('등록 ID 넣기')
        self.b_use_cfg.setToolTip('등록된 급이기 ID를 모두 ID 칸에 넣습니다')
        self.b_use_cfg.clicked.connect(self.use_registered_ids)
        rr.addWidget(self.b_use_cfg)
        self.b_use_ok = button('검색된 ID 넣기')
        self.b_use_ok.setToolTip('방금 응답한 급이기 ID를 모두 ID 칸에 넣습니다')
        self.b_use_ok.clicked.connect(self.use_responded_ids)
        rr.addWidget(self.b_use_ok)
        rr.addWidget(mini('[등록 ID 넣기] 이 DSMC에 등록된 급이기 ID를 모두 넣습니다.\n[검색된 ID 넣기] 방금 응답한 급이기 ID를 모두 넣습니다.'))
        lay.addLayout(rr)
        fb = QHBoxLayout()
        self.feeder_btns = {}
        tips = {'fasting': '누를 때마다 절식과 해제가 바뀝니다. 바뀐 상태를 읽어 보여 줍니다.',
                'feed': '사료를 내보냅니다. 실제로 사료가 나옵니다.',
                'eject': '강제로 토출합니다. 급이기 모터가 실제로 돕니다.',
                'read': '절식 상태, 섭취량, 수동 급이량, 에러 코드, F/W 버전을 읽기만 합니다.'}
        for key, (text, _need) in core.FEEDER_CMDS.items():
            b = button(text, 'amber' if key in ('feed', 'eject') else ('blue' if key == 'read' else None))
            b.setToolTip(tips[key])
            b.clicked.connect(lambda _c=False, k=key: self.feeder_cmd(k))
            fb.addWidget(b, 1)
            self.feeder_btns[key] = b
        fb.addWidget(mini('\n'.join(f'[{core.FEEDER_CMDS[k][0]}] {t}' for k, t in tips.items())))
        lay.addLayout(fb)
        self.can_status = label('—', 'muted', wrap=True)
        lay.addWidget(self.can_status)
        self.can_bar = QProgressBar()
        self.can_bar.setTextVisible(False)
        lay.addWidget(self.can_bar)
        def make_table(headers, widths, tip):
            t = QTableWidget(0, len(headers))
            t.setHorizontalHeaderLabels(headers)
            t.setToolTip(tip)
            t.verticalHeader().setVisible(False)
            t.setAlternatingRowColors(True)              # zebra rows: easier to follow a line
            t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            h = t.horizontalHeader()
            h.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)   # drag to resize
            h.setStretchLastSection(True)
            for col, w in enumerate(widths):
                t.setColumnWidth(col, w)
            return t
        results = QWidget()
        split = QHBoxLayout(results)
        split.setContentsMargins(0, 4, 0, 0)
        lbox, rbox = QVBoxLayout(), QVBoxLayout()
        self.ok_title = InfoLabel('응답 0', '응답한 급이기입니다.\n★: 이 DSMC에 등록된 ID\n자세한 내용은 [로그]에 있습니다.', 'muted')
        self.ok_title.setToolTip('응답한 급이기 (★ = 이 DSMC에 등록된 ID)')
        self.fail_title = InfoLabel('실패 0', '응답이 없거나 오류가 난 ID입니다.\n★(등록된 ID)가 여기 있으면 전원, 배선, ID 설정을 확인하세요.', 'muted')
        self.fail_title.setToolTip('응답이 없거나 오류가 난 ID (★ = 등록된 ID)')
        self.table = make_table(['ID', '등록', '절식', 'F/W', '결과'], (88, 40, 58, 66), '★ = 이 DSMC에 등록된 ID. 자세한 내용은 [로그]에 있습니다')
        self.fail_table = make_table(['ID', '등록', '사유'], (88, 40), '★(등록된 ID)를 위에 보여 줍니다. 자세한 내용은 [로그]에 있습니다')
        lbox.addWidget(self.ok_title)
        lbox.addWidget(self.table, 1)
        rbox.addWidget(self.fail_title)
        rbox.addWidget(self.fail_table, 1)
        split.addLayout(lbox, 3)
        split.addLayout(rbox, 2)
        self.bus_log = QPlainTextEdit()
        self.bus_log.setReadOnly(True)
        self.bus_log.setToolTip('[수신 관찰] 들린 ID만 보여 줍니다. 안 들렸다고 고장은 아닙니다.\n'
                                '[루프백] PASS면 CAN 칩이 정상입니다. 케이블과 급이기는 확인하지 않습니다.')
        self.can_tabs = QTabWidget()
        self.can_tabs.addTab(results, '급이기 결과')
        self.can_tabs.addTab(self.bus_log, '수신 관찰 / 루프백')
        lay.addWidget(self.can_tabs, 1)
        self.bus_job = None
        cols.addWidget(f, 5)

        self._last_note = ('', 0.0)

    # ------------------------------------------------------------------ helpers
    def note(self, msg):
        msg = str(msg)
        if not msg.startswith('CAN ') and self._last_note[0] == msg and time.monotonic() - self._last_note[1] < 30:
            return                       # same line again within 30 s: skip
        self._last_note = (msg, time.monotonic())
        line = time.strftime('%H:%M:%S ') + msg
        self.log.appendPlainText(line)

    # ------------------------------------------------------------------ easy inspection mode
    def _build_easy(self):
        page = QWidget()
        pv = QVBoxLayout(page)
        pv.setContentsMargins(10, 8, 10, 8)
        pv.setSpacing(8)
        # what is inspected: one tab per product (DEEPFEED boards: same IC, different bus speed)
        tb = QHBoxLayout()
        tb.setSpacing(6)
        tb.addWidget(label('검사 대상', 'muted'))
        self.e_tabs = {}
        for key, p in easy_flow.PRODUCTS.items():
            b = button(p['tab'])
            b.setObjectName('tab')
            b.setCheckable(True)
            b.setToolTip('검사하지 않고 Pi의 SD카드만 새 카드로 복제합니다' if key == 'clone' else
                         f'{p["name"]} 검사\nCAN {core.CAN_PRESETS[p["preset"]][0] // 1000} kbps / {core.CAN_PRESETS[p["preset"]][1]}%'
                         + ('\n보드, 센서, 모터, 급이기를 모두 검사합니다' if key == 'dsmc' else '\n급이기 보드의 통신만 검사합니다'))
            b.clicked.connect(lambda _c=False, k=key: self._easy_product(k))
            tb.addWidget(b)
            self.e_tabs[key] = b
        self.e_bus = label('', 'muted')
        tb.addSpacing(8)
        tb.addWidget(self.e_bus)
        tb.addStretch(1)
        pv.addLayout(tb)
        h = QHBoxLayout()
        h.setSpacing(10)
        pv.addLayout(h, 1)
        # steps
        f, lay = card('검사 순서')
        self.e_prog_text = label('', 'muted')            # "3 / 7 단계" + thin progress bar
        lay.addWidget(self.e_prog_text)
        self.e_prog = QProgressBar()
        self.e_prog.setRange(0, len(easy_flow.STEPS))
        self.e_prog.setTextVisible(False)
        lay.addWidget(self.e_prog)
        lay.addSpacing(6)
        self.e_steps = []
        for _k, name in easy_flow.STEPS:
            lb = label(name)
            lb.setMinimumHeight(44)
            lay.addWidget(lb)
            self.e_steps.append(lb)
        lay.addStretch(1)
        self.e_keys = label('Esc 키: 모터 바로 정지', 'muted')
        lay.addWidget(self.e_keys)
        f.setFixedWidth(280)
        h.addWidget(f)
        # current step
        f, lay = card()
        self.e_kicker = label('', 'muted')
        self.e_kicker.setStyleSheet(f'color:{BLUE}; font-weight:bold; font-size:11pt;')
        self.e_title = label('')
        self.e_title.setStyleSheet('font-size:24pt; font-weight:bold;')
        self.e_say = label('', wrap=True)
        self.e_say.setStyleSheet('font-size:16pt; font-weight:bold; color:#22344d;')
        for w in (self.e_kicker, self.e_title, self.e_say):
            lay.addWidget(w)
        self.e_warn = label('', wrap=True)              # motor step: safety line, yellow box
        self.e_warn.setStyleSheet('background:#fff4c2; border:2px solid #e0b400; border-radius:8px; padding:8px 12px; color:#5a4300; font-size:14pt; font-weight:bold;')
        self.e_warn.setVisible(False)
        lay.addWidget(self.e_warn)
        tr = QHBoxLayout()
        tr.setSpacing(14)
        self.e_tiles = []
        for _ in range(3):
            t = QLabel('')
            t.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t.setMinimumHeight(190)
            tr.addWidget(t, 1)
            self.e_tiles.append(t)
        lay.addSpacing(8)
        lay.addLayout(tr)
        self.e_detail = label('', 'mono', wrap=True)
        self.e_detail.setStyleSheet("font-family: Consolas, 'Malgun Gothic'; font-size: 12pt;")
        lay.addWidget(self.e_detail)
        self.e_feeders = label('', wrap=True)          # feeder step: table of found feeders (CAN ID · FW · 통신)
        self.e_feeders.setTextFormat(Qt.TextFormat.RichText)
        self.e_feeders.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.e_feeders.setStyleSheet('background:#ffffff;')
        self.e_feeders_box = QScrollArea()               # ~30 feeders fit; more (up to 255) scroll
        self.e_feeders_box.setWidgetResizable(True)
        self.e_feeders_box.setFrameShape(QFrame.Shape.NoFrame)
        self.e_feeders_box.setWidget(self.e_feeders)
        lay.addWidget(self.e_feeders_box, 5)
        self.e_hint = label('', wrap=True)
        self.e_hint.setStyleSheet('background:#f3f6fb; border-radius:8px; padding:10px 14px; color:#3d4a5e; font-size:11.5pt;')
        lay.addWidget(self.e_hint)
        lay.addStretch(1)
        self.e_action = button('', 'blue', big=True)     # THE button of the step: always here, always blue
        self.e_action.setObjectName('hero')
        self.e_action.setMinimumHeight(64)
        self.e_action.clicked.connect(lambda: self.easy.press())
        lay.addWidget(self.e_action)
        self.e_alt = button('')                          # quiet second choice (DEEPFEED result: finish + restore)
        self.e_alt.setObjectName('quiet')
        self.e_alt.clicked.connect(lambda: self.easy.press_alt())
        self.e_alt.setVisible(False)
        lay.addWidget(self.e_alt)
        fr = QHBoxLayout()                       # feeder step: fasting ON / OFF (same place as the action button)
        fr.setSpacing(12)
        self.e_fast_on = button('절식 ON', 'blue', big=True)
        self.e_fast_on.clicked.connect(lambda: self.easy.fasting(True))
        self.e_fast_off = button('절식 OFF', 'blue', big=True)
        self.e_fast_off.clicked.connect(lambda: self.easy.fasting(False))
        for b in (self.e_fast_on, self.e_fast_off):
            b.setObjectName('hero')
            b.setMinimumHeight(64)
            b.setVisible(False)
            fr.addWidget(b, 1)
        lay.addLayout(fr)
        lay.addSpacing(6)
        ln = QFrame()
        ln.setObjectName('sep')
        lay.addWidget(ln)
        nav = QHBoxLayout()                      # small, quiet: only for when something went wrong
        nav.setSpacing(8)
        nav.addWidget(label('문제가 있을 때', 'muted'))
        self.e_first = button('처음으로')
        self.e_first.setToolTip('운영 프로그램을 되돌리고 연결을 끊은 뒤\n1단계(Pi 연결)로 돌아갑니다')
        self.e_first.clicked.connect(self._easy_new_pi)
        self.e_prev = button('◀ 이전 단계')
        self.e_prev.setToolTip('바로 앞 단계 화면으로 돌아갑니다')
        self.e_prev.clicked.connect(lambda: self.easy.prev())
        self.e_retry = button('이 단계 다시')
        self.e_retry.setToolTip('이 단계만 처음부터 다시 검사합니다')
        self.e_retry.clicked.connect(lambda: self.easy.retry())
        self.e_fail = button('불량 처리하고 넘기기')
        self.e_fail.setToolTip('이 단계를 끝낼 수 없을 때만 누르세요\n남은 항목을 불량(FAIL)으로 기록하고 다음 단계로 갑니다')
        self.e_fail.clicked.connect(self._easy_fail)
        self.e_fail.setObjectName('warnline')
        self.e_next = button('다음 단계 ▶', 'blue')     # the big centre button does this now; kept hidden
        self.e_next.clicked.connect(lambda: self.easy.next())
        self.e_next.setVisible(False)
        for b in (self.e_first, self.e_prev, self.e_retry):
            b.setObjectName('quiet')
            nav.addWidget(b)
        nav.addStretch(1)
        nav.addWidget(self.e_fail)
        nav.addWidget(self.e_next)
        lay.addLayout(nav)
        h.addWidget(f, 1)
        # results
        f, lay = card('검사 결과')
        self.e_result_card = f                           # hidden on the SD 복제 tab (nothing is inspected)
        self.e_total = label('')                         # overall verdict: first thing the eye lands on
        self.e_total.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.e_total)
        self.e_info = label('', 'muted', wrap=True)
        lay.addWidget(self.e_info)
        ln = QFrame()
        ln.setObjectName('sep')
        lay.addWidget(ln)
        self.e_items = label('', wrap=True)
        self.e_items.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.e_items)
        lay.addStretch(1)
        ln = QFrame()
        ln.setObjectName('sep')
        lay.addWidget(ln)
        self.e_autosave = QCheckBox('검사가 끝나면 결과를 자동 저장 (CSV)')
        self.e_autosave.setChecked(bool(core.load_settings().get('autosave', True)))
        self.e_autosave.toggled.connect(lambda on: core.save_settings(autosave=bool(on)))
        lay.addWidget(self.e_autosave)
        rb = QHBoxLayout()
        rb.setSpacing(8)
        self.e_save = button('결과 저장')
        self.e_save.setToolTip('문서 폴더의 DSMC_검사결과에 저장합니다 (엑셀로 열림)\n마지막 단계에서 누를 수 있습니다')
        self.e_save.clicked.connect(lambda: self.easy.save())
        self.e_restart = button('이 장비 다시 검사')
        self.e_restart.setToolTip('연결은 그대로 두고 같은 장비를 다시 검사합니다\n화면의 결과는 지워집니다')
        self.e_restart.clicked.connect(self._easy_restart)
        for b in (self.e_save, self.e_restart):
            b.setObjectName('quiet')
            rb.addWidget(b, 1)
        lay.addLayout(rb)
        self.e_new_pi = button('다음 장비 검사 ▶', 'blue')   # kept for the code paths; the result step's big centre button does this
        self.e_new_pi.clicked.connect(self._easy_new_pi)
        self.e_new_pi.setVisible(False)
        f.setFixedWidth(380)
        h.addWidget(f)
        return page

    def inspect_settings(self):
        cfg = self._inspect_dialog(self.easy.next_cfg or self.easy.cfg)
        if cfg is None:
            return
        core.save_settings(inspect=cfg)
        now = self.easy.set_cfg(cfg)
        off = [easy_flow.LABEL[k] for k, on in cfg['items'].items() if not on]
        self.note('검사 설정 저장' + (f' (끈 항목: {", ".join(off)})' if off else '') + ('' if now else '. 지금 검사가 끝난 뒤부터 적용됩니다'))

    def _inspect_dialog(self, cfg):
        """Which checks the inspection does and the pass limits -> new settings, or None if cancelled."""
        dlg = QDialog(self)
        dlg.setWindowTitle('검사 설정')
        v = QVBoxLayout(dlg)
        v.addWidget(label('체크한 항목만 검사합니다. 한 단계의 항목을 모두 끄면 그 단계를 건너뜁니다.\nSTM32 응답은 항상 검사합니다.', 'muted', wrap=True))
        grid = QGridLayout()
        boxes, row = {}, 0
        for step_key, step_name in easy_flow.STEPS:
            keys = easy_flow.STEP_ITEMS.get(step_key)
            if not keys:
                continue
            grid.addWidget(label(step_name, 'cardTitle'), row, 0, 1, 4)
            row += 1
            for i, k in enumerate(keys):
                cb = QCheckBox(easy_flow.LABEL[k])
                cb.setChecked(cfg['items'].get(k, True))
                cb.setEnabled(k != 'stm')
                grid.addWidget(cb, row + i // 4, i % 4)
                boxes[k] = cb
            row += (len(keys) + 3) // 4
        v.addLayout(grid)
        v.addWidget(label('판정 기준', 'cardTitle'))
        lg = QGridLayout()
        edits = {}
        for i, (k, (lab, unit, lo, hi)) in enumerate(easy_flow.LIMITS.items()):
            lg.addWidget(label(f'{lab} ({unit})', 'muted'), i // 2, (i % 2) * 2)
            e = QLineEdit(f'{cfg[k]:g}')
            e.setToolTip(f'{lo:g} ~ {hi:g} {unit}')
            lg.addWidget(e, i // 2, (i % 2) * 2 + 1)
            edits[k] = e
        v.addLayout(lg)

        def fill(c):
            for k, cb in boxes.items():
                cb.setChecked(c['items'].get(k, True))
            for k, e in edits.items():
                e.setText(f'{c[k]:g}')

        def collect(strict=False):
            raw = {'items': {k: cb.isChecked() for k, cb in boxes.items()}}
            bad = []
            for k, e in edits.items():
                try:
                    raw[k] = float(e.text().strip())
                    lo, hi = easy_flow.LIMITS[k][2], easy_flow.LIMITS[k][3]
                    if not lo <= raw[k] <= hi:
                        bad.append(f'{easy_flow.LIMITS[k][0]}: {lo:g} ~ {hi:g}')
                except ValueError:
                    bad.append(f'{easy_flow.LIMITS[k][0]}: 숫자를 넣으세요')
            if strict and bad:
                QMessageBox.warning(dlg, core.APP_NAME, '판정 기준을 확인하세요\n\n' + '\n'.join(bad))
                return None
            return easy_flow.make_cfg(raw)

        def to_file():
            path, _ = QFileDialog.getSaveFileName(dlg, '검사 설정을 파일로 저장', 'DSMC_검사설정.json', 'JSON (*.json)')
            c = collect(strict=True)
            if path and c:
                try:
                    easy_flow.save_cfg_file(c, path)
                    self.note('검사 설정 파일 저장: ' + path)
                except OSError as e:
                    QMessageBox.critical(dlg, core.APP_NAME, f'파일로 저장하지 못했습니다.\n\n{e}')

        def from_file():
            path, _ = QFileDialog.getOpenFileName(dlg, '검사 설정 파일 불러오기', '', 'JSON (*.json)')
            if path:
                try:
                    fill(easy_flow.load_cfg_file(path))
                except Exception as e:
                    QMessageBox.critical(dlg, core.APP_NAME, f'파일을 불러오지 못했습니다.\n\n{e}')

        fr = QHBoxLayout()
        for text, fn in (('기본값으로', lambda: fill(easy_flow.make_cfg(None))), ('파일로 저장…', to_file), ('파일 불러오기…', from_file)):
            b = button(text)
            b.clicked.connect(fn)
            fr.addWidget(b)
        fr.addStretch(1)
        v.addLayout(fr)
        result = {}

        def ok():
            c = collect(strict=True)
            if c is not None:
                result['cfg'] = c
                dlg.accept()
        bb = QDialogButtonBox()
        bb.addButton('저장', QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton('취소', QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(ok)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return result.get('cfg')

    def _easy_fail(self):
        k = self.easy.key()
        if self.ask('남은 항목을 불량(FAIL)으로 기록하고 다음 단계로 넘어갑니다.\n\n계속할까요?') and self.easy.key() == k and self.easy.status[k] == 'running':
            self.easy.fail_and_next()      # 창이 떠 있는 동안 검사가 끝났으면 그 결과를 그대로 둔다

    def _easy_product(self, key):
        if key == self.easy.product:
            self.e_tabs[key].setChecked(True)
            return
        if self.next_flow or self.busy_svc:
            QMessageBox.warning(self, core.APP_NAME, '진행 중인 작업이 있습니다.\n끝난 뒤 바꾸세요.')
            self._easy_tabs_sync()
            return
        if self.clone.get('running') and key != 'clone':
            QMessageBox.warning(self, core.APP_NAME, 'SD 복제 중입니다.\n복제가 끝난 뒤 바꾸세요.')
            self._easy_tabs_sync()
            return
        busy = self.easy.motor_active() or self._can_running()
        if busy or (self.easy.items and not self.easy.saved_path):
            if busy:
                QMessageBox.warning(self, core.APP_NAME, '검사가 진행 중입니다.\n지금 단계가 끝난 뒤 바꾸세요.')
                self._easy_tabs_sync()
                return
            if not self.ask(f'검사 대상을 [{easy_flow.PRODUCTS[key]["name"]}](으)로 바꿉니다.\n저장하지 않은 지금 결과는 지워집니다.\n\n계속할까요?'):
                self._easy_tabs_sync()
                return
        self.easy.set_product(key)
        core.save_settings(inspect_product=key)
        self._easy_tabs_sync()
        self.note(f'검사 대상: {easy_flow.PRODUCTS[key]["name"]}' + ('' if key == 'clone' else f' (CAN {self.easy.bus_text()})'))

    def _easy_tabs_sync(self):
        for k, b in self.e_tabs.items():
            b.setChecked(k == self.easy.product)
        txt = f'CAN {self.easy.bus_text()}  ·  ' + ('보드, 센서, 모터, 급이기 검사' if not self.easy.feed_only() else '급이기 보드 통신 검사')
        if self.easy.clone_only():
            txt = '검사하지 않고 SD카드만 복제'
        if self.e_bus.text() != txt:
            self.e_bus.setText(txt)

    def _easy_restart(self):
        if self.easy.motor_active():           # 묻는 창이 떠 있는 동안에도 모터가 돌면 안 된다
            self.motor_stop()
            self.easy.abort('중단됨 (다시 검사)')
        if self.easy.items:
            msg = '연결은 그대로 두고 이 장비를 다시 검사합니다.\n' + ('화면의 결과는 지워집니다.' if self.easy.saved_path else '저장하지 않은 지금 결과는 지워집니다.')
            if not self.ask(msg + '\n\n계속할까요?'):
                return
        self.easy.reset()

    def _easy_new_pi(self):
        """Production line: [다음 장비 ▶] = restore (if needed) -> save -> disconnect -> IP search -> auto connect."""
        if self.busy_svc or self.next_flow or getattr(self, 'searching', False):
            return
        if self.clone.get('running'):
            QMessageBox.warning(self, core.APP_NAME, 'SD 복제 중입니다.\n복제가 끝난 뒤 다시 누르세요.')
            return
        if self.easy.motor_active():           # 묻는 창이 떠 있는 동안에도 모터가 돌면 안 된다
            self.motor_stop()
            self.easy.abort('중단됨 (처음으로)')
        cut = bool(self.svc.get('session') and self.svc_error.lstrip('!') and not self.live(need_stm=False))      # Pi가 꺼졌거나 이미 바꿔 끼움: 복구할 상대가 없다
        if cut and not self.ask('이 Pi와 연결이 끊겨 운영 복구를 할 수 없습니다.\n아직 켜져 있으면 운영 프로그램이 멈춘 채로 남습니다.\n\n복구하지 않고 처음(Pi 연결)으로 갈까요?', warn=True):
            return
        if self.easy.overall() == 'RUN' and self.easy.items and self.easy.idx < len(self.easy.steps) - 1:
            if not self.ask('이 장비 검사가 아직 끝나지 않았습니다.\n\n지금까지 결과만 저장하고 처음(Pi 연결)으로 갈까요?'):
                return
        if self.can and self.can.get('running'):
            self.can_stop()
        self.next_flow = 'wait' if self.svc.get('session') and not cut else 'save'
        self.next_flow_t = time.monotonic()
        self._next_flow_tick()

    def _link_lost(self, why, tell):
        """검사 모드에서 Pi가 꺼지거나 바뀜: 남은 옛 연결로 [검사 시작]을 보여 주지 않고 1단계(Pi 연결)로 간다."""
        if self.stack.currentIndex() != 0 or self.next_flow or self.busy_svc or self.clone.get('running'):
            return False
        self.motor_stop()
        self.easy.abort('중단됨 (연결 끊김)')
        unrestored = self.svc.get('session')
        self.next_flow = 'save'
        self.note(f'처음(Pi 연결)으로 돌아감: {why}')
        if tell or self.easy.items:
            QMessageBox.warning(self, core.APP_NAME, f'{why}\n\n처음(Pi 연결)으로 돌아갑니다.\n지금까지 결과는 저장합니다.' + ('\n\n⚠ 운영 복구를 하지 못했습니다. 방금 장비가 아직 켜져 있으면 운영 프로그램이 멈춰 있으니 담당자를 부르세요.' if unrestored else ''))
        return True

    def _next_flow_tick(self):
        """Drives [다음 장비 ▶] from the UI timer."""
        f = self.next_flow
        if not f:
            return
        if f == 'wait':                    # 모터와 CAN이 멈춘 뒤에 복구를 요청한다 (도는 중이면 Pi가 거절)
            if (self._motor_busy() or self._can_running()) and time.monotonic() - self.next_flow_t < 6:
                return
            self.next_flow, self.next_flow_t = 'restore', time.monotonic()
            self.note('다음 장비: 운영 복구부터')
            self._svc_put('restore')
            return
        if f == 'restore':
            if self.busy_svc:
                return
            if self.svc.get('session'):
                if time.monotonic() - self.next_flow_t > 3 and self.svc_error:
                    self.next_flow = None
                    QMessageBox.warning(self, core.APP_NAME, f'운영 복구를 하지 못해 처음(Pi 연결)으로 가지 않았습니다.\n\n{core.error_detail(self.svc_error.lstrip("!"))}\n\n같은 버튼을 다시 누르세요. 계속 안 되면 담당자를 부르세요.')
                return
            f = self.next_flow = 'save'
        if f == 'save':
            if self.easy.items and not self.easy.saved_path:
                self._easy_do('save_csv', self._easy_ctx())
                if not self.easy.saved_path:          # save failed: stay with this device
                    self.next_flow = None
                    return
            if self.ssh:
                self.note(f'{self.ssh.host} 연결 끊음 (다음 장비)')
                self.ssh.close()
            self.ssh = None
            self.bench = None
            self.state = None
            self.svc = {}
            self.svc_error = ''
            self.install_err = ''
            self.bench_err = ''
            self.clone = {}
            self.clone_easy = self.clone_lost = False
            self.can = {}
            self.connecting = False
            self.conn_text.setText('새 장비 연결 대기')
            self.easy.reset()
            self.next_flow = None          # the operator swaps board + Pi, then presses [장비 찾기 · 연결]
        elif f == 'connect' and self.svc and not self.busy_svc:
            self.next_flow = None
            if self.svc.get('service_revision') not in (None, core.REVISION) and not self.svc.get('session') and self.saved_pw:
                self.note('다음 장비: 검사 서버 설치 (기억한 비밀번호)')
                self.install(auto=True)

    def toggle_mode(self):
        easy = self.stack.currentIndex() != 0
        if not easy and self.easy.motor_active():       # leaving easy mode mid motor test: stop it first
            self.motor_stop()
            self.easy.abort('중단됨 (개발자 모드로 전환)')
            self.easy.pending_actions = []
        elif easy and (self.run_id or self._motor_busy()):   # 검사 모드에는 [STOP]이 없으므로 멈추고 넘어간다
            self.motor_stop()
        self.stack.setCurrentIndex(0 if easy else 1)
        self.b_mode.setText('개발자 모드' if easy else '검사 모드')
        for w in self.dev_head:                   # board / IP / 연결 / 설치 / SD 복제 / settings: developer mode only
            w.setVisible(not easy)
        self._upd_button()

    def _easy_ctx(self):
        live = self.live()
        st = self.state if live else None
        s = self.svc or {}
        return dict(now=time.monotonic(), connected=bool(self.ssh and s.get('ok')), rev_ok=s.get('service_revision') == core.REVISION,
                    install_needed=self._install_needed(), install_error=self.install_err,
                    installing=self.busy_svc == 'install',
                    session=bool(s.get('session')), live=live, state=st, dec=core.decode_state(st) if st else None, can=self.can or {},
                    clone=self.clone, clone_lost=self.clone_lost,
                    can_running=bool(self.can and self.can.get('running')) or self.can_starting, can_error=self.can_err, bench=self.live(need_stm=False), motor_error=self.start_err,
                    pi_error=self._pi_error(), bench_error=self.bench_err, ip=self.ip.text().strip(),
                    registered=self.registered_ids(), hostname=s.get('hostname', ''), autosave=self.e_autosave.isChecked(),
                    busy=bool(self.busy_svc or self.connecting or getattr(self, 'searching', False)), searching=bool(getattr(self, 'searching', False)))

    def _pi_error(self):
        """Pi가 버전 대신 오류로 답했을 때의 오류. 버전을 모를 뿐 새 Pi나 예전 버전이라는 뜻은 아니다."""
        s = self.svc or {}
        return str(s.get('error') or '알 수 없는 오류') if s and not s.get('ok') and s.get('service_revision') is None else ''

    def _motor_busy(self):
        return self.live(need_stm=False) and bool((self.state.get('motor') or {}).get('busy'))

    def _can_running(self):
        """검사 서버와 끊긴 뒤 남은 옛 상태는 '진행 중'으로 보지 않는다."""
        return self.can_starting or (self.live(need_stm=False) and bool((self.can or {}).get('running')))

    def _svc_put(self, action):
        """검사 시작 / 운영 복구 / 설치를 하나만 보낸다. 상태 확인이 도는 사이 두 번 눌러도 한 번만 간다."""
        if self.busy_svc:
            return
        self.busy_since = time.monotonic()
        self.progress_text = ''
        self.busy_svc = (action[0] if isinstance(action, tuple) else action).split('-')[0]
        self.svc_q.put(action)

    def _install_needed(self):
        """Pi reached but our inspection server is not (properly) on it:
        a new Pi refuses the service key / this PC has no key yet, the last install failed, or an old version answers."""
        if not self.ssh or self.connecting:
            return False
        err = self.svc_error.lstrip('!')
        if err and ('서비스 키' in err or '검사 프로그램이 없거나' in err or self.install_err):
            return True
        s = self.svc or {}
        return bool(s) and (s.get('service_revision') != core.REVISION or bool(self.bench_err)) and not s.get('session')

    def _easy_do(self, action, ctx):
        if action == 'connect':
            self.connect_pi()
        elif action == 'find':
            self.search_pi(auto=True)
        elif action == 'install':
            self.install(auto=True)
        elif action == 'enter':
            self.enter()
        elif action == 'can_loopback':
            self.can_start('loopback', bus=self.easy.bus())
        elif action in ('motor_cw', 'motor_ccw'):
            self.direction = action[6:]           # pick()은 구동 중이면 무시하므로 방향을 바로 정한다
            self.motor_start()
        elif action == 'motor_stop':
            self.motor_stop()
        elif action == 'feeder_scan':             # developer-mode ID / speed fields stay as they are: the tab sets the bus
            self.can_start('active', id_range=(1, 255), bus=self.easy.bus())
        elif action == 'feeder_read':
            self.feeder_cmd('read', ids=self.easy.feeder_target, bus=self.easy.bus())
        elif action == 'feeder_fasting':          # inspection-mode [절식 ON/OFF]: toggles only the feeders that need it
            self.feeder_cmd('fasting', confirmed=True, ids=self.easy.feeder_target, bus=self.easy.bus())
        elif action == 'next_feeder':             # DEEPFEED: same Pi, next board
            if self.easy.items and not self.easy.saved_path:
                self._easy_do('save_csv', ctx)
            if self.easy.saved_path or not self.easy.items:
                self.easy.next_feeder()
        elif action == 'clone_scan':
            self.clone_easy = True
            self.note('SD 복제: USB 리더 확인…')
            self.svc_q.put('clone-scan')
        elif action == 'clone_cancel':
            if self.clone.get('running'):          # finished meanwhile: nothing to stop
                self.clone_click()
        elif action == 'restore':
            self.restore()
        elif action == 'next_unit':
            self._easy_new_pi()
        elif action == 'save_csv':
            try:
                docs = ''
                try:
                    from PySide6.QtCore import QStandardPaths
                    docs = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
                except Exception:
                    pass
                folder = (docs + '/DSMC_검사결과') if isinstance(docs, str) and docs else None
                skey = self._seq_key()
                if not self.easy.seq:
                    self.easy.seq = core.seq_next(key=skey)
                self.easy.saved_path = easy_flow.save_csv(self.easy.record(ctx), folder, easy_flow.PRODUCTS[self.easy.product]['file'])
                core.seq_commit(self.easy.seq, key=skey)
                self.note(f'검사 결과 저장 (순번 {self.easy.seq}): ' + self.easy.saved_path)
            except PermissionError as e:
                QMessageBox.critical(self, core.APP_NAME, f'결과를 저장하지 못했습니다.\n\n엑셀에서 결과 파일을 열어 두었으면 닫고 [결과 저장]을 누르세요.\n\n담당자용 원문: {e}')
            except Exception as e:
                QMessageBox.critical(self, core.APP_NAME, f'결과를 저장하지 못했습니다.\n\n{e}')

    def _seq_key(self):
        return 'seq' if self.easy.product == 'dsmc' else 'seq_' + self.easy.product

    def _easy_refresh(self):
        try:
            ctx = self._easy_ctx()
            v = self.easy.tick(ctx)
            for a in v['actions']:
                self._easy_do(a, ctx)
        except Exception as e:             # never leave a motor test running on a program error
            if self.easy.motor_active():
                self.motor_stop()
                self.easy.abort('중단됨 (프로그램 오류)')
                self.easy.pending_actions = []
            self.note(f'검사 모드 오류: {type(e).__name__}: {e}')
            return
        chip = {'pass': ('✓', GREEN, '#dff5e7', '#13803f', 'PASS'), 'fail': ('✗', RED, '#fde2e2', '#c62828', 'FAIL'),
                'skip': ('–', MUTED, '#eef1f5', '#6b7686', '건너뜀'), 'running': (None, BLUE, '#e8efff', BLUE, '◀ 지금'), 'pending': (None, '#c9cfd8', '', MUTED, '')}
        done = sum(1 for _n, stt in v['steps'] if stt in ('pass', 'fail', 'skip'))
        prog = f'{done} / {len(v["steps"])} 단계 완료'
        if self.e_prog_text.text() != prog:
            self.e_prog_text.setText(prog)
            self.e_prog.setRange(0, len(v['steps']))
            self.e_prog.setValue(done)
        self._easy_tabs_sync()
        for i, lb in enumerate(self.e_steps):           # DEEPFEED has 4 steps: hide the rest
            lb.setVisible(i < len(v['steps']))
        self.e_keys.setVisible(v.get('product', 'dsmc') == 'dsmc')
        self.e_result_card.setVisible(v.get('product') != 'clone')
        for i, (lb, (name, stt)) in enumerate(zip(self.e_steps, v['steps'])):
            mark, circ, bg, fg, word = chip[stt]
            cur = i == v['current']
            num = mark or str(i + 1)
            text = (f'<span style="background:{circ}; color:#ffffff; font-weight:bold;">&nbsp;{num}&nbsp;</span>&nbsp;&nbsp;'
                    f'<span style="font-weight:bold; color:{BLUE if cur else (INK if stt in ("pass", "fail", "skip") else MUTED)};">{name}</span>'
                    + (f'&nbsp;&nbsp;<span style="color:{fg};">{word}</span>' if word else ''))
            if lb.text() != text:
                lb.setText(text)
            self._style(lb, f'font-size:12pt; padding:6px 10px; border-radius:8px; background:{"#e8efff" if cur else "transparent"};')
        for w, t in ((self.e_kicker, v['kicker']), (self.e_title, v['title']), (self.e_say, v['say']), (self.e_detail, v['detail']), (self.e_hint, v['hint'])):
            if w.text() != t:
                w.setText(t)
        self.e_detail.setVisible(bool(v['detail']))
        if self.e_warn.text() != v.get('warn', ''):
            self.e_warn.setText(v.get('warn', ''))
        self.e_warn.setVisible(bool(v.get('warn')))
        cards = core.feeder_cards_html(v.get('feeders') or [])
        if self.e_feeders.text() != cards:
            self.e_feeders.setText(cards)
        self.e_feeders_box.setVisible(bool(cards))
        n = len(v.get('feeders') or [])
        want = min(380, 64 + 24 * (n if n <= 8 else -(-n // 3)))      # 줄 수만큼 자리를 준다 (feeder_cards_html과 같은 배치)
        self.e_feeders_box.setMinimumHeight(min(150, want))
        self.e_feeders_box.setMaximumHeight(want)
        self.e_hint.setVisible(bool(v['hint']))
        styles = {'pass': f'background:{GREEN}; color:#ffffff;', 'fail': f'background:{RED}; color:#ffffff;',
                  'now': f'background:#ffffff; color:{BLUE}; border:3px solid {BLUE};', 'todo': 'background:#eef1f5; color:#9aa5b5;'}
        for i, t in enumerate(self.e_tiles):
            if i < len(v['tiles']):
                big, sub, state, kind = v['tiles'][i]
                txt = f'<div style="font-size:40pt; font-weight:900;">{big}</div><div style="font-size:14pt; font-weight:bold;">{sub}</div><div style="font-size:15pt; font-weight:900;">{state}</div>'
                if t.text() != txt:
                    t.setText(txt)
                self._style(t, 'border-radius:14px; ' + styles[kind])
                t.setVisible(True)
            else:
                t.setVisible(False)
        self.e_action.setVisible(bool(v['action']))
        self.e_action.setText(v['action'] or '')
        self.e_action.setEnabled(bool(v['action_on']))
        self.e_alt.setVisible(bool(v.get('alt')))
        self.e_alt.setText(v.get('alt') or '')
        self.e_alt.setEnabled(not self.busy_svc and not self.next_flow)
        fast = v.get('fasting')
        for b in (self.e_fast_on, self.e_fast_off):
            b.setVisible(fast is not None)
            b.setEnabled(bool(fast) and not self.can_starting and not (self.can or {}).get('running'))
        idle = not self.next_flow and not self.busy_svc      # 복구나 저장 중에 단계를 바꾸면 결과가 두 번 저장된다
        self.e_prev.setEnabled(v['prev_on'] and idle)
        self.e_next.setEnabled(v['next_on'])
        self.e_next.setVisible(False)
        self.e_fail.setVisible(v['fail_on'])
        self.e_retry.setEnabled(v['current'] >= 2 and idle)
        self.e_fail.setEnabled(idle)
        self.e_restart.setEnabled(idle)
        self.e_first.setEnabled(idle and bool(self.ssh))
        inf = v['info']
        skey = self._seq_key()
        seq = self.easy.seq or core.seq_next(key=skey)
        head = f'순번 <b style="font-size:14pt; color:#17263c;">#{seq}</b> &nbsp;·&nbsp; 오늘 저장 <b>{core.seq_next(key=skey) - 1}</b>대<br>'
        if self.easy.feed_only():
            info = head + (f'검사 <b>{easy_flow.PRODUCTS[self.easy.product]["name"]}</b> &nbsp;·&nbsp; CAN <b>{v["bus"]}</b><br>'
                           f'검사용 Pi <b>{inf.get("host") or "—"}</b>')
        else:
            info = head + (f'장비 <b>{inf.get("host") or "—"}</b> &nbsp;·&nbsp; CAN ID <b>{inf.get("canid", "—")}</b><br>'
                           f'보드 FW <b>{inf.get("fw") or "—"}</b> &nbsp;·&nbsp; PCB <b>{inf.get("pcb", "—")}</b>')
        self.e_info.setTextFormat(Qt.TextFormat.RichText)
        if self.e_info.text() != info:
            self.e_info.setText(info)
        cc = {'PASS': ('#dff5e7', '#13803f'), 'FAIL': ('#fde2e2', '#c62828'), 'WAIT': ('#fff1d6', '#a66a00'), 'INFO': ('#eef1f5', '#4a5566'), 'SKIP': ('#eef1f5', '#6b7686')}
        word = {'WAIT': '검사 중', 'INFO': '참고', 'SKIP': '건너뜀'}
        rows = ''.join(f'<tr bgcolor="{"#f7f9fc" if i % 2 else "#ffffff"}"><td style="padding:4px 6px;"><b>{n}</b></td><td style="padding:4px 6px; color:#3d4a5e;">{val}</td>'
                       f'<td align="right" style="padding:4px 6px;"><span style="background:{cc[stt][0]}; color:{cc[stt][1]}; font-weight:bold;">&nbsp;{word.get(stt, stt)}&nbsp;</span></td></tr>'
                       for i, (n, val, stt) in enumerate(v['items']))
        html = f'<table width="100%" cellspacing="0" style="font-size:11pt;">{rows}</table>' if rows else '<span style="color:#6b7686;">검사를 진행하면 여기에 결과가 쌓입니다.</span>'
        if self.e_items.text() != html:
            self.e_items.setText(html)
        p_, f_ = v['counts']
        ov = v['overall']
        total = {'PASS': f'✓ 합격 (정상 {p_})', 'FAIL': f'✗ 불합격 (불량 {f_}, 정상 {p_})', 'RUN': f'검사 중 (정상 {p_}, 불량 {f_})'}[ov]
        if self.e_total.text() != total:
            self.e_total.setText(total)
        bg, fg = {'PASS': ('#dff5e7', '#13803f'), 'FAIL': ('#fde2e2', '#c62828'), 'RUN': ('#e8efff', '#2563eb')}[ov]
        self._style(self.e_total, f'font-size:17pt; font-weight:900; border-radius:10px; padding:14px; background:{bg}; color:{fg};')
        self.e_save.setEnabled(bool(v['items']) and v['current'] == len(v['steps']) - 1)   # only on 결과 확인

    # ---------------------------------------------------------------- self-update (company GitHub Releases)
    def _upd_button(self):
        st, info = self.upd['state'], self.upd['info']
        dev = self.stack.currentIndex() != 0
        if st in ('found', 'downloading') and info:
            self.b_update.setText(f'⬆ 새 버전 {info["version"]}' if st == 'found' else f'⬇ 받는 중 {self.upd["pct"]}%')
            self._set_prop(self.b_update, 'kind', 'amber')
            self.b_update.setVisible(True)
        else:
            self.b_update.setText('업데이트 확인')
            self._set_prop(self.b_update, 'kind', '')
            self.b_update.setVisible(dev)             # 검사 모드: only shown when there is something to install
        self.b_update.setEnabled(st not in ('checking', 'downloading'))

    def check_update(self, auto=False):
        if self.upd['state'] in ('checking', 'downloading', 'restarting'):
            return
        cfg = updater.load_config(core.load_settings())
        self.upd['cfg'] = cfg
        if not cfg['full']:
            if not auto:
                self.update_settings()
            return
        self.upd['state'] = 'checking'
        self._upd_button()

        def done(info, err):
            if err:
                self.upd.update(state='error', err=str(err))
                self.note(f'업데이트 확인 실패: {err}')
                if not auto:
                    QMessageBox.warning(self, core.APP_NAME, f'업데이트를 확인하지 못했습니다.\n\n{err}')
            elif updater.is_newer(info['version'], core.APP_VERSION):
                self.upd.update(state='found', info=info)
                self.note(f'새 버전 {info["version"]}이 있습니다 (지금 {core.APP_VERSION})')
                if not auto or self._update_blocked() is None:
                    self._upd_button()
                    self.update_click()
            else:
                self.upd.update(state='none', info=info)
                self.note(f'최신 버전입니다 ({core.APP_VERSION}, GitHub {info["version"]})')
                if not auto:
                    QMessageBox.information(self, core.APP_NAME, f'최신 버전을 쓰고 있습니다 ({core.APP_VERSION}).')
            self._upd_button()
        self.background(updater.check_latest, cfg, done=done)

    def _update_blocked(self):
        """Reason why the program must not restart now, or None."""
        if (self.svc or {}).get('session'):
            return '검사 중입니다.\n[운영 복구]를 하거나 마지막 화면의 버튼으로 검사를 끝낸 뒤 업데이트하세요.'
        if self.busy_svc or self.next_flow or self.connecting or getattr(self, 'searching', False):
            return '연결, 설치, 복구 중 하나가 진행 중입니다.\n끝난 뒤 다시 누르세요.'
        if self.clone.get('running'):
            return 'SD 복제 중입니다.\n복제가 끝난 뒤 다시 누르세요.'
        if self._motor_busy():
            return '모터가 돌고 있습니다.\n[STOP]으로 멈춘 뒤 다시 누르세요.'
        return None

    def update_click(self):
        st = self.upd['state']
        if st in ('checking', 'downloading', 'restarting'):
            return
        if st not in ('found',):
            self.check_update(auto=False)
            return
        info, cfg = self.upd['info'], self.upd['cfg']
        why = self._update_blocked()
        if why:
            QMessageBox.warning(self, core.APP_NAME, '지금은 업데이트할 수 없습니다.\n\n' + why)
            return
        exe = updater.exe_path()
        if exe is None:
            QMessageBox.information(self, core.APP_NAME, f'새 버전 {info["version"]}이 있습니다.\n지금은 소스(RUN.cmd)로 실행 중이라 자동으로 바꾸지 않습니다.\n새 소스를 직접 받으세요.')
            return
        notes = info.get('notes') or ''
        if not self.ask(f'새 버전 {info["version"]}이 있습니다 (지금 {core.APP_VERSION}).\n\n'
                        + (f'변경 내용:\n{notes[:600]}\n\n' if notes else '')
                        + '지금 설치할까요? 약 1분 뒤 프로그램이 다시 켜집니다.'):
            return
        dest = exe.parent / updater.UPDATE_NAME
        self.upd.update(state='downloading', pct=0)
        self._upd_button()

        def prog(p):
            self.upd['pct'] = p

        def done(path, err):
            if err:
                self.upd.update(state='found', err=str(err))
                self._upd_button()
                self.note(f'업데이트 실패: {err}')
                QMessageBox.warning(self, core.APP_NAME, f'업데이트하지 못했습니다. 지금 버전은 그대로 쓸 수 있습니다.\n\n{err}')
                return
            why = self._update_blocked()
            if why:                                       # something started while downloading: keep the file, try again later
                self.upd['state'] = 'found'
                self._upd_button()
                QMessageBox.warning(self, core.APP_NAME, '새 버전을 받았지만 지금은 설치할 수 없습니다.\n\n' + why)
                return
            try:
                updater.start_finish(path, exe)
            except OSError as e:
                self.upd['state'] = 'found'
                self._upd_button()
                QMessageBox.warning(self, core.APP_NAME, f'새 버전을 실행하지 못했습니다.\n\n{e}')
                return
            self.note(f'새 버전 {info["version"]}을 설치하고 프로그램을 다시 켭니다')
            self.upd['state'] = 'restarting'
            self._exit_later()
            self.close()
        self.background(updater.download, info, cfg, dest, prog, done=done)

    def _exit_later(self, after=10):
        """The new exe waits for this process to end: make sure it does, even if a thread hangs."""
        import os
        t = threading.Timer(after, os._exit, (0,))
        t.daemon = True
        t.start()

    def update_settings(self):
        if self.upd['state'] in ('checking', 'downloading', 'restarting'):
            return
        cfg = updater.load_config(core.load_settings())
        repo, ok = QInputDialog.getText(self, core.APP_NAME, '업데이트를 받을 GitHub 저장소를 넣으세요.\n예: owner/repo'
                                        + (f'\n지금: {cfg["repo"]} ({cfg["source"]})' if cfg['repo'] else ''), QLineEdit.EchoMode.Normal, cfg['repo'])
        if not ok:
            return
        if repo.strip() and not updater.parse_repo(repo)[1]:
            QMessageBox.warning(self, core.APP_NAME, '저장소 주소가 올바르지 않습니다.\n예: owner/repo 또는 https://주소/owner/repo')
            return
        tok, ok = QInputDialog.getText(self, core.APP_NAME, '읽기 전용 토큰을 넣으세요.\n공개 저장소이거나 바꾸지 않으려면 비워 두고 [확인]을 누르세요.', QLineEdit.EchoMode.Password)
        if not ok:
            return
        kw = dict(update_repo=repo.strip())
        if tok.strip():
            kw['update_token'] = tok.strip()
        core.save_settings(**kw)
        self.note('업데이트 설정 저장: ' + (repo.strip() or '(없음)'))
        if repo.strip():
            self.check_update(auto=False)

    def show_log(self):
        self.log_win.show()
        self.log_win.raise_()
        self.log_win.activateWindow()

    def choose(self, text, options):
        """Small choice dialog -> index of the chosen option or None."""
        box = QMessageBox(self)
        box.setWindowTitle(core.APP_NAME)
        box.setText(text)
        btns = [box.addButton(o, QMessageBox.ButtonRole.AcceptRole) for o in options]
        cancel = box.addButton('취소', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)          # Enter must not send a command
        box.exec()
        c = box.clickedButton()
        return btns.index(c) if c in btns else None

    # ------------------------------------------------------------------ IP search
    def search_pi(self, auto=False):
        if self.busy_svc or getattr(self, 'searching', False):
            return
        self.searching = True
        self.b_search.setEnabled(False)

        def done(res, err):
            self.searching = False
            self.b_search.setEnabled(True)
            if auto:
                self.next_flow = None
            if err:
                self.note(f'IP 검색 오류: {err}')
                self.conn_text.setText('Pi를 찾지 못함')
                QMessageBox.warning(self, core.APP_NAME, f'Pi를 찾는 중 오류가 났습니다. 다시 눌러 주세요.\n\n담당자용 원문: {err}')
                return
            pis = [d for d in (res or []) if d.get('pi')]
            if auto and len(pis) == 1:            # production line: exactly one Pi found -> connect right away
                self.ip.setText(pis[0]['host'])
                self.note(f'다음 장비: {pis[0]["host"]} 자동 연결')
                self.next_flow = 'connect' if self.connect_pi() else None
                return
            if not res:
                self.conn_text.setText('Pi를 찾지 못함')
                QMessageBox.information(self, core.APP_NAME, 'Pi를 찾지 못했습니다.\n\n'
                                        '1. Pi 전원과 LAN 선을 확인하세요.\n'
                                        '2. 전원을 켠 지 1~2분 지난 뒤 다시 찾으세요.\n'
                                        '3. 계속 안 되면 담당자를 부르세요.\n\n'
                                        '담당자: PC와 Pi를 LAN 선으로 직접 연결했으면 선을 뺐다 꽂고 1분 안에 다시 찾으세요. PC 랜카드는 IPv6를 켜고 "자동으로 IP 받기"로 두세요. Pi의 IP는 Pi에서 hostname -I 로 볼 수 있습니다.')
                return
            items = [core.describe_candidate(d) for d in res]
            item, ok = QInputDialog.getItem(self, core.APP_NAME, f'장비 {len(res)}대를 찾았습니다. 연결할 장비를 고르세요.', items, 0, False)
            if ok and item:
                self.ip.setText(res[items.index(item)]['host'])
                self.next_flow = 'connect' if self.connect_pi() and auto else None
        self.busy_since = time.monotonic()
        self.background(core.discover, lambda pct, msg: self.post('conn', f'IP 검색 {pct}% · {msg}'), done=done)

    def post(self, kind, *payload):
        self.q.put((kind, payload))

    def background(self, fn, *args, done=None):
        def run():
            try:
                res = fn(*args)
                if done:
                    self.post('call', done, res, None)
            except Exception as e:
                if done:
                    self.post('call', done, None, e)
                else:
                    self.post('note', f'오류: {e}')
        threading.Thread(target=run, daemon=True).start()

    def ask_trust(self, host, kind, new_fp, old_fp):
        """Called from a worker thread: ask in the UI thread and wait for the answer."""
        with self.trust_lock:
            ev = threading.Event()
            box = {}
            self.post('trust', host, kind, new_fp, old_fp, ev, box)
            ev.wait()
            return box.get('ok', False)

    def ask(self, text, warn=False):
        fn = QMessageBox.warning if warn else QMessageBox.question
        r = fn(self, core.APP_NAME, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        return r == QMessageBox.StandardButton.Yes

    def live(self, need_stm=True):
        """Bench server answering (and, unless need_stm=False, the STM32 behind it). DEEPFEED tabs only need the CAN side."""
        fresh = self.bench is not None and self.state is not None and time.monotonic() - self.state_t < 2.0
        return fresh and (not need_stm or (bool(self.state.get('ok')) and float(self.state.get('age') or 0) < 3))    # 3초 넘게 안 바뀐 값은 실시간이 아니다

    def _style(self, w, css):
        if self._styles.get(id(w)) != css:      # avoid re-applying identical style sheets 5x per second
            self._styles[id(w)] = css
            w.setStyleSheet(css)

    def _set_prop(self, w, name, value):
        if w.property(name) != value:
            w.setProperty(name, value)
            w.style().unpolish(w)
            w.style().polish(w)

    # ------------------------------------------------------------------ service actions
    def _host(self):
        try:
            return core.check_ip(self.ip.text())
        except ValueError:
            QMessageBox.critical(self, core.APP_NAME, 'IP 주소가 올바르지 않습니다.\n예: 192.168.0.82')
            return None

    def connect_pi(self):
        if self.busy_svc:
            return
        host = self._host()
        if not host:
            return
        if self.run_id or self._motor_busy() or self.easy.motor_active():     # 묻기 전에 먼저 멈춘다
            self.motor_stop()
            self.easy.abort('중단됨 (다시 연결)')
        other = bool(self.ssh and self.ssh.host != host)
        if other:                              # 다른 장비로 바꾸면 잃는 것을 먼저 알린다
            lose = (['지금 장비의 운영 프로그램이 멈춘 채로 남습니다. 먼저 [운영 복구]를 하세요.'] if self.svc.get('session') else []) + \
                   (['저장하지 않은 지금 결과는 지워집니다.'] if self.easy.items and not self.easy.saved_path else [])
            if lose and not self.ask('다른 장비에 연결합니다.\n\n' + '\n'.join('· ' + x for x in lose) + '\n\n그래도 연결할까요?', warn=True):
                return
            self.easy.reset()
            self.clone = {}
            self.clone_easy = self.clone_lost = False
        core.save_settings(ip=host)
        self.can = None
        self.can_err = ''
        old = self.ssh
        if old:
            old.close()
        self.ssh = core.Ssh(host, self.ask_trust)
        if old and not other:                  # 키를 거절하는 Pi: 같은 장비에 다시 연결할 때 재설치를 시키지 않는다
            self.ssh.password = old.password
        self.bench = None
        self.bench_err = ''
        self.state = None
        self.svc = {}
        self.svc_error = ''
        self.install_err = ''
        self.conn_text.setText(f'{host} 연결 중…')
        self.connecting = True
        self.busy_since = time.monotonic()
        self.svc_q.put('status')
        return True

    def install(self, auto=False):
        if self.busy_svc:
            return
        if self.stack.currentIndex() == 0 and self.ssh:
            host = self.ssh.host      # inspection mode: the Pi found by [장비 찾기 · 연결] (the IP box is hidden there)
        else:
            host = self._host()
        if not host:
            return
        if self.svc.get('session'):
            QMessageBox.warning(self, core.APP_NAME, '검사 중에는 설치할 수 없습니다.\n먼저 [운영 복구]를 누르세요.')
            return
        if auto and self.saved_pw:
            pw = self.saved_pw
        else:
            pw, ok = QInputDialog.getText(self, core.APP_NAME,
                                          f'Pi({host})에 검사 프로그램을 설치합니다.\n\n'
                                          'Pi 비밀번호(사용자 pi)를 입력하세요.',
                                          QLineEdit.EchoMode.Password)
            if not ok or not pw:
                return
            if not self.saved_pw and self.ask('이 비밀번호를 기억할까요?\n\n프로그램을 끌 때까지만 기억하고, 파일에는 저장하지 않습니다.'):
                self.saved_pw = pw
        core.save_settings(ip=host)
        if not self.ssh or self.ssh.host != host:
            if self.ssh:
                self.ssh.close()
            self.ssh = core.Ssh(host, self.ask_trust)
        self._svc_put(('install', pw))

    def chosen_board(self):
        t = self.board.currentText()
        return t if t in core.BOARDS else None

    def enter(self):
        b = self.chosen_board()
        det = self.svc.get('detected_board')
        if b is None and not det:
            QMessageBox.warning(self, core.APP_NAME, '보드 버전을 알아내지 못했습니다.\n담당자를 부르세요.\n\n담당자: 개발자 모드 위쪽 [보드]에서 1.3 또는 1.8을 고르세요.')
            return
        if b and det and b != det and not self.ask(f'고른 보드는 {b}인데 Pi 설정은 {det}입니다.\n잘못 고르면 통신이 안 되거나 모터가 잠깁니다.\n\n{b}(으)로 진행할까요?', warn=True):
            return
        if not self.safety_ok:
            if not self.ask('운영 프로그램을 멈추고 검사를 시작합니다. 돌던 모터는 자동으로 멈춥니다.\n\n'
                            '시작하기 전에 확인하세요.\n· 모터 주변에 손이나 물건이 없습니다.\n· 모터 전원을 바로 끌 수 있습니다.\n\n시작할까요?', warn=True):
                return
            self.safety_ok = True
        self._svc_put('enter' if b is None else 'enter-' + b)

    def restore(self):
        if self.clone.get('running'):
            QMessageBox.warning(self, core.APP_NAME, 'SD 복제 중입니다.\n복제가 끝난 뒤 [운영 복구]를 누르세요.')
            return
        if self._motor_busy():
            QMessageBox.warning(self, core.APP_NAME, '모터가 돌고 있습니다.\n[STOP]으로 멈춘 뒤 [운영 복구]를 누르세요.')
            return
        if self._can_running():
            QMessageBox.warning(self, core.APP_NAME, 'CAN 작업 중입니다.\n[중지]를 누른 뒤 [운영 복구]를 누르세요.')
            return
        self._svc_put('restore')

    def _svc_worker(self):
        next_poll = 0.0
        while self.alive:
            try:
                item = self.svc_q.get(timeout=.25)
            except queue.Empty:
                item = 'status' if self.ssh and self.busy_svc is None and time.monotonic() >= next_poll and not self.svc_error.startswith('!') else None
            ssh = self.ssh
            if not item:
                continue
            action, arg = (item if isinstance(item, tuple) else (item, None))
            if not ssh:                     # 보내기 전에 연결이 끊김: 버튼을 다시 켠다
                if action != 'status' and not action.startswith('clone-'):
                    self.busy_svc = None
                continue
            if action.startswith('clone-'):          # SD clone: short calls, the copy itself runs on the Pi
                try:
                    self.post('clone', ssh, action, ssh.service(action), None)
                except Exception as e:
                    self.post('clone', ssh, action, None, e)
                continue
            base = action.split('-')[0]
            if base != 'status':
                self.busy_svc = base
            try:
                if action == 'install':
                    res = ssh.install(arg, lambda pct, msg: self.post('conn', f'설치 {pct}% · {msg}'))
                else:
                    if base != 'status':
                        self.post('note', {'enter': f'검사 시작 중… (보드 {"자동 감지" if action == "enter" else action[6:]})', 'restore': '운영 복구 중…'}[base])
                    res = ssh.service(action)
                bench = self.bench
                if res.get('token') and (bench is None or bench.token != res['token'] or not self.live(need_stm=False)):
                    res['bench_host'] = core.find_bench_host(ssh.host, ssh.peer, res.get('ipv4'))
                self.post('svc', ssh, base, res, None)
            except Exception as e:
                self.post('svc', ssh, base, None, e)
            finally:
                if base != 'status':         # 상태 확인이 끝났다고 그사이 누른 작업 표시를 지우면 안 된다
                    self.busy_svc = None
                next_poll = time.monotonic() + SVC_POLL_S

    def _on_svc(self, ssh, action, res, err):
        if ssh is not self.ssh:
            return
        self.connecting = False
        names = {'install': '설치', 'enter': '검사 시작', 'restore': '운영 복구'}
        if err is not None:
            fatal = isinstance(err, core.UserCancelled) or '서비스 키' in str(err) or '설치' in str(err) or '비밀번호' in str(err)
            before = self.svc_error
            self.svc_fails = self.svc_fails + 1 if action == 'status' else 0
            self.svc_error = ('!' if fatal else '') + str(err)
            self.conn_text.setText('설치 필요' if '설치' in str(err) else '연결 실패')
            if action != 'status' or str(err) != self.last_err:
                self.note(f'{action}: {err}')
            self.last_err = str(err)
            if action != 'status' or self.next_flow == 'connect':
                self.next_flow = None          # 실패하면 자동 진행을 끝내고 버튼을 돌려준다
            if action == 'install':
                self.install_err = str(err)
                if '비밀번호' in str(err):
                    self.saved_pw = ''     # a wrong remembered password must not be reused: the next press asks again
            if action in names:
                QMessageBox.critical(self, core.APP_NAME, f'{names[action]} 실패\n\n{core.error_detail(err)}'
                                     + ('\n\n비밀번호를 확인하고 [설치 / 업데이트]를 다시 누르세요.' if action == 'install' and '비밀번호' in str(err) else ''))
            elif action == 'status' and self.svc and not self.install_err and (fatal and not before.startswith('!') or self.svc_fails == 2 and not self.svc.get('session') and self.easy.idx > 0):
                self._link_lost('Pi와 연결이 끊겼거나 다른 Pi로 바뀌었습니다.', bool(self.svc.get('session')))      # 검사 중(session)의 잠깐 끊김은 다시 붙기를 기다린다
            return
        before, self.svc_error, self.svc_fails = self.svc_error, '', 0
        if action == 'install':
            self.install_err = self.bench_err = ''
        old, self.svc = self.svc, res or {}
        if not self.svc.get('ok') and 'session' not in self.svc:      # 상태를 못 읽었을 뿐 검사가 끝난 것은 아니다: STOP과 [운영 복구]를 남긴다
            self.svc.update({k: old[k] for k in ('session', 'board', 'detected_board') if k in old})
        if action == 'status' and before and old.get('session') and self.svc.get('ok') and not self.svc.get('session'):
            if self._link_lost('Pi가 다시 켜졌거나 다른 Pi로 바뀌었습니다.', True):
                return
        rev = self.svc.get('service_revision')
        self.conn_text.setText(f'{ssh.host} 연결됨' + ('' if rev == core.REVISION else '  ·  상태 확인 필요' if self._pi_error() else '  ·  업데이트 필요'))
        if not self.svc.get('ok'):
            if action != 'status' or self.svc.get('error') != self.last_err:
                self.note(f'{action}: {self.svc.get("error")}')
            self.last_err = str(self.svc.get('error'))
            if action == 'restore' or self.next_flow == 'connect':
                self.next_flow = None          # refused by the Pi: give the buttons back
            if action in ('enter', 'restore'):
                QMessageBox.critical(self, core.APP_NAME, f'{names[action]} 실패\n\n{core.error_detail(self.svc.get("error"))}')
        else:
            self.last_err = ''
            if action == 'enter':
                self.note('검사 시작 완료')
                if self.svc.get('auto_stopped'):
                    self.note('운영 중 돌던 모터를 자동으로 멈췄습니다')
                self.graph.clear()
            elif action == 'restore':
                self.note('운영 복구 완료')
            elif action == 'install':
                self.note('설치 완료')
                if self.svc.get('key_note'):
                    self.note('Pi가 서비스 키를 거절해 비밀번호로 연결했습니다. 프로그램을 다시 켜면 [설치 / 업데이트]를 한 번 더 눌러야 합니다. 이유: ' + self.svc['key_note'])
        token = self.svc.get('token')
        if token and 'bench_host' in self.svc:
            host = self.svc['bench_host']
            if host is None:
                if not self.bench_err:
                    self.bench_err = 'PC에서 Pi의 검사 서버에 연결하지 못했습니다.\n[운영 복구]를 누른 뒤 [설치 / 업데이트]를 누르세요'
                    self.note(self.bench_err.replace('\n', ' '))
                return
            self.bench_err = ''
            if self.bench is None or self.bench.token != token or self.bench.host != host:
                self.bench = core.Bench(host, token)
        elif not token and self.bench is not None and not self.svc.get('session'):
            self.bench = None
            self.state = None
            self.can = None

    # ------------------------------------------------------------------ live polling
    def _poll_worker(self):
        while self.alive:
            bench = self.bench
            if bench is None:
                time.sleep(.2)
                continue
            t0 = time.monotonic()
            try:
                self.post('state', bench, bench.state(), None)
            except Exception as e:
                self.post('state', bench, None, e)
            if (self.can or {}).get('running') or time.monotonic() < self.can_watch_until or time.monotonic() - self.can_t > 1.0:
                t_fetch = time.monotonic()
                try:
                    self.post('can', bench, bench.can_state(), None, t_fetch)
                except Exception as e:
                    self.post('can', bench, None, e, t_fetch)
            time.sleep(max(.02, STATE_POLL_S - (time.monotonic() - t0)))

    def _heartbeat(self, bench, rid):
        while self.alive and self.run_id == rid:
            if time.monotonic() - self.ui_tick > 1.0:
                break                 # window frozen / not refreshing: let the Pi lease (2 s) stop the motor
            try:
                bench.motor('heartbeat', rid)
            except core.BenchError as e:
                if 'lease' in str(e).lower():
                    break             # run finished on the Pi side
            time.sleep(HEARTBEAT_S)
        if self.run_id == rid:
            self.run_id = None

    # ------------------------------------------------------------------ motor
    def pick(self, d):
        if self.state and self.state.get('motor', {}).get('busy'):
            return
        self.direction = d

    def motor_start(self):
        if not self.live() or not self.direction:
            return
        rid = uuid.uuid4().hex
        self.run_id = rid
        self.start_err = ''
        bench = self.bench
        direction = self.direction
        action = 'start_cw' if direction == 'cw' else 'start_ccw'

        def go():
            bench.motor(action, rid)
            if self.run_id != rid:    # STOP was pressed while START was in flight
                bench.motor('stop')
                raise core.BenchError('START 직후 STOP을 눌러 멈췄습니다')
            threading.Thread(target=self._heartbeat, args=(bench, rid), daemon=True).start()
            return action

        def done(res, err):
            if err:
                self.run_id = None
                self.start_err = str(err)
                self.note(f'START 실패: {err}')
        self.background(go, done=done)

    def esc_stop(self):
        """Esc: stop the motor, and in easy mode also end the motor test (no automatic next direction)."""
        self.motor_stop()
        self.easy.abort('중단됨 (Esc)')
        self.easy.pending_actions = [a for a in self.easy.pending_actions if a != 'motor_stop']

    def motor_stop(self):
        bench = self.bench
        turning = bool(self.run_id) or self._motor_busy()
        self.run_id = None
        if bench is None:
            return

        def failed(res, err):
            if not err:
                return
            self.note(f'STOP 요청 실패: {err}. 모터 전원을 직접 끌 준비를 하세요')
            if turning:                      # 로그만으로는 못 본다: 돌고 있었으면 바로 알린다
                QMessageBox.critical(self, core.APP_NAME, '⚠ 정지 명령을 보내지 못했습니다.\n\n모터가 돌고 있으면 모터 전원을 직접 끄세요.\n(Pi는 통신이 끊기면 약 2초 뒤 스스로 모터를 멈춥니다)')

        def go():
            last = None
            for _ in range(3):     # STOP is retried; the Pi also stops when the heartbeat lease expires
                try:
                    return bench.motor('stop')
                except Exception as e:
                    last = e
                    time.sleep(.15)
            raise last
        self.background(go, done=failed)

    def motor_cmd(self, action):
        if not self.live():
            return
        bench = self.bench
        self.background(lambda: bench.motor(action), done=lambda res, err: self.note(f'{action}: {err or "요청"}'))

    # ------------------------------------------------------------------ CAN
    def _apply_preset(self):
        p = core.CAN_PRESETS.get(self.preset.currentText())
        self.baud.setEnabled(not p)
        self.sample.setEnabled(not p)
        if p:
            self.baud.setCurrentText(str(p[0]))
            self.sample.setCurrentText(str(p[1]))

    def _clear_table(self):
        self.table.setRowCount(0)
        self.fail_table.setRowCount(0)
        self.tree_rows = 0
        self.table_index = {}
        self.responded = []
        self.ok_title.setText('응답 0')
        self.fail_title.setText('실패 0')

    def can_start(self, mode, id_range=None, bus=None):
        if not self.live(need_stm=bus is None):
            self.can_err = '검사 서버나 보드(STM32)가 응답하지 않습니다.'
            return
        start, end = id_range or (self.id_start.text(), self.id_end.text())
        baud, sample = bus or (self.baud.currentText(), self.sample.currentText())
        timeout, repeat, duration = ('100', '1', '10') if bus else (self.timeout.text(), self.repeat.text(), self.duration.text())   # 검사 모드는 개발자 칸 값에 흔들리지 않는다
        params = dict(mode=mode, baud=baud, sample=sample, start=str(start), end=str(end),
                      timeout=timeout, repeat=repeat, duration=duration, extra='')
        if mode == 'loopback':
            params.update(start='', end='')
        bench = self.bench
        self._clear_table()
        self.can_tabs.setCurrentIndex(1 if mode in ('listen', 'loopback') else 0)
        if mode in ('listen', 'loopback'):
            self.bus_job = dict(mode=mode, seen=0, missing=0, done=False)
            self.bus_log.appendPlainText(time.strftime('%H:%M:%S ') + (f'수신 관찰 시작 ({self.duration.text()}초, ID {self.id_start.text()}-{self.id_end.text()})…' if mode == 'listen' else '루프백 시험…'))
        self.can_starting = True
        self.can_err = ''
        self.can = dict(running=True, rows=[])
        self.background(lambda: bench.can_start(params), done=lambda res, err: self._can_started(err, f'CAN {mode}'))

    # ------------------------------------------------------------------ (i) explanations
    def _board_now(self):
        s = self.svc or {}
        return s.get('board') if s.get('session') else (self.chosen_board() or s.get('detected_board'))

    def _prot_tip(self, board=None):
        board = board or self._board_now()
        if board == '1.3':
            return ('자동 정지 조건 (V1.3)\n· 위치 센서 감지\n· OCD(전류 감지) 신호 변화\n· 화면이 멈추거나 통신이 2초 끊김\n'
                    '· 과전류는 STM32가 처리\n\n비상시에는 모터 전원을 직접 끄세요.')
        return ('자동 정지 조건 (V1.8)\n· 과전류: 1250 mA 이상이 0.25초 이어짐 (시작 후 1초 제외)\n· 회전 신호(FG)가 1.5초 동안 없음 (모터 걸림)\n'
                '· 위치 센서(원점, 시작, 끝) 감지\n· STM32 보호 동작 (C31 과전류, C32 FG)\n· 화면이 멈추거나 통신이 2초 끊김\n\n비상시에는 모터 전원을 직접 끄세요.')

    # ------------------------------------------------------------------ SD clone
    def clone_click(self):
        if not self.ssh or not self.svc:
            QMessageBox.warning(self, core.APP_NAME, '먼저 Pi에 [연결]하세요.')
            return
        if self.clone.get('running'):
            if self.ask('SD 복제를 중지할까요?\n\n중지하면 새 카드는 쓸 수 없습니다. 처음부터 다시 복제해야 합니다.', warn=True):
                self.svc_q.put('clone-cancel')
            return
        if self.svc.get('service_revision') != core.REVISION:
            QMessageBox.warning(self, core.APP_NAME, 'Pi 검사 프로그램이 예전 버전입니다.\n먼저 [Pi 설치 / 업데이트]를 누르세요.')
            return
        if not self.svc.get('session'):
            QMessageBox.warning(self, core.APP_NAME, '먼저 [검사 시작]을 누르세요.\n운영 프로그램을 멈춘 상태에서만 복제할 수 있습니다.')
            return
        self.note('SD 복제: USB 리더 확인…')
        self.clone_easy = False
        self.svc_q.put('clone-scan')

    def _on_clone(self, ssh, action, res, err):
        if ssh is not self.ssh:
            return
        if err is not None or not (res or {}).get('ok'):
            msg = str(err) if err is not None else str((res or {}).get('error'))
            self.note(f'SD 복제 ({action}): {msg}')
            text = core.ko_error(msg)
            if action == 'clone-status':
                self.clone_lost = True
            elif self.clone_easy and action != 'clone-cancel':
                self.easy.clone_stopped(text)
                self.clone_lost = action.startswith('clone-start')     # the copy may have started anyway: _clone_tick asks until the Pi answers
            else:
                QMessageBox.critical(self, core.APP_NAME, f'SD 복제를 하지 못했습니다.\n\n{core.error_detail(msg)}')
            return
        was = self.clone
        self.clone = res.get('clone') or {}
        self.clone_lost = False
        if action == 'clone-scan' and not self.clone.get('running'):
            (self._clone_pick_easy if self.clone_easy else self._clone_pick)(res)
        elif action.startswith('clone-start'):
            if self.clone_easy:
                self.easy.clone_started()
            self.note(f'SD 복제 시작: /dev/{self.clone.get("dev")}')
        if was.get('running') and not self.clone.get('running'):
            if self.stack.currentIndex() == 0 and self.easy.key() == 'clone':
                self.note(f'SD 복제 {self.clone.get("phase", "")} {self.clone.get("error", "")}'.strip())     # the tab shows it
            else:
                self._clone_finished()

    def _clone_pick_easy(self, res):
        """검사 모드: no list, no typing. Only goes on when exactly one USB card is plugged in, after one confirmation."""
        if not self.easy.clone_waiting():          # the operator left the step meanwhile
            return
        gb = lambda b: f'{b / 1e9:.1f} GB'
        cards = [t for t in res['targets'] if t['size']]          # empty slots of a multi-slot reader report 0 bytes
        if len(cards) != 1:
            self.easy.clone_stopped('새 카드를 찾지 못했습니다. USB 리더를 다시 꽂고 [복제 시작]을 누르세요.' if not cards else
                                    f'USB 카드가 {len(cards)}장 꽂혀 있습니다. 새 카드 1장만 남기고 [복제 시작]을 누르세요.')
            return
        t = cards[0]
        if not t['fits']:
            self.easy.clone_stopped('이 카드는 사용 중이라 쓸 수 없습니다. 다른 카드를 꽂으세요.' if t.get('in_use') else
                                    f'새 카드 용량이 작습니다 ({gb(t["size"])}). {gb(res["source"]["need"])} 이상인 카드를 꽂으세요.')
            return
        pi_os = {'vfat', 'ext4'} <= {p['fstype'] for p in t['parts']}
        if not self.ask(('⚠ 이 카드에는 라즈베리 OS가 들어 있습니다. 다른 장비의 카드가 아닌지 확인하세요.\n\n' if pi_os else '')
                        + f'새 카드: {t["model"]} {gb(t["size"])} (/dev/{t["name"]})\n\n이 카드의 내용을 모두 지우고 복제할까요?', warn=True):
            self.easy.clone_stopped()
            return
        self.svc_q.put(f'clone-start-{t["name"]}')

    def _clone_pick(self, res):
        src, targets = res['source'], res['targets']
        gb = lambda b: f'{b / 1e9:.1f} GB'
        head = f'원본: {src["disk"]} {gb(src["size"])} (사용 {gb(src["used"])})\n새 카드는 {gb(src["need"])} 이상이어야 합니다'
        if not targets:
            QMessageBox.information(self, core.APP_NAME, f'새 SD카드를 찾지 못했습니다.\n\n새 SD카드를 USB 리더에 넣어 Pi에 꽂은 뒤 다시 누르세요.\n\n{head}')
            return
        tree = core.disk_tree(res.get('disks') or [])
        labels = [f'/dev/{t["name"]} · {t["model"]} · {gb(t["size"])} · {core.card_condition(t)}' + ('' if t['fits'] else ('  ✖ 사용 중' if t.get('in_use') else '  ✖ 용량 부족')) for t in targets]
        picked = self._clone_dialog(head, tree, labels)
        if picked is None:
            return
        i, typed = picked
        t = targets[i]
        if not t['fits']:
            why = f'사용 중인 디스크 ({", ".join(t["in_use"])})' if t.get('in_use') else f'용량 부족: {gb(t["size"])}, 필요한 용량 {gb(src["need"])}'
            QMessageBox.critical(self, core.APP_NAME, f'이 카드(/dev/{t["name"]})에는 복제할 수 없습니다.\n\n{why}\n\n복제하지 않았습니다.')
            return
        if typed.strip() != t['name']:
            QMessageBox.critical(self, core.APP_NAME, f'⚠ 장치 이름이 선택과 다릅니다.\n\n선택: {t["name"]}\n입력: {typed.strip() or "(빈칸)"}\n\n복제하지 않았습니다. 디스크 목록에서 이름을 다시 확인하세요.')
            return
        pi_os = {'vfat', 'ext4'} <= {p['fstype'] for p in t['parts']}
        if pi_os and not self.ask(f'⚠ 이 카드(/dev/{t["name"]})에는 라즈베리 OS가 들어 있습니다.\n다른 장비의 카드가 아닌지 확인하세요.\n\n지우고 복제할까요?', warn=True):
            return
        if not self.ask(f'/dev/{t["name"]} ({t["model"]} {gb(t["size"])})의 모든 데이터를 지우고 복제를 시작합니다.\n'
                        '장비 이름과 설정은 원본과 같습니다.\n\n시작할까요?', warn=True):
            return
        self.svc_q.put(f'clone-start-{t["name"]}')

    def _clone_dialog(self, head, tree, labels):
        """Disk list like lsblk + target choice + typed device name -> (index, typed) or None."""
        dlg = QDialog(self)
        dlg.setWindowTitle('SD 복제할 카드 선택')
        v = QVBoxLayout(dlg)
        v.addWidget(label(head, 'muted'))
        v.addWidget(label('디스크 목록 (lsblk)', 'cardTitle'))
        box = QPlainTextEdit(tree)
        box.setReadOnly(True)
        box.setStyleSheet("font-family: Consolas, 'D2Coding', monospace; font-size: 10pt;")
        box.setMinimumSize(760, 220)
        v.addWidget(box)
        row = QHBoxLayout()
        row.addWidget(label('복제할 카드', 'muted'))
        combo = QComboBox()
        combo.addItems(labels)
        row.addWidget(combo, 1)
        v.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(label('확인을 위해 장치 이름을 입력하세요 (예: sda)', 'muted'))
        name = QLineEdit()
        row2.addWidget(name, 1)
        v.addLayout(row2)
        v.addWidget(label('⚠ 선택한 카드의 모든 데이터가 지워집니다.\n★ 원본 카드가 아닌지, 이름과 크기가 맞는지 확인하세요.', 'muted', wrap=True))
        bb = QDialogButtonBox()
        ok_b = bb.addButton('복제 시작', QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton('취소', QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        ok_b.setProperty('kind', 'red')
        v.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return combo.currentIndex(), name.text()

    def _clone_finished(self):
        c = self.clone
        if c.get('done'):
            self.note('SD 복제 완료')
            QMessageBox.information(self, core.APP_NAME, f'SD 복제가 끝났습니다 (/dev/{c.get("dev")}).\n\n'
                                    '1. 지금 새 카드를 빼세요.\n   이 Pi를 재부팅하기 전에 꼭 빼야 합니다.\n'
                                    '2. 모두 끝났으면 [운영 복구]를 누르세요.' + (f'\n\n참고: {c["warn"]}' if c.get('warn') else ''))
        else:
            self.note(f'SD 복제 {c.get("phase", "")}: {c.get("error", "")}')
            QMessageBox.critical(self, core.APP_NAME, f'SD 복제 {c.get("phase") or "실패"}\n\n{core.error_detail(c.get("error") or "원인을 알 수 없습니다. 다시 복제하세요.")}')

    def _clone_tick(self):
        """From the UI timer: follow a running clone (and check once after connecting)."""
        now = time.monotonic()
        if self.ssh and self.svc and self.clone_checked is not self.ssh:
            self.clone_checked = self.ssh
            self.svc_q.put('clone-status')
            self.clone_poll_t = now
        elif (self.clone.get('running') or (self.clone_easy and self.clone_lost)) and now - self.clone_poll_t > 1.5:
            self.clone_poll_t = now
            self.svc_q.put('clone-status')

    def registered_ids(self):
        fc = self.svc.get('feeder_cfg') or {}
        out = set()
        for v in (fc.get('feeders') or {}).values():
            try:
                if 1 <= int(v) <= 255:
                    out.add(int(v))
            except (TypeError, ValueError):
                pass
        return sorted(out)

    def use_responded_ids(self):
        if self.responded:
            self.feeder_id.setText(core.ids_text(self.responded))

    def use_registered_ids(self):
        ids = self.registered_ids()
        if ids:
            self.feeder_id.setText(core.ids_text(ids))

    def feeder_cmd(self, key, confirmed=False, ids=None, bus=None):
        if not self.live(need_stm=bus is None):
            self.can_err = '검사 서버나 보드(STM32)가 응답하지 않습니다.'
            return
        text, need = core.FEEDER_CMDS[key]
        from_field = ids is None             # easy mode passes its own IDs and leaves the developer field alone
        try:
            ids = list(ids) if ids is not None else core.parse_id_list(self.feeder_id.text())
            if not ids:
                raise ValueError('ID를 넣으세요')
        except ValueError as e:
            QMessageBox.warning(self, core.APP_NAME, f'급이기 ID를 확인하세요.\n{e}\n\n예: 127 또는 1-30, 35')
            return
        cid = core.ids_text(ids)
        target = f'ID {cid}' + (f' ({len(ids)}대)' if len(ids) > 1 else '')
        value = 1
        from_feeder = need and self.value_src.currentText() == '급이기 설정값'
        if need and not from_feeder:
            try:
                value = int(self.feeder_value.text().strip())
                if not 1 <= value <= core.FEEDER_VALUE_MAX:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(self, core.APP_NAME, f'보낼 양은 1~{core.FEEDER_VALUE_MAX} 사이로 넣으세요.')
                return
        if confirmed:
            pass
        elif key == 'fasting':
            if not self.ask(f'급이기 {target}의 절식 상태를 바꿉니다.\n누를 때마다 절식과 해제가 바뀝니다.\n\n보낼까요?'):
                return
        elif key != 'read':
            extra = {'feed': '실제로 사료가 나옵니다.', 'eject': '실제로 모터가 돕니다. 손과 이물질을 치우세요.'}[key]
            amount = '급이기 설정값' if from_feeder else f'값 {value}'
            if not self.ask(f'급이기 {target}에 [{text}] 명령을 보냅니다.\n양: {amount}\n\n⚠ {extra}\n\n보낼까요?', warn=True):
                return
        if from_field:
            core.save_settings(feeder_id=str(cid))
        baud, sample = bus or (self.baud.currentText(), self.sample.currentText())
        params = dict(mode='command', baud=baud, sample=sample, id=str(cid), cmd=key,
                      value=value, value_from='feeder' if from_feeder else 'manual', timeout='100' if bus else self.timeout.text())
        if key != 'read':
            params.update(confirm_cmd=key, confirm_id=str(cid))   # only after the dialog above was accepted
        bench = self.bench
        self._clear_table()
        self.can_starting = True
        self.can_err = ''
        self.can = dict(running=True, rows=[])
        self.background(lambda: bench.can_start(params), done=lambda res, err: self._can_started(err, f'급이기 {cid} {text}'))

    def _can_started(self, err, what):
        self.can_starting = False
        self.can_started_t = time.monotonic()
        if err:
            self.can = {}
            self.can_err = str(err)
            self.note(f'{what}: {err}')
        else:                      # results every 0.2 s from now on, even if the job ends before we ever see it running
            try:
                dur = float(self.duration.text() or 0) if 'listen' in what else 0.0
            except ValueError:
                dur = 0.0
            self.can_watch_until = time.monotonic() + max(5.0, dur + 3)

    def can_stop(self):
        if self.bench:
            bench = self.bench
            self.background(bench.can_stop, done=lambda res, err: err and self.note(f'CAN 중지: {err}'))

    def can_clear(self):
        if self.bench:
            bench = self.bench
            self._clear_table()
            self.bus_log.clear()
            self.bus_job = None
            self.background(bench.can_clear, done=lambda res, err: err and self.note(f'CAN 지우기: {err}'))

    # ------------------------------------------------------------------ UI loop
    def _drain(self):
        for _ in range(500):
            try:
                kind, p = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(kind, p)
            except Exception as e:
                self.note(f'내부 오류({kind}): {e}')

    def _handle(self, kind, p):
        if kind == 'svc':
            self._on_svc(*p)
        elif kind == 'clone':
            self._on_clone(*p)
        elif kind == 'state':
            bench, res, err = p
            if bench is self.bench and err is None:
                self.state, self.state_t = res, time.monotonic()
                self.bench_err = ''
                if res.get('ok') and res.get('seq') != self.last_seq and res.get('regs') and res.get('board') != '1.3':
                    self.last_seq = res.get('seq')
                    self.graph.add(time.monotonic(), int(res['regs'][20]))
        elif kind == 'can':
            bench, res, err = p[:3]
            t_fetch = p[3] if len(p) > 3 else time.monotonic()
            if bench is self.bench and err is None:
                if self.can_starting or t_fetch < self.can_started_t:   # a new job was asked for: older snapshots show the last job
                    self.can = dict(running=True, rows=[])
                else:
                    self.can, self.can_t = res, time.monotonic()
        elif kind == 'note':
            self.note(p[0])
        elif kind == 'conn':
            self.conn_text.setText(p[0])
            self.progress_text = p[0]
        elif kind == 'call':
            fn, res, err = p
            if fn:
                fn(res, err)
        elif kind == 'trust':
            host, kv, new_fp, old_fp, ev, box = p
            if kv == 'new':
                msg = f'처음 연결하는 장비입니다: {host}\n\n이 장비에 연결할까요?\n\n담당자용 키: {new_fp}'
            else:
                msg = f'⚠ 전에 연결했던 장비와 다릅니다: {host}\n\nPi나 SD카드를 바꿨거나 OS를 다시 설치했으면 [예]를 누르세요.\n모르겠으면 [아니요]를 누르고 담당자를 부르세요.\n\n담당자용 키\n이전: {old_fp}\n현재: {new_fp}'
            try:
                box['ok'] = self.ask(msg, warn=kv != 'new')
            finally:
                ev.set()

    def _refresh(self):
        if not self.upd['auto_done'] and time.monotonic() - self.upd['t0'] > 4:   # check GitHub once, 4 s after start
            self.upd['auto_done'] = True
            threading.Thread(target=updater.cleanup_leftover, daemon=True).start()
            self.check_update(auto=True)
        try:
            self.ui_tick = time.monotonic()
            self._refresh_body()
        except Exception as e:
            self.note(f'화면 갱신 오류: {e}')

    def _card(self, key, text, color):
        self.svc_cards[key].setText(text)
        self._style(self.svc_cards[key], f'color:{color};')

    def _banner(self, text, kind, tip=''):
        colors = {'busy': ('#2563eb', '#ffffff'), 'ok': ('#1f9d55', '#ffffff'), 'warn': ('#d98a00', '#ffffff'),
                  'err': ('#d64545', '#ffffff'), 'idle': ('#e8ecf2', '#17263c')}
        bg, fg = colors[kind]
        self.banner.setText(text)
        self.banner.setToolTip(tip)
        self._style(self.banner, f'font-size:12.5pt; font-weight:bold; padding:9px 18px; background:{bg}; color:{fg};')

    def _update_banner(self):
        self.clone_bar.setVisible(bool(self.clone.get('running')) and not self.busy_svc)
        if not self.clone.get('running'):
            self.clone_t0 = None
        s = self.svc
        el = int(time.monotonic() - self.busy_since)
        steps = {'install': ('설치 중', 'Pi에 검사 프로그램을 복사하고 설치합니다'),
                 'enter': ('검사 시작 중', '운영 프로그램을 멈추고 검사 서버를 켭니다\n실패하면 자동으로 되돌립니다'),
                 'restore': ('운영 복구 중', '검사 서버를 끄고 운영 프로그램을 다시 켭니다')}
        if self.upd['state'] == 'downloading':
            self._banner(f'⬇ 새 버전 {self.upd["info"]["version"]} 받는 중 {self.upd["pct"]}%  ·  끝나면 프로그램이 다시 켜집니다', 'busy')
            self._upd_button()
            return
        busy = self.busy_svc                 # 작업 스레드가 중간에 지울 수 있으므로 한 번만 읽는다
        if busy:
            title, tip = steps[busy]
            extra = f'  ·  {self.progress_text}' if busy == 'install' and self.progress_text else ''
            self._banner(f'⏳ {title}…  {el}초{extra}', 'busy', tip + '\n끝날 때까지 기다리세요')
        elif self.clone.get('running'):
            c = self.clone
            gb = lambda b: f'{(b or 0) / 1e9:.1f}'
            extra = f'  ·  {gb(c.get("copied"))}/{gb(c.get("used"))} GB' if c.get('copied') else ''
            self._banner(f'💾 SD 복제 중 {c.get("pct", 0):.0f}%  ·  {c.get("phase", "")}{extra}  ·  /dev/{c.get("dev", "")}', 'busy',
                         '복제가 끝날 때까지 USB 리더와 전원을 빼지 마세요')
            pct = max(0.0, min(100.0, float(c.get('pct') or 0)))
            left = ''
            if not self.clone_t0 or pct < self.clone_t0[1]:
                self.clone_t0 = (time.monotonic(), pct)
            t0, p0 = self.clone_t0                        # Pi 시계는 틀릴 수 있어 이 PC에서 본 속도로 계산한다
            if pct >= 12 and pct - p0 >= 3:
                secs = (time.monotonic() - t0) * (100 - pct) / (pct - p0)
                left = f'  ·  남은 시간 약 {int(secs // 60)}분 {int(secs % 60):02d}초' if secs < 6 * 3600 else ''
            self.clone_bar.setValue(int(pct * 10))
            self.clone_bar.setFormat(f'SD 복제 {pct:.0f}%  ·  {c.get("phase", "")}{extra}{left}')
        elif self.searching:
            self._banner(f'🔍 {self.progress_text or "IP 검색 중"}  ({el}초)', 'busy', '공유기 연결과 PC 직접 연결을 모두 찾습니다')
        elif self.connecting:
            self._banner(f'⏳ {self.ssh.host if self.ssh else ""} 연결 중…  {el}초', 'busy')
        elif self._pi_error():
            err = self._pi_error()
            self._banner(f'⚠ {self.ssh.host if self.ssh else ""}  ·  Pi 상태를 확인하지 못했습니다', 'warn', core.error_detail(err))
        elif self.svc_error and self.stack.currentIndex() == 0 and self._install_needed():
            host = self.ssh.host if self.ssh else ''
            if self.install_err:
                self._banner(f'⚠ {host}  ·  설치하지 못했습니다. 아래 [설치 / 업데이트]를 다시 누르세요', 'warn', core.error_detail(self.install_err))
            else:
                self._banner(f'⚠ {host}  ·  새 Pi입니다. 아래 [설치 / 업데이트]를 누르세요', 'warn',
                             'Pi에 검사 프로그램이 아직 없습니다. 설치는 약 1분 걸립니다')
        elif self.svc_error:
            err = self.svc_error.lstrip('!')
            self._banner('✗ ' + (core.ko_error(err).splitlines() or ['알 수 없는 오류'])[0][:90], 'err', core.error_detail(err))
        elif not self.ssh or not s:
            if self.stack.currentIndex() == 0:
                self._banner('연결된 장비 없음  ·  아래 [장비 찾기 · 연결]을 누르세요', 'idle', 'IP는 자동으로 찾습니다')
            else:
                self._banner('연결된 장비 없음  ·  IP를 넣고 [연결]을 누르세요. 모르면 [IP 검색]', 'idle', 'IP를 모르면 [IP 검색]을 누르세요')
        elif s.get('service_revision') != core.REVISION:
            self._banner((f'⚠ {self.ssh.host}  ·  Pi 업데이트가 필요합니다. 아래 버튼을 누르세요' if self.stack.currentIndex() == 0 else
                          f'⚠ {self.ssh.host}  ·  Pi 업데이트가 필요합니다. ' + ('[운영 복구]를 누른 뒤 [Pi 설치 / 업데이트]를 누르세요' if s.get('session') else '[Pi 설치 / 업데이트]를 누르세요')), 'warn',
                         f'Pi 검사 서버 rev {s.get("service_revision")} / 이 프로그램 rev {core.REVISION}')
        elif not s.get('ok'):
            err = str(s.get('error'))
            self._banner('✗ ' + (core.ko_error(err).splitlines() or ['알 수 없는 오류'])[0][:90], 'err', core.error_detail(err))
        elif s.get('session'):
            if self.stack.currentIndex() == 0 and self.easy.clone_only():
                self._banner(f'● {self.ssh.host} · SD 복제 준비됨', 'ok', '모두 끝나면 [끝내기 · 운영 복구]를 누르세요')
            elif self.live():
                self._banner(f'● 검사 중 · {self.ssh.host} · 보드 {s.get("board")} · STM32 정상', 'ok',
                             '운영 프로그램이 멈춰 있습니다. 끝나면 [운영 복구]를 누르세요')
            elif self.stack.currentIndex() == 0 and self.easy.feed_only() and self.live(need_stm=False):
                self._banner(f'● 검사 중 · {self.ssh.host} · {easy_flow.PRODUCTS[self.easy.product]["name"]} · CAN {self.easy.bus_text()}', 'ok',
                             '모두 끝나면 [검사 끝내기 · 운영 복구]를 누르세요')
            else:
                self._banner(f'⚠ 검사 중 · STM32 응답 없음 · {self.ssh.host}', 'warn',
                             '보드 선택, UART 케이블, 보드 전원을 확인하세요. [운영 복구]는 할 수 있습니다')
        else:
            on = [n for n, r in (s.get('pm2') or {}).items() if r.get('status') == 'online']
            self._banner(f'✓ {self.ssh.host} 연결됨' if self.stack.currentIndex() == 0 else f'✓ {self.ssh.host} 연결됨 · 운영 중: {", ".join(on) or "없음"}', 'ok',
                         '[검사 시작]을 누르면 운영 프로그램을 멈추고 검사합니다')

    def _refresh_body(self):
        if self.stack.currentIndex() == 0:
            self._easy_refresh()
        self._clone_tick()
        self._next_flow_tick()
        self.b_clone.setText('복제 중지' if self.clone.get('running') else 'SD 복제')
        self._set_prop(self.b_clone, 'kind', 'red' if self.clone.get('running') else '')
        self._update_banner()
        s = self.svc
        board = s.get('board') if s.get('session') else (self.chosen_board() or s.get('detected_board'))
        self.subtitle.setText(f'PCB V{board} · FW {"3" if board == "1.3" else "4"}.x' if board else 'PCB —')
        det = s.get('detected_board')
        self.detected.setText(f'감지: {det}' if det else ('감지 실패. 직접 고르세요' if s.get('detect_source') else ''))
        self.detected.setToolTip(str(s.get('detect_source', '')))
        self.board.setEnabled(not s.get('session') and not self.busy_svc)
        self.prot_text.setToolTip(self._prot_tip(board))
        pm2 = s.get('pm2') or {}
        for name in ('DSMC', 'DSMCFeed'):
            if not s:
                self._card(name, '—', MUTED)
            elif name in pm2:
                st = pm2[name]['status']
                self._card(name, {'online': '실행 중', 'stopped': '정지', 'errored': '오류', 'launching': '켜는 중', 'stopping': '끄는 중'}.get(st, st), GREEN if st == 'online' else (RED if st == 'errored' else MUTED))
            else:
                self._card(name, '없음', MUTED)
        sv = (s.get('service') or {}).get('status') if s else None
        busy_svc = self.busy_svc
        if busy_svc:
            self._card('service', {'enter': '시작 중…', 'restore': '복구 중…', 'install': '설치 중…'}[busy_svc], AMBER)
        else:
            self._card('service', ({'active': '실행 중', 'inactive': '꺼짐', 'failed': '오류', 'activating': '켜는 중', 'deactivating': '끄는 중'}.get(sv, sv or '—')) + (' (검사 중)' if s.get('session') else ''),
                       GREEN if sv == 'active' else (RED if s.get('session') else MUTED))
        live = self.live()
        if live:
            self._card('stm', f'정상  {(self.state.get("age") or 0) * 1000:.0f} ms', GREEN)
        elif self.bench and self.state:
            self._card('stm', '응답 없음', RED)
            self.svc_cards['stm'].setToolTip(core.error_detail(self.state.get('error') or '응답 없음'))
        else:
            self._card('stm', '—', MUTED)

        ready = bool(self.ssh and s.get('ok') is not None and s.get('service_revision') == core.REVISION and not self.busy_svc)
        self.b_enter.setEnabled(ready and not s.get('session'))
        self.b_restore.setEnabled(bool(self.ssh and s.get('session') and not self.busy_svc))
        self.b_install.setEnabled(not self.busy_svc and not s.get('session'))
        self.b_install.setToolTip('검사 중에는 설치할 수 없습니다. 먼저 [운영 복구]를 누르세요' if s.get('session') else 'Pi에 검사 프로그램을 설치하거나 최신으로 바꿉니다 (약 1분)')
        self.b_connect.setEnabled(not self.busy_svc)

        m = (self.state or {}).get('motor', {}) if live else {}
        can_run = bool(live and self.can and self.can.get('running'))
        dec = core.decode_state(self.state) if live else None
        busy = bool(m.get('busy'))
        motor_ok = bool(live and not can_run and not m.get('fault'))
        self.b_cw.setEnabled(motor_ok and not busy)
        self.b_ccw.setEnabled(motor_ok and not busy)
        self.b_start.setEnabled(motor_ok and not busy and self.direction is not None)
        self.b_stop.setEnabled(self.bench is not None)
        self._set_prop(self.b_cw, 'selected', 'true' if self.direction == 'cw' else 'false')
        self._set_prop(self.b_ccw, 'selected', 'true' if self.direction == 'ccw' else 'false')
        self._motor_status(live, m, busy, can_run, dec)
        leds_all = dec['leds'] if dec else [(n, t, False, False, tip) for n, t, _l, tip in core.leds_for(board)]
        ko = {1: '원점', 2: '시작', 3: '끝'}
        for n, pl in self.sensor_pills:
            led = next((x for x in leds_all if x[0] == n), None)
            name, on, tip = (led[1], led[2], led[4]) if led else ('—', False, '')
            self.sensor_tips[n] = f'{name} ({ko[n]} 위치 센서)\n{tip}'
            pl.setText(f'{name}  {ko[n]}\n' + (('● 감지' if on else '미감지') if dec else '—'))
            self._style(pl, 'font-size:14pt; font-weight:bold; border-radius:8px; padding:4px; ' +
                        (f'background:{GREEN}; color:#ffffff;' if (dec and on) else 'background:#eef1f5; color:#6b7686;'))
        leds = [x for x in leds_all if x[0] not in (1, 2, 3)]     # sensors are the big boxes above
        for i, (box, dot, txt) in enumerate(self.led_cells):
            if i < len(leds):
                n, text, on, warn, tip = leds[i]
                box.setVisible(True)
                if txt.text() != text:
                    txt.setText(text)
                    box.setToolTip(tip)
                    self.led_tips[i] = tip
                self._style(dot, f'color:{(RED if warn else (BLUE if n in core.INFO_BITS else GREEN)) if on else OFF}; font-size:12pt;')
            else:
                box.setVisible(False)
        if dec:
            vals = dec['values']
            for i, (kl, vl) in enumerate(self.val_rows):
                if i >= len(vals):            # V1.3 has fewer values: hide the spare rows
                    self.val_boxes[i].setVisible(False)
                    vl.setVisible(False)
                    continue
                k, v = vals[i]
                self.val_boxes[i].setVisible(True)
                vl.setVisible(True)
                if kl.text() != k:
                    kl.setText(k)
                    kl.setToolTip(core.VALUE_TIPS.get(k, ''))
                    vl.setToolTip(core.VALUE_TIPS.get(k, ''))
                vl.setText(v)
            self.big_state.setText(('RUN ' + ('CW' if dec['cw'] else 'CCW')) if dec['running'] else 'STOP')
            self._style(self.big_state, f'font-size:24pt; font-weight:bold; color:{GREEN if dec["running"] else MUTED};')
            cur = dec['current_ma']
            self.big_current.setText('— mA' if cur is None else f'{cur} mA')
            self._style(self.big_current, f'font-size:18pt; color:{INK if cur is None else (RED if cur >= OC_LIMIT else (AMBER if cur >= 1000 else INK))};')
        self.graph.setVisible(board != '1.3')

        can_ok = bool(live and not busy and not can_run)
        for b in (self.b_can_active, self.b_can_listen, self.b_can_loop, *self.feeder_btns.values()):
            b.setEnabled(can_ok)
        self.b_can_stop.setEnabled(can_run)
        self.b_can_clear.setEnabled(bool(live and not can_run))
        fc = s.get('feeder_cfg')
        ids = self.registered_ids()
        if fc is None:
            self.feeder_cfg.setText('등록 ID: —')
            self.feeder_cfg.setToolTip('DSMCFeed 설정이 없습니다' if s else '연결하면 보입니다')
        else:
            stalls = '\n'.join(f'  ID {v} = 칸 {k}' for k, v in sorted((fc.get('feeders') or {}).items(), key=lambda kv: kv[1]))
            self.feeder_cfg.setText(f'등록 ID: {core.ids_text(sorted(set(ids))) if ids else "없음"}' + (f' ({len(set(ids))}대)' if len(set(ids)) > 1 else ''))
            self.feeder_cfg.setToolTip('이 DSMC 운영 설정에 등록된 급이기\n' + (stalls or '  없음')
                                       + (f'\nDSMC 자체 CAN ID: {fc["canid"]}' if fc.get('canid') is not None else ''))
        self.b_use_cfg.setEnabled(bool(ids))
        self.b_use_ok.setEnabled(bool(self.responded))
        c = self.can if live else None
        if self.can_err:
            self.can_status.setText('시작하지 못했습니다: ' + core.ko_error(self.can_err))
            self.can_status.setToolTip('')
        elif not c:
            self.can_status.setText('—')
            self.can_status.setToolTip('')
        if c:
            if not self.can_err:
                self.can_status.setText(f'{core.can_status_text(c.get("status") or "시작하는 중")}  ·  보냄 {c.get("tx") or 0}  ·  받음 {c.get("rx") or 0}  ·  오류 {c.get("errors") or 0}')
            self.can_status.setToolTip(f'CAN 칩 오류 카운터: TEC {c.get("tec")} / REC {c.get("rec")} / EFLG 0x{int(c.get("eflg") or 0):02X}\n'
                                       'TEC, REC가 계속 오르면 배선, 종단저항, 속도를 확인하세요')
            self.can_bar.setMaximum(max(1, int(c.get('total') or 1)))
            self.can_bar.setValue(int(c.get('progress') or 0))
            rows = c.get('rows') or []
            if len(rows) < self.tree_rows:
                self._clear_table()
            new = rows[self.tree_rows:]
            new_table = False
            for row in new:                      # details go to the log, the table keeps one line per ID
                ident, result, rid, raw, ms, detail, fw = (list(row) + [''] * 7)[:7]
                if result in BUS_RESULTS:        # listen / loopback -> their own box, never the feeder tables
                    job = self.bus_job if self.bus_job is not None else dict(mode='', seen=0, missing=0, done=False)
                    self.bus_job = job
                    if result == 'RX OBSERVED':
                        job['seen'] += 1
                        self.bus_log.appendPlainText(f'  수신 {rid or ident} · {detail}' + (f' · {raw}' if raw else ''))
                    elif result == 'NOT OBSERVED':
                        job['missing'] += 1
                    else:
                        self.bus_log.appendPlainText('  루프백 PASS: CAN 칩 정상' if result == 'LOOPBACK PASS' else '  루프백 FAIL: CAN 칩과 SPI 배선을 확인하세요')
                    continue
                new_table = True
                self.note(f'CAN {ident} · {result}: {fw}' + (f' · {raw}' if raw else '') + (f' · {ms} ms' if ms else ''))
            job = self.bus_job
            if job and not job['done'] and not c.get('running') and (job['seen'] or job['missing']):
                job['done'] = True
                self.bus_log.appendPlainText(f'  관찰 끝: 들린 ID {job["seen"]}개, 안 들린 ID {job["missing"]}개')
            if new_table:
                summ = core.summarize_can_rows([r for r in rows if (list(r) + ['', ''])[1] not in BUS_RESULTS])
                reg = set(self.registered_ids())
                num = lambda d: int(d['id'].split()[0]) if d['id'].split()[0].isdigit() else -1
                ok_rows = sorted((d for d in summ.values() if core.responded(d)), key=lambda d: (num(d) not in reg, num(d)))
                bad_rows = sorted((d for d in summ.values() if not core.responded(d)), key=lambda d: (num(d) not in reg, num(d)))
                self.responded = sorted(int(d['id'].split()[0]) for d in ok_rows if d['id'].split()[0].isdigit())
                self.table.setRowCount(0)
                for d in ok_rows:
                    r = self.table.rowCount()
                    self.table.insertRow(r)
                    for col, v in enumerate((d['id'], '★' if num(d) in reg else '', d['state'], d['fw'], d['result'])):
                        it = QTableWidgetItem(str(v))
                        if col == 4:
                            it.setForeground(QColor(RED if d['level'] == 'bad' else (GREEN if d['level'] == 'ok' else INK)))
                        if col == 2 and d['state'] == '절식 중':
                            it.setForeground(QColor(AMBER))
                        self.table.setItem(r, col, it)
                self.fail_table.setRowCount(0)
                for d in bad_rows:
                    r = self.fail_table.rowCount()
                    self.fail_table.insertRow(r)
                    self.fail_table.setItem(r, 0, QTableWidgetItem(d['id']))
                    self.fail_table.setItem(r, 1, QTableWidgetItem('★' if num(d) in reg else ''))
                    it = QTableWidgetItem(d['result'] or '응답 없음')
                    it.setForeground(QColor(RED))
                    self.fail_table.setItem(r, 2, it)
                nreg_ok = sum(num(d) in reg for d in ok_rows)
                nreg_bad = sum(num(d) in reg for d in bad_rows)
                self.ok_title.setText(f'응답 {len(ok_rows)}' + (f'  (★등록 {nreg_ok})' if reg else ''))
                self.fail_title.setText(f'실패 {len(bad_rows)}' + (f'  (★등록 {nreg_bad} ⚠)' if nreg_bad else ''))
            self.tree_rows = len(rows)

    def _motor_status(self, live, m, busy, can_run, dec):
        mark = lambda ok: f'<span style="color:{GREEN if ok else RED}; font-weight:bold;">{"✓" if ok else "✗"}</span>'
        mm = (self.state or {}).get('motor') or {}
        if not live and mm.get('fault'):
            title, _d, _l = core.stop_reason(mm.get('message', ''))
            self.motor_reason.setText('⚠ ' + title + ' (STM32 응답 없음)')
            self._style(self.motor_reason, f'font-size:11pt; font-weight:bold; color:{RED};')
            self.motor_checks.setText('')
            self.motor_msg.setText(mm.get('message', ''))
            return
        if not live:
            self.motor_reason.setText('[검사 시작]을 누르면 쓸 수 있습니다' if self.bench is None else 'STM32 응답을 기다리는 중…')
            self._style(self.motor_reason, f'font-size:11pt; font-weight:bold; color:{MUTED};')
            self.motor_checks.setText('')
            self.motor_msg.setText('')
            return
        self.motor_msg.setText(m.get('message', ''))
        if busy or (dec and dec['running']):
            self.motor_reason.setText('구동 중')
            self.motor_reason.setToolTip('아래 항목 중 하나라도 ✗가 되면 자동으로 멈춥니다')
            self._style(self.motor_reason, f'font-size:11pt; font-weight:bold; color:{GREEN};')
            rows = core.run_watch(self.state)
        else:
            title, _detail, level = core.stop_reason(m.get('message', ''))
            self.motor_reason.setText(('마지막 결과: ' if m.get('message') else '') + title)
            if self.start_err and level != 'alarm':      # '모터 전원을 직접 끄세요' 경고를 가리지 않는다
                title, level = 'START를 하지 못했습니다: ' + core.ko_error(self.start_err), 'stop'
                self.motor_reason.setText(title)
            self._style(self.motor_reason, f'font-size:11pt; font-weight:bold; color:{RED if level == "alarm" else (AMBER if level == "stop" else INK)};')
            rows = core.start_checks(self.state, self.direction, can_run)
            ready = all(ok for ok, _ in rows)
            self.motor_reason.setToolTip('')
            rows = [(ready, 'START 가능' if ready else 'START 불가: ✗ 항목을 확인하세요')] + rows
        self.motor_checks.setText('<br>'.join(f'{mark(ok)} {text}' for ok, text in rows))

    def closeEvent(self, event):
        if self.easy.motor_active():          # 아래 묻는 창이 떠 있는 동안 다음 방향이 시작되면 안 된다
            self.easy.abort('중단됨 (프로그램 종료)')
        if self.bench and (self.run_id or (self.state or {}).get('motor', {}).get('busy')):
            self.run_id = None
            try:
                self.bench.motor('stop')      # synchronous: sent before the window goes away
            except Exception:
                pass
        busy = {'install': 'Pi에 설치하는 중입니다. 지금 끄면 설치가 끝나지 않을 수 있습니다.', 'enter': '검사를 시작하는 중입니다. 지금 끄면 운영 프로그램이 멈춘 채로 남을 수 있습니다.',
                'restore': '운영 프로그램을 되돌리는 중입니다. 끝난 뒤 끄는 것이 안전합니다.'}.get(self.busy_svc)
        why = busy or ('SD 복제 중입니다. 프로그램을 꺼도 Pi에서 복제는 계속되고, 운영 프로그램은 멈춘 채로 남습니다.' if self.clone.get('running') else
                       'Pi 운영 프로그램이 아직 멈춰 있습니다. [운영 복구]를 먼저 하세요.' if self.svc.get('session') else '')
        if why and self.upd['state'] != 'restarting' and not self.ask(why + '\n\n그래도 프로그램을 끌까요?', warn=True):
            event.ignore()
            return
        try:
            self.log_win.close()          # the log window goes with the main window
        except Exception:
            pass
        self.alive = False
        if self.ssh:
            self.ssh.close()
        event.accept()


LIGHT_QSS = """
QWidget { font-family: 'Malgun Gothic'; }
QDialog, QMessageBox, QInputDialog, QFileDialog { background: #ffffff; color: #17263c; }
QMessageBox QLabel { font-size: 10.5pt; }
QDialogButtonBox QPushButton, QMessageBox QPushButton { min-width: 84px; }
QLabel, QCheckBox, QRadioButton, QGroupBox { color: #17263c; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit, QListView, QTreeView, QTableView, QTableWidget {
  background: #ffffff; color: #17263c; selection-background-color: #2563eb; selection-color: #ffffff; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { background: #eef1f5; color: #8a94a3; }
QComboBox QAbstractItemView { background: #ffffff; color: #17263c; }
QToolTip { background: #17263c; color: #ffffff; border: 1px solid #0d1726; border-radius: 6px; padding: 6px 8px; }
"""


def light_palette():
    """Same light look on every PC: a Windows dark theme must not turn the dialogs dark (unreadable text)."""
    from PySide6.QtGui import QColor, QPalette
    pal = QPalette()
    for role, hexc in ((QPalette.ColorRole.Window, '#f3f5f8'), (QPalette.ColorRole.WindowText, '#17263c'), (QPalette.ColorRole.Base, '#ffffff'),
                       (QPalette.ColorRole.AlternateBase, '#f4f6f9'), (QPalette.ColorRole.Text, '#17263c'), (QPalette.ColorRole.Button, '#eef1f5'),
                       (QPalette.ColorRole.ButtonText, '#17263c'), (QPalette.ColorRole.ToolTipBase, '#17263c'), (QPalette.ColorRole.ToolTipText, '#ffffff'),
                       (QPalette.ColorRole.Highlight, '#2563eb'), (QPalette.ColorRole.HighlightedText, '#ffffff'), (QPalette.ColorRole.PlaceholderText, '#8a94a3'),
                       (QPalette.ColorRole.BrightText, '#ffffff'), (QPalette.ColorRole.Link, '#2563eb')):
        pal.setColor(role, QColor(hexc))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor('#8a94a3'))
    return pal


def korean_qt_buttons(app):
    """Qt's own dialog buttons in Korean (예 / 아니요 / 확인 / 취소) using the translation file shipped with Qt."""
    try:
        from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
        tr = QTranslator(app)
        if tr.load(QLocale(QLocale.Language.Korean, QLocale.Country.SouthKorea), 'qtbase', '_',
                   QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(tr)
            app._ko_tr = tr                     # keep a reference
    except Exception:
        pass                                    # no translation file: English buttons, nothing else changes


def finish_update_mode():
    """This exe was started by the old version with --finish-update: swap the files, restart, exit (no window)."""
    try:
        ok, msg = updater.finish_update(sys.argv)
    except Exception as e:                      # the old program is gone already: never fail silently
        import traceback
        ok, msg = False, f'업데이트 마무리 실패: {e}\n{traceback.format_exc()[-800:]}\n이 파일을 직접 실행하세요: {sys.executable}'
    try:
        (core.app_dir() / 'update.log').open('a', encoding='utf-8').write(time.strftime('%Y-%m-%d %H:%M:%S ') + msg.replace('\n', ' ') + '\n')
    except OSError:
        pass
    if not ok and sys.platform == 'win32':
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, msg, core.APP_NAME, 0x30)


def main():
    if '--finish-update' in sys.argv:
        finish_update_mode()
        return
    app = QApplication(sys.argv)
    app.setStyle('Fusion')                  # do not follow the Windows dark theme
    app.setPalette(light_palette())
    app.setStyleSheet(LIGHT_QSS)
    korean_qt_buttons(app)
    app.setFont(QFont('Malgun Gothic', 10))
    w = App()
    w.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
