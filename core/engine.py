"""Engine I/O: only registered suite objects and exact integration rules."""
import json
import ipaddress
import re
import shlex
import subprocess
import time
from .config import BOOT_GUARD_TABLE, PolicyError, require

SAFE_ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'}


def command(argv, text=None, optional=False, deadline=None):
    timeout = 120
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
        require(timeout > 0, 'Apply deadline expired before the next firewall operation')
        if argv and argv[0].endswith('-restore'):
            require(timeout >= 1, 'Insufficient deadline budget to acquire the iptables lock safely')
            argv = [*argv]
            wait_at = argv.index('--wait') + 1
            argv[wait_at] = str(max(1, min(10, int(timeout))))
    r = subprocess.run(argv, input=text, text=True, capture_output=True, env=SAFE_ENV, timeout=timeout, check=False)
    if not optional:
        require(r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}")
    return r


_frontend = 'auto'


class TransactionBatch(list):
    """Sequence of engine transactions with an optional apply deadline."""
    deadline = None

def ipcmd(f, suffix=''):
    base = 'iptables' if str(f) == '4' else 'ip6tables'
    return base + ('' if _frontend == 'auto' else '-' + _frontend) + suffix


def _filter_save_incompatible(text):
    return bool(re.search(r"(?m)^# Table [`']filter' is incompatible\b", text))


def inspect(backend, frontend='auto'):
    global _frontend
    _frontend = frontend
    tables = command(['nft', '-j', 'list', 'tables'])
    nt = [(x['table']['family'], x['table']['name']) for x in json.loads(tables.stdout)['nftables'] if 'table' in x]
    versions = {str(f): command([ipcmd(f), '--version']).stdout.strip() for f in (4, 6)}
    detected = {'nft' if '(nf_tables)' in value else 'legacy' if '(legacy)' in value else 'unknown' for value in versions.values()}
    effective = next(iter(detected)) if len(detected) == 1 else 'mixed'
    if backend == 'iptables':
        require(effective in ('nft','legacy'), 'IPv4/IPv6 iptables frontends differ or are unknown; migrate explicitly')
    if effective in ('nft','legacy'):
        # Pin binaries for this operation instead of rereading mutable alternatives.
        _frontend = effective
    iprules = {str(f): command([ipcmd(f, '-save')]).stdout for f in (4, 6)}
    nft_docker_chains = {}
    if effective == 'nft':
        for family, name in (('4', 'ip'), ('6', 'ip6')):
            if _filter_save_incompatible(iprules[family]):
                nft_docker_chains[family] = {}
                for chain in ('FORWARD', 'DOCKER-USER'):
                    result = command(['nft', '-j', '-s', 'list', 'chain', name, 'filter', chain], optional=True)
                    nft_docker_chains[family][chain] = result.stdout if result.returncode == 0 else None
    docker_nf = any(n == 'docker-bridges' for _, n in nt)
    docker_ip = (any(':DOCKER-USER ' in text for text in iprules.values())
                 or any(chains.get('DOCKER-USER') is not None for chains in nft_docker_chains.values()))
    docker = 'mixed' if docker_nf and docker_ip else 'nftables' if docker_nf else 'iptables' if docker_ip else 'none'
    return {'tables': nt, 'versions': versions, 'frontend': effective, 'iprules': iprules, 'docker': docker,
            'nft_docker_chains': nft_docker_chains,
            'nft_version': command(['nft', '--version']).stdout.strip()}


SUPPORTED_IPTABLES_VERSIONS = {'1.8.10'}


def version_identity(versions):
    identities = set()
    for family, name in (('4', 'iptables'), ('6', 'ip6tables')):
        value = versions.get(family, '')
        match = re.fullmatch(re.escape(name) + r' v([0-9]+\.[0-9]+\.[0-9]+)[^()\n]* \((nf_tables|legacy)\)[^\n]*', value)
        require(match, f'Compatibility: unknown IPv{family} iptables version identity')
        identities.add((match[1], 'nft' if match[2] == 'nf_tables' else 'legacy'))
    require(len(identities) == 1, 'Compatibility: IPv4/IPv6 versions or frontends differ')
    return next(iter(identities))


def compatibility(previous, live, accept_version_change=False):
    new_version, frontend = version_identity(live['versions'])
    require(live.get('frontend', frontend) == frontend, 'Compatibility: inconsistent effective frontend')
    if not previous or not previous.get('versions'):
        require(new_version in SUPPORTED_IPTABLES_VERSIONS or accept_version_change,
                'Compatibility: iptables version not evaluated; use explicit --accept-version-change maintenance flow')
        return {'decision': 'evaluated-version' if new_version in SUPPORTED_IPTABLES_VERSIONS else 'operator-maintenance',
                'previous': None, 'current': live['versions'], 'frontend': frontend}
    old_version, old_frontend = version_identity(previous['versions'])
    pinned = previous.get('config', {}).get('IPTABLES_FRONTEND', old_frontend)
    require(frontend == old_frontend == pinned, 'iptables frontend changed; explicit migration required')
    equal = previous['versions'] == live['versions']
    acceptance = previous.get('compatibility', {})
    accepted = (acceptance.get('decision') == 'operator-maintenance'
                and acceptance.get('current') == live['versions']
                and acceptance.get('frontend') == frontend)
    known_equal = equal and (new_version in SUPPORTED_IPTABLES_VERSIONS or accepted)
    evaluated = old_version in SUPPORTED_IPTABLES_VERSIONS and new_version in SUPPORTED_IPTABLES_VERSIONS
    require(known_equal or evaluated or accept_version_change,
            'iptables backend/version changed and transition is not evaluated; use --accept-version-change explicitly in maintenance')
    return {'decision': 'unchanged' if known_equal else 'evaluated-version' if evaluated else 'operator-maintenance',
            'previous': previous['versions'], 'current': live['versions'], 'frontend': frontend}


