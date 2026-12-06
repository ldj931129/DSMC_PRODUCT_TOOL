#!/usr/bin/env python3
"""Root-owned fixed-action SSH maintenance helper (DSMC V3.9 / PCB V1.3 + V1.8). Never accepts shell commands."""
import os,re,sys,json,time,socket,subprocess,fcntl,pathlib,urllib.request
from dsmc_test import owners
from token_store import server_token
BASE=pathlib.Path('/opt/dsmc-bench'); SESSION=pathlib.Path('/run/dsmc-bench-session.json'); UNIT='dsmc-bench.service'
# Each PM2 name may run from one of the known install paths. Either program, or both, may be absent.
NAMES={'DSMC':('/home/pi/deepscan.dsmc/server.js','/home/pi/pr-dsmc/server.js'),'DSMCFeed':('/home/pi/dsmc.feed/index.js',)}
# STM32 UART per board: V1.3 GPIO0/1 = /dev/ttyAMA1, V1.8 GPIO14/15 = /dev/serial0 (-> ttyAMA0).
# owners() compares st_rdev, so the serial0 symlink is fine. CAN (MCP2515) is SPI0 CE0 on both.
BOARDS={'1.3':'/dev/ttyAMA1','1.8':'/dev/serial0'}
PORT_BOARD={v:k for k,v in BOARDS.items()}
SPI='/dev/spidev0.0'
ENV=pathlib.Path('/run/dsmc-bench.env')
PROD_DIRS=('/home/pi/deepscan.dsmc','/home/pi/pr-dsmc')
REVISION=389
_board=None   # board chosen by this invocation (enter)
def strip_js_comments(t):
    """Remove // and /* */ comments outside string literals (config.js has URLs inside strings)."""
    out=[];i=0;q=None;n=len(t)
    while i<n:
        c=t[i]
        if q:
            out.append(c)
            if c=='\\' and i+1<n:out.append(t[i+1]);i+=2;continue
            if c==q:q=None
        elif c in '\'"`':q=c;out.append(c)
        elif t.startswith('//',i):
            j=t.find('\n',i);i=n if j<0 else j;continue
        elif t.startswith('/*',i):
            j=t.find('*/',i+2);i=n if j<0 else j+2;continue
        else:out.append(c)
        i+=1
    return ''.join(out)
def detect_board():
    """Same rules as production hardware_config.js (env overrides DSMC_MCU_* are not used by the bench)."""
    try:
        for d in PROD_DIRS:
            cfg=pathlib.Path(d,'config.js')
            if cfg.is_file():
                t=strip_js_comments(cfg.read_text(errors='replace'))
                # Same priority as hardware_config.js resolveMcuUartConfig: mcuSerialPort > mcuUartChannel > legacy uartChannel > revision.
                m=re.search(r'''mcuSerialPort\s*:\s*['"]([^'"]+)['"]''',t)
                if m:
                    if m.group(1) in PORT_BOARD:return PORT_BOARD[m.group(1)],f'{cfg.name}: mcuSerialPort {m.group(1)}'
                    return None,f'{cfg.name}: 알 수 없는 mcuSerialPort {m.group(1)}'
                m=re.search(r'mcuUartChannel\s*:\s*([12])\b',t)
                if m:return ('1.3' if m.group(1)=='1' else '1.8'),f'{cfg.name}: mcuUartChannel {m.group(1)}'
                m=re.search(r'(?<![A-Za-z])uartChannel\s*:\s*([01])\b',t)
                if m:return ('1.8' if m.group(1)=='1' else '1.3'),f'{cfg.name}: uartChannel {m.group(1)} (legacy)'
                m=re.search(r'''hardwareRevision\s*:\s*['"]?(\d+)\.(\d+)''',t)
                if m:return ('1.8' if (int(m.group(1)),int(m.group(2)))>=(1,8) else '1.3'),f'{cfg.name}: hardwareRevision {m.group(1)}.{m.group(2)}'
            if pathlib.Path(d,'hardware_config.js').is_file():return '1.8','hardware_config.js 기본값 1.8'
            for f in ('gpioConfig_0_9.js','modbus.js','server.js'):
                fp=pathlib.Path(d,f)
                if fp.is_file():
                    t=fp.read_text(errors='replace')
                    for port,b in PORT_BOARD.items():
                        if f"'{port}'" in t or f'"{port}"' in t:return b,f'{f}: {port}'
    except OSError:
        pass
    return None,'운영 설정에서 보드를 찾지 못함'
