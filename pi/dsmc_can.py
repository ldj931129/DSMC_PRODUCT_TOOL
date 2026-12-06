"""MCP2515 direct SPI test. DeepFeed APP version query (CAN Updater v4.3.2) and single-feeder control
(fasting / manual feed / ejection / state read) using the DSMCFeed frame format; isolated bench only."""
import os, re, time, struct, threading, ctypes, secrets, copy, csv, io, binascii

DEVICE='/dev/spidev0.0'
# 20 MHz: 20 TQ, 80% sample point, PROP=7 PS1=8 PS2=4.
TIMING={125000:3,250000:1,500000:0}
SAMPLE_TIMING={80:(0xBE,0x03),60:(0xAC,0x07)} # CNF2,CNF3; 60%: PROP=5 PS1=6 PS2=8
def timing_bytes(baud,sample=80):
    cnf2,cnf3=SAMPLE_TIMING[sample]
    return bytes([cnf3,cnf2,TIMING[baud]])

def parse_id(s):
    s=str(s).strip(); n=int(s,16 if s.lower().startswith('0x') else 10)
    if not 0<=n<=0x7ff: raise ValueError('Standard ID must be 0..2047')
    return n

PROTOCOL='deepfeed-app-version-v1'

def crc16_ccitt(raw):
    return binascii.crc_hqx(raw,0xffff)

def app_version_request():
    raw=bytes((0x10,0x80,0,0,0,0))
    return raw+crc16_ccitt(raw).to_bytes(2,'big')

def parse_app_version(raw):
    # Same validation as CAN Updater v4.3.2 feeder_protocol.py / feeder.go.
    if len(raw)!=8 or raw[0]!=0x10 or not(raw[1]&0x40):return None
    if crc16_ccitt(raw[:6])!=int.from_bytes(raw[6:8],'big'):return None
    return int.from_bytes(raw[2:6],'big')&0xffff

def demo_response(version=0x2102):
    raw=b'\x10\x40'+version.to_bytes(4,'big')
    return raw+crc16_ccitt(raw).to_bytes(2,'big')

# ---- DSMCFeed frame: [type][flag][int32 BE value][CRC16-CCITT(0xFFFF) of bytes 0..5, BE]; reply uses the same CAN ID ----
FLAG_REQUEST=0x80;FLAG_RESPONSE=0x40;FLAG_DEVICE_SET=0x10;FLAG_COMMAND=0x08
# command -> (type, fixed value or None = user value). Types from dsmc.feed/feederMap.js
# 'fasting': the real feeder toggles fasting on each 0x02 command (value 1); value 0 does nothing (tested on feeder 127)
FEEDER_CMDS={'fasting':(0x02,1),'fasting_on':(0x02,1),'fasting_off':(0x02,0),'feed':(0x01,None),'eject':(0x03,None),'read':(None,None)}
CMD_NAMES={0x01:'수동급이',0x02:'절식',0x03:'강제토출'}
# state read-back after a command (type, label)
READS=((0x26,'절식 상태'),(0x25,'현재 섭취량'),(0x1C,'당일 섭취량'),(0x29,'수동 급이량'),(0x0F,'에러 코드'),(0x10,'F/W 버전'))
USER_VALUE_MAX=1000   # unit is defined by the feeder FW; keep small until confirmed
def feeder_frame(typ,flag,value):
    raw=bytes((typ,flag))+(value&0xffffffff).to_bytes(4,'big')
    return raw+crc16_ccitt(raw).to_bytes(2,'big')
def parse_feeder(raw):
    if len(raw)!=8 or crc16_ccitt(raw[:6])!=int.from_bytes(raw[6:8],'big'):return None
    return raw[0],raw[1],int.from_bytes(raw[2:6],'big')
def fw_dotted(v):
    """Feeder FW is hex-coded per digit: 0x2102 (=8450) -> 2.1.0.2 (files DeepFeed_2106.bin = 0x2106). Verified on a real feeder."""
    return '.'.join(f'{v&0xffff:04X}')
def read_text(typ,v):
    if typ==0x26:return f'{v} ({"절식 중" if v>=1 else "급이 (절식 아님)"})'
    if typ==0x0F:return f'0x{v:08X}'
    if typ==0x10:return f'{fw_dotted(v)}  ({v&0xffff})'
    return str(v)