def preflight(policy, previous, live, accept_version_change=False, legacy_owned=()):
    require(not previous or previous['backend'] == policy['backend'], 'Backend change requires disabling old suite and an explicit migration')
    if policy['backend'] == 'nftables' and not policy.get('disabled'):
        require(not any(obj.get('family') == 'inet' and obj.get('name') == BOOT_GUARD_TABLE
                        for obj in policy.get('objects', [])),
                f'nftables table inet {BOOT_GUARD_TABLE} is reserved for the boot guard')
    v = policy['config']
    if previous and policy['backend'] == 'iptables':
        if policy.get('disabled'):
            expected = previous.get('config', {}).get('IPTABLES_FRONTEND')
            if expected not in ('nft', 'legacy'):
                old_versions = previous.get('versions', {})
                markers = {'nft' if '(nf_tables)' in value else 'legacy' if '(legacy)' in value else 'unknown'
                           for value in old_versions.values()}
                expected = next(iter(markers)) if len(markers) == 1 else 'unknown'
            require(expected in ('nft', 'legacy') and live.get('frontend') == expected,
                    'iptables frontend changed; refusing to disable through a different engine')
        else:
            compatibility(previous, live, accept_version_change)
    if not previous and policy['backend'] == 'iptables' and not policy.get('disabled'):
        compatibility(None, live, accept_version_change)
    if policy['access']['containers'] and not policy.get('disabled'):
        docker = live['docker']
        require(docker != 'none', 'No Docker integration objects detected; start/configure Docker separately before applying')
        require(docker != 'mixed', 'Ambiguous Docker backends: nft tables plus DOCKER-USER; migrate explicitly')
        require(v['DOCKER_BACKEND'] in ('auto', docker), 'Declared Docker backend differs from kernel objects')
        require(policy['backend'] != 'iptables' or docker == 'iptables', 'iptables suite with native nft Docker unsupported')
        if docker == 'iptables' and policy['backend'] == 'iptables':
            diagnostic = docker_forward_diagnostic(live, ('4', '6'), previous if previous and not previous.get('disabled') else None)
            require(diagnostic['ok'], 'Docker integration preflight failed: ' + '; '.join(diagnostic['errors']))
    if policy['backend'] == 'nftables' and policy['access']['forward'] and not policy.get('disabled'):
        require(live['docker'] not in ('iptables', 'mixed'), 'Native nft routed grants with Docker iptables may encounter FORWARD DROP; use iptables suite or migrate Docker explicitly')
    if policy['backend'] == 'nftables':
        registered = {(x['family'], x['name']) for x in (previous or {}).get('objects', [])}
        registered.update(legacy_owned)
        for obj in policy['objects']:
            key = (obj['family'], obj['name'])
            require(key not in live['tables'] or key in registered, f"Object not owned: {key}; explicit legacy migration required")
        shared = _shared_descriptors(*(p for p in (previous, policy) if p))
        if shared:
            require(policy['backend'] == 'nftables' and live.get('docker') == 'iptables'
                    and live.get('frontend') == 'nft',
                    'Shared routing requires Docker iptables with the nft frontend')
            require(v.get('DOCKER_BACKEND') in ('auto', 'iptables'),
                    'Shared routing requires DOCKER_BACKEND=iptables')
            for family, table, chain in sorted({(x['family'], x['table'], x['chain']) for x in shared}):
                require(_chain_exists(family, table, chain),
                        f'Shared routing requires existing nft chain {family}/{table}/{chain}')
                _require_docker_user_link(family)
            candidate_compat = [x for x in policy.get('shared_rules', [])
                                if x.get('format') == 'iptables-nft']
            if candidate_compat and (previous or {}).get('shared_rules'):
                require({x['comment']: _rule_semantics(x['text'])
                         for x in policy['shared_rules']} ==
                        {x['comment']: _rule_semantics(x['text'])
                         for x in previous['shared_rules']},
                        'S2S grant changes require a separate disable and re-enable maintenance flow')
            previous_compat = {x['comment'] for x in (previous or {}).get('shared_rules', [])
                               if x.get('format') == 'iptables-nft'}
            for desc in candidate_compat:
                native = [row for row in _inventory_chain(desc['family'], 'filter', 'DOCKER-USER')
                          if row['comment'] == desc['comment']]
                registered_native = {x['comment'] for x in (previous or {}).get('shared_rules', [])
                                     if 'format' not in x}
                require(not native or desc['comment'] in registered_native,
                        f'Unregistered native S2S marker collision: {desc["comment"]}')
                if desc['comment'] not in previous_compat:
                    require(not _compat_exists(desc, live),
                            f'Unregistered S2S iptables marker collision: {desc["comment"]}')
            for family in {x['family'] for x in candidate_compat if x['comment'] not in previous_compat}:
                saved = live['iprules']['4' if family == 'ip' else '6']
                if _filter_save_incompatible(saved):
                    result = command(['nft', '-j', '-a', 'list', 'chain', family, 'filter', 'DOCKER-USER'])
                    try:
                        entries = json.loads(result.stdout)['nftables']
                        opaque = [expr['xt'] for item in entries if isinstance(item, dict)
                                  and isinstance(item.get('rule'), dict)
                                  for expr in item['rule'].get('expr', [])
                                  if isinstance(expr, dict) and isinstance(expr.get('xt'), dict)
                                  and expr['xt'].get('name') == 'comment']
                    except (ValueError, KeyError, TypeError) as exc:
                        raise PolicyError('Invalid Docker shared-chain inventory') from exc
                    require(not opaque,
                            'Opaque iptables comment rules in incompatible DOCKER-USER; cannot prove S2S ownership')
    else:
        old = (previous or {}).get('families', {})
        for f, tables in policy['families'].items():
            live_tables = parse_save(live['iprules'][f])
            for t, chains in tables.items():
                for chain in chains:
                    require(chain not in live_tables.get(t, {}).get('chains', {}) or chain in old.get(f, {}).get(t, {}), f"Chain not registered: {f}/{t}/{chain}")
    # Never silently run beside an old layout with broad/bypassing rules.
    if previous and policy['backend'] == 'iptables' and not policy.get('disabled'):
        # At boot, the confirmed journal may outlive the kernel ruleset. Permit
        # a full restore only when none of the registered suite chains exist;
        # if any do exist, keep requiring intact first-position integration.
        registered = previous.get('families', {})
        owned_present = False
        for f, tables in registered.items():
            parsed = parse_save(live['iprules'][f])
            owned_present |= any(
                chain in parsed.get(table, {}).get('chains', {})
                for table, chains in tables.items() for chain in chains
            )
        if owned_present:
            for f in ('4','6'):
                parsed = parse_save(live['iprules'][f])
                for table, parent, c in previous.get('hooks', []):
                    # Removing the last container grant must remain possible if
                    # Docker has gone away or its own hook has changed. The
                    # candidate no longer relies on DOCKER-USER in that case.
                    if parent == 'DOCKER-USER' and not policy.get('access', {}).get('containers'):
                        continue
                    rs = [r for r in parsed.get(table, {}).get('rules', []) if r[1] == parent]
                    if c not in previous.get('families', {}).get(f, {}).get(table, {}):
                        continue
                    require(rs and rs[0] == hook_rule(parent, c), f'Suite integration missing or no longer first: IPv{f} {table}/{parent}; operator review required')
    if not previous:
        require(not any(':UDP_GAME_NEW_LIMIT ' in x or ':SSHfilter ' in x for x in live['iprules'].values()), 'Legacy suite detected; follow migration guide before claiming new objects')


