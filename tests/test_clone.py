"""SD clone (pi/sd_clone.py) with every system command faked: target filtering, size checks, refusals,
the worker's command order, network-ID reset on the clone, cancel and failure paths."""
import json, os, pathlib, subprocess, sys, tempfile, types
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pi'))
import sd_clone as c

ok = 0


def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)


tmp = pathlib.Path(tempfile.mkdtemp())
c.STATE = tmp / 'state.json'
c.MNT = tmp / 'mnt'
c.LOG = tmp / 'log'
c.BOOT_SELECT = tmp / 'boot_sector.txt'
c.LOCK = tmp / 'clone.lock'
c.RSYNC_ERR = tmp / 'rsync.err'
GB = 10**9
DEVS = [
    {'name': 'mmcblk0', 'type': 'disk', 'size': 32 * GB, 'tran': None, 'children': [
        {'name': 'mmcblk0p1', 'size': 268435456, 'fstype': 'vfat', 'mountpoint': '/boot'},
        {'name': 'mmcblk0p2', 'size': 31 * GB, 'fstype': 'ext4', 'mountpoint': '/'}]},
    {'name': 'sda', 'type': 'disk', 'size': 16 * GB, 'tran': 'usb', 'rm': True, 'vendor': 'Generic', 'model': 'SD Reader', 'serial': 'S1', 'children': [
        {'name': 'sda1', 'size': 15 * GB, 'fstype': 'exfat', 'label': 'PHOTOS', 'mountpoint': '/media/pi/PHOTOS'}]},
    {'name': 'sdb', 'type': 'disk', 'size': 2 * GB, 'tran': 'usb', 'rm': True, 'model': 'Tiny', 'children': []},
    {'name': 'sdd', 'type': 'disk', 'size': 500 * GB, 'tran': 'usb', 'rm': False, 'model': 'USB SSD backup', 'children': []},
    {'name': 'sde', 'type': 'disk', 'size': 64 * GB, 'tran': 'usb', 'rm': True, 'model': 'Busy', 'children': [
        {'name': 'sde1', 'size': 60 * GB, 'fstype': 'ext4', 'mountpoint': '/mnt/data'}]},
    {'name': 'nvme0n1', 'type': 'disk', 'size': 256 * GB, 'tran': 'nvme', 'children': []},
    {'name': 'sdc', 'type': 'disk', 'size': 64 * GB, 'tran': 'sata', 'children': []},
]
DUMP = """label: dos
label-id: 0x88a39fa6
device: /dev/mmcblk0
unit: sectors
sector-size: 512

/dev/mmcblk0p1 : start=        8192, size=      524288, type=c
/dev/mmcblk0p2 : start=      532480, size=    61988864, type=83
"""
calls = []


def fake_sh(*args, check=True, timeout=600, input=None):
    calls.append((args, input))
    a = args[0]
    if a == 'findmnt':
        return ('179:2' if args[-1] == '/' else '179:1') + '\n'
    if a == 'lsblk' and '-J' in args:
        return json.dumps({'blockdevices': DEVS})
    if a == 'lsblk':
        return 'mmcblk0\n'
    if a == 'cat':
        return '532480\n'
    if a == 'sfdisk' and '-d' in args:
        return DUMP
    if a == 'blkid':
        return 'abcd-uuid\n' if 'UUID' in args else 'rootfs\n'
    if a == 'sh':
        return '/usr/bin/rsync\n'
    return ''


