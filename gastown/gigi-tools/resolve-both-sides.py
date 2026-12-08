#!/usr/bin/env python3
"""resolve-both-sides.py <file>: resolve every conflict by keeping main's side first, then the PR's side.

Only for files where both sides ADD separate entries (the breach catalog). It refuses, writing nothing and
exiting non-zero, when a conflict has an empty side or when the two sides share a non-blank line longer than
three characters (the same entry added twice, or an edit to the same line), and prints the shared lines.
Handles diff3 conflict blocks (the base section is dropped)."""
import re
import sys

CONFLICT = re.compile(r'<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n', re.S)


def main(path):
    text = open(path).read()
    out, last, n = [], 0, 0
    for m in CONFLICT.finditer(text):
        pr_side = m.group(1).split('||||||| ')[0]
        main_side = m.group(2)
        if not pr_side.strip() or not main_side.strip():
            sys.exit(f"{path}: conflict {n + 1} has an empty side; resolve it by hand")
        shared = sorted({l for l in pr_side.splitlines() if len(l.strip()) > 3} &
                        {l for l in main_side.splitlines() if len(l.strip()) > 3})
        if shared:
            print(f"{path}: conflict {n + 1}: both sides contain these lines, resolve by hand:", file=sys.stderr)
            for l in shared:
                print(f"  {l[:120]}", file=sys.stderr)
            sys.exit(1)
        print("MAIN:", main_side.splitlines()[0][:90])
        print("PR  :", pr_side.splitlines()[0][:90])
        out += [text[last:m.start()], main_side, pr_side]
        last = m.end()
        n += 1
    if not n:
        sys.exit(f"{path}: no conflict found")
    out.append(text[last:])
    open(path, 'w').write(''.join(out))
    print("resolved", n)


if __name__ == '__main__':
    main(sys.argv[1])