def parse_save(text):
    tables = {}
    current = None
    for line in text.splitlines():
        if line.startswith('*'):
            current = tables.setdefault(line[1:], {'chains': {}, 'rules': []})
        elif line.startswith(':') and current is not None:
            chain = line.split()[0][1:]
            current['chains'][chain] = line
        elif line.startswith('-A ') and current is not None:
            current['rules'].append(shlex.split(line))
    return tables


def hook_rule(parent, target):
    return ['-A', parent, '-m', 'comment', '--comment', 'l4d2-suite:integration', '-j', target]


def _jump_targets(rule, chain):
    """Return jump/goto operations in one parsed iptables-save rule."""
    result = []
    i = 2
    while i < len(rule):
        token = rule[i]
        if token in ('-j', '--jump', '-g', '--goto') and i + 1 < len(rule):
            result.append((token, rule[i + 1]))
            i += 2
        elif token.startswith('--jump='):
            result.append(('--jump', token.split('=', 1)[1]))
            i += 1
        elif token.startswith('--goto='):
            result.append(('--goto', token.split('=', 1)[1]))
            i += 1
        else:
            i += 1
    return [(operation, target) for operation, target in result if target == chain]


def _unconditional_jump(rule, source, target):
    """Accept only a plain jump plus inert comment/counter syntax."""
    if len(rule) < 3 or rule[:2] != ['-A', source]:
        return False
    tokens = list(rule[2:])
    if len(tokens) >= 3 and tokens[0] == '-c' and all(x.isdecimal() for x in tokens[1:3]):
        tokens = tokens[3:]
    jumps = 0
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == '-m' and i + 1 < len(tokens) and tokens[i + 1] == 'comment':
            if i + 3 >= len(tokens) or tokens[i + 2] != '--comment':
                return False
            i += 4
            continue
        if token in ('-j', '--jump') and i + 1 < len(tokens) and tokens[i + 1] == target:
            jumps += 1
            i += 2
            continue
        if token == '--jump=' + target:
            jumps += 1
            i += 1
            continue
        return False
    return jumps == 1


