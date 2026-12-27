"""Compare the skips in pytest JUnit reports with the committed list.

    python .github/scripts/check_test_skips.py REPORT...

``tests/ci-skips.json`` names every test that CI may skip on each platform,
under the reason. A skip or an expected failure that is not listed fails the
run, so a missing dependency cannot switch a test off unnoticed. A listed test
that runs fails it too: take it off the list. The list holds for CI only. Other
machines skip other tests.
"""
import argparse
import json
import sys
from pathlib import Path
import xml.etree.ElementTree as ET

SKIPS = Path('tests/ci-skips.json')
PLATFORMS = {'linux': 'linux', 'darwin': 'macos', 'win32': 'windows'}


def test_id(case):
    """``tests.test_x::test_y``, or ``tests.test_x`` when the whole module was skipped."""
    return '::'.join(part for part in (case.get('classname'), case.get('name')) if part)


def load_skips(path, platform):
    try:
        groups = json.loads(path.read_text(encoding='utf-8'))[platform]
        entries = [(test, reason) for reason, tests in groups.items() for test in tests]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f'Unreadable list of skips {path} for {platform}: {error!r}')
    allowed = dict(entries)
    if len(allowed) != len(entries):
        raise SystemExit(f'{path} lists a test twice for {platform}')
    if not all(reason.strip() for reason in allowed.values()):
        raise SystemExit(f'{path} has an empty reason for {platform}')
    return allowed


def check(reports, allowed):
    """Return the problems, and how many tests ran and were skipped."""
    skipped, ran = {}, set()
    for report in reports:
        for case in ET.parse(report).getroot().iter('testcase'):
            element = case.find('skipped')
            if element is None:
                ran.add(test_id(case))
            else:
                skipped[test_id(case)] = element.get('message') or 'no message'
    if not ran:
        raise SystemExit('No test ran according to ' + ', '.join(map(str, reports)))
    problems = [f'skipped but not listed: {test} ({why})' for test, why in sorted(skipped.items()) if test not in allowed]
    # A module that is listed as a whole reports its tests under their own names once it runs.
    problems += [f'listed but it ran: {test}' for test in sorted(allowed)
                 if test in ran or ('::' not in test and any(name.startswith((f'{test}::', f'{test}.')) for name in ran))]
    return problems, len(ran), len(skipped)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('reports', type=Path, nargs='+', help='pytest JUnit XML reports')
    parser.add_argument('--skips', type=Path, default=SKIPS)
    parser.add_argument('--platform', choices=sorted(PLATFORMS.values()), default=PLATFORMS.get(sys.platform))
    args = parser.parse_args()
    for report in args.reports:
        if not report.exists():
            raise SystemExit(f'Report file does not exist: {report}')
    problems, ran, skipped = check(args.reports, load_skips(args.skips, args.platform))
    if problems:
        raise SystemExit(f'Skips differ from {args.skips} ({args.platform}):\n  - ' + '\n  - '.join(problems))
    print(f'{ran} tests ran; all {skipped} skipped tests are listed in {args.skips}')


if __name__ == '__main__':
    main()
