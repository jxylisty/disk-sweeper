import csv
import sys

BS = chr(92)
csv_path = sys.argv[1]
targets = sys.argv[2:]

rows = []
with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
    for row in csv.reader(f):
        if len(row) < 7 or not row[0]:
            continue
        fn = row[0].rstrip(BS)
        try:
            size = int(row[1] or 0)
            nf = int(row[6] or 0)
        except ValueError:
            continue
        rows.append((fn, size, nf, row[3] if len(row) > 3 else ""))

for t in targets:
    t = t.rstrip(BS)
    pre = t.lower() + BS
    depth = len(t.split(BS))
    agg = {}
    for fn, size, nf, mt in rows:
        low = fn.lower()
        if nf == 0:
            continue
        if low == t.lower():
            continue
        if not low.startswith(pre):
            continue
        segs = fn.split(BS)
        if len(segs) - 1 == depth:
            k = segs[depth]
            if size > agg.get(k, (0, ""))[0]:
                agg[k] = (size, mt)
    if not agg:
        print("=== " + t + " === (no subdirs)")
        continue
    print("=== " + t + " ===")
    for k, (sz, mt) in sorted(agg.items(), key=lambda x: -x[1][0])[:12]:
        print("%8.2f GB  %s  %s" % (sz / 2 ** 30, mt[:10], k))
    print()
