"""Bench movement via existing production sequence (DSMC V1.8 / STM32 FW 3.x-4.x). Not a safety controller."""
import threading,time,struct,re
from dsmc_test import frame,crc16,ProtocolError,DemoLink,identity_ok,BOARD_INFO

COILS={16,20,21,24,25,26,27,28}
LEASE=2.0
# Long finite bench target; no verified firmware unlimited sentinel.
BENCH_TARGET=32767
# FW >= 0x4000 moved overcurrent / F.G supervision from the MCU to the Pi server
# (deepscan.dsmc/motor_protection.js). Production is stopped during bench mode, so the
# bench server applies the same thresholds. Manual mode in production = stop, no auto retry.
REMOTE_PROTECTION_MIN_FW=0x4000
OC_LIMIT_MA=1250;OC_DEBOUNCE=.25;OC_BLANKING=1.0
FG_TIMEOUT=1.5

def write(c,fc,addr,val):
    tx=frame(struct.pack('>BBHH',c.sid,fc,addr,val));rx=b''
    try:
        rx=c.link.exchange(tx)
        if rx!=tx or crc16(rx)!=0:raise ProtocolError('FC%02X echo missing or invalid'%fc)
        c.log('CONTROL','ACK',f'{"C" if fc==5 else "R"}{addr}={val}',tx.hex(' '),rx.hex(' '))
    except Exception as e:c.log('CONTROL','FAIL',str(e),tx.hex(' '),rx.hex(' '));raise

def write_coil(c,addr,val):
    if addr not in COILS or type(val) is not bool:raise ValueError('Write not allowlisted')
    write(c,5,addr,0xff00 if val else 0)

def bit(b,n):return bool(b&(1<<n))
def odometry(r,i):return struct.unpack('<i',struct.pack('<HH',r[i],r[i+1]))[0]

