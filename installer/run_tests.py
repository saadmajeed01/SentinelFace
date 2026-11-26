"""Run regressions and expose individual failures as GitHub check annotations.

Preserves unittest's nonzero exit status. Annotations let reviewers identify
failures directly on the check without downloading the full runner log.
"""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def escape_command(value):
    return str(value).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def main():
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), top_level_dir=str(ROOT))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        for test, traceback in result.failures + result.errors:
            print(f'::error title=Regression test failed::{escape_command(str(test) + chr(10) + traceback)}')
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