def docker_forward_diagnostic(live, families=('4', '6'), previous=None):
    """Read-only structural diagnosis for iptables Docker forwarding.

    Docker's FORWARD chain must reach DOCKER-USER through one unconditional,
    first rule. When a registered suite hook is already installed there, it must
    remain the unique first rule in DOCKER-USER. The function only inspects the
    supplied snapshots; it never repairs topology. An incompatible iptables-save
    filter table is reported separately from missing kernel chains.
    """
    report = {'ok': True, 'families': {}, 'errors': []}
    for family in families:
        family = str(family)
        saved = live.get('iprules', {}).get(family, '')
        if _filter_save_incompatible(saved):
            status = _incompatible_filter_diagnostic(
                live.get('nft_docker_chains', {}).get(family, {}),
                'ip' if family == '4' else 'ip6')
            report['families'][family] = status
            report['errors'].extend(f'IPv{family}: {message}' for message in status['errors'])
            continue
        parsed = parse_save(saved)
        rules = parsed.get('filter', {}).get('rules', [])
        chains = parsed.get('filter', {}).get('chains', {})
        forward = [rule for rule in rules if len(rule) >= 2 and rule[1] == 'FORWARD']
        links = [(index, rule) for index, rule in enumerate(forward) if _jump_targets(rule, 'DOCKER-USER')]
        errors = []
        if 'FORWARD' not in chains:
            errors.append('filter/FORWARD chain is absent')
        if 'DOCKER-USER' not in chains:
            errors.append('filter/DOCKER-USER chain is absent')
        if len(links) != 1:
            errors.append(f'expected one FORWARD jump to DOCKER-USER, found {len(links)}')
        elif links[0][0] != 0:
            errors.append(f'FORWARD rule {links[0][0] + 1} jumps to DOCKER-USER; it must be first')
        elif not _unconditional_jump(links[0][1], 'FORWARD', 'DOCKER-USER'):
            errors.append('first FORWARD link to DOCKER-USER is conditional or has unsupported syntax')

        own_target = None
        if previous:
            own_hooks = [h for h in previous.get('hooks', []) if h[:2] == ['filter', 'DOCKER-USER']]
            prior_chains = previous.get('families', {}).get(str(family), {}).get('filter', {})
            for _table, _parent, target in own_hooks:
                if target not in prior_chains or target not in chains:
                    continue  # No registered object in this family: restore can recreate it.
                own_target = target
                own_rule = hook_rule('DOCKER-USER', target)
                duser_rules = [rule for rule in rules if len(rule) >= 2 and rule[1] == 'DOCKER-USER']
                count = duser_rules.count(own_rule)
                if count != 1:
                    errors.append(f'DOCKER-USER has {count} exact suite hooks to {target}; expected one')
                elif not duser_rules or duser_rules[0] != own_rule:
                    errors.append(f'DOCKER-USER rule 1 is not the suite hook to {target}')
                break

        status = {
            'ok': not errors,
            'forward_chain': 'present' if 'FORWARD' in chains else 'absent',
            'docker_user_chain': 'present' if 'DOCKER-USER' in chains else 'absent',
            'forward_link_count': len(links),
            'forward_link_position': links[0][0] + 1 if links else None,
            'suite_hook_target': own_target,
            'iptables_save_compatible': True if 'filter' in parsed else None,
            'errors': errors,
        }
        report['families'][family] = status
        report['errors'].extend([f'IPv{family}: {message}' for message in errors])
    report['ok'] = not report['errors']
    return report


def _incompatible_filter_diagnostic(chains, nft_family):
    """Describe only topology confirmed by direct nft reads, never infer absence."""
    state = {}
    entries = {}
    for chain in ('FORWARD', 'DOCKER-USER'):
        raw = chains.get(chain)
        try:
            parsed = json.loads(raw)['nftables'] if raw is not None else []
            matches = [item['chain'] for item in parsed if isinstance(item, dict)
                       and isinstance(item.get('chain'), dict)
                       and item['chain'].get('family') == nft_family
                       and item['chain'].get('table') == 'filter'
                       and item['chain'].get('name') == chain]
            state[chain] = 'present' if len(matches) == 1 else 'unknown'
            entries[chain] = parsed if len(matches) == 1 else []
        except (ValueError, KeyError, TypeError):
            state[chain], entries[chain] = 'unknown', []
    forward = [item['rule'] for item in entries['FORWARD'] if isinstance(item, dict)
               and isinstance(item.get('rule'), dict)
               and item['rule'].get('family') == nft_family
               and item['rule'].get('table') == 'filter'
               and item['rule'].get('chain') == 'FORWARD']
    links = []
    for index, rule in enumerate(forward):
        expr = rule.get('expr')
        if not isinstance(expr, list):
            continue
        jumps = [item['jump'] for item in expr if isinstance(item, dict)
                 and isinstance(item.get('jump'), dict)
                 and item['jump'].get('target') == 'DOCKER-USER']
        if jumps:
            unconditional = len(jumps) == 1 and all(
                isinstance(item, dict) and (set(item) == {'counter'} or
                                                item == {'jump': {'target': 'DOCKER-USER'}})
                for item in expr)
            links.append((index, unconditional))
    errors = ['iptables-save cannot serialize filter (native nft expression in an iptables-nft table)']
    if state['FORWARD'] == 'unknown' or state['DOCKER-USER'] == 'unknown':
        errors.append('direct nft chain inventory is unavailable or invalid')
    elif len(links) != 1:
        errors.append(f'expected one FORWARD jump to DOCKER-USER, found {len(links)}')
    elif links[0] != (0, True):
        errors.append('FORWARD must jump unconditionally to DOCKER-USER first')
    return {'ok': False, 'forward_chain': state['FORWARD'],
            'docker_user_chain': state['DOCKER-USER'],
            'forward_link_count': len(links) if state['FORWARD'] == 'present' else None,
            'forward_link_position': links[0][0] + 1 if links else None,
            'suite_hook_target': None, 'iptables_save_compatible': False, 'errors': errors}


def actual_hooks(policy, live):
    hooks = [list(x) for x in policy.get('hooks', [])]
    if live['docker'] == 'iptables' and policy['access']['containers']:
        hooks = [[t, 'DOCKER-USER' if p == 'FORWARD' and t == 'filter' else p, c] for t, p, c in hooks]
    return hooks


