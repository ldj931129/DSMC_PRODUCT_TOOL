#!/usr/bin/env python3
"""Clone the running Pi's SD card to a card in a USB reader on the same Pi (root only).

File-level copy, like rpi-clone: the partition table is copied with the same disk ID (so cmdline.txt /
fstab PARTUUIDs stay valid and the clone boots the same), the boot partition is copied block for block,
the root partition is made fresh to fill the new card and the files are copied with rsync (cp -a if rsync
is missing). The new card may be smaller than the original as long as the used data fits.

The clone keeps the hostname and SSH keys. Its DHCP client ID and machine-id are cleared so two clones on
one network do not ask the router for the same IP address.

Actions (called from service_control.py, which runs as root through the restricted service key):
  scan               -> source card + USB cards that can be written
  start <sdX>        -> start a detached worker, return at once
  status             -> progress of the current / last clone
  cancel             -> stop a running clone (the target card is left unusable)
"""
import fcntl, json, os, pathlib, re, signal, subprocess, sys, time

STATE = pathlib.Path('/run/dsmc-clone.json')
MNT = pathlib.Path('/run/dsmc-clone-mnt')
LOG = pathlib.Path('/run/dsmc-clone.log')
LOCK = pathlib.Path('/run/dsmc-clone.lock')     # held by the worker for its whole life
RSYNC_ERR = pathlib.Path('/run/dsmc-clone-rsync.err')
BOOT_SELECT = pathlib.Path('/home/pi/boot_sector.txt')
ENV = dict(os.environ, PATH='/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
EXCLUDES = ('/var/swap', '/tmp/*', '/var/tmp/*', '/home/pi/dsmc-lite-install.*', '/lost+found')
DEV_RE = re.compile(r'sd[a-z]')


def sh(*args, check=True, timeout=600, input=None):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input, env=ENV)
    if check and r.returncode:
        raise RuntimeError(f'{args[0]} 실패: {(r.stderr or r.stdout).strip()[-300:]}')
    return r.stdout


def blockdevs():
    out = sh('lsblk', '-J', '-b', '-o', 'NAME,TYPE,SIZE,TRAN,RM,MODEL,VENDOR,SERIAL,FSTYPE,LABEL,MOUNTPOINT,PARTUUID')
    return json.loads(out)['blockdevices']


def source():
    """The card the Pi is running from: disk, boot partition, root partition (2-partition Raspberry Pi OS layout)."""
    def part_of(mnt):
        mm = sh('findmnt', '-n', '-o', 'MAJ:MIN', mnt).strip()
        return os.path.basename(os.path.realpath(f'/dev/block/{mm}'))
    root = part_of('/')
    disk = sh('lsblk', '-no', 'PKNAME', f'/dev/{root}').strip().splitlines()[0]
    try:
        boot_part = part_of('/boot')
    except RuntimeError:
        boot_part = None
    if boot_part and not boot_part.startswith(disk):
        raise RuntimeError(f'루트(/dev/{root})와 부팅(/dev/{boot_part})이 다른 장치에 있음 (USB 부팅 구성) — 복제 지원 안 함')
    dev = next((d for d in blockdevs() if d['name'] == disk), None)
    parts = (dev or {}).get('children') or []
    if len(parts) != 2:
        raise RuntimeError(f'지원하지 않는 파티션 구성 (/dev/{disk}: 파티션 {len(parts)}개, 2개만 지원)')
    boot, rootp = parts
    if (boot.get('fstype') or '') != 'vfat' or (rootp.get('fstype') or '') != 'ext4' or rootp.get('mountpoint') != '/':
        raise RuntimeError(f'지원하지 않는 파티션 구성 (/dev/{disk}: {boot.get("fstype")} + {rootp.get("fstype")})')
    st = os.statvfs('/')
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    start = int(sh('cat', f'/sys/class/block/{rootp["name"]}/start').strip()) * 512
    return dict(disk=disk, size=int(dev['size']), boot=boot['name'], root=rootp['name'], used=used,
                root_start=start, need=start + int(used * 1.10) + 256 * 2**20)


