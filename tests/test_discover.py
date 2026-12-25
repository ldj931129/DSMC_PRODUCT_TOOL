"""IP search helpers: Windows command output parsing (Korean / English), candidate ranking, bench host choice, ID lists."""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import lite_core as core

ok = 0
def rejected_ids(x):
    try:
        core.parse_id_list(x)
        return False
    except ValueError:
        return True
def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print('PASS', name)

ARP_KO = """
인터페이스: 192.168.0.15 --- 0x7
  인터넷 주소           물리적 주소           유형
  192.168.0.1           88-36-6c-11-22-33     동적
  192.168.0.82          dc-a6-32-ab-cd-ef     동적
  192.168.0.255         ff-ff-ff-ff-ff-ff     정적
  224.0.0.22            01-00-5e-00-00-16     정적

인터페이스: 169.254.10.2 --- 0x12
  인터넷 주소           물리적 주소           유형
  169.254.33.7          e4-5f-01-00-11-22     동적
"""
arp = core.parse_arp(ARP_KO)
check('ARP (Korean) parsed, broadcast/multicast dropped', ('192.168.0.82', 'dc:a6:32:ab:cd:ef') in arp and ('169.254.33.7', 'e4:5f:01:00:11:22') in arp and not any(ip.endswith('.255') or ip.startswith('224.') for ip, _ in arp))
check('Raspberry Pi MAC recognised', core.is_pi_mac('dc-a6-32-ab-cd-ef') and core.is_pi_mac('E4:5F:01:00:11:22') and not core.is_pi_mac('88-36-6c-11-22-33'))
check('newer Raspberry Pi MAC blocks recognised, neighbours of shared blocks are not',
      all(core.is_pi_mac(x) for x in ('88-A2-9E-01-02-03', '98-FE-54-01-02-03', 'F0-40-AF-91-02-03', '8C-1F-64-34-A1-02'))
      and not any(core.is_pi_mac(x) for x in ('F0-40-AF-81-02-03', '8C-1F-64-34-B1-02', '', None)))

IF_EN = """
Idx     Met         MTU          State                Name
---  ----------  ----------  ------------  ---------------------------
  1          75  4294967295  connected     Loopback Pseudo-Interface 1
 12          25        1500  connected     Ethernet
 18          35        1500  disconnected  Wi-Fi
"""
IF_KO = """
Idx     Met         MTU          상태                이름
---  ----------  ----------  ------------  ---------------------------
  1          75  4294967295  연결됨           Loopback Pseudo-Interface 1
 12          25        1500  연결됨           이더넷
"""
check('IPv6 interfaces (EN/KO): connected, no loopback', core.parse_ipv6_interfaces(IF_EN) == [12] and core.parse_ipv6_interfaces(IF_KO) == [12])

check('IPv6 interfaces: unknown state word still asked', core.parse_ipv6_interfaces(IF_KO.replace('연결됨', 'verbunden')) == [12])

NB_KO = """
인터페이스 12: 이더넷

인터넷 주소                              물리적 주소       유형
--------------------------------------------  -----------------  -----------
fe80::1a2b:3c4d:5e6f:7788                     dc-a6-32-ab-cd-ef  Reachable
ff02::1                                       33-33-00-00-00-01  Permanent
fe80::9999                                    33-33-00-00-00-02  Permanent
"""
nb = core.parse_ipv6_neighbors(NB_KO)
check('IPv6 neighbours with %scope, multicast dropped', nb == [('fe80::1a2b:3c4d:5e6f:7788%12', 'dc:a6:32:ab:cd:ef')])

# discover() with injected commands (no network): ARP Pi on link-local, no subnet scan
core.resolve_names = lambda names, timeout=3.0: {}
_banner = core.ssh_banner
core.ssh_banner = lambda host, timeout=.6: 'SSH-2.0-OpenSSH_8.4p1 Raspbian-5+deb11u3' if host.startswith(('169.254.33.7', '192.168.0.82')) else None
fake = lambda args, timeout=6: ARP_KO if args[0] == 'arp' else ''
res = core.discover(cmd=fake, local=['169.254.10.2'], deep=False)
check('discover: Pi candidates from ARP, best first: ' + ', '.join(d['host'] for d in res), [d['host'] for d in res] == ['169.254.33.7', '192.168.0.82'] and all(d['pi'] for d in res))
core.ssh_banner = lambda host, timeout=.6: 'SSH-2.0-OpenSSH_8.4p1 Raspbian'
fake2 = lambda args, timeout=6: ARP_KO if args[0] == 'arp' else (NB_KO if 'neighbors' in args else (IF_KO if 'interfaces' in args else ''))
core.os.name, saved = 'nt', core.os.name
try:
    res2 = core.discover(cmd=fake2, local=['192.168.0.15'], deep=False)