def snapshot(policy, live):
    if not policy:
        return None
    snap = {'backend': policy['backend']}
    if policy['backend'] == 'nftables':
        snap['objects'] = []
        for obj in policy['objects']:
            if (obj['family'], obj['name']) in live['tables']:
                # Stateless export excludes counters/expiration values; kernel accepts it as a declaration.
                text = command(['nft', '-s', 'list', 'table', obj['family'], obj['name']]).stdout
                snap['objects'].append({**obj, 'text': text})
        rules = []
        for desc in policy.get('shared_rules', []):
            if desc.get('format') == 'iptables-nft':
                family = '4' if desc['family'] == 'ip' else '6'
                require(not _filter_save_incompatible(live['iprules'][family]),
                        'Cannot snapshot opaque S2S iptables rule')
                if _compat_exists(desc, live):
                    rules.append(desc.copy())
                continue
            found = _inventory_chain(desc['family'], desc['table'], desc['chain'])
            matches = [row for row in found if row['comment'] == desc['comment']]
            require(len(matches) <= 1, f"Ambiguous registered shared rule {desc['comment']}")
            if matches:
                require(_rule_semantics(matches[0]['text']) == _rule_semantics(desc['text']),
                        f"Registered shared rule changed: {desc['comment']}")
                rules.append({**desc, 'text': matches[0]['text']})
        snap['shared_rules'] = rules
    else:
        snap['families'] = {}
        snap['hooks'] = policy['hooks']
        for f, tables in policy['families'].items():
            parsed = parse_save(live['iprules'][f])
            snap['families'][f] = {}
            for t, chains in tables.items():
                rules = parsed.get(t, {}).get('rules', [])
                snap['families'][f][t] = {c: [r[2:] for r in rules if r[1] == c] for c in chains if c in parsed.get(t, {}).get('chains', {})}
    return snap


def quote_args(args):
    # iptables-restore reads double quotes; POSIX single quote escaping is NOT its grammar.
    return ' '.join('"' + a.replace('\\', '\\\\').replace('"', '\\"') + '"' if any(c.isspace() or c in '\\"' for c in a) else a for a in args)


def nft_transaction(target, union, live, rollback=False):
    policies = [p for p in [*union, target] if p]
    keys = {(o['family'], o['name']) for p in policies for o in p.get('objects', [])}
    lines = [f'delete table {f} {n}' for f,n in sorted(keys) if (f,n) in live['tables']]
    lines += [o['text'] for o in (target or {}).get('objects', [])]
    descriptors = [x for x in _shared_descriptors(*policies) if 'format' not in x]
    if descriptors:
        registered = {(x['family'], x['table'], x['chain'], x['comment']): x
                      for x in _shared_descriptors(union[0] if union else None) if 'format' not in x}
        if rollback and len(union) > 1:
            registered.update({(x['family'], x['table'], x['chain'], x['comment']): x
                               for x in _shared_descriptors(union[1]) if 'format' not in x})
        inventory = {}
        for key in sorted({(x['family'], x['table'], x['chain']) for x in descriptors}):
            inventory[key] = _inventory_chain(*key)
        for desc in descriptors:
            key = (desc['family'], desc['table'], desc['chain'])
            matches = [row for row in inventory[key] if row['comment'] == desc['comment']]
            require(len(matches) <= 1, f"Ambiguous shared rule marker {desc['comment']}")
            if matches:
                owned = registered.get((desc['family'], desc['table'], desc['chain'], desc['comment']))
                require(owned is not None, f"Unregistered shared rule marker collision: {desc['comment']}")
                require(_rule_semantics(matches[0]['text']) == _rule_semantics(owned['text']),
                        f"Registered shared rule changed: {desc['comment']}")
                lines.append(f"delete rule {desc['family']} {desc['table']} {desc['chain']} handle {matches[0]['handle']}")
        for desc in (target or {}).get('shared_rules', []):
            if desc.get('format') == 'iptables-nft':
                continue
            lines.append(f"insert rule {desc['family']} {desc['table']} {desc['chain']} "
                         f"{_canonical_shared_text(desc['text'])}")
    return '\n'.join(lines) + '\n'


_SHARED_COMMENT = re.compile(r'l4d2-suite:s2s:[0-9a-f]{16}\Z')
_OWN_LINE = re.compile(r'^\s*(.*?)\s+# handle ([0-9]+)\s*$')
_SHARED_RULE = re.compile(
    r'iifname (?:"([A-Za-z0-9_.:-]{1,15})"|([A-Za-z0-9_.:-]{1,15})) '
    r'oifname (?:"([A-Za-z0-9_.:-]{1,15})"|([A-Za-z0-9_.:-]{1,15})) '
    r'(ip|ip6) saddr ([0-9a-fA-F:.]+(?:/[0-9]{1,3})?) \5 daddr ([0-9a-fA-F:.]+(?:/[0-9]{1,3})?)'
    r'( ct direction reply ct state (?:\{ established, related \}|established,related))? '
    r'counter(?: packets [0-9]+ bytes [0-9]+)? accept comment "(l4d2-suite:s2s:[0-9a-f]{16})"\Z')


def _rule_semantics(text):
    """Parse only the compiler's one-rule grammar and discard kernel counters."""
    match = _SHARED_RULE.fullmatch(text)
    require(match is not None, 'Unsafe shared routing rule literal')
    iif = match[1] or match[2]
    oif = match[3] or match[4]
    family, source, destination, reply, comment = match[5], match[6], match[7], match[8], match[9]
    require(family == ('ip' if ':' not in source and ':' not in destination else 'ip6'),
            'Shared routing address family differs')
    def canonical_network(value, version):
        if '/' not in value:
            value += '/32' if version == 4 else '/128'
        try:
            net = ipaddress.ip_network(value, strict=True)
        except ValueError as exc:
            raise PolicyError('Invalid shared routing network literal') from exc
        require(net.version == version, 'Shared routing address family differs')
        return str(net)
    version = 4 if family == 'ip' else 6
    source = canonical_network(source, version)
    destination = canonical_network(destination, version)
    return (iif, oif, family, source, destination, bool(reply), comment)


def _canonical_shared_text(text):
    iif, oif, family, source, destination, reply, comment = _rule_semantics(text)
    state = ' ct direction reply ct state { established, related }' if reply else ''
    return (f'iifname "{iif}" oifname "{oif}" {family} saddr {source} '
            f'{family} daddr {destination}{state} counter accept comment "{comment}"')


