#!/usr/bin/env python3
"""DSMC WEB V3.9 (PCB V1.3/V1.8). Read-only default; opt-in experimental bench motor commands."""
import argparse, csv, datetime, json, os, pathlib, socket, socketserver, threading, time, signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dsmc_can import Jobs
from token_store import server_token
from motor_control import Motor, BenchDemo
from dsmc_test import SerialLink, DemoLink, Client, BITS, REGS, BOARD_INFO
from env_sensor import EnvSensor

HTML = r'''<!doctype html><html lang="ko"><meta charset="utf-8"><title>DSMC V3.9 (PCB V1.3/V1.8) Monitor</title><style>body{font:16px system-ui;background:#eef2f7;color:#17263c;max-width:950px;margin:40px auto}section{background:white;padding:20px;border-radius:12px;margin:12px}pre{white-space:pre-wrap}b{font-size:20px}</style><h1>DSMC V3.9 (PCB V1.3/V1.8) · 실시간 모니터</h1><p>브라우저는 조회 전용. 모터 제어는 Windows GUI에서만 가능합니다.</p><section><b id="status">연결 중</b><pre id="data"></pre></section><section><a href="/log.csv">통신 CSV 다운로드</a></section><script>async function poll(){try{let s=await (await fetch('/api/state',{cache:'no-store'})).json();let ok=s.ok&&s.age<3;document.getElementById('status').textContent=(s.demo?'DEMO | ':'')+(ok?'ONLINE':'OFFLINE');document.getElementById('data').textContent=ok?['FW ID: '+(s.identity?.[2]||'—'),...Object.entries(s.bitNames).map(([n,k])=>k+' : '+((s.coils>>>Number(n))&1?'HIGH':'LOW')),...s.regs.map((v,i)=>'R'+String(i).padStart(2,'0')+' = '+v),'Motor: '+s.motor.message].join('\n'):'실시간 값 없음';}catch(e){document.getElementById('status').textContent='OFFLINE';document.getElementById('data').textContent='';}setTimeout(poll,300)}poll()</script></html>'''

class Server6(ThreadingHTTPServer):
    """IPv4 and IPv6 on one port: with a direct cable the Pi may have no IPv4 address at all."""
    address_family=socket.AF_INET6
    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,0)
        socketserver.TCPServer.server_bind(self)          # HTTPServer.server_bind would do a slow DNS lookup of '::'
        self.server_name,self.server_port='dsmc',self.server_address[1]
    def verify_request(self,request,client_address):
        return client_address[0].lower().startswith(('::ffff:','fe80:')) or client_address[0]=='::1'   # never the internet over a global IPv6 address
def make_server(listen,port,handler):
    if listen=='::':
        try:return Server6((listen,port),handler)
        except OSError:listen='0.0.0.0'                   # IPv6 disabled on this Pi
    return ThreadingHTTPServer((listen,port),handler)

