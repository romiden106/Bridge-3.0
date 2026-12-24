#!/usr/bin/env python3
"""Send selected Windows files to a paired Android device via local GlassBridge."""
import sys
from pathlib import Path
from dock_win import send_file

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Usage: python send_to_phone.py <file> [file ...]')
        raise SystemExit(1)
    for arg in sys.argv[1:]:
        p = Path(arg)
        if p.is_file():
            try:
                send_file(p, print)
            except Exception as e:
                print(f'GlassBridge send failed: {p.name}: {e}')
        else:
            print('Not a file:', arg)