def ipv4_addresses():
    """Pi IPv4 addresses (incl. 169.254 link-local) so the PC can reach the bench HTTP port after an IPv6/mDNS SSH login."""
    out=[]
    try:
        for line in run('ip','-4','-o','addr','show').splitlines():
            m=re.search(r'^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)',line)
            if m and m.group(1)!='lo':out.append({'if':m.group(1),'ip':m.group(2),'prefix':int(m.group(3))})
    except Exception:
        pass
    return out
FEED_CONFIG='/home/pi/dsmc.feed/config.js'
def feeder_config():
    """Feeder CAN IDs this DSMC is configured for (DSMCFeed config.js `feeders: {'1-4-2': 41}`), comments ignored."""
    try:
        t=strip_js_comments(pathlib.Path(FEED_CONFIG).read_text(errors='replace'))
    except OSError:
        return None
    m=re.search(r'feeders\s*:\s*\{([^}]*)\}',t)
    feeders={}
    if m:
        for stall,cid in re.findall(r'''['"]([^'"]+)['"]\s*:\s*(\d+)''',m.group(1)):feeders[stall]=int(cid)
    c=re.search(r'\bCANID\s*:\s*(\d+)',t)
    return {'feeders':feeders,'canid':int(c.group(1)) if c else None}
def session_board():
    try:return json.loads(SESSION.read_text()).get('board','1.8')
    except (OSError,ValueError):return None
def active_board():
    return _board or session_board() or detect_board()[0] or '1.8'
def ports():return (BOARDS[active_board()],SPI)
TOKEN='/var/lib/dsmc-bench/control.token'
def run(*args,timeout=15,home='/root'):
    extra=os.path.dirname(pm2_bin())  # nvm installs keep node next to pm2
    p=subprocess.run(args,capture_output=True,text=True,timeout=timeout,env=dict(os.environ,HOME=home,PM2_HOME=home+'/.pm2',PATH=(extra+':' if extra else '')+'/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'))
    if p.returncode:raise RuntimeError(f'{args[0]} failed: '+(p.stderr or p.stdout)[-500:])
    return p.stdout.strip()
# Production PM2 may run as root or as pi. Each daemon is driven as its own user so no root-owned files land in ~pi/.pm2.
PM2_HOMES=(('root','/root'),('pi','/home/pi'))
def pm2_bin():return (BASE/'pm2.path').read_text().strip() if (BASE/'pm2.path').exists() else ''
def pm2_daemons():
    found=[(u,h) for u,h in PM2_HOMES if pathlib.Path(h,'.pm2','rpc.sock').exists()]
    if found and not pm2_bin():raise RuntimeError('PM2 데몬은 실행 중인데 pm2 실행 파일을 모릅니다: [설치/업데이트] 다시 실행')
    return found
def pm2(user,*args):
    home=dict(PM2_HOMES)[user]
    cmd=[pm2_bin(),*args] if user=='root' else ['runuser','-u',user,'--',pm2_bin(),*args]
    return run(*cmd,home=home)
def parse_jlist(out,user=''):
    # pm2 may print notices before the JSON ("[PM2] Spawning PM2 daemon…", ">>>> In-memory PM2 is out-of-date…").
    out=(out or '').strip()
    try:return json.loads(out or '[]')
    except ValueError:pass
    for ln in reversed(out.splitlines()):          # the JSON is one line, normally the last
        ln=ln.strip()
        if ln.startswith('[') and not ln.startswith('[PM2'):
            try:
                v=json.loads(ln)
                if isinstance(v,list):return v
            except ValueError:pass
    raise RuntimeError(f'pm2 jlist 결과 해석 실패 ({user}): '+out[:160].replace('\n',' | '))
