#!/usr/bin/env python3
# DSMC PCB V1.8 (STM32 FW 3.x/4.x) bench diagnostics; default read-only, optional guarded motor pulse.
import argparse, csv, datetime, glob, os, pathlib, select, signal, stat, struct, sys, time

BITS = {0:'READY',1:'ZP / PA4',2:'SP / PA5',3:'EP / PA6',4:'ESP / PA7',5:'OCD / PB13',6:'DIR (1=CW) / PB8',7:'START / PB7',8:'MOTOR_PWR_EN / PB6',9:'RPI_RESET / PB15',10:'CHARGER_nON / PB14',11:'DOCKING',12:'MOTOR_PWR_DET / PA8',26:'SOFT_STOP',27:'AUTO (0=MANUAL)',28:'OVERRUN_STOP',30:'MOTOR_PROTECT_ACTIVE',31:'MOTOR_OVERCURRENT',32:'MOTOR_FG_FAULT',33:'MOTOR_POWER_CYCLE'}
REGS = {0:'RTU_TYPE',1:'SW_VERSION',2:'MODBUS_ID',3:'BAUDRATE',4:'ADC_CONTACT',5:'ADC_BAT_PLUS',6:'ADC_BAT_MINUS',7:'ENCODER_L',8:'ENCODER_H',9:'MAIN_LOOPTIME',10:'VELOCITY (pulse/50ms)',11:'DIST_ZP_TO_EP',12:'DIST_EP_TO_ZP',13:'TARGET_DIST',14:'DIST_EP_TO_SP',15:'ADJ_DOCKING',16:'LAST_HALL (1ZP 2SP 3EP 4ESP)',17:'HALL_CHATTER',18:'ADC_BATTERY',19:'DEEPSWITCH_ID',20:'MOTOR_CURRENT_MA',21:'ANSWER_DELAY',22:'MAX_DUTY',23:'MIN_DUTY',24:'DUTY',25:'MOTOR_CURRENT_ADC',26:'RESET_SRC',27:'WDT_TIMEOUT',28:'FW_TOTAL_L',29:'FW_TOTAL_H',30:'BW_TOTAL_L',31:'BW_TOTAL_H'}
# PCB V1.3 / FW 3.x labels (kept from the V1.3 tool; C26/C27 used by the movement sequence)
BITS_13 = {1:'ZERO / PA4',2:'START / PA5',3:'END / PA6',5:'CURRENT_SENSE / PB13',6:'CW_CCW / PB8',7:'ST_SP / PB7',8:'MOTOR_PWR_EN / PB6',9:'RPI_RESET / PB15',10:'DOCKER_ON_OFF / PB14',12:'MOTOR_PWR_DET / PA8',26:'SOFT_STOP',27:'AUTO (0=MANUAL)'}
REGS_13 = {0:'ID raw 0',1:'SW_VERSION',2:'Slave ID default field',3:'Baud selector',4:'ADC scaled A (candidate 0.01 V)',5:'ADC-derived B (raw)',6:'ADC-derived C (raw)',7:'TACHO timer counter',9:'Loop time (candidate ms)',10:'TACHO delta (candidate)',13:'TARGET_DIST',18:'ADC scaled D (candidate 0.01 V)',24:'PWM timer compare raw',26:'Reset flags (raw)'}
# board -> STM32 UART, FW major, coils read (FW 3.x answers C0..C31; FW 4.x C0..C63), labels
BOARD_INFO = {'1.3':dict(port='/dev/ttyAMA1',fw_major=3,coils=32,bits=BITS_13,regs=REGS_13),
              '1.8':dict(port='/dev/serial0',fw_major=4,coils=64,bits=BITS,regs=REGS)}
RTU_TYPE=0x4C52
SUPPORTED_FW_MAJOR=(3,4)
def identity_ok(r):
    """RTU type 'LR' and SW_VERSION major 3 or 4 (V1.8 board runs 0x4000)."""
    return len(r)>=2 and r[0]==RTU_TYPE and (r[1]>>12) in SUPPORTED_FW_MAJOR

class ProtocolError(Exception): pass

def crc16(data):
    c=0xffff
    for v in data:
        c ^= v
        for _ in range(8): c=(c>>1)^0xa001 if c&1 else c>>1
    return c

def frame(body): return body+struct.pack('<H',crc16(body))
def request(sid,fc,start=0,count=0):
    if not 1<=sid<=247 or fc not in (1,3,17): raise ValueError('read-only functions 01/03/11 only')
    if fc!=17 and not (0<=start and 1<=count and start+count<=(64 if fc==1 else 32)): raise ValueError('range')
    return frame(bytes([sid,fc])+(struct.pack('>HH',start,count) if fc!=17 else b''))