def targets(src):
    out = []
    for d in blockdevs():
        if d.get('type') != 'disk' or not DEV_RE.fullmatch(d['name']) or d.get('tran') != 'usb' or d['name'] == src['disk']:
            continue
        if d.get('rm') not in (True, 1, '1'):          # SD card readers are removable; USB SSD/HDD (backup disks) are not
            continue
        parts = d.get('children') or []
        in_use = [p.get('mountpoint') for p in parts if p.get('mountpoint') and not str(p.get('mountpoint')).startswith('/media/')]
        out.append(dict(name=d['name'], size=int(d['size'] or 0), model=' '.join(x for x in (d.get('vendor'), d.get('model')) if x).strip() or 'USB',
                        fits=int(d['size'] or 0) >= src['need'] and not in_use, in_use=in_use, serial=d.get('serial') or '',
                        parts=[dict(name=p['name'], size=int(p['size'] or 0), fstype=p.get('fstype') or '', label=p.get('label') or '',
                                    mounted=p.get('mountpoint') or '') for p in parts]))
    return out


def lock_held():
    """True while a worker holds the clone lock (immune to pid reuse)."""
    try:
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def read_state():
    try:
        s = json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}
    if s.get('running') and not lock_held():
        s.update(running=False, phase='중단됨', error=s.get('error') or '복제 작업이 비정상 종료됨 — 새 카드는 다시 복제하세요')
    return s


def save(s):
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(s, ensure_ascii=False))
    os.replace(tmp, STATE)


def running():
    return lock_held()


def worker_pid_ok(pid):
    try:
        pid = int(pid)
        cmd = pathlib.Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
    except (OSError, ValueError, TypeError):
        return False
    return pid > 1 and any(x.endswith(b'sd_clone.py') for x in cmd) and b'worker' in cmd


# ------------------------------------------------------------------ actions
def disks(src, tg):
    """Every disk like lsblk, with what it is for this clone (role) — shown to the person before they pick."""
    by = {t['name']: t for t in tg}
    out = []
    for d in blockdevs():
        if d.get('type') != 'disk' or str(d.get('name', '')).startswith(('loop', 'ram', 'zram')):
            continue
        n = d['name']
        if n == src['disk']:
            role = 'source'
        elif n in by:
            role = 'ok' if by[n]['fits'] else ('in_use' if by[n]['in_use'] else 'small')
        elif d.get('tran') == 'usb' and d.get('rm') not in (True, 1, '1'):
            role = 'fixed'
        else:
            role = 'other'
        out.append(dict(name=n, size=int(d.get('size') or 0), tran=d.get('tran') or '', model=' '.join(x for x in (d.get('vendor'), d.get('model')) if x).strip(),
                        role=role, parts=[dict(name=p['name'], size=int(p.get('size') or 0), fstype=p.get('fstype') or '', label=p.get('label') or '',
                                              mounted=p.get('mountpoint') or '') for p in d.get('children') or []]))
    return out


def scan():
    src = source()
    tg = targets(src)
    boot_usb = BOOT_SELECT.exists() and BOOT_SELECT.read_text().strip() == 'usb'
    return dict(source=src, targets=tg, disks=disks(src, tg), clone=read_state(), boot_select_usb=boot_usb)


def start(dev, session_active):
    if not DEV_RE.fullmatch(dev or ''):
        raise RuntimeError('복제 대상 장치 이름이 올바르지 않음')
    if not session_active:
        raise RuntimeError('먼저 [검사 시작]으로 운영 프로그램을 멈춘 뒤 복제하세요 (복사 중 파일이 바뀌지 않게)')
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RuntimeError('이미 SD 복제가 진행 중입니다')
    try:
        return _start(dev, fd)
    finally:
        os.close(fd)        # the worker keeps its own copy of the locked descriptor


def _start(dev, fd):
    src = source()
    t = next((x for x in targets(src) if x['name'] == dev), None)
    if t is None:
        raise RuntimeError(f'/dev/{dev} 를 찾지 못함 (USB 리더를 다시 꽂고 [새로고침])')
    if t['in_use']:
        raise RuntimeError(f'/dev/{dev} 가 사용 중 ({", ".join(t["in_use"])}) — 복제 대상으로 쓸 수 없음')
    if not t['fits']:
        raise RuntimeError(f'새 카드가 작음: {t["size"] / 1e9:.1f} GB < 필요 {src["need"] / 1e9:.1f} GB (원본 사용량 {src["used"] / 1e9:.1f} GB)')
    save(dict(running=True, pid=0, dev=dev, phase='시작', pct=0, started=time.time(), error='', warn='', done=False,
              expect_size=t['size'], expect_serial=t['serial'], model=t['model']))
    log = open(LOG, 'w')
    p = subprocess.Popen([sys.executable, '-I', os.path.abspath(__file__), 'worker', dev], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True, env=ENV, cwd='/', pass_fds=(fd,))
    s = read_state()
    s['pid'] = p.pid
    save(s)
    return s