def _compat_args(desc):
    iif, oif, _family, source, destination, reply, comment = _rule_semantics(desc['text'])
    args = ['-i', iif, '-o', oif, '-s', source, '-d', destination]
    if reply:
        args += ['-m', 'conntrack', '--ctdir', 'REPLY', '--ctstate', 'ESTABLISHED,RELATED']
    return args + ['-m', 'comment', '--comment', comment, '-j', 'ACCEPT']


def _compat_rule_semantics(rule, family):
    """Accept only the exact fields of an iptables-nft-generated S2S grant."""
    require(rule[:2] == ['-A', 'DOCKER-USER'], 'Invalid S2S iptables chain')
    values, modules = {}, []
    allowed = {'-s', '-d', '-i', '-o', '-m', '--ctdir', '--ctstate', '--comment', '-j'}
    require(len(rule[2:]) % 2 == 0, 'Invalid S2S iptables rule syntax')
    for key, value in zip(rule[2::2], rule[3::2]):
        require(key in allowed, 'Unexpected S2S iptables rule option')
        if key == '-m':
            modules.append(value)
        else:
            require(key not in values, 'Duplicate S2S iptables rule option')
            values[key] = value
    reply = '--ctdir' in values or '--ctstate' in values
    required = {'-s', '-d', '-i', '-o', '--comment', '-j'}
    if reply:
        required |= {'--ctdir', '--ctstate'}
    require(set(values) == required and
            sorted(modules) == (['comment', 'conntrack'] if reply else ['comment']) and
            values['-j'] == 'ACCEPT' and
            (not reply or values['--ctdir'] == 'REPLY' and
             len(values['--ctstate'].split(',')) == 2 and
             set(values['--ctstate'].split(',')) == {'ESTABLISHED', 'RELATED'}),
            'Unsafe S2S iptables rule semantics')
    try:
        source = ipaddress.ip_network(values['-s'], strict=False)
        destination = ipaddress.ip_network(values['-d'], strict=False)
    except ValueError as exc:
        raise PolicyError('Invalid S2S iptables address') from exc
    require(source.version == destination.version == (4 if family == 'ip' else 6),
            'S2S iptables address family differs')
    return (values['-i'], values['-o'], family, str(source), str(destination), reply,
            values['--comment'])


def _compat_inventory(live, family):
    saved = live['iprules']['4' if family == 'ip' else '6']
    require(not _filter_save_incompatible(saved), 'iptables-nft filter inventory is incompatible')
    parsed = parse_save(saved)
    require('DOCKER-USER' in parsed.get('filter', {}).get('chains', {}),
            'Missing iptables-nft DOCKER-USER inventory')
    rules = [r for r in parsed['filter']['rules'] if len(r) >= 2 and r[1] == 'DOCKER-USER']
    rows = []
    for position, rule in enumerate(rules):
        comments = [rule[i + 1] for i, token in enumerate(rule[:-1]) if token == '--comment']
        marked = [c for c in comments if c.startswith('l4d2-suite:s2s:')]
        if marked:
            require(len(marked) == 1 and _SHARED_COMMENT.fullmatch(marked[0]),
                    'Malformed S2S iptables ownership marker')
            rows.append({'comment': marked[0], 'semantics': _compat_rule_semantics(rule, family),
                         'position': position})
    return rows, rules


def _compat_exists(desc, live):
    family = desc['family']
    saved = live['iprules']['4' if family == 'ip' else '6']
    if _filter_save_incompatible(saved):
        cmd = 'iptables-nft' if family == 'ip' else 'ip6tables-nft'
        result = command([cmd, '-C', 'DOCKER-USER', *_compat_args(desc)], optional=True)
        return result.returncode == 0
    rows, _rules = _compat_inventory(live, family)
    matches = [row for row in rows if row['comment'] == desc['comment']]
    require(len(matches) <= 1, 'Duplicate S2S iptables ownership marker')
    if matches:
        require(matches[0]['semantics'] == _rule_semantics(desc['text']),
                'Registered S2S iptables rule changed')
    return bool(matches)


def _shared_descriptors(*policies):
    result = []
    for policy in policies:
        if not policy:
            continue
        seen = set()
        for desc in policy.get('shared_rules', []):
            require(isinstance(desc, dict) and set(desc) in (
                {'family', 'table', 'chain', 'comment', 'text'},
                {'family', 'table', 'chain', 'comment', 'text', 'format'}),
                    'Invalid shared routing descriptor')
            require(desc.get('format', 'nft') in ('nft', 'iptables-nft') and
                    ('format' not in desc or desc['format'] == 'iptables-nft'),
                    'Invalid shared routing representation')
            require(isinstance(desc['comment'], str) and isinstance(desc['family'], str)
                    and desc['family'] in ('ip', 'ip6') and desc['table'] == 'filter'
                    and desc['chain'] == 'DOCKER-USER' and _SHARED_COMMENT.fullmatch(desc['comment']),
                    'Invalid shared routing ownership descriptor')
            text = desc['text']
            require(isinstance(text, str) and '\n' not in text and '\r' not in text
                    and text.endswith('comment "' + desc['comment'] + '"'),
                    'Invalid shared routing rule literal')
            semantics = _rule_semantics(text)
            require(semantics[2] == desc['family'] and semantics[6] == desc['comment'],
                    'Shared routing rule and descriptor differ')
            require('format' not in desc or semantics[5],
                    'iptables-nft shared representation is only for S2S replies')
            require(desc['comment'] not in seen, 'Duplicate shared routing marker in one policy')
            seen.add(desc['comment'])
            result.append(desc)
    by_marker = {}
    for desc in result:
        key = (desc['family'], desc['table'], desc['chain'], desc['comment'])
        require(key not in by_marker or _rule_semantics(by_marker[key]['text']) == _rule_semantics(desc['text']),
                f"Shared routing marker collision: {desc['comment']}")
        by_marker[key] = desc
    return list({(x['family'], x['table'], x['chain'], x['comment'], x.get('format', 'nft')): x
                 for x in result}.values())