def decode(rx,sid,fc,expected=None):
    if len(rx)<5 or crc16(rx)!=0: raise ProtocolError('bad length / CRC: '+rx.hex(' '))
    if rx[0]!=sid: raise ProtocolError('wrong slave ID')
    if rx[1]==fc|0x80:
        if len(rx)!=5: raise ProtocolError('invalid exception')
        raise ProtocolError('Modbus exception 0x%02X'%rx[2])
    if rx[1]!=fc or len(rx)!=rx[2]+5: raise ProtocolError('wrong function / byte count')
    if expected is not None and rx[2]!=expected: raise ProtocolError('unexpected payload size')
    return rx[3:-2]

def ports():
    return sorted(set(p for pattern in ('/dev/serial[0-9]*','/dev/ttyAMA*','/dev/ttyS[0-9]*','/dev/ttyUSB*','/dev/ttyACM*') for p in glob.glob(pattern) if os.path.exists(p)))

def owners(port):
    target=os.stat(port).st_rdev; result=[]; inaccessible=0
    for d in glob.glob('/proc/[0-9]*/fd'):
        pid=int(d.split('/')[2])
        if pid==os.getpid(): continue
        try: entries=os.listdir(d)
        except PermissionError: inaccessible+=1; continue
        except OSError: continue
        for fd in entries:
            try:
                s=os.stat(d+'/'+fd)
                if stat.S_ISCHR(s.st_mode) and s.st_rdev==target:
                    cmd=pathlib.Path('/proc/%d/comm'%pid).read_text().strip()
                    result.append((pid,cmd)); break
            except OSError: pass
    return result,inaccessible

class SerialLink:
    def __init__(self,port,baud,timeout):
        import termios as t, fcntl
        self.t=t; self.timeout=timeout; self.fd=None
        busy,hidden=owners(port)
        if busy: raise RuntimeError('UART already open: %s. Stop owner safely first.'%busy)
        if hidden: raise RuntimeError('Cannot inspect all UART owners; run with sudo.')
        self.fd=os.open(port,os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd,t.TIOCEXCL)
            self.old=t.tcgetattr(self.fd); a=t.tcgetattr(self.fd)
            a[0]=0; a[1]=0; a[2]=t.CS8|t.CREAD|t.CLOCAL; a[3]=0
            a[4]=a[5]=getattr(t,'B'+str(baud)); a[6][t.VMIN]=0; a[6][t.VTIME]=0
            t.tcsetattr(self.fd,t.TCSANOW,a)
            t.tcflush(self.fd,t.TCIOFLUSH)
        except BaseException: self.close(); raise
    def exchange(self,tx):
        t=self.t; time.sleep(.005); t.tcflush(self.fd,t.TCIFLUSH)
        if os.write(self.fd,tx)!=len(tx): raise ProtocolError('short UART write')
        t.tcdrain(self.fd); end=time.monotonic()+self.timeout; rx=bytearray()
        while time.monotonic()<end:
            if not select.select([self.fd],[],[],max(0,end-time.monotonic()))[0]: break
            try: chunk=os.read(self.fd,256)
            except BlockingIOError: continue
            if not chunk: continue
            rx.extend(chunk)
            if len(rx)>=3:
                n=5 if rx[1]&0x80 else 8 if rx[1] in (5,6) else rx[2]+5
                if len(rx)>=n: break
        if not rx: raise ProtocolError('no response / timeout')
        return bytes(rx)
    def close(self):
        if self.fd is not None:
            try:
                if hasattr(self,'old'): self.t.tcsetattr(self.fd,self.t.TCSANOW,self.old)
            finally: os.close(self.fd); self.fd=None