# reads after each command; a batch keeps it short (one value that shows the effect)
BATCH_READS={'fasting':((0x26,'절식 상태'),(0x10,'F/W 버전')),'fasting_on':((0x26,'절식 상태'),),'fasting_off':((0x26,'절식 상태'),),'feed':((0x29,'수동 급이량'),(0x10,'F/W 버전')),
             'eject':((0x0F,'에러 코드'),(0x10,'F/W 버전')),'read':((0x26,'절식 상태'),(0x25,'현재 섭취량'),(0x1C,'당일 섭취량'),(0x0F,'에러 코드'),(0x10,'F/W 버전'))}
MAX_BATCH=255
FASTING={'fasting':'toggle','fasting_on':1,'fasting_off':0}   # target; the fasting state (0x26) is read before and after
def parse_id_list(spec):
    """'1-30, 35;40' -> sorted unique IDs (each 1..255)."""
    ids=set()
    spec=re.sub(r'\s*-\s*','-',str(spec))          # '1 - 30' -> '1-30'
    for part in spec.replace(';',',').replace(' ',',').split(','):
        part=part.strip()
        if not part:continue
        if '-' in part[1:]:
            a,b=part.split('-',1);a,b=parse_id(a),parse_id(b)
            if a>b:raise ValueError(f'ID 범위 {part}: 시작 > 끝')
            ids.update(range(a,b+1))
        else:ids.add(parse_id(part))
    if not ids:raise ValueError('급이기 ID를 입력하세요')
    if any(not 1<=i<=255 for i in ids):raise ValueError('급이기 ID는 1..255')
    return sorted(ids)
def ids_text(ids):
    """[1,2,3,5] -> '1-3,5' (canonical, also used as the confirmation value)."""
    out=[];i=0
    while i<len(ids):
        j=i
        while j+1<len(ids) and ids[j+1]==ids[j]+1:j+=1
        out.append(str(ids[i]) if i==j else f'{ids[i]}-{ids[j]}');i=j+1
    return ','.join(out)
class DemoFeeder:
    """Answers like a feeder for --demo: commands are acknowledged, reads return current state."""
    def __init__(self):self.state={};self.manual=500;self.ejected=0   # a feeder normally has a manual amount set
    @property
    def fasting(self):return self.state.get(None,0)
    @fasting.setter
    def fasting(self,v):self.state[None]=v
    def reply(self,raw,cid=None):
        f=parse_feeder(raw)
        if not f:return None
        typ,flag,v=f
        st=self.state.setdefault(cid,0)
        if flag&FLAG_COMMAND:
            if typ==0x02:                       # like the real feeder: each command toggles, value 0 is ignored
                if v:self.state[cid]=st^1
                return feeder_frame(0x02,FLAG_DEVICE_SET,self.state[cid])
            elif typ==0x01:self.manual=v
            elif typ==0x03:self.ejected+=1
            return feeder_frame(typ,FLAG_RESPONSE,v)
        if flag&FLAG_REQUEST:
            val={0x26:st,0x25:120,0x1C:2400,0x29:self.manual,0x0F:0,0x10:0x2102}.get(typ)
            return None if val is None else feeder_frame(typ,FLAG_RESPONSE,val)
        return None

