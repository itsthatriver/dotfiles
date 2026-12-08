#!/usr/bin/env python3
"""resolve-both-sides.py <file>: resolve every conflict by keeping main's side first, then the PR's side.
Only for files where both sides ADD separate entries (breach catalog). Prints each side's first line."""
import re, sys
p = sys.argv[1]
s = open(p).read()
def pick(m):
    head, main = m.group(1).split('||||||| ')[0], m.group(2)
    print("MAIN:", main.splitlines()[0][:90]); print("PR  :", head.splitlines()[0][:90])
    return main + ("" if main.endswith("\n\n") or head.startswith("\n") else "") + head
s, n = re.subn(r'<<<<<<< HEAD\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n', pick, s, flags=re.S)
open(p, 'w').write(s)
print("resolved", n)
