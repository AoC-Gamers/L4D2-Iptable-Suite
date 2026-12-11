#!/usr/bin/python3
"""Kernel-only S2S schema 3 -> 4 migration and rollback in a private netns."""
import copy
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import engine
from core.compiler import generate
from core.config import Configuration
from core.store import Store


assert os.readlink('/proc/self/ns/net') != os.environ['SUITE_HOST_NETNS']
engine.command(['iptables-nft', '-N', 'DOCKER-USER'])
engine.command(['iptables-nft', '-I', 'FORWARD', '1', '-j', 'DOCKER-USER'])

candidate = generate(Configuration('nftables', only=['openvpn_sitetosite'], overrides={
    'OVPNS2S_INTERFACE': 'tun0',
    'OVPNS2S_LOCAL_INTERFACE': 'lan0',
    'OVPNS2S_LOCAL_SUBNETS': '192.0.2.0/24',
    'OVPNS2S_REMOTE_SUBNETS': '10.8.0.0/24',
    'OVPNS2S_ALLOW_LAN': 'true',
    'ROUTED_POLICY': 'unmanaged',
}))
old = copy.deepcopy(candidate)
old['schema'] = 3
for desc in old['shared_rules']:
    desc.pop('format', None)

live = engine.inspect('nftables')
old_install = engine.prepare(old, [old], live)
engine.check(old_install)
engine.execute(old_install)
live = engine.inspect('nftables')
assert not engine.docker_forward_diagnostic(live, ('4',))['ok']
engine.require_owned_present(old, live)

engine.preflight(candidate, old, live)
snapshot = engine.snapshot(old, live)
forward_before = engine.command(['nft', '-j', '-s', 'list', 'chain', 'ip', 'filter', 'FORWARD']).stdout
upgrade = engine.prepare(candidate, [old, candidate], live)
assert [kind for kind, _ in upgrade] == ['iptables-nft-restore', 'nft']
engine.check(upgrade)
engine.execute(engine.TransactionBatch([upgrade[0]]))
partial_live = engine.inspect('nftables')
assert not engine.docker_forward_diagnostic(partial_live, ('4',))['ok']
partial_rollback = engine.prepare(snapshot, [old, candidate, snapshot], partial_live, rollback=True)
engine.check(partial_rollback)
engine.execute(partial_rollback)
live = engine.inspect('nftables')
engine.require_owned_present(old, live)
upgrade = engine.prepare(candidate, [old, candidate], live)
engine.check(upgrade)
engine.execute(upgrade)
live = engine.inspect('nftables')
assert engine.docker_forward_diagnostic(live, ('4',))['ok']
assert live['docker'] == 'iptables'
assert engine.command(['nft', '-j', '-s', 'list', 'chain', 'ip', 'filter', 'FORWARD']).stdout == forward_before
engine.require_owned_present(candidate, live)
rows, _ = engine._compat_inventory(live, 'ip')
assert len(rows) == 2
assert {x['comment'] for x in rows} == {x['comment'] for x in candidate['shared_rules']}

rollback = engine.prepare(snapshot, [old, candidate, snapshot], live, rollback=True)
assert [kind for kind, _ in rollback] == ['nft', 'iptables-nft-restore']
engine.check(rollback)
engine.execute(rollback)
live = engine.inspect('nftables')
assert not engine.docker_forward_diagnostic(live, ('4',))['ok']
engine.require_owned_present(old, live)
assert all(not engine._compat_exists(x, live) for x in candidate['shared_rules']
           if x.get('format') == 'iptables-nft')

upgrade = engine.prepare(candidate, [old, candidate], live)
engine.check(upgrade)
engine.execute(upgrade)
live = engine.inspect('nftables')
engine.require_owned_present(candidate, live)
disable = engine.prepare(None, [candidate], live)
assert [kind for kind, _ in disable] == ['iptables-nft-restore', 'nft']
engine.check(disable)
engine.execute(disable)
live = engine.inspect('nftables')
rows, _ = engine._compat_inventory(live, 'ip')
assert not rows
assert engine.docker_forward_diagnostic(live, ('4',))['ok']
store = Store(os.environ['SUITE_TEST_STATE'])
with store.lock():
    assert store.apply_locked(candidate, local=True) is None
    assert store.get('current')['schema'] == 4
    assert store.apply_locked({**candidate, 'disabled': True}, local=True) is None
    assert store.get('current') is None
    assert store.apply_locked(old, local=True) is None
    token = store.apply_locked(candidate, timeout=30, watchdog='process')
    assert token and store.get('pending')['candidate']['schema'] == 4
    assert engine.docker_forward_diagnostic(engine.inspect('nftables'), ('4',))['ok']
    assert store.rollback_locked(token)
    assert store.get('current')['schema'] == 3
    assert not engine.docker_forward_diagnostic(engine.inspect('nftables'), ('4',))['ok']
    assert store.apply_locked({**old, 'disabled': True}, local=True) is None
print('S2S COMPAT KERNEL PASS: upgrade, serialization, ownership, journal rollback, disable')