def _chain_exists(family, table, chain):
    result = command(['nft', '-a', '-s', 'list', 'chain', family, table, chain], optional=True)
    return result.returncode == 0


def _require_docker_user_link(family):
    result = command(['nft', '-j', '-s', 'list', 'chain', family, 'filter', 'FORWARD'], optional=True)
    require(result.returncode == 0, f'Shared routing requires existing {family}/filter/FORWARD chain')
    try:
        entries = json.loads(result.stdout)['nftables']
    except (ValueError, KeyError, TypeError) as exc:
        raise PolicyError('Invalid nft FORWARD chain inventory') from exc
    chains = [x['chain'] for x in entries if isinstance(x, dict) and 'chain' in x
              and x['chain'].get('family') == family and x['chain'].get('table') == 'filter'
              and x['chain'].get('name') == 'FORWARD']
    rules = [x['rule'] for x in entries if isinstance(x, dict) and 'rule' in x
             and x['rule'].get('family') == family and x['rule'].get('table') == 'filter'
             and x['rule'].get('chain') == 'FORWARD']
    require(len(chains) == 1 and rules, f'Invalid {family}/filter/FORWARD chain topology')
    links = []
    for index, rule in enumerate(rules):
        expressions = rule.get('expr')
        require(isinstance(expressions, list), 'Invalid nft FORWARD rule expression')
        targets = []
        for expression in expressions:
            if isinstance(expression, dict) and set(expression) == {'counter'}:
                counter = expression['counter']
                require(counter is None or isinstance(counter, dict)
                        and set(counter) <= {'packets', 'bytes'}
                        and all(isinstance(n, int) and n >= 0 for n in counter.values()),
                        'Invalid nft counter in FORWARD chain')
            elif isinstance(expression, dict) and set(expression) == {'jump'}:
                jump = expression['jump']
                require(isinstance(jump, dict) and set(jump) == {'target'}
                        and isinstance(jump['target'], str), 'Invalid nft jump in FORWARD chain')
                if jump['target'] == 'DOCKER-USER':
                    targets.append(jump['target'])
            else:
                targets.append(None)
        if 'DOCKER-USER' in targets:
            require(index == 0 and targets == ['DOCKER-USER'],
                    f'{family}/filter/FORWARD must jump unconditionally to DOCKER-USER first')
            links.append(index)
    require(links == [0], f'{family}/filter/FORWARD has no unique first DOCKER-USER jump')


def _require_shared_order(descriptors):
    compat_families = {x['family'] for x in descriptors if x.get('format') == 'iptables-nft'}
    groups = {}
    for desc in (x for x in descriptors if x['family'] not in compat_families):
        groups.setdefault((desc['family'], desc['table'], desc['chain']), set()).add(desc['comment'])
    for (family, table, chain), expected in groups.items():
        rows = _inventory_chain(family, table, chain)
        positions = [row['position'] for row in rows if row['comment'] in expected]
        require(len(positions) == len(expected), 'Readiness: shared routing ownership is ambiguous')
        last = max(positions)
        result = command(['nft', '-a', '-s', 'list', 'chain', family, table, chain], optional=True)
        require(result.returncode == 0, f'Readiness: missing shared chain {family}/{table}/{chain}')
        index = 0
        for line in result.stdout.splitlines():
            match = _OWN_LINE.fullmatch(line)
            if not match:
                continue
            if index < last and index not in positions:
                require(not re.search(r'(?:^|\s)(?:accept|drop|reject|return|jump|goto)(?:\s|$)', match[1]),
                        f'Readiness: foreign terminal rule precedes shared routing in {family}/{table}/{chain}')
            index += 1
    compat_groups = {}
    for desc in (x for x in descriptors if x['family'] in compat_families):
        compat_groups.setdefault(desc['family'], set()).add(desc['comment'])
    for family, expected in compat_groups.items():
        live = {'iprules': {'4' if family == 'ip' else '6':
                           command(['iptables-nft-save' if family == 'ip' else 'ip6tables-nft-save',
                                    '-t', 'filter']).stdout}}
        rows, rules = _compat_inventory(live, family)
        own = [row['position'] for row in rows if row['comment'] in expected]
        require(len(own) == len(expected), 'Readiness: S2S iptables ownership is ambiguous')
        last = max(own)
        for index, rule in enumerate(rules[:last]):
            if index not in own:
                require(not any(token in ('-j', '--jump', '-g', '--goto') for token in rule[2:]),
                        'Readiness: foreign terminal rule precedes S2S iptables grants')


def _inventory_chain(family, table, chain):
    result = command(['nft', '-a', '-s', 'list', 'chain', family, table, chain], optional=True)
    require(result.returncode == 0, f'Missing shared routing chain {family}/{table}/{chain}')
    rows = []
    marker = 'l4d2-suite:s2s:'
    position = 0
    for line in result.stdout.splitlines():
        if marker not in line:
            if '# handle ' in line:
                position += 1
            continue
        match = _OWN_LINE.fullmatch(line)
        require(match is not None, 'Malformed shared routing rule inventory; refusing transaction')
        literal, handle = match.groups()
        comments = re.findall(r'comment\s+"([^"]*)"', literal)
        owned = [comment for comment in comments if comment.startswith(marker)]
        require(len(owned) == 1 and _SHARED_COMMENT.fullmatch(owned[0]),
                'Malformed shared routing ownership comment; refusing transaction')
        rows.append({'comment': owned[0], 'handle': int(handle), 'text': literal.strip(), 'position': position})
        position += 1
    return rows