finally:
    core.os.name = saved
check('same Pi over IPv4 and IPv6 shown once: ' + ', '.join(d['host'] for d in res2), [d['host'] for d in res2].count('192.168.0.82') == 1 and not any(':' in d['host'] for d in res2) and 'IPv6도 가능' in core.describe_candidate([d for d in res2 if d['host'] == '192.168.0.82'][0]))
new_pi = NB_KO.replace('dc-a6-32', '88-a2-9e')
core.os.name = 'nt'
try:
    res3 = core.discover(cmd=lambda args, timeout=6: new_pi if 'neighbors' in args else (IF_KO if 'interfaces' in args else ''), local=[], deep=False)
finally:
    core.os.name = saved
check('direct cable: newer Pi found over IPv6 link-local', [d['host'] for d in res3] == ['fe80::1a2b:3c4d:5e6f:7788%12'] and res3[0]['pi'])
check('candidate description readable', 'Raspberry Pi' in core.describe_candidate(res[0]) and 'ARP' in core.describe_candidate(res[0]))

check('bench host: IPv4 SSH host used as is', core.pick_bench_host('192.168.0.82', [], local=[]) == '192.168.0.82')
check('bench host: IPv6 / name SSH -> Pi IPv4 on a PC subnet', core.pick_bench_host('dsmcMP2.local', [{'ip': '10.0.0.5'}, {'ip': '169.254.33.7'}], local=['169.254.10.2']) == '169.254.33.7')
check('bench host: none when Pi has no IPv4', core.pick_bench_host('fe80::1%12', [], local=['169.254.10.2']) is None)
# 64-bit Raspberry Pi OS says "Debian", and its MAC is in the ARP table only after the SSH sweep touched it
seen = []
core.ssh_banner = lambda host, timeout=.6: (seen.append(host), 'SSH-2.0-OpenSSH_9.2p1 Debian-2+deb12u3' if host == '192.168.0.82' else None)[1]
res4 = core.discover(cmd=lambda args, timeout=6: ARP_KO if args[0] == 'arp' and '192.168.0.82' in seen else '', local=['192.168.0.15'])
check('64-bit Pi OS met for the first time is recognised as a Pi', [(d['host'], d['pi']) for d in res4] == [('192.168.0.82', True)])
import socket
srv = socket.create_server(('127.0.0.1', 0)); _cc = socket.create_connection
socket.create_connection = lambda a, timeout=None: _cc(srv.getsockname(), timeout)
check('open port 22 but slow banner: still listed', _banner('x') == '')
port = srv.getsockname()[1]; socket.create_connection = _cc
check('bench host: IPv4 SSH address wins without probing', core.find_bench_host('dsmcMP2.local', '10.1.2.3', [{'ip': '10.0.0.5'}], port=1) == '10.1.2.3')
socket.create_connection = lambda a, timeout=None: _cc(('127.0.0.1', port), timeout) if a[0] == 'fe80::7%12' else (_ for _ in ()).throw(OSError())
check('bench host: Pi without a reachable IPv4 -> IPv6 of the SSH connection', core.find_bench_host('fe80::7%12', '', [{'ip': '10.0.0.5'}]) == 'fe80::7%12')
socket.create_connection = lambda a, timeout=None: (_ for _ in ()).throw(OSError())
check('bench host: nothing answers, or only a global IPv6 the server refuses -> None', core.find_bench_host('x.local', '2001:db8::1', []) is None and core.find_bench_host('fe80::7%12', '', []) is None)
socket.create_connection = _cc
check('bench URL with an IPv6 scope', core.Bench('fe80::7%12', 't').base == 'http://[fe80::7%2512]:8080')
def rejected(x):
    try:
        core.check_ip(x)
        return False
    except ValueError:
        return True
check('host input accepts IPv4 / IPv6 link-local / name, rejects junk',
      core.check_ip(' 192.168.0.82 ') == '192.168.0.82' and core.check_ip('[fe80::1%12]') == 'fe80::1%12'
      and core.check_ip('dsmcMP2.local') == 'dsmcMP2.local' and all(rejected(x) for x in ('192.168.0.300', 'a b', '-x', '1.2.3', 'fe80::1%a b', 'fe80::1%')))
check('feeder ID list: "1-3, 7;9" -> canonical "1-3,7,9"', core.ids_text(core.parse_id_list('1 - 3, 07;9')) == '1-3,7,9' and rejected_ids('0-3') and rejected_ids('5-1'))
print(f'\nALL {ok} PASS')