class DemoLink:
    def __init__(self): self.i=0; self.motion=0
    def exchange(self,tx):
        assert crc16(tx)==0
        sid,fc=tx[:2]
        if fc==17: data=b'\x01\xff0.0.0.0'
        elif fc==3:
            start,n=struct.unpack('>HH',tx[2:6]); vals=[0x4c52,0x4000,1,4,248,250,250,0]+[0]*24
            if self.motion: vals[7]=self.i; vals[24]=30
            data=struct.pack('>'+str(n)+'H',*vals[start:start+n])
        elif fc==1:
            start,n=struct.unpack('>HH',tx[2:6]); self.i+=1
            v=(1<<1)|(1<<2)|(1<<3)|(1<<10)|(1<<12)
            if self.motion: v|=(1<<self.motion)|(1<<7)|(1<<8)
            elif self.i%20>=10: v^=(1<<1)|(1<<2)|(1<<3)
            data=((v>>start)&((1<<n)-1)).to_bytes((n+7)//8,'little')
        elif fc==5:
            addr,val=struct.unpack('>HH',tx[2:6]); assert addr in (16,20,21) and val==0xff00
            self.motion=0 if addr==16 else addr
            return tx
        else: raise AssertionError('unsupported function')
        return frame(bytes([sid,fc,len(data)])+data)
    def close(self): pass

class Client:
    def __init__(self,link,sid,log,coil_count=64): self.link=link; self.sid=sid; self.log=log; self.coil_count=coil_count
    def read(self,fc,start=0,count=0):
        tx=request(self.sid,fc,start,count); rx=b''
        try:
            rx=self.link.exchange(tx)
            expected=(count+7)//8 if fc==1 else count*2 if fc==3 else None
            data=decode(rx,self.sid,fc,expected); self.log('FRAME','OK',f'FC={fc:02X}',tx.hex(' '),rx.hex(' ')); return data
        except Exception as e:
            self.log('FRAME','FAIL',str(e),tx.hex(' '),rx.hex(' ')); raise
    def registers(self): return list(struct.unpack('>32H',self.read(3,0,32)))
    def coils(self): return int.from_bytes(self.read(1,0,self.coil_count),'little')  # V1.8/FW4: C0..C63, V1.3/FW3: C0..C31
    def ident(self):
        b=self.read(17)
        if len(b)<2: raise ProtocolError('short slave ID data')
        return b[0],b[1],b[2:].decode('ascii',errors='replace')

# These three commands are inferred from the exact supplied BIN. No arbitrary writes.
# FC05 addresses are zero-based: 16 -> stop, 20/21 -> motion routines.
def motor_command(c,addr):
    if addr not in (16,20,21): raise ValueError('motor command not allowlisted')
    tx=frame(struct.pack('>BBHH',c.sid,5,addr,0xff00)); rx=b''
    try:
        rx=c.link.exchange(tx)
        if rx!=tx or crc16(rx)!=0: raise ProtocolError('no valid FC05 echo')
        c.log('MOTOR_CMD','ACK',f'C{addr}=1',tx.hex(' '),rx.hex(' '))
    except Exception as e:
        c.log('MOTOR_CMD','FAIL',str(e),tx.hex(' '),rx.hex(' ')); raise

def motor_pulse(c,log,addr,confirm=True):
    print('EXPERIMENTAL motor pulse. Hardware not validated. Disconnect mechanical load.')
    print('Use a guarded bench, independent physical 24V E-STOP, and an operator at the switch.')
    print('Software stop is NOT guaranteed on UART loss, crash, power loss or wrong firmware.')
    if confirm and input('Type BENCH SAFE to continue: ')!='BENCH SAFE': return False
    sid,run,identification=c.ident(); r=c.registers(); b=c.coils()
    if sid!=c.sid or not identity_ok(r):
        raise ProtocolError('BIN identity candidate mismatch; no motion command sent')
    if (b & 0x00ff0180) or not (b&(1<<12)) or (b&0x0e)!=0x0e or b&(1<<28):
        raise ProtocolError('not idle / power detect / sensor / fault interlock; no motion command sent')
    # Identity is a compatibility check, not proof that the flashed bytes are identical.
    initial=r[7]; current=(b>>5)&1; seen_motion=False; seen_tacho=False; problem=None; stopped=False
    old_timeout=getattr(c.link,'timeout',None)
    if old_timeout is not None: c.link.timeout=min(old_timeout,.2)
    try:
        try:
            start=time.monotonic(); motor_command(c,addr)
            while time.monotonic()-start<1.0:
                b=c.coils(); r=c.registers()
                seen_motion|=bool(b&(1<<7) and b&(1<<8)); seen_tacho|=r[7]!=initial
                print(f'ST={(b>>7)&1} PWR={(b>>8)&1} TACHO={r[7]} PWM={r[24]}')
                log('MOTOR_SAMPLE','CHECK',f'coils=0x{b:08X} tach={r[7]} pwm={r[24]}')
                if not b&(1<<12) or (b&0x0e)!=0x0e or b&(1<<28) or ((b>>5)&1)!=current:
                    raise ProtocolError('input changed / protection candidate, stopping')
                time.sleep(.05)
        except (Exception,KeyboardInterrupt) as e: problem=str(e) or 'interrupted'
        finally:
            for _ in range(3):
                try:
                    motor_command(c,16); time.sleep(.05); b=c.coils()
                    if not b&0x00ff0180: stopped=True; break
                except (Exception,KeyboardInterrupt) as e: print('STOP retry:',e)
            if not stopped:
                print('!!! STOP NOT VERIFIED. CUT MOTOR POWER USING PHYSICAL E-STOP NOW. !!!')
                log('MOTOR_STOP','FAIL','logic stop not verified; physical stop required')
            else: log('MOTOR_STOP','CHECK','PB6/PB7 and command bits cleared; verify physical stop')
    finally:
        if old_timeout is not None: c.link.timeout=old_timeout
    result='CHECK' if stopped and seen_motion and seen_tacho and not problem else 'FAIL'
    print(f'Motor {result}: logic_motion={seen_motion}, tacho_change={seen_tacho}, logic_stop={stopped}; {problem or "physical verification required"}')
    log('MOTOR_PULSE',result,f'coil={addr}; motion={seen_motion}; tacho={seen_tacho}; stop={stopped}; {problem}')
    return stopped and seen_motion and seen_tacho and not problem

def now(): return datetime.datetime.now().isoformat(timespec='seconds')

def show(c,log):
    r=c.registers(); b=c.coils()
    print('FC03: 32 registers / FC01: 32 coils OK')
    print('Register 0/1 identity raw: %04X %04X'%(r[0],r[1]))
    for k,v in BITS.items(): print(f'  C{k:02d} {v:25s} {(b>>k)&1}')
    print('All register values (zero based):')
    for k,v in enumerate(r): print(f'  R{k:02d} = {v:5d}  0x{v:04X}  {REGS.get(k,"unmapped/raw")}')
    log('SNAPSHOT','OK',f'coils=0x{b:08X}; registers={r}')
    return r,b

def ident(c,log):
    sid,run,s=c.ident(); print(f'FC11 Report Slave ID: ID={sid} RUN=0x{run:02X} ID_TEXT={s!r}')
    print('ID_TEXT is not a confirmed release version. BIN reference: 0.0.0.0')
    log('IDENT','MATCH' if s=='0.0.0.0' else 'DIFFERENT',f'id={sid} run={run:02X} text={s}')

def observe(c,log,seconds=10,sensor=None):
    print('READ ONLY. No motor commands. Keep physical emergency stop ready.')
    if sensor is not None: print('Remove magnet -> apply -> remove. Hold each state at least 1 second.')
    history=[]; last=None; start=time.monotonic(); errors=0; count=0
    try:
        while time.monotonic()-start<seconds:
            try:
                b=c.coils(); r=c.registers(); count+=1
                state=(b>>sensor)&1 if sensor is not None else None
                if sensor is not None and state!=last: history.append(state); last=state
                msg=f'Z={(b>>1)&1} S={(b>>2)&1} E={(b>>3)&1} CUR={(b>>5)&1} ST={(b>>7)&1} PWR={(b>>8)&1} UPSTREAM_PWR={(b>>12)&1} DOCK={(b>>10)&1} TACHO={r[7]} PWM_RAW={r[24]}'
                print(msg,flush=True); log('MONITOR','OK',msg+f' ADC_RAW={r[4:7]} R18={r[18]}')
            except (ProtocolError,OSError) as e:
                errors+=1; print('Communication FAIL:',e); log('MONITOR','FAIL',str(e))
            time.sleep(.2)
    except KeyboardInterrupt:
        print('\nObservation cancelled'); log('OBSERVE','CANCEL','operator interrupted'); return
    if sensor is not None:
        passed=errors==0 and any(history[i:i+3]==[1,0,1] for i in range(len(history)-2))
        status='PASS' if passed else 'RETEST'
        print(f'{BITS[sensor]}: {status}, transitions={history}, errors={errors}')
        log('SENSOR '+BITS[sensor],status,str(history)+f' errors={errors}')
    else:
        print(f'Samples={count}, errors={errors}; hardware verdict requires fixture/measurement.')
        log('OBSERVE','CHECK' if count and not errors else 'FAIL',f'samples={count} errors={errors}')

def selftest():
    assert crc16(b'123456789')==0x4b37
    assert request(1,3,0,1).hex()=='010300000001840a'
    c=Client(DemoLink(),1,lambda *x:None)
    assert c.ident()==(1,255,'0.0.0.0') and c.registers()[:4]==[0x4c52,0x4000,1,4]
    assert c.coils()&(1<<12)
    for bad in [b'', b'\x01\x03\x02\x00\x00\x00\x00',frame(b'\x02\x03\x02\x00\x00'),frame(b'\x01\x83\x02')]:
        try: decode(bad,1,3,2)
        except ProtocolError: pass
        else: raise AssertionError('bad frame accepted')
    try: request(1,5,20,1)
    except ValueError: pass
    else: raise AssertionError('write allowed')
    print('PASS: CRC, frame, identity, register, coil, exception, write rejection (simulation only).')

def main():
    p=argparse.ArgumentParser(description='DSMC PCB V1.8 TEST - READ ONLY')
    p.add_argument('--enable-motor',action='store_true',help='experimental motor pulse menu; secured bench only'); p.add_argument('--ports',action='store_true'); p.add_argument('--port'); p.add_argument('--baud',type=int,default=115200,choices=[9600,19200,38400,57600,115200]); p.add_argument('--id',type=int,default=1); p.add_argument('--timeout',type=float,default=.6); p.add_argument('--once',action='store_true'); p.add_argument('--demo',action='store_true'); p.add_argument('--self-test',action='store_true'); p.add_argument('--log-dir',default='logs'); a=p.parse_args()
    if a.self_test: selftest(); return 0
    if a.ports:
        for dev in ports():
            try: print(dev,'->',os.path.realpath(dev),'owners:',owners(dev)[0])
            except OSError as e: print(dev,e)
        print('I2C:',glob.glob('/dev/i2c-*'),'CAN:',glob.glob('/sys/class/net/can*'))
        return 0
    if not a.demo and not a.port: p.error('use --ports then --port /dev/serial0 (V1.8; verify against production config)')
    if not 1<=a.id<=247 or not .1<=a.timeout<=5: p.error('invalid ID/timeout')
    if not a.demo and os.geteuid()!=0: p.error('run sudo for UART owner verification')
    folder=pathlib.Path(a.log_dir); folder.mkdir(parents=True,exist_ok=True)
    path=folder/(('DEMO_' if a.demo else 'DSMC_')+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.csv')
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f); w.writerow(['time','item','result','detail','TX_hex','RX_hex'])
        def log(item,status,detail,tx='',rx=''):
            w.writerow([now(),item,status,detail,tx,rx]); f.flush()
        link=None
        try:
            link=DemoLink() if a.demo else SerialLink(a.port,a.baud,a.timeout); c=Client(link,a.id,log)
            print('DSMC PCB TEST v1.0 - '+('SIMULATION ONLY' if a.demo else 'GUARDED MOTOR ENABLED' if a.enable_motor else 'READ ONLY')); print('CSV:',path)
            if a.once:
                ok=True
                for fn in (ident,show):
                    try: fn(c,log)
                    except (OSError,ProtocolError) as e: print('FAIL:',e); ok=False
                return 0 if ok else 1
            while True:
                print('\n1 Identity | 2 All data | 3 Live monitor (15s) | 4 ZERO | 5 START | 6 END | 7 Manual motor observation (20s) | 8 Manual checklist | 0 Exit')
                if a.enable_motor: print('9 Experimental CW pulse | 10 Experimental CCW pulse')
                choice=input('Select: ').strip()
                try:
                    if choice=='0': break
                    if choice=='1': ident(c,log)
                    elif choice=='2': show(c,log)
                    elif choice=='3': observe(c,log,15)
                    elif choice in ('4','5','6'): observe(c,log,15,int(choice)-3)
                    elif choice=='7':
                        print('Only observe a separately operated motor on a secured bench. Do not actuate using this program. SW1 can initiate movement; use approved procedure only.')
                        if input('Type OBSERVE to begin: ')=='OBSERVE': observe(c,log,20)
                    elif choice in ('9','10') and a.enable_motor:
                        motor_pulse(c,log,20 if choice=='9' else 21)
                    elif choice=='8':
                        for item in ('24V input','5V Pi rail','3.3V MCU rail','12V Docker rail','24V motor rail / E-stop','Motor direction / tachometer','CAN with peer','RS485 with peer (if populated)','I2C temp/humidity sensor','LED / connector visual'):
                            ans=input(item+' [P=pass/F=fail/S=skip]: ').upper(); result={'P':'MANUAL_PASS','F':'MANUAL_FAIL'}.get(ans,'SKIP'); log(item,result,'operator judgement')
                    else: print('Unknown selection')
                except (OSError,ProtocolError) as e: print('FAIL:',e); log('MENU','FAIL',str(e))
        except (RuntimeError,OSError,ProtocolError) as e: print('ERROR:',e,file=sys.stderr); log('SESSION','FAIL',str(e)); return 1
        except (KeyboardInterrupt,EOFError): print('\nExit')
        finally:
            if link: link.close()
            print('Saved:',path)
    return 0
if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    sys.exit(main())
