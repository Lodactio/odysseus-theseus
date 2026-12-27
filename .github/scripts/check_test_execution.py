"""Reject skipped, empty or incomplete native CI runs.

``--inventory`` compares the report with the committed list of every test, so a
test that disappears, or that nobody listed, fails the run:

    node .github/scripts/run_native_tests.mjs
    python .github/scripts/check_test_execution.py \\
        test-results/native-node/junit.xml --inventory tests/native-ci-inventory.json --update

``--update`` rewrites the list from the report. A name that it drops also needs
an entry in ``removed`` with the reason. ``--base-ref`` checks that against the
base commit and needs no report.
"""
import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path
import xml.etree.ElementTree as ET


def report_cases(root):
    """Yield ``(name, element)``, with the names of enclosing suites in front."""
    def walk(element, suites):
        for child in element:
            if child.tag == 'testsuite':
                yield from walk(child, (*suites, child.get('name', '')))
            elif child.tag == 'testcase':
                yield ' > '.join((*suites, child.get('name', ''))), child
    return walk(root, ())


def load_inventory(text, source):
    try:
        data = json.loads(text)
        tests, removed = data['tests'], data['removed']
    except (ValueError, KeyError, TypeError) as error:
        raise SystemExit(f'Unreadable test inventory {source}: {error!r}')
    if not isinstance(tests, list) or not tests or not all(isinstance(t, str) for t in tests):
        raise SystemExit(f'{source}: "tests" must be a non-empty list of names')
    if not isinstance(removed, dict) or not all(isinstance(r, str) and r.strip() for r in removed.values()):
        raise SystemExit(f'{source}: "removed" must give a reason for each name')
    return tests, removed


def describe(names):
    return ''.join(f'\n  - {name}' + (f' (x{count})' if count > 1 else '') for name, count in sorted(names.items()))


def check_inventory(cases, path):
    ran = Counter(name for name, _ in cases)
    listed = Counter(load_inventory(path.read_text(encoding='utf-8'), path)[0])
    problems = ''
    if listed - ran:
        problems += f'\nListed in {path} but not run:{describe(listed - ran)}'
    if ran - listed:
        problems += f'\nRun but not listed in {path}:{describe(ran - listed)}'
    if problems:
        raise SystemExit(f'The tests that ran are not the listed ones.{problems}\nTo change the list, see {__file__}')


def update_inventory(cases, path):
    removed = load_inventory(path.read_text(encoding='utf-8'), path)[1] if path.exists() else {}
    data = {'tests': sorted(name for name, _ in cases), 'removed': removed}
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def check_removals(path, base_ref):
    """A name on the base's list may only go with a recorded reason."""
    def git(*command):
        return subprocess.run(['git', *command], capture_output=True, text=True, encoding='utf-8')

    if git('cat-file', '-e', f'{base_ref}^{{commit}}').returncode:
        raise SystemExit(f'Base commit is not available: {base_ref}')
    if not git('ls-tree', '--name-only', base_ref, '--', path.as_posix()).stdout.strip():
        print(f'{base_ref} has no {path}; nothing to compare')
        return
    shown = git('show', f'{base_ref}:./{path.as_posix()}')
    if shown.returncode:
        raise SystemExit(f'Cannot read {path} at {base_ref}: {shown.stderr.strip()}')
    base_tests, base_removed = load_inventory(shown.stdout, f'{path} at {base_ref}')
    before = Counter(base_tests)
    tests, removed = load_inventory(path.read_text(encoding='utf-8'), path)
    # A reason that the base already has was given for an earlier removal.
    explained = {name for name, reason in removed.items() if base_removed.get(name) != reason}
    unexplained = Counter({name: count for name, count in (before - Counter(tests)).items() if name not in explained})
    if unexplained:
        raise SystemExit(f'Removed from {path} without a new reason in "removed":{describe(unexplained)}')
    print(f'Every test removed since {base_ref} has a reason')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('report', type=Path, nargs='?', help='Path to JUnit XML report')
    parser.add_argument('--minimum', type=int, default=1, help='Minimum expected test cases')
    parser.add_argument('--inventory', type=Path, help='Committed list of every expected test')
    parser.add_argument('--update', action='store_true', help='Rewrite the inventory from a passing report')
    parser.add_argument('--base-ref', help='Check removals from the inventory against this commit')
    args = parser.parse_args()
    if (args.update or args.base_ref) and not args.inventory:
        parser.error('--update and --base-ref need --inventory')
    if args.base_ref:
        if args.report or args.update:
            parser.error('--base-ref takes no report')
        return check_removals(args.inventory, args.base_ref)
    if not args.report:
        parser.error('a report is required')

    if not args.report.exists():
        raise SystemExit(f'Report file does not exist: {args.report}')
    cases = list(report_cases(ET.parse(args.report).getroot()))
    if len(cases) < args.minimum:
        raise SystemExit(f'Incomplete execution: {len(cases)} cases, expected at least {args.minimum}')
    for name, case in cases:
        if any(case.find(tag) is not None for tag in ('skipped', 'failure', 'error')):
            raise SystemExit(f'Case did not pass: {case.get("classname")}::{name}')
    if args.update:
        update_inventory(cases, args.inventory)
    elif args.inventory:
        check_inventory(cases, args.inventory)
    print(f'Verified {len(cases)} executed cases; no skipped, failed or errored cases')


if __name__ == '__main__':
    main()
