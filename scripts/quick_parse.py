import csv
import os
import sys

path = sys.argv[1] if len(sys.argv) > 1 else r"D:\Projects\disk-sweeper\logs\wiztree_c.csv"
root = (sys.argv[2] if len(sys.argv) > 2 else "C:").rstrip("\\")
BS = chr(92)
top, imp, bigfiles, fext = {}, {}, [], {}
total = 0
BIG = 300 * 1024 * 1024
with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
    for row in csv.reader(f):
        if len(row) < 7 or not row[0]:
            continue
        fname = row[0].rstrip(BS)
        if not fname.lower().startswith(root.lower()):
            continue
        try:
            size = int(row[1] or 0)
            nfolders = int(row[6] or 0)
        except ValueError:
            continue
        if fname.lower() == root.lower():
            total = size
            continue
        segs = fname.split(BS)
        depth = len(segs) - 1
        if depth == 1:
            top[segs[1]] = max(top.get(segs[1], 0), size)
        if depth == 2 and nfolders > 0:
            imp[segs[1] + BS + segs[2]] = max(imp.get(segs[1] + BS + segs[2], 0), size)
        if nfolders == 0:
            ext = os.path.splitext(fname)[1].lower() or "(none)"
            fext[ext] = fext.get(ext, 0) + size
            if size > BIG:
                bigfiles.append((size, fname))

print(f"Total: {total/2**30:.1f} GB")
print("-- 顶层目录 --")
for k, v in sorted(top.items(), key=lambda x: -x[1])[:20]:
    print(f"{v/2**30:8.2f} GB   {k}")
print("-- 二层目录 (Users/ProgramData/Program Files) --")
for k, v in sorted(imp.items(), key=lambda x: -x[1]):
    if k.split(BS)[0].lower() in ("users", "programdata", "program files", "program files (x86)"):
        print(f"{v/2**30:8.2f} GB   {k}")
print("-- 最大文件 >300MB --")
for sz, p in sorted(bigfiles, reverse=True)[:25]:
    print(f"{sz/2**30:8.2f} GB   {p}")
