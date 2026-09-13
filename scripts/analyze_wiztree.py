"""
analyze_wiztree.py — 解析 WizTree 导出的 CSV，聚合磁盘占用维度。

用法：
    python analyze_wiztree.py [csv路径...]
    默认分析当前目录下 C:/D:/E: 盘的 CSV（C:\wiztree_c.csv 等）。

输出维度：顶层目录 / 二层目录 / 最大文件 / 扩展名分布。
运行前建议：$env:PYTHONIOENCODING="utf-8"  避免中文乱码。
"""
import csv
import os
import sys

TOP_N_DIR = 25
BIG_FILE_THRESHOLD = 300 * 1024 * 1024  # 300MB
BIG_FILE_N = 40
EXT_N = 15


def analyze(path, root):
    print(f"\n===== {root} 盘分析 =====")
    total = 0
    top, imp, bigfiles, fext = {}, {}, [], {}

    with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 7 or not row[0]:
                continue
            fname = row[0].rstrip("\\")
            if not fname.lower().startswith(root.lower()):
                continue
            try:
                size = int(row[1] or 0)
                nfolders = int(row[6] or 0)
            except ValueError:
                continue
            segs = fname.split("\\")
            depth = len(segs) - 1

            if fname.lower() == root.lower():
                total = size
                continue
            if depth == 1:
                top[segs[1]] = max(top.get(segs[1], 0), size)
            if depth == 2 and nfolders > 0:
                key = segs[1] + "\\" + segs[2]
                imp[key] = max(imp.get(key, 0), size)
            if nfolders == 0:
                ext = os.path.splitext(fname)[1].lower() or "(none)"
                fext[ext] = fext.get(ext, 0) + size
                if size > BIG_FILE_THRESHOLD:
                    bigfiles.append((size, fname))

    print(f"Total: {total/2**30:.1f} GB")

    def show(title, data, n, is_list=False):
        print(f"\n-- {title} --")
        items = sorted(data, reverse=True) if is_list else sorted(data.items(), key=lambda x: -x[1])
        for i, it in enumerate(items[:n]):
            if is_list:
                sz, p = it
            else:
                sz, p = it[1], it[0]
            print(f"{sz/2**30:8.2f} GB   {p}")

    show("顶层目录", top, TOP_N_DIR)
    show("二层目录", imp, 25)
    show(f"最大文件 (>300MB)", bigfiles, BIG_FILE_N, is_list=True)
    show("扩展名分布", fext, EXT_N)


def main():
    roots = ["C", "D", "E", "F"]
    if len(sys.argv) > 1:
        targets = sys.argv[1:]
    else:
        targets = [rf"{c}:\wiztree_{c.lower()}.csv" for c in roots]

    for path in targets:
        path = os.path.abspath(path)
        if not os.path.exists(path):
            print(f"[跳过] 不存在: {path}")
            continue
        root = path.split(":")[0]
        analyze(path, root)


if __name__ == "__main__":
    main()