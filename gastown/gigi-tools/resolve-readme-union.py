#!/usr/bin/env python3
"""resolve-readme-union.py <README.md>: resolve a values-table conflict by keeping every row from both sides.

Order is the PR side's, with main-only rows inserted after their predecessor on main's side; a new row's key
column is padded to its neighbour. It refuses, writing nothing and exiting non-zero, when both sides have a row
with the same key but different text (one side's edit would be lost), when there are no table rows, or when the
conflict has an empty side, when main's side has a non-blank line that is not a table row and not already on the PR side (a note, a heading), or when neither side has a table row; it prints the lines or rows. Handles diff3 conflict blocks (the base section is dropped)."""
import re
import sys

CONFLICT = re.compile(r'<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n', re.S)
squash = lambda l: re.sub(r'\s+', ' ', l).strip()


def key(line):
    return line.split('|')[1].strip() if line.startswith('|') else line


def main(path):
    text = open(path).read()
    m = CONFLICT.search(text)
    if not m:
        sys.exit(f"{path}: no conflict found")
    pr_side = m.group(1).split('||||||| ')[0].splitlines()
    main_side = m.group(2).splitlines()
    if not pr_side or not main_side:
        sys.exit(f"{path}: a side of the conflict is empty; resolve it by hand")
    if not any(l.startswith('|') for l in pr_side + main_side):
        sys.exit(f"{path}: the conflict has no table rows; resolve it by hand")
    pr_lines = {squash(l) for l in pr_side}
    other = [l for l in main_side if l.strip() and not l.startswith('|') and squash(l) not in pr_lines]
    if other:
        print(f"{path}: main's side has non-table lines this resolver would drop; resolve by hand:", file=sys.stderr)
        for l in other:
            print(f"  {l[:150]}", file=sys.stderr)
        sys.exit(1)
    pr_rows = {key(l): l for l in pr_side if l.startswith('|')}
    differing = [(pr_rows[key(l)], l) for l in main_side
                 if l.startswith('|') and key(l) in pr_rows and not set(key(l)) <= set('- ')
                 and squash(pr_rows[key(l)]) != squash(l)]
    if differing:
        print(f"{path}: both sides changed the same row; resolve by hand:", file=sys.stderr)
        for mine, theirs in differing:
            print(f"  PR  : {mine[:150]}\n  MAIN: {theirs[:150]}", file=sys.stderr)
        sys.exit(1)
    out = list(pr_side)
    for i, line in enumerate(main_side):
        if not line.startswith('|') or key(line) in {key(x) for x in out}:
            continue
        prev = key(main_side[i - 1]) if i else None
        at = [j for j, x in enumerate(out) if key(x) == prev]
        out.insert(at[0] + 1 if at else len(out), line)
        print("inserted", key(line))
    fixed = []
    for n, line in enumerate(out):
        if line.startswith('| `') and n and out[n - 1].startswith('| `'):
            width = len(out[n - 1].split('|')[1])
            if len(line.split('|')[1]) != width:
                cells = line.split('|')
                cells[1] = ' ' + cells[1].strip().ljust(width - 2) + ' '
                line = '|'.join(cells)
        fixed.append(line)
    result = text[:m.start()] + '\n'.join(fixed) + '\n' + text[m.end():]
    if re.search(r'^(<<<<<<<|=======|>>>>>>>)', result, re.M):
        sys.exit(f"{path}: more conflicts remain; resolve them by hand")
    open(path, 'w').write(result)


if __name__ == '__main__':
    main(sys.argv[1])
