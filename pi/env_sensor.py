"""Board temperature / humidity: Sensirion SHT40 on the Pi I2C bus (GPIO2/3, /dev/i2c-1), address 0x44.

Same sensor and formulas as production deepscan.dsmc/thermometer.js (SHT40_AD1B_R2, command 0xFD).
The older SHT3x-style part (thermometer.js SHT40_AB1B_R2, command 0x2400) is tried if 0xFD gets no answer.
Production drives the bus through rpio (/dev/mem) and does not need the kernel I2C device. The bench reads
only through /dev/i2c-1 and never changes the system: if that device is not enabled, the reading is skipped
("I2C 꺼짐") instead of turning it on at runtime.
"""
import fcntl, os, time

DEV = '/dev/i2c-1'
ADDR = 0x44
I2C_SLAVE = 0x0703


def crc8(data):
    c = 0xFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x31) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def decode(raw, kind='sht40'):
    """6 bytes (T msb, T lsb, crc, RH msb, RH lsb, crc) -> (°C, %RH). Raises ValueError on a bad CRC."""
    if len(raw) != 6 or crc8(raw[0:2]) != raw[2] or crc8(raw[3:5]) != raw[5]:
        raise ValueError('CRC 오류')
    t = -45 + 175 * (raw[0] << 8 | raw[1]) / 65535
    rh_raw = raw[3] << 8 | raw[4]
    rh = (-6 + 125 * rh_raw / 65535) if kind == 'sht40' else 100 * rh_raw / 65535
    return round(t, 1), round(min(100.0, max(0.0, rh)), 1)


def bus_ready():
    """True if the kernel I2C device exists. Nothing is enabled or loaded here."""
    return os.path.exists(DEV)


def read_once():
    fd = os.open(DEV, os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_SLAVE, ADDR)
        last = None
        for kind, cmd in (('sht40', b'\xFD'), ('sht3x', b'\x24\x00')):
            try:
                os.write(fd, cmd)
                time.sleep(.02)
                return decode(os.read(fd, 6), kind) + (kind,)
            except (OSError, ValueError) as e:
                last = e
        raise OSError(f'온습도 센서(0x44) 응답 없음: {last}')
    finally:
        os.close(fd)


class EnvSensor:
    """Polled from the bench worker: read() at most every `period` s, returns the last result dict."""
    def __init__(self, demo=False, period=2.0):
        self.demo, self.period, self.next = demo, period, 0.0
        self.state = dict(ok=False, temp=None, humi=None, sensor='', error='측정 대기', note='')
        self.enabled = False

    def read(self):
        now = time.monotonic()
        if now < self.next:
            return self.state
        self.next = now + self.period
        if self.demo:
            self.state = dict(ok=True, temp=24.3, humi=55.1, sensor='DEMO', error='', note='')
            return self.state
        if not bus_ready():
            self.state = dict(ok=False, skip=True, temp=None, humi=None, sensor='', note='',
                              error=f'Pi I2C 꺼짐 ({DEV} 없음) — 이 Pi에선 확인 불가')
            self.next = now + 30.0
            return self.state
        try:
            t, h, kind = read_once()
            self.state = dict(ok=True, temp=t, humi=h, sensor=kind.upper(), error='', note=self.state.get('note', ''))
        except Exception as e:
            self.state = dict(ok=False, temp=None, humi=None, sensor='', error=str(e)[:160], note=self.state.get('note', ''))
            self.next = now + max(self.period, 5.0)      # a missing sensor is not retried 5x a second
        return self.state