def main():
    p=argparse.ArgumentParser(); p.add_argument('--board',choices=sorted(BOARD_INFO),default='1.8'); p.add_argument('--port',default=None); p.add_argument('--baud',type=int,default=115200); p.add_argument('--id',type=int,default=1); p.add_argument('--listen',default='::'); p.add_argument('--http-port',type=int,default=8080); p.add_argument('--demo',action='store_true'); p.add_argument('--enable-motor',action='store_true'); p.add_argument('--enable-aux',action='store_true'); p.add_argument('--enable-rpi-reset',action='store_true'); p.add_argument('--log-dir',default=str(pathlib.Path(__file__).resolve().parent/'logs')); p.add_argument('--token-file',default=None,help='Persistent token file; default /var/lib/dsmc-bench/control.token for real hardware'); a=p.parse_args()
    if not 1<=a.id<=247: p.error('invalid slave ID')
    info=BOARD_INFO[a.board]; a.port=a.port or info['port']
    if not a.demo and os.geteuid()!=0: p.error('sudo required to check UART owners')
    token_path=a.token_file or (None if a.demo else '/var/lib/dsmc-bench/control.token')
    saved_token=server_token(token_path) if token_path else None
    folder=pathlib.Path(a.log_dir);folder.mkdir(parents=True,exist_ok=True)
    path=folder/(( 'DEMO_WEB_' if a.demo else 'DSMC_WEB_')+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.csv')
    lock=threading.Lock(); stop=threading.Event(); state={'ok':False,'seq':0,'errors':0,'samples':0,'regs':None,'coils':0,'identity':None,'error':'Waiting for first sample','updated':'','port':a.port,'baud':a.baud,'sid':a.id,'demo':a.demo,'regNames':info['regs'],'bitNames':info['bits'],'server_revision':381,'board':a.board}; last=[0.0]
    env=EnvSensor(demo=a.demo)           # board SHT40 temperature/humidity, own thread (I2C must not slow the UART loop)
    def env_loop():
        while not stop.is_set():
            e=dict(env.read())
            with lock: state['env']=e
            stop.wait(.5)
    threading.Thread(target=env_loop,daemon=True).start()
    link=BenchDemo(0x3000 if a.board=='1.3' else 0x4000) if a.demo else SerialLink(a.port,a.baud,.2 if a.enable_motor else .6)
    motor=Motor(a.enable_motor,a.enable_aux,a.enable_rpi_reset,board=a.board); gate=threading.Lock(); quiesced=threading.Event()
    def worker():
        with path.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.writer(f);w.writerow(['time','item','result','detail','TX_hex','RX_hex']);f.flush()
            def log(item,status,detail,tx='',rx=''):
                with lock:
                    w.writerow([datetime.datetime.now().isoformat(timespec='milliseconds'),item,status,detail,tx,rx]);f.flush()
            c=Client(link,a.id,log,info['coils']); next_ident=0
            last_logged=[None,0.0]
            def sample():
                b=c.coils();r=c.registers();stamp=datetime.datetime.now().isoformat(sep=' ',timespec='milliseconds')
                # CSV: only on change or every 10 s (10 Hz polling would otherwise fill the SD card)
                if b!=last_logged[0] or time.monotonic()-last_logged[1]>=10:
                    log('SAMPLE','OK',f'coils=0x{b:08X}; registers={r}');last_logged[0]=b;last_logged[1]=time.monotonic()
                with lock: state.update(ok=True,seq=state['seq']+1,samples=state['samples']+1,regs=r,coils=b,error='',updated=stamp);last[0]=time.monotonic()
                return b,r
            while not stop.is_set():
                action=motor.take()
                if action:
                    motor.execute(c,action,sample,stop)
                    log('MOTOR_RESULT','CHECK',motor.snapshot()['message'])
                ident_error=''
                if time.monotonic()>=next_ident:
                    try:
                        identity=c.ident()
                        with lock: state['identity']=identity
                    except Exception as e:
                        ident_error='FC11: '+str(e)
                        with lock: state['identity']=None;state['errors']+=1
                    next_ident=time.monotonic()+10
                try:
                    sample()
                    if ident_error:
                        with lock:state['error']=ident_error
                except Exception as e:
                    with lock: state.update(ok=False,errors=state['errors']+1,error=str(e))
                stop.wait(.10 if a.enable_motor else .25)
    can=Jobs(a.demo)
    if saved_token:can.token=saved_token
    print('CAN / MOTOR access token (GUI): '+can.token,flush=True)
    class Handler(BaseHTTPRequestHandler):
        def can_auth(self):
            import hmac
            return hmac.compare_digest(self.headers.get('X-DSMC-Token',''),can.token)
        def do_POST(self):
            if self.path not in ('/api/can/start','/api/can/stop','/api/can/clear','/api/motor','/api/service/quiesce'):self.send_error(404);return
            if not self.can_auth():self.send_error(403);return
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<=n<=8192:raise ValueError('Invalid request length')
                body=json.loads(self.rfile.read(n) or b'{}')
                if self.path=='/api/service/quiesce':
                    if self.client_address[0] not in ('127.0.0.1','::ffff:127.0.0.1'):raise ValueError('Local helper only')
                    with gate:
                        with lock:
                            fresh=state['ok'] and time.monotonic()-last[0]<2
                            # STM32 answering: require C7/C8 off. STM32 silent: the bench never got a motion through, motor thread idle is enough.
                            safe=(not state['coils']&384) if fresh else True
                        if not safe or motor.snapshot()['busy'] or motor.snapshot()['fault'] or can.snapshot()['running']:raise ValueError('Stop not verified / test running')
                        quiesced.set()
                elif self.path=='/api/motor':
                    with gate:
                        if stop.is_set() or quiesced.is_set():raise ValueError('Server stopping / quiesced')
                        if body.get('action') not in ('stop','power_off') and can.snapshot()['running']:raise ValueError('Stop CAN job before motor test')
                        motor.submit(body.get('action'),body.get('confirmed'),body.get('run_id'))
                elif self.path.endswith('/start'):
                    with gate:
                        if quiesced.is_set() or motor.snapshot()['busy'] or motor.snapshot()['fault']:raise ValueError('Server quiesced / motor busy or stop unverified')
                        can.start(body)
                elif self.path.endswith('/clear'):can.clear()
                else:can.stop.set()
                self.send_json({'ok':True})
            except Exception as e:self.send_json({'ok':False,'error':str(e)},400)
        def send_json(self,payload,status=200):
            body=json.dumps(payload).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

        def do_GET(self):
            if self.path in ('/api/can/state','/can.csv'):
                if not self.can_auth():self.send_error(403);return
                if self.path.endswith('/state'):self.send_json(can.snapshot());return
                body=can.csv();typ='text/csv; charset=utf-8'
            elif self.path=='/': body=HTML.encode();typ='text/html; charset=utf-8'
            elif self.path=='/api/state':
                with lock: payload=dict(state,age=time.monotonic()-last[0])
                payload['motor']=motor.snapshot();body=json.dumps(payload).encode()
                typ='application/json'
            elif self.path=='/log.csv':
                try:
                    with lock: body=path.read_bytes()
                except FileNotFoundError: self.send_error(503);return
                typ='text/csv; charset=utf-8'
            else: self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',typ);self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(body)))
            if self.path=='/log.csv': self.send_header('Content-Disposition','attachment; filename="'+path.name+'"')
            self.end_headers()
            try: self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError): pass
        def log_message(self,*args): pass
    server=None; thread=None
    try:
        server=make_server(a.listen,a.http_port,Handler);thread=threading.Thread(target=worker,daemon=True);thread.start();print(f'DSMC WEB V3.9 (PCB V1.3/V1.8) | {"DEMO" if a.demo else "UART / CAN BENCH DIAGNOSTIC"} | http://{a.listen}:{a.http_port}\nCSV: {path}\nCtrl+C to exit',flush=True);server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        stop.set(); motor.cancel.set()
        can.close()
        if server: server.server_close()
        if thread: thread.join()
        link.close();print('UART closed. CSV:',path,flush=True)
if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    main()