_HINT=None   # PM2 users that hold our programs (set from the session): skip other daemons, each `pm2 jlist` costs ~1 s on a Pi
def processes():
    # No PM2 at all is a valid state (nothing to stop or restore); UART/SPI owner checks still guard the hardware.
    rows=[]
    for user,_ in pm2_daemons():
        if _HINT is not None and user not in _HINT:continue
        for r in parse_jlist(pm2(user,'jlist'),user):r['_user']=user;rows.append(r)
    result={}
    for name,paths in NAMES.items():
        found=[r for r in rows if r.get('name')==name]
        # A known executable under another PM2 name is ambiguous, not absent.
        if any(r.get('name') not in NAMES and r.get('pm2_env',{}).get('pm_exec_path') in paths for r in rows):raise RuntimeError('Unexpected PM2 name for '+name)
        if not found:continue
        if len(found)!=1 or found[0]['pm2_env'].get('pm_exec_path') not in paths:raise RuntimeError('Ambiguous/unexpected PM2 process: '+name+' ('+str([r.get('pm2_env',{}).get('pm_exec_path') for r in found])+')')
        r=found[0];result[name]={'status':r['pm2_env']['status'],'pid':int(r.get('pid') or 0),'path':r['pm2_env'].get('pm_exec_path'),'user':r['_user']}
    return result
def checked_processes(original):
    p=processes()
    if set(p)!=set(original):raise RuntimeError('PM2 target set changed during maintenance; administrator check required')
    return p
def owner_names(p,r):
    names={v['pid']:n for n,v in p.items() if v['pid'] and v['status']=='online'}
    foreign={path:[f'{c}(pid {pid})' for pid,c in entries if pid not in names] for path,entries in r.items()}
    foreign={k:v for k,v in foreign.items() if v}
    if foreign:raise RuntimeError('미등록 프로그램이 UART/SPI 사용 중: '+'; '.join(f'{k} ← {", ".join(v)}' for k,v in foreign.items())+' — 임의 종료하지 않음')
    return {path:sorted({names[pid] for pid,_ in entries}) for path,entries in r.items()}
def resources():
    out={}
    for path in ports():
        if not os.path.exists(path):raise RuntimeError('Missing device '+path+f' (보드 {active_board()})')
        busy,hidden=owners(path)
        if hidden:raise RuntimeError('Cannot inspect all owners for '+path)
        out[path]=busy
    return out
def service():
    vals=dict(x.split('=',1) for x in run('systemctl','show',UNIT,'-p','ActiveState','-p','MainPID').splitlines() if '=' in x)
    return {'status':vals.get('ActiveState','unknown'),'pid':int(vals.get('MainPID','0'))}