class BenchDemo(DemoLink):
    def __init__(self,fw=0x4000):super().__init__();self.fw=fw;self.b=0x102e;self.b|=1<<5;self.n=0;self.target=0;self.current_ma=None;self.stall=False
    def exchange(self,tx):
        sid,fc=tx[:2]
        if fc==6:
            addr,self.target=struct.unpack('>HH',tx[2:6]);assert addr==13;return tx
        if fc==5:
            addr,v=struct.unpack('>HH',tx[2:6]);assert addr in COILS and v in (0,0xff00);v=bool(v)
            if addr==16:self.b&=~((1<<7)|(1<<8))
            elif addr in (20,21) and v:
                self.b|=(1<<7)|(1<<8);self.b=(self.b|64) if addr==20 else (self.b&~64)
            else:self.b=(self.b|(1<<addr)) if v else (self.b&~(1<<addr))
            if addr==25:self.b=(self.b|1024) if v else (self.b&~1024)
            if addr==24:self.b|=512
            self.motion=bool(self.b&128);return tx
        if fc==1:
            start,n=struct.unpack('>HH',tx[2:6]);data=((self.b>>start)&((1<<n)-1)).to_bytes((n+7)//8,'little');return frame(bytes([sid,fc,len(data)])+data)
        if fc==3:
            start,n=struct.unpack('>HH',tx[2:6]);self.n+=int(bool(self.motion));mv=bool(self.motion);cur=(self.current_ma if self.current_ma is not None else 420) if mv else 0;r=[0x4c52,self.fw,1,4,301,57,57,self.n,0,0,1 if mv and not self.stall else 0,0,0,self.target,0,30,0,0,291,0,cur,2,50,25,(49 if self.stall else 30) if mv else 0,cur*3 if mv else 0,3072,300,0,0,0,0];data=struct.pack('>'+str(n)+'H',*r[start:start+n]);return frame(bytes([sid,fc,len(data)])+data)
        return super().exchange(tx)

class Motor:
    def __init__(self,enabled,aux=False,reset=False,board=None):
        self.board=board
        self.enabled=enabled;self.aux=aux;self.reset=reset;self.lock=threading.RLock();self.cancel=threading.Event();self.pending=None;self.busy=False;self.fault=False;self.run_id=None;self.lease=0.;self.message='방향 선택 후 START | STOP 또는 MCU 보호 정지까지' if enabled else 'Read only: --enable-motor required'
    def snapshot(self):
        with self.lock:return dict(enabled=self.enabled,aux=self.aux,reset=self.reset,busy=self.busy,fault=self.fault,message=self.message,control_mode='movement-v38',max_run=None,protection=dict(overcurrent_ma=OC_LIMIT_MA,debounce_s=OC_DEBOUNCE,blanking_s=OC_BLANKING,fg_timeout_s=FG_TIMEOUT,remote_min_fw=REMOTE_PROTECTION_MIN_FW))
    def submit(self,action,confirmed=False,run_id=None):
        with self.lock:
            if not self.enabled:raise ValueError('Control disabled')
            if action=='stop':
                self.cancel.set()
                if not self.busy:self.pending='stop';self.busy=True
                self.message='STOP 요청';return
            if action=='heartbeat':
                if not self.busy or self.run_id is None or self.run_id!=run_id or self.cancel.is_set() or time.monotonic()>=self.lease:raise ValueError('No active run lease')
                self.lease=time.monotonic()+LEASE;return
            if action not in ('start_cw','start_ccw','charge_on','charge_off','rpi_reset') or confirmed is not True:raise ValueError('Bench confirmation required')
            if action.startswith('charge') and not self.aux:raise ValueError('Charge control requires --enable-aux')
            if action=='rpi_reset' and not self.reset:raise ValueError('RPI RESET requires --enable-rpi-reset')
            if self.busy or self.fault:raise ValueError('Busy or unverified STOP: physical power cut / check required')
            if action.startswith('start_'):
                if not isinstance(run_id,str) or not re.fullmatch('[0-9a-f]{32}',run_id):raise ValueError('Missing run ID')
                self.run_id=run_id;self.lease=time.monotonic()+LEASE
            self.cancel.clear();self.pending=action;self.busy=True;self.message='Queued '+action.upper()
    def take(self):
        with self.lock:a=self.pending;self.pending=None;return a
    def note(self,s):
        with self.lock:self.message=s
    def stop_motor(self,c):
        for _ in range(2):
            try:write_coil(c,16,True)
            except Exception:continue
            end=time.monotonic()+.7
            while time.monotonic()<end:
                try:
                    b=c.coils()
                    if not bit(b,7) and not bit(b,8):return True
                except Exception:pass
                time.sleep(.04)
        return False
    def execute(self,c,action,sample,shutdown):
        need_stop=False;stopped=False;problem='';result='';motion=False;tacho=False;old_target=None;target_written=False;last_sample=None
        is_run=action.startswith('start_')
        def check_cancel():
            if self.cancel.is_set() or shutdown.is_set():raise ProtocolError('STOP 요청')
            if is_run:
                with self.lock:
                    if time.monotonic()>=self.lease:raise ProtocolError('GUI 연결 유지 신호 없음: 자동 정지')
        def interlock(b,current=None):
            detected=[name for n,name in [(1,'ZERO'),(2,'START'),(3,'END')] if not bit(b,n)]
            if detected:raise ProtocolError('마그네틱 센서 감지: '+', '.join(detected))
            if not bit(b,12):raise ProtocolError('MOTOR POWER DET LOW')
            if current is not None and bit(b,5)!=current:raise ProtocolError('CURRENT SENSE 상태 변화')
        try:
            if action=='stop' or self.cancel.is_set() or shutdown.is_set():need_stop=True;return
            sid,run,ident=c.ident();b,r=sample()
            c.log('IDENTITY','INFO',f'FC11 sid={sid} run={run} id={ident!r}; RTU_TYPE=0x{r[0]:04X} SW=0x{r[1]:04X}')
            if sid!=c.sid or not identity_ok(r):raise ProtocolError(f'보드 식별 불일치 (FC11 ID={sid}, RTU_TYPE=0x{r[0]:04X}, SW=0x{r[1]:04X}; 기대 ID={c.sid}, 0x4C52, FW 3.x/4.x)')
            want=BOARD_INFO.get(self.board,{}).get('fw_major')
            if want is not None and r[1]>>12!=want:raise ProtocolError(f'보드 선택 {self.board}인데 STM32 FW {r[1]>>12}.x (0x{r[1]:04X}) — 보드 선택을 확인하세요')
            remote=r[1]>=REMOTE_PROTECTION_MIN_FW
            if bit(b,7) or bit(b,8):need_stop=True;raise ProtocolError('Motor not idle; stopping instead')
            check_cancel()
            if is_run:
                direction=action=='start_cw';interlock(b);current=bit(b,5);initial=(r[7],r[8]);need_stop=True
                if r[1]>=REMOTE_PROTECTION_MIN_FW and (bit(b,31) or bit(b,32)):raise ProtocolError('MCU 보호 플래그가 이미 켜져 있음(C31 과전류 / C32 F.G) — 원인 확인 후 MCU 리셋 필요')
                # R13 is a finite 16-bit target. Avoid signed overflow and undocumented zero sentinel.
                target=BENCH_TARGET;old_target=r[13]
                write_coil(c,27,False);b,r=sample();check_cancel();interlock(b,current)
                if bit(b,27) or bit(b,7) or bit(b,8):raise ProtocolError('MANUAL / idle feedback mismatch')
                # FW 4.x production clears a latched OVERRUN_STOP before every new motion (FW 3.x / V1.3 never wrote C28).
                if remote:
                    write_coil(c,28,False);b,r=sample();check_cancel();interlock(b,current)
                    if bit(b,28):raise ProtocolError('OVERRUN STOP(C28) 해제 실패')
                write_coil(c,26,False);check_cancel();target_written=True;write(c,6,13,target);b,r=sample();check_cancel();interlock(b,current)
                if r[13]!=target or bit(b,7) or bit(b,8) or bit(b,26):raise ProtocolError('목표 거리 / SOFT STOP / idle 피드백 불일치')
                write_coil(c,20 if direction else 21,True);started=time.monotonic();startup=started+.9;oc_since=None;fg_since=None;peak=0
                self.note(('CW' if direction else 'CCW')+' START 요청 · STOP 가능')
                while True:
                    check_cancel();b,r=sample();last_sample=(b,r);interlock(b,current);tacho|=(r[7],r[8])!=initial
                    if remote and (bit(b,31) or bit(b,32)):raise ProtocolError('MCU 보호 플래그: '+', '.join(n for k,n in ((31,'OVERCURRENT'),(32,'F.G FAULT')) if bit(b,k)))
                    if remote and bit(b,7):
                        now=time.monotonic();peak=max(peak,r[20])
                        if now-started>=OC_BLANKING and r[20]>=OC_LIMIT_MA:
                            oc_since=oc_since or now
                            if now-oc_since>=OC_DEBOUNCE:raise ProtocolError(f'과전류 자동 정지: R20={r[20]} mA ≥ {OC_LIMIT_MA} mA ({OC_DEBOUNCE*1000:.0f} ms 지속)')
                        else:oc_since=None
                        if r[24]>=max(0,r[22]-1) and r[10]==0:
                            fg_since=fg_since or now
                            if now-fg_since>=FG_TIMEOUT:raise ProtocolError(f'F.G 펄스 없음 자동 정지: 최대 DUTY(R24={r[24]})에서 속도 0 ({FG_TIMEOUT:.1f} s 지속, 구속 의심)')
                        else:fg_since=None
                    if bit(b,7):
                        if bit(b,6)!=direction or not bit(b,8):raise ProtocolError('방향 / 구동 전원 피드백 불일치')
                        motion=True;self.note(('CW' if direction else 'CCW')+' RUNNING · STOP 가능')
                    elif motion:result='MCU 자체 정지 (거리 / 내부 조건 미확정)';break
                    elif time.monotonic()>=startup:raise ProtocolError('START 피드백 없음 (C7=0)')
                    self.cancel.wait(.04)
                result+=f' | encoder changed={tacho}'+(f' | 최대 전류 {peak} mA' if remote else '')
            elif action.startswith('charge'):
                write_coil(c,25,action=='charge_off');b,r=sample()
                if bit(b,10)!=(action=='charge_off'):raise ProtocolError('C10 charge nON feedback mismatch')
                result='CHARGE logic confirmed; verify actual voltage'
            elif action=='rpi_reset':write_coil(c,24,True);result='RPI RESET command echoed; hardware unverified'
        except Exception as e:problem=str(e)
        finally:
            if last_sample is not None:
                b,r=last_sample
                c.log('MOTOR_LAST','CHECK',f'C1~4={(b>>1)&15:04b}; C7={int(bit(b,7))}; C8={int(bit(b,8))}; C28={int(bit(b,28))}; C31={int(bit(b,31))}; C32={int(bit(b,32))}; R13={r[13]}; R07={r[7]}; R08={r[8]}; R10={r[10]}; R20={r[20]}mA; R24={r[24]}; R28~31={r[28:32]}')
            if need_stop or self.cancel.is_set():need_stop=True;stopped=self.stop_motor(c)
            restore_failed=False
            if stopped and target_written:
                try:
                    write(c,6,13,old_target)
                    if c.registers()[13]!=old_target:raise ProtocolError('R13 readback mismatch')
                except Exception as e:
                    restore_failed=True;problem+=' | R13 원래값 복구 실패: '+str(e)
            with self.lock:
                if need_stop and not stopped:self.fault=True;self.message='STOP UNVERIFIED - CUT PHYSICAL MOTOR POWER NOW | '+problem
                elif restore_failed:self.fault=True;self.message='STOP 확인 / R13 복구 실패 — 관리자 확인 | '+problem
                else:self.message=(' | '.join(x for x in (result,problem,'STOP logic confirmed' if need_stop else '') if x) or 'No command sent')
                self.busy=False;self.run_id=None;self.cancel.clear()
