"""Validate the current server's startup without printing player chat."""
import re
import sys


def verify(lines):
    calamity = started = False
    for line in lines:
        if re.search(r'error occurred while loading', line, re.I):
            raise SystemExit('ERROR: tModLoader reported a mod load failure. Inspect server logs.')
        if re.match(r'^Adding Content: Calamity Mod v\d', line):
            calamity = True
        if line.strip() == 'Server started':
            started = True
            break
    if not started or not calamity:
        raise SystemExit('ERROR: server startup with Calamity could not be verified. Inspect server logs.')


if __name__ == '__main__':
    verify(sys.stdin)
    # Drain subsequent log lines so kubectl does not fail with a broken pipe.
    for _ in sys.stdin:
        pass
    print('Verified server startup with Calamity.')