def api(path,body=None):
    req=urllib.request.Request('http://127.0.0.1:8080'+path,data=None if body is None else json.dumps(body).encode(),headers={'X-DSMC-Token':server_token(TOKEN),'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=2) as r:return json.load(r)
def state():
    det,src=detect_board()
    s={'service_revision':REVISION,'board':active_board(),'detected_board':det,'detect_source':src,'ports':list(ports()),'session':SESSION.exists(),'ipv4':ipv4_addresses(),'feeder_cfg':feeder_config(),'hostname':socket.gethostname()}
    p=processes();u=service();r=resources();s.update({'pm2':p,'service':u,'owners':r,'absent':[n for n in NAMES if n not in p]})
    uart,spi=ports()
    if SESSION.exists():
        sj=json.loads(SESSION.read_text());original=sj['original'];s['auto_stopped']=bool(sj.get('auto_stopped'))
        if set(p)!=set(original):raise RuntimeError('PM2 target set changed during maintenance; administrator check required')
    if u['status']=='active':
        try:
            d=api('/api/state');s['uart_ok']=bool(d.get('ok') and d.get('age',999)<2 and not d.get('demo'))
            s['motor_idle']=bool(s['uart_ok'] and not d['coils']&384 and not d['motor']['busy'] and not d['motor']['fault'])
            # Safe to stop the bench even without STM32 answers: the bench itself is not moving or testing anything.
            s['bench_idle']=bool(not d['motor']['busy'] and not d['motor']['fault'] and not (s['uart_ok'] and d['coils']&128))
            s['bench']={'ok':bool(d.get('ok')),'error':d.get('error',''),'port':d.get('port'),'coils':d.get('coils'),'age':round(d.get('age',0),1),
                        'busy':d['motor']['busy'],'fault':d['motor']['fault'],'message':d['motor'].get('message','')}
            s['can_idle']=not api('/api/can/state')['running']
        except Exception as e:s['uart_ok']=False;s['bench']={'unreachable':str(e)}
        if all(x['status']=='stopped' and x['pid']==0 for x in p.values()) and s.get('uart_ok') and u['pid'] and SESSION.exists() and {x[0] for x in r[uart]}=={u['pid']} and all(x[0]==u['pid'] for x in r[spi]):s['token']=server_token(TOKEN)
    return s
def why_not_ready(s):
    """Plain reason the bench is not ready, from a state() snapshot."""
    u=s.get('service',{});b=s.get('bench',{})
    if u.get('status')!='active':return '검사 서버가 실행되지 않음/종료됨 (Pi: journalctl -u dsmc-bench -n 30)'
    if 'unreachable' in b:return '검사 서버 HTTP 응답 없음: '+b['unreachable'][:120]
    if not b.get('ok') or b.get('age',99)>=2:return f"STM32 응답 없음 (UART {b.get('port')}, 보드 {s.get('board')}): {b.get('error') or '응답 지연'} — 보드 선택·UART 배선·STM32 전원 확인"
    c=int(b.get('coils') or 0)
    if c&384:return f'모터가 대기 상태가 아님: C7(구동)={c>>7&1}, C8={c>>8&1}'
    if b.get('busy') or b.get('fault'):return '검사 서버 모터 상태 busy/fault: '+str(b.get('message'))[:120]
    return 'UART/SPI 점유 확인 실패: '+json.dumps(s.get('owners',{}),ensure_ascii=False)[:200]
def wait_for(check,seconds=8,stage=''):
    end=time.monotonic()+seconds
    while True:
        if check():return
        if time.monotonic()>=end:raise RuntimeError('State verification timeout' + (': '+stage if stage else '') + '; check status before retry')
        time.sleep(.3)
def stopped(original=None):
    p=checked_processes(original) if original is not None else processes()
    return all(r['status']=='stopped' and r['pid']==0 for r in p.values())
def free():return not any(resources().values())
def enter(board=None):
    if clone_running():raise RuntimeError('SD 복제 중 — 복제가 끝난 뒤 다시 시도하세요')
    global _board
    if SESSION.exists():raise RuntimeError('Maintenance session already exists; use status / restore, do not overwrite original state')
    if board is None:
        board,src=detect_board()
        if board is None:raise RuntimeError('보드 자동 감지 실패('+src+') — 보드를 1.3 / 1.8 중 직접 선택하세요')
    if board not in BOARDS:raise RuntimeError('Unknown board '+str(board))
    global _HINT
    _HINT=None          # discover every PM2 daemon first
    if service()['status'] not in ('inactive','failed'):raise RuntimeError('Bench service already running')
    p=processes()
    bad={n:r['status'] for n,r in p.items() if r['status'] not in ('online','stopped','errored')}
    if bad:raise RuntimeError('PM2 상태 전환 중 '+str(bad)+'; 잠시 후 다시 시도하세요')
    _board=board   # set only after the pre-checks; owner checks below use this board's UART
    original_owners=owner_names(p,resources())
    # An errored (crash-looping) program is stopped for the bench and left stopped on restore.
    original={n:('stopped' if r['status']=='errored' else r['status']) for n,r in p.items()}
    errored=[n for n,r in p.items() if r['status']=='errored']
    users=sorted({r['user'] for r in p.values()})
    fd=os.open(SESSION,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump({'original':original,'original_owners':original_owners,'errored':errored,'board':board,'started':False,'bench_seen':False,'users':users},f);f.flush();os.fsync(f.fileno())
    _HINT=set(users)
    checked_processes(original)
    # one pm2 call per PM2 user for all programs (instead of one call + one check per program)
    for user in users:
        names=[n for n,r in p.items() if r['user']==user and r['status'] in ('online','errored')]
        if names:pm2(user,'stop',*names)
    wait_for(lambda:stopped(original),stage='PM2 stop');wait_for(free,stage='UART/SPI release')
    # Record intent before start, so unexpected death cannot be mistaken for a pre-start failure.
    j=json.loads(SESSION.read_text());j['started']=True
    tmp=SESSION.with_suffix('.tmp');tmp.write_text(json.dumps(j));os.chmod(tmp,0o600);os.replace(tmp,SESSION)
    # The unit reads board / UART from this file (EnvironmentFile); without it the unit refuses to start.
    tmp=ENV.with_suffix('.tmp');tmp.write_text(f'DSMC_BOARD={board}\nDSMC_PORT={BOARDS[board]}\n');os.chmod(tmp,0o600);os.replace(tmp,ENV)
    run('systemctl','start',UNIT)
    last={};auto_err={}
    def ready():
        s=state();last['s']=s;return bool(s.get('token') and s.get('motor_idle'))
    def bench_up():   # cheap first: only the bench HTTP state (a full state() runs pm2 jlist + a /proc scan, several s on a Pi)
        try:d=api('/api/state');return bool(d.get('ok') and d.get('age',99)<2)
        except Exception:return False
    try:
        wait_for(lambda:service()['status']=='active' and bench_up(),30,'bench start / UART response')
        j=json.loads(SESSION.read_text());j['bench_seen']=True
        # A movement production started keeps running inside the STM32 after PM2 stop: stop it (the safe direction)
        # with the bench's verified STOP (C16, then C7/C8 must read off) instead of failing the start.
        try:
            d=api('/api/state')
            if d.get('ok') and d['coils']&384 and not d['motor']['busy']:
                j['auto_stopped']=True
                api('/api/motor',{'action':'stop','confirmed':True})
        except Exception as e:auto_err['e']=str(e)
        tmp=SESSION.with_suffix('.tmp');tmp.write_text(json.dumps(j));os.chmod(tmp,0o600);os.replace(tmp,SESSION)
        wait_for(ready,30,'bench owners / motor idle')
    except Exception:          # incl. pm2 timeouts / JSON errors: never leave production stopped silently
        try:snap=state()
        except Exception:snap=last.get('s',{})
        reason=why_not_ready(snap)
        try:
            if json.loads(SESSION.read_text()).get('auto_stopped'):
                reason+=' · 운영 프로그램이 남긴 모터 동작을 자동 STOP 시도함'+(f' (STOP 요청 실패: {auto_err["e"]})' if 'e' in auto_err else '')
        except (OSError,ValueError):pass
        # Do not leave production stopped: roll back to the saved original state automatically.
        try:restore();back='운영 프로그램을 원래 상태로 자동 복구했습니다'
        except Exception as e:back='자동 복구 실패: '+str(e)+' — [운영 복구]를 다시 누르거나 관리자 확인'
        raise RuntimeError(f'검사 시작 실패: {reason}. {back}.') from None
def clone_running():
    try:
        import sd_clone
        return sd_clone.running()
    except Exception:
        return False
def restore():
    global _HINT
    if clone_running():raise RuntimeError('SD 복제 중 — 복제가 끝난 뒤(또는 [복제 중지] 후) 운영 복구하세요')
    if not SESSION.exists():raise RuntimeError('No saved maintenance session; original PM2 state unknown')
    j=json.loads(SESSION.read_text());u=service()
    if 'users' in j:_HINT=set(j['users'])
    checked_processes(j['original'])
    if 'original_owners' not in j:raise RuntimeError('Legacy maintenance session; restore with original server version / administrator')
    if u['status']=='active':
        if not stopped(j['original']):raise RuntimeError('PM2 changed during bench session; physical isolation / admin check required')
        s=state()
        if 'unreachable' in s.get('bench',{}):
            if j.get('bench_seen',True):raise RuntimeError('검사 서버 응답 없음 — 모터 상태 확인 불가; 물리 전원 확인 후 관리자 복구')
            s={'bench_idle':True,'can_idle':True}       # never answered: it never moved anything
        if not s.get('bench_idle') or not s.get('can_idle'):raise RuntimeError('Motor or CAN busy / STOP not confirmed; stop tests first')
        # Atomically reject new test requests before terminating bench service.
        try:qok=api('/api/service/quiesce',{}).get('ok')
        except Exception as e:
            if j.get('bench_seen',True):raise RuntimeError('Bench quiesce rejected: '+str(e)) from None
            qok=True                                    # bench never answered: nothing to quiesce
        if not qok:raise RuntimeError('Bench quiesce rejected')
        j['quiesced']=True
        tmp=SESSION.with_suffix('.tmp');tmp.write_text(json.dumps(j));os.chmod(tmp,0o600);os.replace(tmp,SESSION)
        run('systemctl','stop',UNIT)
    elif j['started'] and not j.get('quiesced') and j.get('bench_seen',True):
        # The bench answered at some point and then died: it may have been mid-motion. Old sessions (no flag) count as seen.
        raise RuntimeError('Bench ended unexpectedly; physical isolation and administrator recovery required')
    wait_for(lambda:service()['status'] in ('inactive','failed'),stage='bench service stop')   # a crashed unit stays 'failed'
    # Partial stop may leave an original service running; do not kill or restart it.
    allowed={r['pid'] for n,r in checked_processes(j['original']).items() if j['original'][n]=='online' and r['status']=='online' and r['pid']}
    if any(pid not in allowed for entries in resources().values() for pid,_ in entries):raise RuntimeError('Unexpected UART/SPI owner during restore')
    j['quiesced']=True
    tmp=SESSION.with_suffix('.tmp');tmp.write_text(json.dumps(j));os.chmod(tmp,0o600);os.replace(tmp,SESSION)
    # A retry after a partially completed restore may see already-online originals.
    p=checked_processes(j['original'])
    todo={}
    for name,original in j['original'].items():
        if original=='stopped' and p[name]['status']!='stopped':raise RuntimeError('Originally stopped service changed: '+name)
        if original=='online' and p[name]['status']=='stopped':todo.setdefault(p[name]['user'],[]).append(name)
        elif original=='online' and p[name]['status']!='online':raise RuntimeError('Unexpected restore status '+name)
    for user,names in todo.items():pm2(user,'restart',*names)   # one call per PM2 user
    wait_for(lambda:all(r['status']==j['original'][n] and (r['pid']>0 if r['status']=='online' else r['pid']==0) for n,r in checked_processes(j['original']).items()),stage='original PM2 states')
    # Verify the restored program owns the expected device, not merely PM2 ONLINE.
    def restored_ports():
        p=checked_processes(j['original']);r=resources()
        # Compare observed pre-test ownership by verified program name, not stale PID.
        current=owner_names(p,r)
        for path in ports():
            # An originally free port is valid. Do not invent an owner from a PM2 name.
            expected=set(j['original_owners'][path])
            if not expected.issubset(current[path]):return False
        return True
    wait_for(restored_ports,12,'original observed UART/SPI owners')
    SESSION.unlink()
    try:ENV.unlink()
    except FileNotFoundError:pass
def acquire_lock(f,kind,seconds):
    end=time.monotonic()+seconds
    while True:
        try:fcntl.flock(f,kind|fcntl.LOCK_NB);return
        except BlockingIOError:
            if time.monotonic()>=end:raise RuntimeError('다른 검사 시작/복구 작업이 진행 중입니다 — 잠시 후 다시 시도 (다른 DSMC PRODUCT TOOL 창이 열려 있는지 확인)')
            time.sleep(.2)
CLONE_ACTIONS=('clone-scan','clone-status','clone-cancel','clone-start-sda','clone-start-sdb','clone-start-sdc','clone-start-sdd')
def clone_main(action):
    # SD clone: light and separate from the PM2 state machine (no heavy state(), no control lock while copying)
    import sd_clone
    try:
        if action=='clone-scan':r=sd_clone.scan()
        elif action=='clone-status':r={'clone':sd_clone.read_state()}
        elif action=='clone-cancel':r={'clone':sd_clone.cancel()}
        else:r={'clone':sd_clone.start(action[len('clone-start-'):],SESSION.exists())}
        print(json.dumps({'ok':True,**r},ensure_ascii=False))
    except Exception as e:
        print(json.dumps({'ok':False,'error':str(e)},ensure_ascii=False))
def main():
    if os.geteuid()!=0 or len(sys.argv)!=2 or sys.argv[1] not in ('status','enter','enter-1.3','enter-1.8','restore')+CLONE_ACTIONS:raise SystemExit(2)
    if sys.argv[1].startswith('clone-'):return clone_main(sys.argv[1])
    try:
        with open('/run/dsmc-bench-control.lock','a') as f:
            action=sys.argv[1]
            global _HINT
            if SESSION.exists():
                try:_HINT=set(json.loads(SESSION.read_text())['users'])
                except (OSError,ValueError,KeyError):_HINT=None
            # status only reads: shared lock, several may run at once. enter/restore: exclusive.
            # Wait instead of failing at once (a status pass takes several seconds on a Pi; two PC windows may overlap).
            acquire_lock(f,fcntl.LOCK_SH if action=='status' else fcntl.LOCK_EX,30 if action=='status' else 90)
            if action=='enter':enter()
            elif action.startswith('enter-'):enter(action[6:])
            elif action=='restore':restore()
            print(json.dumps({'ok':True,**state()}))
    except Exception as e:
        try:s=state()
        except Exception:s={}
        print(json.dumps({'ok':False,'error':str(e),**s}))
if __name__=='__main__':main()