def profile(p):
    mode=p.get('mode','listen'); baud=int(p.get('baud',500000))
    if mode not in ('listen','active','loopback','command') or baud not in TIMING: raise ValueError('Invalid mode/baud')
    sample=int(p.get('sample',80))
    if sample not in SAMPLE_TIMING:raise ValueError('Sample point must be 60 or 80')
    if mode=='command':
        if p.get('confirmed') is not True: raise ValueError('Confirm feeder command on isolated bench')
        if p.get('protocol')!=PROTOCOL:raise ValueError('Update PC tool and Pi server')
        ids=parse_id_list(p.get('id',''))
        if len(ids)>MAX_BATCH:raise ValueError(f'한 번에 최대 {MAX_BATCH}대')
        cmd=str(p.get('cmd',''))
        if cmd not in FEEDER_CMDS:raise ValueError('Unknown feeder command')
        typ,fixed=FEEDER_CMDS[cmd];value=fixed
        value_from=str(p.get('value_from','manual'))
        if value_from not in ('manual','feeder'):raise ValueError('value_from: manual / feeder')
        if typ is not None and fixed is None and value_from=='feeder':
            value=None       # per feeder: its own configured manual feed amount (0x29) is read and sent back
        elif typ is not None and fixed is None:
            v=p.get('value',0)
            if isinstance(v,bool) or not (isinstance(v,int) or (isinstance(v,str) and v.strip().isdigit())):raise ValueError('값은 정수')
            value=int(v)
            if not 1<=value<=USER_VALUE_MAX:raise ValueError(f'값은 1..{USER_VALUE_MAX}')
        # A write must name the exact action and target, so a generic/scripted request cannot trigger it by accident.
        if typ is not None and (p.get('confirm_cmd')!=cmd or str(p.get('confirm_id','')).replace(' ','')!=ids_text(ids)):raise ValueError('급이기 명령 확인값 불일치 (confirm_cmd / confirm_id)')
        timeout=int(p.get('timeout',300))
        if not 50<=timeout<=2000:raise ValueError('timeout 50..2000 ms')
        data=feeder_frame(typ,FLAG_COMMAND,value) if typ is not None and value is not None else b''
        reads=READS if len(ids)==1 else BATCH_READS[cmd]
        return dict(mode=mode,baud=baud,sample=sample,ids=ids,duration=1,timeout=timeout/1000,repeat=1,data=data,typ=typ,cmd=cmd,value=value,reads=reads)
    ids=set(); start=str(p.get('start','')).strip(); end=str(p.get('end','')).strip()
    if start or end:
        a,b=parse_id(start),parse_id(end)
        if a>b: raise ValueError('START > END')
        ids.update(range(a,b+1))
    for s in str(p.get('extra','')).replace(';',',').replace(' ',',').split(','):
        if s.strip(): ids.add(parse_id(s))
    if not ids and mode!='loopback': raise ValueError('Specify at least one ID')
    duration=int(p.get('duration',10)); timeout=int(p.get('timeout',300)); repeat=int(p.get('repeat',1))
    if not 1<=duration<=60 or not 50<=timeout<=2000 or not 1<=repeat<=20: raise ValueError('Duration 1..60 s / timeout 50..2000 ms / repeat 1..20')
    data=b''
    if mode=='active':
        if p.get('confirmed') is not True: raise ValueError('Confirm isolated bench with actuator power disconnected')
        if any(not 1<=i<=255 for i in ids):raise ValueError('DeepFeed APP ID: 1..255 only')
        if len(ids)*repeat>2048:raise ValueError('Max 2048 requests per run')
        if p.get('protocol')!=PROTOCOL:raise ValueError('Update Windows GUI and Pi server to V3.2')
        data=app_version_request()
    return dict(mode=mode,baud=baud,sample=sample,ids=sorted(ids),duration=duration,timeout=timeout/1000,repeat=repeat,data=data)