def cancel():
    s = read_state()
    if not s.get('running'):
        return s
    if worker_pid_ok(s.get('pid')):         # never signal a reused pid / pid 0
        try:
            os.killpg(int(s['pid']), signal.SIGTERM)
        except OSError:
            pass
    for _ in range(50):
        if not read_state().get('running'):
            break
        time.sleep(.2)
    return read_state()


def rewrite_table(dump, dev):
    """sfdisk -d of the source -> table for /dev/<dev>: same disk ID and partition starts/types, root (2) fills the card."""
    lines = []
    for ln in dump.splitlines():
        if ln.startswith(('device:', 'first-lba:', 'last-lba:')):
            continue
        m = re.match(r'\s*/dev/\S+?(\d+)\s*:(.*)', ln)
        if m:
            num, rest = m.groups()
            if num == '2':
                rest = re.sub(r',\s*size=\s*\d+', '', rest)
            ln = f'/dev/{dev}{num} :{rest}'
        lines.append(ln)
    return '\n'.join(lines) + '\n'


# ------------------------------------------------------------------ worker
class Cancelled(Exception):
    pass


def worker(dev):
    s = read_state()
    s.update(pid=os.getpid(), running=True, phase='준비', pct=0, error='', done=False)
    save(s)
    child = [None]

    def on_term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)     # a second SIGTERM must not interrupt the cleanup
        raise Cancelled()
    signal.signal(signal.SIGTERM, on_term)

    def step(phase, pct):
        s.update(phase=phase, pct=round(pct, 1))
        save(s)
    try:
        src = source()
        t = next((x for x in targets(src) if x['name'] == dev), None)
        if t is None or not t['fits']:
            raise RuntimeError(f'/dev/{dev} 를 쓸 수 없음 (빠졌거나 용량 부족·사용 중)')
        if t['size'] != s.get('expect_size') or t['serial'] != s.get('expect_serial', ''):
            raise RuntimeError(f'/dev/{dev} 가 선택한 카드와 다름 (다시 꽂았나요?) — 다시 선택하세요')
        s.update(src=src['disk'], used=src['used'], target_size=t['size'], model=t['model'])
        step('대상 카드 준비', 1)
        for p in t['parts']:
            if p['mounted']:
                sh('umount', f'/dev/{p["name"]}')
        sh('wipefs', '-a', f'/dev/{dev}')

        step('파티션 표 복사', 2)
        table = rewrite_table(sh('sfdisk', '-d', f'/dev/{src["disk"]}'), dev)
        sh('sfdisk', '-q', f'/dev/{dev}', input=table, timeout=60)
        sh('blockdev', '--rereadpt', f'/dev/{dev}', check=False, timeout=30)
        sh('udevadm', 'settle', check=False, timeout=30)
        want_start = re.search(rf'/dev/{dev}2 : start=\s*(\d+)', table)
        for _ in range(100):
            try:
                if want_start and int(pathlib.Path(f'/sys/class/block/{dev}2/start').read_text()) == int(want_start.group(1)):
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.1)
        else:
            raise RuntimeError('새 카드 파티션 표가 반영되지 않음 — 리더를 다시 꽂고 다시 복제하세요')
        for n in (1, 2):                                    # a desktop auto-mounter may have grabbed them
            sh('umount', f'/dev/{dev}{n}', check=False, timeout=30)

        step('부팅 파티션 복사', 4)
        sh('sync')
        sh('dd', f'if=/dev/{src["boot"]}', f'of=/dev/{dev}1', 'bs=4M', 'conv=fsync', 'status=none', timeout=900)
        label_id = re.search(r'label-id:\s*0x([0-9a-fA-F]+)', table)
        if label_id:                                        # the clone must boot from its own card: root=PARTUUID=<id>-02
            bmnt = MNT.parent / 'dsmc-clone-boot'
            bmnt.mkdir(exist_ok=True)
            sh('mount', f'/dev/{dev}1', str(bmnt))
            try:
                cl = bmnt / 'cmdline.txt'
                if cl.exists():
                    txt = cl.read_text()
                    new = re.sub(r'root=\S+', f'root=PARTUUID={label_id.group(1).lower()}-02', txt, count=1)
                    if new != txt:
                        cl.write_text(new)
            finally:
                sh('umount', str(bmnt), check=False)

        step('루트 파티션 만들기', 8)
        uuid = sh('blkid', '-s', 'UUID', '-o', 'value', f'/dev/{src["root"]}').strip()
        label = sh('blkid', '-s', 'LABEL', '-o', 'value', f'/dev/{src["root"]}', check=False).strip() or 'rootfs'
        sh('mkfs.ext4', '-F', '-q', '-U', uuid, '-L', label, f'/dev/{dev}2', timeout=900)
        MNT.mkdir(exist_ok=True)
        sh('mount', f'/dev/{dev}2', str(MNT))

        step('파일 복사', 10)
        if sh('sh', '-c', 'command -v rsync || true').strip():
            cmd = ['rsync', '-aHAXxS', '--numeric-ids'] + [f'--exclude={e}' for e in EXCLUDES] + ['/', f'{MNT}/']
            ok_codes = (0, 24)                                  # 24: files vanished while copying (logs) — harmless
        else:
            cmd = ['cp', '-ax', '--preserve=all', '/.', f'{MNT}/']
            ok_codes = (0,)
        errf = open(RSYNC_ERR, 'w')                      # a file, not a pipe: lots of warnings must not block rsync
        child[0] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=errf, env=ENV)
        while child[0].poll() is None:
            st = os.statvfs(MNT)
            done = (st.f_blocks - st.f_bfree) * st.f_frsize
            s['copied'] = done
            step('파일 복사', 10 + 85 * min(1.0, done / max(1, src['used'])))
            time.sleep(1)
        errf.close()
        try:
            err = RSYNC_ERR.read_text(errors='replace')[-300:].strip()
        except OSError:
            err = ''
        rc = child[0].returncode
        if rc == 23 and cmd[0] == 'rsync':               # some files could not be copied exactly (live system); e2fsck below still checks the FS
            s['warn'] = f'일부 파일 복사 경고 (rsync 23): {err[-160:]}'
        elif rc not in ok_codes:
            raise RuntimeError(f'파일 복사 실패 ({cmd[0]} 코드 {rc}): {err}')
        child[0] = None

        step('복제본 네트워크 ID 초기화', 96)            # same hostname, but its own DHCP lease
        for f in ('var/lib/dhcpcd5/duid', 'var/lib/dhcpcd/duid', 'etc/dhcpcd.duid', 'etc/dhcpcd.secret'):
            try:
                (MNT / f).unlink()
            except FileNotFoundError:
                pass
        (MNT / 'etc/machine-id').write_text('')
        dbus = MNT / 'var/lib/dbus/machine-id'
        if dbus.exists() and not dbus.is_symlink():
            dbus.unlink()

        step('마무리 (기록·검사)', 97)
        sh('sync', timeout=900)
        sh('umount', str(MNT), timeout=300)
        r = subprocess.run(['e2fsck', '-fn', f'/dev/{dev}2'], capture_output=True, text=True, timeout=900, env=ENV)
        if r.returncode not in (0,):
            raise RuntimeError(f'복제본 파일시스템 검사 실패 (e2fsck 코드 {r.returncode}) — 다시 복제하세요')
        s.update(running=False, done=True, phase='완료', pct=100, finished=time.time())
        save(s)
    except BaseException as e:
        if child[0] and child[0].poll() is None:
            child[0].terminate()
            try:
                child[0].wait(10)
            except Exception:
                child[0].kill()
        subprocess.run(['umount', '-l', str(MNT)], capture_output=True, env=ENV)
        msg = '사용자가 중지함 — 새 카드는 쓸 수 없는 상태, 다시 복제하세요' if isinstance(e, (Cancelled, KeyboardInterrupt)) else str(e)
        s.update(running=False, done=False, phase='실패' if not isinstance(e, Cancelled) else '중지됨', error=msg, finished=time.time())
        save(s)


if __name__ == '__main__':
    if os.geteuid() != 0:
        raise SystemExit(2)
    if len(sys.argv) == 3 and sys.argv[1] == 'worker' and DEV_RE.fullmatch(sys.argv[2]):
        worker(sys.argv[2])
    else:
        raise SystemExit(2)