c.sh = fake_sh
USED = 4 * GB
c.os = types.SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith('__')})
c.os.statvfs = lambda p: types.SimpleNamespace(f_blocks=USED // 4096 + 1000, f_bfree=1000, f_frsize=4096)
c.os.path = types.SimpleNamespace(**{k: getattr(os.path, k) for k in dir(os.path) if not k.startswith('__')})
c.os.path.realpath = lambda p: {'/dev/block/179:2': '/dev/mmcblk0p2', '/dev/block/179:1': '/dev/mmcblk0p1'}.get(p, p)
_exists = os.path.exists


src = c.source()
check('source = card holding /, 2 partitions, used 4 GB', src['disk'] == 'mmcblk0' and src['boot'] == 'mmcblk0p1' and src['root'] == 'mmcblk0p2' and abs(src['used'] - USED) < 10**7)
ts = {t['name']: t for t in c.targets(src)}
check('targets: only removable USB disks sdX (no SD, NVMe, SATA, USB SSD)', set(ts) == {'sda', 'sdb', 'sde'})
check('disk mounted outside /media is in use -> not usable', not ts['sde']['fits'] and ts['sde']['in_use'] == ['/mnt/data'])
check('16 GB card fits a 4 GB used 32 GB card (smaller card OK)', ts['sda']['fits'] and ts['sda']['model'] == 'Generic SD Reader')
check('2 GB card does not fit', not ts['sdb']['fits'])
check('existing partitions listed for the warning', ts['sda']['parts'][0]['label'] == 'PHOTOS')
c.BOOT_SELECT.write_text('usb\n')
check('scan reports USB boot selection', c.scan()['boot_select_usb'] is True)
roles = {d['name']: d['role'] for d in c.scan()['disks']}
check('disk list like lsblk with roles: ' + str(roles), roles == {'mmcblk0': 'source', 'sda': 'ok', 'sdb': 'small', 'sdd': 'fixed', 'sde': 'in_use', 'nvme0n1': 'other', 'sdc': 'other'})

for dev, sess, want in (('sda', False, '검사 시작'), ('sdb', True, '작음'), ('sde', True, '사용 중'), ('sdd', True, '찾지 못함'), ('sdz', True, '찾지 못함'), ('../x', True, '올바르지')):
    try:
        c.start(dev, sess); err = ''
    except RuntimeError as e:
        err = str(e)
    check(f'start {dev} refused: {err[:40]}', want in err)

# ---- worker, all commands faked
(c.MNT / 'etc').mkdir(parents=True)
(c.MNT / 'var/lib/dhcpcd5').mkdir(parents=True)
(c.MNT / 'etc/machine-id').write_text('0123456789abcdef\n')
(c.MNT / 'var/lib/dhcpcd5/duid').write_text('xx')


class FakePopen:
    def __init__(self, cmd, **kw):
        calls.append((tuple(cmd), None)); self.cmd = cmd; self.n = 0
        self.stderr = types.SimpleNamespace(read=lambda: '')
        self.returncode = None
    def poll(self):
        self.n += 1
        if self.n > 2: self.returncode = RC[0]
        return self.returncode
    def terminate(self): self.returncode = -15
    def wait(self, t=None): return self.returncode
    def kill(self): pass


RC = [0]
real_run = subprocess.run
c.subprocess = types.SimpleNamespace(Popen=FakePopen, DEVNULL=None, PIPE=None,
                                     run=lambda a, **k: types.SimpleNamespace(returncode=0, stdout='', stderr=''))
c.time = types.SimpleNamespace(sleep=lambda s: None, time=lambda: 0.0)
import fcntl
_real_path = pathlib.Path
class FakeSysPath(type(pathlib.Path())):
    pass
c.pathlib = types.SimpleNamespace(Path=lambda p: _real_path(str(p).replace('/sys/class/block/sda2/start', str(tmp / 'sda2_start'))))
(tmp / 'sda2_start').write_text('532480\n')
(tmp / 'dsmc-clone-boot').mkdir()
(tmp / 'dsmc-clone-boot' / 'cmdline.txt').write_text('console=tty1 root=/dev/sda2 rootfstype=ext4 rootwait\n')
lockfd = os.open(c.LOCK, os.O_RDWR | os.O_CREAT); fcntl.flock(lockfd, fcntl.LOCK_EX)   # what start() hands the worker
c.save(dict(running=True, pid=os.getpid(), dev='sda', phase='시작', pct=0, expect_size=16 * GB, expect_serial='S1'))
calls.clear()
c.worker('sda')
s = c.read_state()
seq = [a[0] for a, _ in calls]
check('worker done 100%: ' + str(s.get('phase')), s['done'] and s['pct'] == 100 and not s['running'] and not s.get('error'))
check('mounted target partition unmounted first, then wiped', ('umount', '/dev/sda1') in [a for a, _ in calls] and seq.index('wipefs') > seq.index('umount'))
table = next(i for a, i in calls if a[0] == 'sfdisk' and '-q' in a)
check('table written with same disk ID, root fills card', 'label-id: 0x88a39fa6' in table and '/dev/sda2 : start=      532480, type=83' in table and 'mmcblk0' not in table)
check('boot copied block for block', any(a[0] == 'dd' and 'if=/dev/mmcblk0p1' in a and 'of=/dev/sda1' in a for a, _ in calls))
check('root made with the same UUID/label', any(a[:5] == ('mkfs.ext4', '-F', '-q', '-U', 'abcd-uuid') and 'rootfs' in a for a, _ in calls))
rs = next(a for a, _ in calls if a[0] == 'rsync')
check('rsync -aHAXxS from / into the clone, swap excluded', '-aHAXxS' in rs and rs[-2] == '/' and '--exclude=/var/swap' in rs)
main = [x for x in seq if x in ('sfdisk', 'dd', 'mkfs.ext4', 'rsync', 'e2fsck', 'wipefs')]
check('order: wipe -> table -> boot -> mkfs -> copy: ' + ' '.join(main), main[:5] == ['wipefs', 'sfdisk', 'sfdisk', 'dd', 'mkfs.ext4'] and main[-1] == 'rsync')
check('clone boots from its own card: cmdline root=PARTUUID=88a39fa6-02', 'root=PARTUUID=88a39fa6-02 ' in (tmp / 'dsmc-clone-boot' / 'cmdline.txt').read_text())
check('partition table re-read and verified before writing', 'blockdev' in seq and seq.index('blockdev') < seq.index('dd'))
check('clone gets its own DHCP ID + machine-id (hostname kept)', not (c.MNT / 'var/lib/dhcpcd5/duid').exists() and (c.MNT / 'etc/machine-id').read_text() == '')

RC[0] = 23
c.save(dict(running=True, pid=os.getpid(), dev='sda', expect_size=16 * GB, expect_serial='S1'))
c.worker('sda')
s = c.read_state()
check('rsync 23 (live files) -> done with a warning', s['done'] and 'rsync 23' in s['warn'])
RC[0] = 12
c.save(dict(running=True, pid=os.getpid(), dev='sda', expect_size=16 * GB, expect_serial='S1'))
c.worker('sda')
s = c.read_state()
check('copy error -> failed with reason: ' + s['error'][:40], not s['running'] and not s['done'] and 'rsync' in s['error'])
RC[0] = 0
c.save(dict(running=True, pid=os.getpid(), dev='sda', expect_size=16 * GB, expect_serial='OTHER'))
c.worker('sda')
check('card swapped after selection -> refused', '다름' in c.read_state()['error'])
check('cancel never signals a pid that is not our worker', c.worker_pid_ok(os.getpid()) is False and c.worker_pid_ok(0) is False)
fcntl.flock(lockfd, fcntl.LOCK_UN)

c.save(dict(running=True, pid=os.getpid(), dev='sda', phase='파일 복사', pct=40))
check('worker gone (lock free) -> not running, even if its pid is alive (pid reuse)', c.read_state()['running'] is False and '비정상' in c.read_state()['error'])
fd2 = os.open(c.LOCK, os.O_RDWR); fcntl.flock(fd2, fcntl.LOCK_EX)
try:
    c.start('sda', True); e2 = ''
except RuntimeError as e:
    e2 = str(e)
check('second start while one runs -> refused: ' + e2[:30], '진행 중' in e2)
fcntl.flock(fd2, fcntl.LOCK_UN)
print(f'\nALL {ok} PASS')
