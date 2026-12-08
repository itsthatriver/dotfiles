#!/usr/bin/env python3
"""resolve-readme-union.py <README.md>: resolve a values-table conflict by keeping every row from both sides,
ordered as the PR side (HEAD) with main-only rows inserted after their main predecessor; pads the key column
to match its neighbours."""
import re, sys
p = sys.argv[1]
s = open(p).read()
m = re.search(r'<<<<<<< HEAD\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n', s, re.S)
if not m:
    sys.exit("no conflict")
a, b = m.group(1).split('||||||| ')[0].splitlines(), m.group(2).splitlines()
key = lambda l: l.split('|')[1].strip() if l.startswith('|') else l
out = list(a)
for i, l in enumerate(b):
    if key(l) in [key(x) for x in out]:
        continue
    prev = key(b[i - 1]) if i else None
    idxs = [j for j, x in enumerate(out) if key(x) == prev]
    out.insert(idxs[0] + 1 if idxs else len(out), l)
    print("inserted", key(l))
fixed = []
for n, l in enumerate(out):
    if l.startswith('| `') and n and out[n - 1].startswith('| `'):
        w = len(out[n - 1].split('|')[1])
        if len(l.split('|')[1]) != w:
            c = l.split('|'); c[1] = ' ' + c[1].strip().ljust(w - 2) + ' '; l = '|'.join(c)
    fixed.append(l)
s = s[:m.start()] + "\n".join(fixed) + "\n" + s[m.end():]
if re.search(r'^(<<<<<<<|=======|>>>>>>>)', s, re.M):
    sys.exit("more conflicts remain")
open(p, 'w').write(s)
