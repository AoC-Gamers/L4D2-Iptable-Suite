#!/usr/bin/python3
"""Compiler regressions for bounded iptables hashlimit state."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.compiler import generate, short
from core.config import Configuration


class HashlimitCapacityTests(unittest.TestCase):
    def candidate(self, backend, capacity=16):
        return generate(Configuration(
            backend,
            only=['tcp_ssh', 'http_https_protect', 'l4d2_tcp_protect'],
            overrides={
                'SSH_PORT': '22222',
                'HTTP_HTTPS_PORTS': '18080',
                'L4D2_GAMESERVER_TCP_PORTS': '18081',
                'STATE_CAPACITY': str(capacity),
                'FAMILY_POLICY': 'ipv4-block-ipv6',
            },
            privileged=False,
        ))

    def test_iptables_capacity_overrides_module_defaults_for_every_hashlimit(self):
        candidate = self.candidate('iptables')
        rules = [
            rule
            for family in candidate['families'].values()
            for tables in family.values()
            for chain_rules in tables.values()
            for rule in chain_rules
            if '--hashlimit-name' in rule
        ]
        self.assertTrue(rules, 'expected generated hashlimit rules')
        for rule in rules:
            with self.subTest(rule=rule):
                for flag in ('--hashlimit-htable-size', '--hashlimit-htable-max'):
                    self.assertIn(flag, rule)
                    self.assertEqual(rule[rule.index(flag) + 1], '16')
                self.assertIn('--hashlimit-htable-expire', rule)

    def test_other_backend_is_unchanged(self):
        candidate = self.candidate('nftables')
        text = '\n'.join(obj['text'] for obj in candidate['objects'])
        self.assertIn(' size 16 {', text)

    def test_iptables_refill_expiry_replaces_module_expiry(self):
        candidate = generate(Configuration(
            'iptables',
            only=['tcp_ssh', 'http_https_protect'],
            overrides={
                'SSH_RATE': '1/hour', 'SSH_BURST': '20',
                'HTTP_HTTPS_RATE': '1/hour', 'HTTP_HTTPS_BURST': '10',
            },
            privileged=False,
        ))
        rules = [
            rule
            for family in candidate['families'].values()
            for tables in family.values()
            for chain_rules in tables.values()
            for rule in chain_rules
            if '--hashlimit-name' in rule
        ]
        expiries = {rule[rule.index('--hashlimit-htable-expire') + 1] for rule in rules}
        self.assertEqual(expiries, {'72000000', '36000000'})

    def test_game_oob_budget_is_bounded_and_precedes_class_accept(self):
        for backend in ('nftables', 'iptables'):
            with self.subTest(backend=backend):
                candidate = generate(Configuration(
                    backend, profiles=['games'],
                    overrides={'FAMILY_POLICY': 'ipv4-block-ipv6'} if backend == 'iptables' else {},
                    privileged=False,
                ))
                if backend == 'nftables':
                    text = '\n'.join(obj['text'] for obj in candidate['objects'])
                    game = [line for line in text.splitlines() if 'add rule inet firewall_main input_l4d2_udp ' in line]
                    host = [line for line in text.splitlines() if 'add rule inet firewall_main input ' in line]
                    self.assertLess(next(i for i, line in enumerate(host) if 'meta nfproto ipv6 udp dport' in line and 'drop' in line),
                                    next(i for i, line in enumerate(host) if 'jump input_core_allow' in line))
                    self.assertLess(next(i for i, line in enumerate(game) if 'jump oob_global_limit' in line),
                                    next(i for i, line in enumerate(game) if 'jump a2s_info_limit' in line))
                    self.assertIn('udp dport timeout 5s limit rate 240/second burst 960 packets', text)
                    self.assertIn('jump oob_global_limit_sourcetv', text)
                else:
                    chains = candidate['families']['4']['filter']
                    game = chains[short('input')]
                    oob = short('host_OOB_GLOBAL_LIMIT')
                    a2s = short('host_A2S_LIMITS')
                    self.assertLess(next(i for i, rule in enumerate(game) if rule[-1] == oob),
                                    next(i for i, rule in enumerate(game) if rule[-1] == a2s))
                    budget = chains[oob][0]
                    self.assertEqual(budget[budget.index('--hashlimit-htable-size') + 1], '8192')
                    self.assertEqual(budget[budget.index('--hashlimit-htable-expire') + 1], '5000')
                    tv = short('host_OOB_GLOBAL_LIMIT_SOURCETV')
                    self.assertIn(tv, [rule[rule.index('-j') + 1] for rule in game if '-j' in rule])
                    self.assertEqual(chains[tv][0][chains[tv][0].index('--hashlimit-htable-size') + 1], '8192')

    def test_game_oob_budget_inherits_existing_global_tuning(self):
        for backend in ('nftables', 'iptables'):
            values = {'UDP_NEW_GLOBAL_RATE': '600', 'UDP_NEW_GLOBAL_BURST': '2400',
                      'SOURCETV_UDP_NEW_GLOBAL_RATE': '1800', 'SOURCETV_UDP_NEW_GLOBAL_BURST': '7200'}
            if backend == 'iptables':
                values['FAMILY_POLICY'] = 'ipv4-block-ipv6'
            config = Configuration(backend, profiles=['games'], overrides=values)
            self.assertEqual(config.values['L4D2_OOB_GLOBAL_RATE'], '600')
            self.assertEqual(config.values['L4D2_OOB_GLOBAL_BURST'], '2400')
            self.assertEqual(config.values['SOURCETV_OOB_GLOBAL_RATE'], '1800')
            self.assertEqual(config.values['SOURCETV_OOB_GLOBAL_BURST'], '7200')
            config = Configuration(backend, profiles=['games'], overrides={**values, 'L4D2_OOB_GLOBAL_RATE': '300'})
            self.assertEqual(config.values['L4D2_OOB_GLOBAL_RATE'], '300')
            self.assertEqual(config.values['L4D2_OOB_GLOBAL_BURST'], '2400')


if __name__ == '__main__':
    unittest.main(verbosity=2)