def ip_transaction(target, union, live, f):
    parsed = parse_save(live['iprules'][str(f)])
    oldtables = {}
    hooks = set()
    for p in union:
        if not p:
            continue
        for t, chains in p.get('families', {}).get(str(f), {}).items():
            oldtables.setdefault(t, set()).update(chains)
        hooks.update(tuple(h) for h in p.get('hooks', []))
    newtables = (target or {}).get('families', {}).get(str(f), {})
    result = []
    for t in sorted(set(oldtables) | set(newtables), key=lambda t: (t != 'filter', t)):
        rules = parsed.get(t, {}).get('rules', [])
        present = parsed.get(t, {}).get('chains', {})
        desired = newtables.get(t, {})
        owned = oldtables.get(t, set()) | set(desired)
        lines = ['*' + t]
        for c in sorted(owned):
            if c in desired:
                lines.append(':' + c + ' - [0:0]')
            if c in present or c in desired:
                lines.append('-F ' + c)
        wanted_hooks = {tuple(h) for h in (target or {}).get('hooks', [])}
        for table, parent, c in sorted(hooks | wanted_hooks):
            if table != t:
                continue
            exact = hook_rule(parent, c)
            count = rules.count(exact)
            # Idempotence: leave the one existing integration in place.
            if (table, parent, c) in wanted_hooks and count == 1:

                continue
            for _ in range(count):
                lines.append(quote_args(['-D', *exact[1:]]))
            if (table, parent, c) in wanted_hooks:
                lines.append(quote_args(['-I', parent, '1', *exact[2:]]))
        for c, rs in desired.items():
            lines += [quote_args(['-A', c, *r]) for r in rs]
        for c in sorted(owned - set(desired)):
            if c in present:
                # Foreign references must fail the transaction rather than delete foreign rules.
                lines.append('-X ' + c)
        lines.append('COMMIT')
        result.append('\n'.join(lines) + '\n')
    return result


def prepare(target, union, live, *, rollback=False):
    backend = target['backend'] if target else next(p['backend'] for p in union if p)
    if backend == 'nftables':
        target_compat = [x for x in _shared_descriptors(target) if x.get('format') == 'iptables-nft']
        known_compat = [x for x in _shared_descriptors(*union) if x.get('format') == 'iptables-nft']
        wanted = {(x['family'], x['comment']) for x in target_compat}
        add = [x for x in target_compat if not _compat_exists(x, live)]
        remove = [x for x in known_compat if (x['family'], x['comment']) not in wanted
                  and _compat_exists(x, live)]
        def restore_rules(descriptors, action):
            result = []
            for family in ('ip', 'ip6'):
                selected = [x for x in descriptors if x['family'] == family]
                if selected:
                    lines = ['*filter']
                    for desc in selected:
                        prefix = ['-I', 'DOCKER-USER', '1'] if action == 'add' else ['-D', 'DOCKER-USER']
                        lines.append(quote_args([*prefix, *_compat_args(desc)]))
                    lines.append('COMMIT')
                    cmd = 'iptables-nft-restore' if family == 'ip' else 'ip6tables-nft-restore'
                    result.append((cmd, '\n'.join(lines) + '\n'))
            return result
        stage = restore_rules(add, 'add')
        cleanup = restore_rules(remove, 'remove')
        nft = ('nft', nft_transaction(target, union, live, rollback=rollback))
        return TransactionBatch((cleanup + [nft]) if target is None else (stage + [nft] + cleanup))
    result = []
    for f in ('4', '6'):
        result += [(ipcmd(f, '-restore'), t) for t in ip_transaction(target, union, live, f)]
    return TransactionBatch(result)


def check(transactions):
    for engine, text in transactions:
        argv = ['nft', '-c', '-f', '-'] if engine == 'nft' else [engine, '--wait', '10', '--test', '--noflush']
        command(argv, text)


def execute(transactions):
    deadline = getattr(transactions, 'deadline', None)
    for engine, text in transactions:
        argv = ['nft', '-f', '-'] if engine == 'nft' else [engine, '--wait', '10', '--noflush']
        command(argv, text, deadline=deadline)


def require_owned_present(policy, live):
    """Partial operations require a complete existing managed dependency graph."""
    if policy['backend'] == 'nftables':
        require(all((o['family'],o['name']) in live['tables'] for o in policy['objects']), 'Partial operation requires all registered tables to exist')
        for desc in _shared_descriptors(policy):
            if desc.get('format') == 'iptables-nft':
                family = '4' if desc['family'] == 'ip' else '6'
                require(not _filter_save_incompatible(live['iprules'][family])
                        and _compat_exists(desc, live),
                        f"Readiness: S2S iptables rule missing or changed: {desc['comment']}")
                continue
            matches = [x for x in _inventory_chain(desc['family'], desc['table'], desc['chain'])
                       if x['comment'] == desc['comment']]
            require(len(matches) == 1 and _rule_semantics(matches[0]['text']) == _rule_semantics(desc['text']),
                    f"Readiness: shared routing rule missing or changed: {desc['comment']}")
        if policy.get('shared_rules'):
            _require_shared_order(_shared_descriptors(policy))
    else:
        for f, tables in policy['families'].items():
            parsed = parse_save(live['iprules'][f])
            for t, chains in tables.items():
                require(set(chains) <= set(parsed.get(t,{}).get('chains',{})), 'Partial operation requires all registered chains to exist')