class SPI:
    def __init__(self):
        import fcntl
        from dsmc_test import owners
        busy,hidden=owners(DEVICE)
        if busy or hidden: raise RuntimeError(f'SPI busy or owner check incomplete: {busy}, hidden={hidden}')
        self.fd=os.open(DEVICE,os.O_RDWR|os.O_CLOEXEC)
        try: fcntl.flock(self.fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException: os.close(self.fd);raise
    def x(self, data):
        import fcntl
        data=bytes(data); tx=ctypes.create_string_buffer(data,len(data));rx=ctypes.create_string_buffer(len(data))
        # Linux spi_ioc_transfer ABI, 32 bytes on both ARM32/ARM64.
        desc=struct.pack('=QQIIHBBBBBB',ctypes.addressof(tx),ctypes.addressof(rx),len(data),1000000,0,8,0,0,0,0,0)
        fcntl.ioctl(self.fd,0x40206B00,desc)
        return rx.raw
    def close(self): os.close(self.fd)

class MCP:
    def __init__(self, spi): self.spi=spi
    def read(self,a,n=1): return self.spi.x([3,a]+[0]*n)[2:]
    def wr(self,a,*v): self.spi.x([2,a,*v])
    def mod(self,a,m,v): self.spi.x([5,a,m,v])
    def mode(self,m):
        self.mod(0x0f,0xe0,m); end=time.monotonic()+.15
        while time.monotonic()<end:
            if self.read(0x0e)[0]&0xe0==m:return
            time.sleep(.002)
        raise RuntimeError('MCP2515 mode change failed')
    def init(self, baud, mode, sample=80):
        self.spi.x([0xc0]);time.sleep(.01)
        self.mode(0x80)
        expected=timing_bytes(baud,sample)
        self.wr(0x28,*expected)
        actual=self.read(0x28,3)
        if actual!=expected:raise RuntimeError('SPI register readback failed')
        self.cnf=dict(cnf1=actual[2],cnf2=actual[1],cnf3=actual[0])
        self.wr(0x2b,0,0);self.wr(0x60,0x64);self.wr(0x70,0x60)
        self.mod(0x0f,0x08,0x08) # one-shot; no indefinite automatic retransmission
        self.mode({'listen':0x60,'active':0,'command':0,'loopback':0x40}[mode])
    def errors(self):
        t,r=self.read(0x1c,2);return dict(tec=t,rec=r,eflg=self.read(0x2d)[0])
    def clear_overflow(self):
        self.mod(0x2d,0xC0,0)     # EFLG RX0OVR / RX1OVR
    def recv(self):
        out=[]; flags=self.read(0x2c)[0]
        for i,a in enumerate((0x60,0x70)):
            if not flags&(1<<i):continue
            b=self.read(a,14);self.mod(0x2c,1<<i,0)
            ctl,h,l,e8,e0,dlc=b[:6]; ext=bool(l&8);cid=(h<<3)|(l>>5)
            if ext:cid=(cid<<18)|((l&3)<<16)|(e8<<8)|e0
            out.append((cid,ext,bool(ctl&8),bytes(b[6:6+min(dlc&15,8)])))
        return out
    def send(self,cid,data):
        if self.read(0x30)[0]&8: raise RuntimeError('TX buffer busy')
        self.mod(0x2c,4,0);self.wr(0x30,0);self.wr(0x31,cid>>3,(cid&7)<<5,0,0,len(data),*data);self.spi.x([0x81]);end=time.monotonic()+.1
        while time.monotonic()<end:
            ctrl=self.read(0x30)[0]
            if not ctrl&8:
                flags=self.read(0x2c)[0];self.last_tx=dict(ctrl=ctrl,flags=flags)
                return not bool(ctrl&0x70) and bool(flags&4)
            time.sleep(.001)
        self.mod(0x30,8,0);raise RuntimeError('TX timeout')
    def close(self):
        try:self.mod(0x30,8,0);self.mode(0x60)
        finally:self.spi.close()

class Jobs:
    def __init__(self,demo=False):
        self.demo=demo; self.feeder=DemoFeeder(); self.token=secrets.token_hex(12);self.lock=threading.Lock();self.stop=threading.Event();self.thread=None
        self.state=dict(running=False,status='Ready',rows=[],progress=0,total=0,tx=0,rx=0,errors=0,tec=0,rec=0,eflg=0,demo=demo,protocol=PROTOCOL,timing_revision=37,baud=None,sample=None,cnf=None,tx_ok=0,tx_failed=0)
    def snapshot(self):
        with self.lock:return copy.deepcopy(self.state)
    def start(self,p):
        cfg=profile(p)
        with self.lock:
            if self.thread and self.thread.is_alive():raise ValueError('CAN job already running')
            total=len(cfg['ids'])*cfg['repeat'] if cfg['mode']=='active' else cfg['duration'] if cfg['mode']=='listen' else len(cfg['ids'])*(len(cfg['reads'])+(1 if cfg.get('typ') is not None else 0)+(1 if cfg['cmd'] in FASTING or (cfg.get('typ') is not None and cfg.get('value') is None) else 0)) if cfg['mode']=='command' else 1
            self.stop.clear();self.state.update(running=True,status='Starting',rows=[],progress=0,total=total,tx=0,rx=0,errors=0,tec=0,rec=0,eflg=0,baud=cfg['baud'],sample=cfg['sample'],cnf=None,tx_ok=0,tx_failed=0)
            self.thread=threading.Thread(target=self.run,args=(cfg,),daemon=True);self.thread.start()
    def update(self,**kw):
        with self.lock:self.state.update(kw)
    def inc(self,key,n=1):
        with self.lock:self.state[key]+=n
    def row(self,cid,status,rxid='',data=b'',ms='',detail='',fw='—'):
        with self.lock:self.state['rows'].append([f'{cid} (0x{cid:03X})',status,rxid,data.hex(' ').upper(),ms,detail,fw])
    def run(self,c):
        m=None; status='Done'
        try:
            if not self.demo:
                m=MCP(SPI());m.init(c['baud'],c['mode'],c['sample']);self.update(cnf=getattr(m,'cnf',None))
            else:
                a=timing_bytes(c['baud'],c['sample']);self.update(cnf=dict(cnf1=a[2],cnf2=a[1],cnf3=a[0]))
            self.update(status='DEMO' if self.demo else 'MCP2515 SPI OK')
            if c['mode']=='loopback':
                payload=b'\xA5\x5A';cid=0x123;self.inc('tx');ok=True if self.demo else m.send(cid,payload);got=self.demo
                end=time.monotonic()+.2
                while m and time.monotonic()<end and not self.stop.is_set():
                    if any(x==(cid,False,False,payload) for x in m.recv()):got=True;break
                    time.sleep(.002)
                if got:self.inc('rx')
                self.row(cid,'LOOPBACK PASS' if ok and got else 'LOOPBACK FAIL',f'0x{cid:03X}' if got else '',payload if got else b'',detail='Internal only; no bus test');self.update(progress=1)
            elif c['mode']=='command':
                self.command(m,c)
            elif c['mode']=='listen':
                wanted=set(c['ids']);seen={};begin=time.monotonic();end=begin+c['duration']
                while time.monotonic()<end and not self.stop.is_set():
                    frames=m.recv() if m else [(c['ids'][0],False,False,b'\x10\x01')]
                    for cid,ext,rtr,data in frames:
                        if not ext and cid in wanted:
                            self.inc('rx');seen[cid]=(data,seen.get(cid,(b'',0))[1]+1,rtr)
                    if m:self.update(**m.errors())
                    self.update(progress=min(c['duration'],int(time.monotonic()-begin)));self.stop.wait(.005 if m else .2)
                for cid in c['ids']:
                    if cid in seen:
                        d,n,rtr=seen[cid];self.row(cid,'RX OBSERVED',f'0x{cid:03X}',d,detail=f'{n} frames; last RTR={rtr}')
                    else:self.row(cid,'NOT OBSERVED',detail='Passive only; not a missing device verdict')
                if not self.stop.is_set():self.update(progress=c['duration'])
            else:
                want=lambda f:f[0]==0x10 and f[1]&FLAG_RESPONSE
                hexraw=lambda d:d.hex(' ').upper()
                for _ in range(c['repeat']):
                    if self.stop.is_set():break
                    reqs=[(cid,c['data'],want) for cid in c['ids']]
                    res=self.pipeline_retry(m,reqs,c['timeout'],reply=lambda cid,fr:demo_response())
                    for (cid,_f,_w),r in zip(reqs,res):
                        if r is None:self.row(cid,'STOPPED');continue
                        ok,hit,seen=r
                        detail=f'{c["baud"]}bps SP{c["sample"]}% | TX '+('OK' if ok else 'FAIL')+' | '+hexraw(c['data'])+(' | 동일 ID RAW: '+' / '.join(hexraw(d) for d in seen) if seen else '')
                        if hit:
                            version=hit[1][2]&0xffff
                            self.row(cid,'APP PASS',f'0x{cid:03X}',hit[0],hit[2],detail+' | CMD/FLAG/DLC/CRC16 OK',fw=('DEMO ' if self.demo else '')+f'{fw_dotted(version)}  ({version})')
                        else:
                            self.inc('errors');self.row(cid,'TX ERROR' if not ok else 'INVALID RESPONSE' if seen else 'NO RESPONSE',f'0x{cid:03X}' if seen else '',seen[0] if seen else b'',detail=detail+' | APP 응답 확인 실패',fw='형식/CRC 불일치' if seen else '미수신')
            if self.stop.is_set():status='Stopped'
        except Exception as e:status='ERROR: '+str(e);self.inc('errors')
        finally:
            if m:
                try:self.update(**m.errors())
                except Exception as e:status+=' | counters: '+str(e)
                try:m.close()
                except Exception as e:status+=' | close: '+str(e)
            self.update(running=False,status=status)
    PIPE_WINDOW=128      # requests in flight at once (one per CAN ID); absent IDs just time out in parallel
    PIPE_SPACING=.006    # s between transmissions: replies arrive spread out, MCP2515 has only 2 RX buffers
    def pipeline(self,m,reqs,timeout,reply=None,progress=True):
        """Send many requests with a sliding window, match replies by CAN ID (one outstanding request per ID).
        reqs: [(cid, frame, want(parsed)->bool)]  ->  [(tx_ok, hit, seen) or None if stopped]; hit=(raw, parsed, ms)."""
        n=len(reqs);res=[None]*n;queue=list(range(n));pending={};last=0.0;demo_q=[];overflow=False;sent=0;checked=0
        while (queue or pending) and not self.stop.is_set():
            now=time.monotonic()
            if queue and len(pending)<self.PIPE_WINDOW and now-last>=self.PIPE_SPACING:
                k=next((k for k,i in enumerate(queue) if reqs[i][0] not in pending),None)
                if k is not None:
                    i=queue.pop(k);cid,frame,_w=reqs[i];self.inc('tx')
                    ok=m.send(cid,frame) if m else True
                    self.inc('tx_ok' if ok else 'tx_failed');last=time.monotonic();sent+=1
                    if not ok:
                        res[i]=(False,None,[])
                        if progress:self.inc('progress')
                    else:
                        pending[cid]=(i,last,[])
                        if not m and reply:
                            r=reply(cid,frame)
                            if r:demo_q.append((cid,False,False,r))
            frames=m.recv() if m else demo_q[:]
            if not m:demo_q.clear()
            for x,ext,rtr,d in frames:
                if ext or rtr or x not in pending:continue
                i,t0,seen=pending[x]
                if len(seen)<16:seen.append(d)
                f=parse_feeder(d)
                if f and reqs[i][2](f):
                    res[i]=(True,(d,f,round((time.monotonic()-t0)*1000,2)),seen);del pending[x]
                    self.inc('rx')
                    if progress:self.inc('progress')
            now=time.monotonic()
            for x,(i,t0,seen) in list(pending.items()):
                if now-t0>=timeout:
                    res[i]=(True,None,seen);del pending[x]
                    if progress:self.inc('progress')
            if m and sent!=checked and (sent==1 or sent%16==0):
                checked=sent;e=m.errors();self.update(**e)
                if e['eflg']&0xC0:overflow=True;m.clear_overflow()
                if e['eflg']&0x20 or e['tec']>=96:raise RuntimeError('CAN error threshold; stopped')
            if not frames:time.sleep(.0005)
        if m:
            e=m.errors();self.update(**e)
            if e['eflg']&0xC0:overflow=True;m.clear_overflow()
            if e['eflg']&0x20 or e['tec']>=96:raise RuntimeError('CAN error threshold; stopped')
        self.last_overflow=overflow
        return res
    def pipeline_retry(self,m,reqs,timeout,reply=None):
        """pipeline(); if the RX buffers overflowed, ask the unanswered IDs once more, slowly."""
        res=self.pipeline(m,reqs,timeout,reply)
        miss=[i for i,r in enumerate(res) if r and not r[0]]                      # TX not acknowledged (e.g. lost arbitration)
        if getattr(self,'last_overflow',False):
            miss+=[i for i,r in enumerate(res) if r and r[0] and r[1] is None]    # may have been dropped by a full RX buffer
        if miss and not self.stop.is_set():
            w,sp=self.PIPE_WINDOW,self.PIPE_SPACING;self.PIPE_WINDOW,self.PIPE_SPACING=4,.015
            try:again=self.pipeline(m,[reqs[i] for i in miss],min(timeout,.15),reply,progress=False)
            finally:self.PIPE_WINDOW,self.PIPE_SPACING=w,sp
            for i,r in zip(miss,again):
                if r and (r[1] or not res[i][0]):res[i]=r
        return res
    def exchange(self,m,cid,frame,timeout,want=None):
        """Send one frame to cid and collect same-ID standard replies until want(parsed) matches or timeout."""
        start=time.monotonic();self.inc('tx')
        if m:
            for _drain in range(8):
                if not m.recv():break
            ok=m.send(cid,frame)
        else:ok=True
        self.inc('tx_ok' if ok else 'tx_failed')
        seen=[];hit=None;deadline=time.monotonic()+timeout
        while ok and time.monotonic()<deadline and not self.stop.is_set():
            if m:frames=m.recv()
            else:
                r=self.feeder.reply(frame);frames=[(cid,False,False,r)] if r else []
            for x,ext,rtr,d in frames:
                if x==cid and not ext and not rtr:
                    if len(seen)<16:seen.append(d)
                    f=parse_feeder(d)
                    if hit is None and f and (want is None or want(f)):hit=(d,f,round((time.monotonic()-start)*1000,2))
            if hit or not m:break
            self.stop.wait(.002)
        if m:
            e=m.errors();self.update(**e)
            if e['eflg']&0x20 or e['tec']>=96:raise RuntimeError('CAN error threshold; stopped')
        return ok,hit,seen
    def command(self,m,c):
        """Batch-friendly: each phase is pipelined over all IDs. Rows are written per ID in ID order at the end."""
        hexraw=lambda d:d.hex(' ').upper();ids=c['ids'];T=c['timeout']
        rows={cid:[] for cid in ids};target=FASTING.get(c['cmd']);before={};skip=set()
        reply=lambda cid,fr:self.feeder.reply(fr,cid)
        want=lambda t:(lambda f:f[0]==t and f[1]&FLAG_RESPONSE)
        def read_rows(typ,label,res_list,tgt_for=None):
            for cid,r in res_list:
                req=feeder_frame(typ,FLAG_REQUEST,0)
                if r is None:continue
                ok,hit,seen=r
                if hit:
                    v=hit[1][2];text=read_text(typ,v);t=tgt_for(cid) if tgt_for else None
                    if isinstance(t,tuple):
                        b=t[1]
                        if b is None:text+=' (전 상태 모름)'
                        elif (v>=1)==(b>=1):text+=' ⚠ 바뀌지 않음'
                        else:text+=f' ✓ {"해제 → 절식" if v>=1 else "절식 → 해제"}'
                    elif t is not None and (v>=1)!=bool(t):text+=f' ⚠ 목표({"절식" if t else "해제"})와 다름'
                    rows[cid].append((label,f'0x{cid:03X}',hit[0],hit[2],f'요청 {hexraw(req)}',text))
                else:
                    self.inc('errors')
                    rows[cid].append((label,'',seen[0] if seen else b'','',f'요청 {hexraw(req)} | 응답 없음'+(' (다른 응답 '+' / '.join(hexraw(d) for d in seen)+')' if seen else ''),'TX ERROR' if not ok else '응답 없음'))
        phase=[''];written=[]
        try:
            batch=len(ids)>1
            # phase 1 probe: fasting -> state before; batch write -> F/W. In a batch only IDs that answer go on
            # (absent IDs would otherwise cost a timeout in every later phase).
            has_cmd=c.get('typ') is not None;cfgval={}
            from_feeder=has_cmd and c.get('value') is None
            probe=0x26 if target is not None else 0x29 if from_feeder else (0x10 if batch and has_cmd else None)
            phase[0]={0x26:'절식 상태 (전)',0x29:'수동 급이량 (설정값)',0x10:'F/W 버전'}.get(probe) or (c['cmd'] if has_cmd else '상태 읽기')
            if probe is not None:
                res=probe_res=self.pipeline_retry(m,[(cid,feeder_frame(probe,FLAG_REQUEST,0),want(probe)) for cid in ids],T,reply)
                read_rows(probe,phase[0],list(zip(ids,res)))
                for cid,r in zip(ids,res):
                    if r is None:skip.add(cid);continue
                    if probe==0x26:before[cid]=r[1][1][2] if r[1] else None
                    if not r[0] or (batch and not r[1]):skip.add(cid);continue   # no CAN ACK / no answer in a batch: no write
                    if probe==0x29:
                        v=r[1][1][2] if r[1] else None
                        if v is None or not 1<=v<=USER_VALUE_MAX:
                            skip.add(cid);self.inc('errors')
                            rows[cid].append(('설정값 사용 불가','',b'','',f'수동 급이량 설정값 {v} — 1..{USER_VALUE_MAX} 밖이거나 읽기 실패: 보내지 않음','보내지 않음'))
                        else:cfgval[cid]=v
                if self.stop.is_set():return
            if has_cmd:                 # phase 2: the command
                typ=c['typ'];todo=[cid for cid in ids if cid not in skip]
                frame_of=lambda cid:c['data'] or feeder_frame(typ,FLAG_COMMAND,cfgval[cid])
                base=CMD_NAMES.get(typ,f'0x{typ:02X}')+(' ON' if c['cmd']=='fasting_on' else ' OFF' if c['cmd']=='fasting_off' else ' (토글)' if c['cmd']=='fasting' else '')
                phase[0]='명령';written=todo
                wreqs=[(cid,frame_of(cid),lambda f,t=typ:f[0]==t and f[1]&(FLAG_RESPONSE|FLAG_DEVICE_SET)) for cid in todo]
                res=self.pipeline(m,wreqs,T,reply)
                again=[i for i,r in enumerate(res) if r and not r[0]]                # not acknowledged on the bus: never reached any node
                if again and not self.stop.is_set():
                    for i,r in zip(again,self.pipeline(m,[wreqs[i] for i in again],T,reply,progress=False)):
                        if r:res[i]=r
                for cid,r in zip(todo,res):
                    if r is None:continue
                    ok,hit,seen=r
                    name=base+(f' 설정값 {cfgval[cid]}' if from_feeder else f' 값 {c["value"]}' if c.get('value') is not None and c['cmd'] not in FASTING else '')
                    detail=f'TX {hexraw(frame_of(cid))} | 동일 ID RAW: '+(' / '.join(hexraw(d) for d in seen) or '없음')
                    if not ok:self.inc('errors');rows[cid].append(('TX ERROR','',frame_of(cid),'',detail+' | CAN ACK 없음',name));skip.add(cid)
                    elif hit:rows[cid].append(('CMD ACK',f'0x{cid:03X}',hit[0],hit[2],detail,name+' 응답 OK'+(f' (급이기 보고: 절식 {hit[1][2]})' if typ==0x02 and hit[1][1]&FLAG_DEVICE_SET else '')))
                    else:rows[cid].append(('CMD SENT',f'0x{cid:03X}' if seen else '',seen[0] if seen else b'','',detail+' | 명령 응답 없음 → 상태 읽기로 확인',name))
                for cid in skip:
                    if not any(x[0]=='TX ERROR' for x in rows[cid]):self.inc('progress',1)
                if self.stop.is_set():return
                self.stop.wait(.3 if len(ids)==1 else .15)
            phase[0]='상태 읽기 (후)'
            reads=[(typ,label) for typ,label in c['reads'] if not (probe in (0x10,0x29) and typ==probe)]   # probe already read it
            def fast_timeout(*results):
                # a feeder that answered once answers again just as fast: later reads wait 4x the slowest answer
                # seen so far (40 ms .. T) instead of T, so a register one device does not implement costs little
                lat=[r[1][2] for res in results for r in res if r and r[1]]
                return min(T,max(.04,4*max(lat)/1000)) if lat else T
            seen_res=[]
            if probe is not None:seen_res.append(probe_res)
            if reads and batch and probe is None:         # plain batch read: the first read finds who is there
                typ,label=reads.pop(0);todo=[cid for cid in ids if cid not in skip]
                if todo and not self.stop.is_set():
                    res=self.pipeline_retry(m,[(cid,feeder_frame(typ,FLAG_REQUEST,0),want(typ)) for cid in todo],T,reply)
                    skip.update(cid for cid,r in zip(todo,res) if r is None or not r[1])
                    seen_res.append(res)
                    read_rows(typ,label,list(zip(todo,res)))
            todo=[cid for cid in ids if cid not in skip]
            if reads and todo and not self.stop.is_set():   # all remaining reads in ONE pipeline (each ID still one at a time)
                Tr=fast_timeout(*seen_res)
                reqs=[(cid,feeder_frame(typ,FLAG_REQUEST,0),want(typ)) for typ,_l in reads for cid in todo]
                res=self.pipeline_retry(m,reqs,Tr,reply)
                for k,(typ,label) in enumerate(reads):
                    part=res[k*len(todo):(k+1)*len(todo)]
                    lab=label+(' (후)' if typ==0x26 and target is not None else '')
                    tg=(lambda cid:('toggle',before.get(cid)) if target=='toggle' else target) if typ==0x26 and target is not None else None
                    read_rows(typ,lab,list(zip(todo,part)),tg)
        except RuntimeError as e:
            for cid in ids:            # bus error: say so on every ID that has no result yet, then stop the job
                if cid in written and not any(x[0] in ('CMD ACK','CMD SENT','TX ERROR') for x in rows[cid]):
                    self.inc('errors');rows[cid].append(('CMD 상태 불명','',b'','',str(e),'전송됐을 수 있음 → [상태 읽기]로 확인'))
                elif not rows[cid]:self.inc('errors');rows[cid].append((phase[0],'',b'','',str(e),'CAN 오류로 중단'))
            raise
        finally:
            for cid in ids:
                for label,rx,data,ms,detail,fw in rows[cid]:self.row(cid,label,rx,data,ms,detail,fw)
            with self.lock:self.state['progress']=max(self.state['progress'],self.state['total']) if not self.stop.is_set() else self.state['progress']
    def clear(self):
        with self.lock:
            if self.thread and self.thread.is_alive():raise ValueError('Stop CAN job before clear')
            self.state.update(status='Ready',rows=[],progress=0,total=0,tx=0,rx=0,errors=0,tec=0,rec=0,eflg=0,baud=None,sample=None,cnf=None,tx_ok=0,tx_failed=0)
    def close(self):
        self.stop.set()
        if self.thread:self.thread.join()
    def csv(self):
        s=self.snapshot();f=io.StringIO();w=csv.writer(f);w.writerow(['mode','request_or_observed_id','result','response_id','raw_data','latency_ms','detail','fw_version']);w.writerows([['DEMO' if s['demo'] else 'LIVE',*r] for r in s['rows']]);return f.getvalue().encode('utf-8-sig')
