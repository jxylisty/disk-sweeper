#!/usr/bin/env python3
"""
sweep — disk-sweeper v2：Windows 磁盘管理 CLI（仅标准库）。

在 v1（WizTree CSV 分析）基础上补齐"管理机制"，而不只是"分析工具"：

    doctor    各盘剩余空间体检，低于阈值退出码 1（供计划任务静默调用）
    scan      磁盘占用分析（WizTree 优先，缺失时退回 Python 扫描），输出 markdown 报告
    clean     白名单清理（默认 dry-run，--yes 才真删），规则见 cleaners.ini
    dups      重复文件检测（大小 → 部分哈希 → 全量哈希 三层漏斗），只报告不删除
    schedule  注册/移除 Windows 每周计划任务（sweep.ps1：静默体检，必要时自动清理+弹窗）

约定（继承 v1 SKILL.md）：
    - 分析大 CSV 一律 Python 流式解析，不用 PowerShell 遍历
    - clean 只动 cleaners.ini 白名单，bypass 回收站，被占用文件自动跳过
    - dups 刻意不做删除，报告出来人工决定
"""
import argparse
import configparser
import csv
import datetime
import fnmatch
import glob as globmod
import hashlib
import os
import re
import shutil
import stat as statmod
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(REPO, "logs")
REPORTS = os.path.join(REPO, "reports")
CHUNK = 1024 * 1024
BIG_FILE_THRESHOLD = 300 * 1024 * 1024
TASK_NAME = "DiskSweeperWeekly"

# ---------------- 基础设施 ----------------


def setup_stdout():
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass


def ensure_dirs():
    os.makedirs(LOGS, exist_ok=True)
    os.makedirs(REPORTS, exist_ok=True)


def log_line(name, text):
    ensure_dirs()
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.join(LOGS, name), "a", encoding="utf-8") as f:
        f.write(f"{ts}  {text}\n")


def human(n):
    if n >= 2**30:
        return f"{n / 2**30:.2f} GB"
    if n >= 2**20:
        return f"{n / 2**20:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def load_config():
    """sweep.ini 可选：[general] threshold_gb / threshold_pct / drives；[wiztree] path"""
    cfg = {"threshold_gb": 20.0, "threshold_pct": 10.0, "drives": ["C", "D", "E", "F"], "wiztree": ""}
    path = os.path.join(REPO, "sweep.ini")
    if os.path.exists(path):
        cp = configparser.ConfigParser()
        cp.read(path, encoding="utf-8")
        if cp.has_section("general"):
            cfg["threshold_gb"] = cp.getfloat("general", "threshold_gb", fallback=cfg["threshold_gb"])
            cfg["threshold_pct"] = cp.getfloat("general", "threshold_pct", fallback=cfg["threshold_pct"])
            cfg["drives"] = [d.strip().upper() for d in cp.get("general", "drives", fallback="C,D,E,F").split(",") if d.strip()]
        if cp.has_section("wiztree"):
            cfg["wiztree"] = os.path.expandvars(cp.get("wiztree", "path", fallback="").strip())
    env = os.environ.get("SWEEP_WIZTREE")
    if env:
        cfg["wiztree"] = os.path.expandvars(env)
    return cfg


def is_reparse(st):
    attr = getattr(st, "st_file_attributes", 0)
    return attr & statmod.FILE_ATTRIBUTE_REPARSE_POINT if attr else bool(getattr(st, "st_symlink", False))


# ---------------- doctor ----------------


def cmd_doctor(args):
    cfg = load_config()
    threshold = args.threshold if args.threshold is not None else cfg["threshold_gb"]
    threshold_pct = args.threshold_pct if args.threshold_pct is not None else cfg["threshold_pct"]
    drives = [d.strip().upper() for d in args.drives.split(",")] if args.drives else cfg["drives"]
    low = []
    lines = []
    for d in drives:
        try:
            u = shutil.disk_usage(f"{d}:\\")
        except OSError:
            lines.append(f"{d}: 读取失败，跳过")
            continue
        free_gb = u.free / 2**30
        free_pct = u.free / u.total * 100
        # 两个阈值任一触发就算低：绝对量管小盘，百分比管大盘
        # （293GB 的盘剩 24GB 只有 8%，只看 20GB 绝对值会误判成健康）
        below_gb = free_gb < threshold
        below_pct = free_pct < threshold_pct
        flag = below_gb or below_pct
        line = f"{d}: 剩余 {free_gb:6.1f} / {u.total / 2**30:7.1f} GB ({free_pct:4.1f}%)"
        if flag:
            reasons = []
            if below_gb:
                reasons.append(f"低于 {threshold:g}GB")
            if below_pct:
                reasons.append(f"低于 {threshold_pct:g}%")
            line += "  [低] " + " / ".join(reasons)
            low.append(d)
        lines.append(line)
    text = "\n".join(lines)
    if not (args.quiet and not low):
        print(text)
    log_line("doctor.log", f"threshold={threshold:g}GB/{threshold_pct:g}% "
                           f"low={','.join(low) if low else 'none'} "
                           + " ".join(f"{d}={shutil.disk_usage(d + ':\\').free / 2**30:.1f}G" for d in drives
                                      if os.path.exists(f"{d}:\\") and shutil.disk_usage(f"{d}:\\").total > 0))
    return 1 if low else 0


# ---------------- scan ----------------


def empty_stats():
    return {"total": 0, "top": {}, "level2": {}, "bigfiles": [], "exts": {}}


def feed(stats, full, size, is_dir):
    """full 形如 'C:\\foo\\bar'（无尾反斜杠）。深度 = '\\' 个数。"""
    depth = full.count("\\")
    if depth == 1:
        stats["top"][full[2:]] = max(stats["top"].get(full[2:], 0), size)
    elif depth == 2 and is_dir:
        key = full[2:]
        stats["level2"][key] = max(stats["level2"].get(key, 0), size)
    if not is_dir:
        ext = os.path.splitext(full)[1].lower() or "(无扩展名)"
        stats["exts"][ext] = stats["exts"].get(ext, 0) + size
        if size > BIG_FILE_THRESHOLD:
            stats["bigfiles"].append((size, full))


def walk_stats(base):
    """Python 引擎：os.scandir 递归聚合。跳过 reparse point（junction/符号链接）防死循环。"""
    stats = empty_stats()
    base_len = len(base)

    def rec(dirpath):
        total = 0
        try:
            entries = list(os.scandir(dirpath))
        except OSError:
            return 0
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
                if statmod.S_ISDIR(st.st_mode):
                    if is_reparse(st):
                        continue
                    sub = rec(e.path)
                    total += sub
                    feed(stats, e.path.rstrip("\\").replace("/", "\\"), sub, True)
                else:
                    total += st.st_size
                    feed(stats, e.path.replace("/", "\\"), st.st_size, False)
            except OSError:
                continue
        return total

    stats["total"] = rec(base + ("\\" if base.endswith(":") else ""))
    return stats


def find_wiztree(cfg):
    if cfg["wiztree"] and os.path.isfile(cfg["wiztree"]):
        return cfg["wiztree"]
    return None


def wiztree_stats(exe, drive):
    csv_path = os.path.join(LOGS, f"wiztree_{drive.lower()}.csv")
    print(f"[wiztree] 导出 {drive}: → {csv_path}（首次需数秒到数十秒）")
    # WizTree 是 GUI 程序，subprocess 直接调用会瞬间返回、CSV 未写完。
    # 必须走 PowerShell Start-Process -Wait（SKILL.md v1 已记录此坑）。
    # 参数坑：-ArgumentList 里不能给参数套内层引号——WizTree 会把带引号的
    # /export=... 当无效参数，静默退化成 2 列格式导出（缺 5 列导致解析全跳过）。
    # 路径用正斜杠避开空格/引号问题，WizTree 接受。
    ps_cmd = (
        f"Start-Process -FilePath '{exe}' -ArgumentList "
        f"'{drive}:','/export={csv_path.replace(chr(92), '/')}','/quit' -Wait"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd],
                       timeout=300, capture_output=True)
    except subprocess.TimeoutExpired:
        print("[wiztree] 导出超时，改用 Python 引擎")
        return None
    time.sleep(2)
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-Process -Name 'WizTree*','WizTree64*' -ErrorAction SilentlyContinue | Stop-Process -Force"],
                   capture_output=True)
    for _ in range(15):
        if os.path.exists(csv_path) and os.path.getsize(csv_path) > 100:
            break
        time.sleep(1)
    if not os.path.exists(csv_path):
        print("[wiztree] 未生成 CSV，改用 Python 引擎")
        return None

    stats = empty_stats()
    root_lower = f"{drive}:".lower()
    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 7 or not row[0]:
                continue
            full = row[0].rstrip("\\").replace("/", "\\")
            if not full.lower().startswith(root_lower):
                continue
            try:
                size = int(row[1] or 0)
                nfolders = int(row[6] or 0)
            except ValueError:
                continue
            if full.lower() == root_lower:
                stats["total"] = size
                continue
            feed(stats, full, size, nfolders > 0)
    try:
        os.remove(csv_path)
    except OSError:
        pass
    return stats


def cleaner_sizes():
    """扫描 cleaners.ini 里各白名单路径当前大小，供报告引用。"""
    rows = []
    for name, c in load_cleaners().items():
        total = 0
        for p in c["paths"]:
            if c["kind"] == "file":
                for g in globmod.glob(p):
                    try:
                        total += os.path.getsize(g)
                    except OSError:
                        pass
                continue
            if not os.path.isdir(p):
                continue
            for dirpath, dirnames, filenames in os.walk(p, onerror=lambda e: None):
                for f in filenames:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, f))
                    except OSError:
                        pass
        rows.append((name, total))
    return rows


def print_stats(stats, title, base):
    print(f"\n===== {title} =====")
    print(f"Total: {stats['total'] / 2**30:.1f} GB")

    def show(label, data, n, is_list=False):
        print(f"\n-- {label} --")
        items = sorted(data, reverse=True)[:n] if is_list else \
            sorted(data.items(), key=lambda x: -x[1])[:n]
        for it in items:
            sz, p = it if is_list else (it[1], it[0])
            print(f"{sz / 2**30:8.2f} GB   {p}")

    show("顶层目录", stats["top"], 25)
    show("二层目录", stats["level2"], 25)
    show("最大文件 (>300MB)", stats["bigfiles"], 40, is_list=True)
    show("扩展名分布", stats["exts"], 15)


def write_report(stats, title, base, engine):
    ensure_dirs()
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    path = os.path.join(REPORTS, f"scan_{os.path.basename(base).replace(':', '').replace(chr(92), '_')}_{ts}.md")
    lines = [f"# DiskSweeper 扫描报告 — {title}",
             f"- 时间：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}",
             f"- 引擎：{engine}；范围：{base}",
             f"- 总计：{stats['total'] / 2**30:.2f} GB", ""]

    def section(name, data, n, is_list=False):
        lines.append(f"## {name}\n")
        items = sorted(data, reverse=True)[:n] if is_list else \
            sorted(data.items(), key=lambda x: -x[1])[:n]
        if not items:
            lines.append("（无）\n")
            return
        for it in items:
            sz, p = it if is_list else (it[1], it[0])
            lines.append(f"- {human(sz)}  `{p}`")
        lines.append("")

    section("顶层目录 TOP", stats["top"], 25)
    section("二层目录 TOP", stats["level2"], 25)
    section("最大文件 (>300MB)", stats["bigfiles"], 40, is_list=True)
    section("扩展名分布", stats["exts"], 15)
    lines.append("## 可清理候选（cleaners.ini 白名单现状）\n")
    for name, sz in sorted(cleaner_sizes(), key=lambda x: -x[1]):
        lines.append(f"- {name}: {human(sz)}")
    lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def cmd_scan(args):
    cfg = load_config()
    drive = args.drive.upper()
    base = (args.path or f"{drive}:").rstrip("\\")
    if len(base) == 1:
        base += ":"
    stats = None
    engine = "python"
    if args.engine in ("auto", "wiztree"):
        exe = find_wiztree(cfg)
        if exe:
            stats = wiztree_stats(exe, drive)
            engine = "wiztree"
        elif args.engine == "wiztree":
            print("未找到 WizTree（sweep.ini [wiztree] path 或环境变量 SWEEP_WIZTREE），退出")
            return 2
        else:
            print("[引擎] 未配置 WizTree，使用 Python 扫描（大范围会慢，可在 sweep.ini 配置 WizTree 提速）")
    if stats is None:
        print(f"[python] 扫描 {base} ...")
        t0 = time.time()
        stats = walk_stats(base)
        print(f"[python] 扫描完成，用时 {time.time() - t0:.0f}s")
    title = f"{base} 盘分析" if base.endswith(":") else f"{base} 分析"
    print_stats(stats, title, base)
    report = write_report(stats, title, base, engine)
    print(f"\n[报告] {report}")
    log_line("scan.log", f"{base} engine={engine} total={stats['total'] / 2**30:.1f}G report={report}")
    return 0


# ---------------- clean ----------------


def load_cleaners():
    """cleaners.ini：每节一个清理器。kind=dir|file, mode=contents|whole,
    paths 逗号分隔, pattern=fnmatch, max_age_days=0 表示不限龄。"""
    path = os.path.join(REPO, "cleaners.ini")
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    cleaners = {}
    for sec in cp.sections():
        if cp.getint(sec, "enabled", fallback=1) != 1:
            continue
        kind = cp.get(sec, "kind", fallback="dir")
        paths = [os.path.expandvars(p.strip().rstrip("\\"))
                 for p in cp.get(sec, "paths", fallback="").split(",") if p.strip()]
        cleaners[sec] = {
            "kind": kind,
            "mode": cp.get(sec, "mode", fallback="contents"),
            "paths": paths,
            "pattern": cp.get(sec, "pattern", fallback="*"),
            "max_age_days": cp.getint(sec, "max_age_days", fallback=0),
        }
    return cleaners


def collect_candidates(c):
    """返回 [(abs_path, size, is_dir)]；dir+contents 按文件粒度收集，含目录整体模式。"""
    cutoff = time.time() - c["max_age_days"] * 86400 if c["max_age_days"] > 0 else float("inf")
    out = []
    for p in c["paths"]:
        if c["kind"] == "file":
            for g in globmod.glob(p):
                try:
                    st = os.stat(g)
                    if (c["max_age_days"] == 0 or st.st_mtime < cutoff) and fnmatch.fnmatch(os.path.basename(g), c["pattern"]):
                        out.append((g, st.st_size, False))
                except OSError:
                    pass
            continue
        if not os.path.isdir(p):
            continue
        if c["mode"] == "whole":
            try:
                st = os.stat(p)
                if c["max_age_days"] == 0 or st.st_mtime < cutoff:
                    out.append((p, dir_size(p), True))
            except OSError:
                pass
            continue
        for dirpath, dirnames, filenames in os.walk(p, onerror=lambda e: None):
            for f in filenames:
                fp = os.path.join(dirpath, f)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                if (c["max_age_days"] == 0 or st.st_mtime < cutoff) and \
                        fnmatch.fnmatch(os.path.relpath(fp, p), c["pattern"]):
                    out.append((fp, st.st_size, False))
    return out


def dir_size(p):
    total = 0
    for dirpath, _, filenames in os.walk(p, onerror=lambda e: None):
        for f in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def delete_one(path, is_dir):
    try:
        if is_dir:
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except OSError:
        return False


def prune_empty(root):
    """自底向上删除 root 下变空的子目录（不动 root 本身）。"""
    for dirpath, dirnames, filenames in os.walk(root, topdown=False, onerror=lambda e: None):
        if os.path.abspath(dirpath) == os.path.abspath(root):
            continue
        try:
            os.rmdir(dirpath)  # 仅空目录成功
        except OSError:
            pass


def cmd_clean(args):
    cleaners = load_cleaners()
    if args.only:
        want = {s.strip() for s in args.only.split(",")}
        cleaners = {k: v for k, v in cleaners.items() if k in want}
    if not cleaners:
        print("没有可用的清理器（检查 cleaners.ini / --only）")
        return 2
    free_before = shutil.disk_usage(os.path.expandvars("%SystemDrive%\\")).free
    plan = {}
    for name, c in cleaners.items():
        cand = collect_candidates(c)
        if cand:
            plan[name] = (c, cand)
    total_bytes = sum(sz for _, cand in plan.values() for _, sz, _ in cand)
    total_cnt = sum(len(cand) for _, cand in plan.values())
    mode_txt = "实际清理" if args.yes else "dry-run 预览（加 --yes 执行）"
    print(f"== clean {mode_txt}：{len(plan)} 个清理器，{total_cnt} 项，合计 {human(total_bytes)} ==\n")
    summary = {}
    for name, (c, cand) in plan.items():
        cnt = 0
        freed = 0
        skipped = 0
        for path, size, is_dir in cand:
            if not args.quiet:
                print(f"  [{name}] {human(size)}  {path}")
            if args.yes:
                if delete_one(path, is_dir):
                    cnt += 1
                    freed += size
                else:
                    skipped += 1
        if args.yes and c["kind"] == "dir" and c["mode"] == "contents":
            for p in c["paths"]:
                if os.path.isdir(p):
                    prune_empty(p)
        summary[name] = (cnt, freed, skipped)
        tail = f"删除 {cnt} 项 {human(freed)}，跳过(占用) {skipped}" if args.yes else f"将删除 {len(cand)} 项 {human(sum(s for _, s, _ in cand))}"
        print(f"[{name}] {tail}\n")
    free_after = shutil.disk_usage(os.path.expandvars("%SystemDrive%\\")).free
    if args.yes:
        print(f"系统盘剩余空间：{human(free_before)} → {human(free_after)}"
              + ("（占用文件延迟释放属正常，重启后到账）" if free_after < free_before + total_bytes else ""))
    log_line("clean.log",
             f"mode={'apply' if args.yes else 'dryrun'} items={total_cnt} bytes={total_bytes} "
             f"summary={ {k: v for k, v in summary.items()} }")
    return 0


# ---------------- dups ----------------


def iter_files(root, min_size):
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        dirnames[:] = [d for d in dirnames
                       if not is_reparse_safe(os.path.join(dirpath, d))]
        for f in filenames:
            fp = os.path.join(dirpath, f)
            try:
                sz = os.path.getsize(fp)
                if sz >= min_size:
                    yield fp, sz
            except OSError:
                pass


def is_reparse_safe(path):
    try:
        return is_reparse(os.stat(path, follow_symlinks=False))
    except OSError:
        return True


def partial_hash(path, size):
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        head = f.read(65536)
        h.update(head)
        if size > 65536:
            f.seek(-65536, os.SEEK_END)
            h.update(f.read())
    return h.digest()


def full_hash(path):
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.digest()


def group_by(items, keyfn):
    g = {}
    for it in items:
        g.setdefault(keyfn(it), []).append(it)
    return {k: v for k, v in g.items() if len(v) > 1}


def cmd_dups(args):
    root = os.path.abspath(args.dir)
    if not os.path.isdir(root):
        print(f"目录不存在：{root}")
        return 2
    min_size = int(args.min_size * 2**20)
    print(f"[dups] 阶段 1/3 按大小分组（>= {args.min_size:g}MB）...")
    by_size = group_by(list(iter_files(root, min_size)), lambda x: x[1])
    print(f"[dups]   {len(by_size)} 组同大小候选")
    print("[dups] 阶段 2/3 部分哈希（首尾 64KB）...")
    stage2 = []
    for sz, items in by_size.items():
        try:
            for it in group_by(items, lambda x: partial_hash(x[0], x[1])).values():
                stage2.append(it)
        except OSError:
            continue
    print(f"[dups]   {len(stage2)} 组进入全量哈希")
    print("[dups] 阶段 3/3 全量哈希...")
    groups = []
    for items in stage2:
        try:
            for g in group_by(items, lambda x: full_hash(x[0])).values():
                groups.append(sorted(g))
        except OSError:
            continue
    groups.sort(key=lambda g: -(g[0][1] * (len(g) - 1)))
    waste = sum(g[0][1] * (len(g) - 1) for g in groups)
    print(f"\n== 发现 {len(groups)} 组重复，可释放 {human(waste)} ==\n")
    for g in groups[:args.max_groups]:
        print(f"[{human(g[0][1])} x{len(g)}]  可省 {human(g[0][1] * (len(g) - 1))}")
        for fp, _ in g:
            print(f"    {fp}")
        print()
    ensure_dirs()
    with open(os.path.join(REPORTS, f"dups_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.md"),
              "w", encoding="utf-8") as f:
        f.write(f"# 重复文件报告 — {root}\n\n共 {len(groups)} 组，可释放 {human(waste)}。\n\n")
        for g in groups:
            f.write(f"- [{human(g[0][1])}] x{len(g)}\n")
            for fp, _ in g:
                f.write(f"  - `{fp}`\n")
    print("[报告] 已写入 reports/（dups 刻意不删除，请人工决定）")
    return 0


# ---------------- schedule ----------------


def ps1_path():
    return os.path.join(REPO, "sweep.ps1")


def run_schtasks(*argv):
    """schtasks 输出跟随系统 OEM 代码页（中文系统 GBK），按字节捕获后自行解码。"""
    r = subprocess.run(["schtasks", *argv], capture_output=True)
    out = r.stdout + r.stderr
    for enc in ("utf-8", "gbk"):
        try:
            return r.returncode, out.decode(enc)
        except UnicodeDecodeError:
            continue
    return r.returncode, out.decode("utf-8", errors="replace")


def cmd_schedule(args):
    tr = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{ps1_path()}"'
    if args.status:
        rc, out = run_schtasks("/Query", "/TN", TASK_NAME)
        print(out if rc == 0 else f"任务 {TASK_NAME} 未注册")
        return rc
    if args.remove:
        rc, out = run_schtasks("/Delete", "/TN", TASK_NAME, "/F")
        print(out)
        return rc
    if args.run:
        rc, out = run_schtasks("/Run", "/TN", TASK_NAME)
        print(out)
        return rc
    if not os.path.isfile(ps1_path()):
        print(f"缺少 {ps1_path()}")
        return 2
    rc, out = run_schtasks("/Create", "/F", "/TN", TASK_NAME, "/SC", "WEEKLY",
                           "/D", "SUN", "/ST", "19:00", "/TR", tr)
    print(out)
    if rc == 0:
        print(f"\n已注册每周日 19:00 静默体检。手动试跑：python sweep.py schedule --run"
              f"\n移除：python sweep.py schedule --remove")
    return r.returncode


# ---------------- buildgarbage ----------------

# 构建产物目录名（不含日期快照逻辑，单列出来做 B 档提示）
BUILD_LEAVES = {"target", "node_modules", ".venv", "venv", "__pycache__",
                ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build",
                ".next", ".nuxt", "obj", "bin"}
# A 档：带日期命名的快照/构建目录，删了只影响「重新构建」，不影响源码
# 必须同时满足：有明确的日期 8 位数字 AND (带构建关键词前缀 OR 独立日期名)
SNAPSHOT_RE = re.compile(
    r"^(?:"
    # release-20261122 / free-release-20261125-da461fe / pro-candidate-20261124-xxx
    r"(?:[a-z]+[-_]){0,3}"
    r"(?:release|build|dist|snapshot|snap|bak|backup|scratch|candidate)"
    r"[-_.]?(?:19|20)\d{6}"
    r"|(?:19|20)\d{6}"                                                            # 20261122
    r")(?:[-_.].*)?$",                                                            # -ui-fix / .1
    re.IGNORECASE,
)
# 无日期但语义明确是临时/废弃目录
JUNK_NAMES = {"_scratch", "scratch", "_tmp", "_temp", ".tmp", ".temp",
              "old", "_old", "bak", "_bak", "deprecated"}
BUILD_MARKERS = {"target", "node_modules", ".venv", "venv", "dist", "build",
                 ".next", ".nuxt", "obj", "__pycache__"}


def dir_usage(p):
    """返回 (总字节, 是否含构建产物标记)。不跟随 reparse point。"""
    total = 0
    has_marker = False
    stack = [p]
    while stack:
        cur = stack.pop()
        try:
            entries = os.scandir(cur)
        except OSError:
            continue
        with entries as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if statmod.S_ISDIR(st.st_mode):
                    if is_reparse(st):
                        continue
                    stack.append(e.path)
                    if e.name.lower() in BUILD_MARKERS:
                        has_marker = True
                else:
                    total += st.st_size
    return total, has_marker


def looks_like_snapshot(path):
    """只看目录自身的名字（不看路径）。返回 (是否快照, 命中的名字)。"""
    name = os.path.basename(path.rstrip(os.sep))
    low = name.lower()
    if low in JUNK_NAMES:
        return True, name
    if SNAPSHOT_RE.match(name):
        return True, name
    # 日期结尾型：integrity-main-20261116 / build-foo-20261116（前缀含构建关键词）
    if re.match(r"^(?:[a-z0-9]+[-_.]){1,4}(?:19|20)\d{6}$", low):
        if any(k in low for k in ("integrity", "release", "build", "dist",
                                  "main", "candidate", "snapshot", "setup")):
            return True, name
    return False, ""


def inner_snapshot_children(path):
    """列出 path 下一层里命中的日期快照子目录：[full_path, ...]"""
    out = []
    try:
        entries = os.scandir(path)
    except OSError:
        return out
    with entries as it:
        for e in it:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if looks_like_snapshot(e.path)[0]:
                out.append(e.path)
    return out


def cmd_buildgarbage(args):
    roots = [os.path.abspath(d) for d in args.dirs] if args.dirs else \
        [f"{d}:\\" for d in load_config()["drives"] if os.path.exists(f"{d}:\\")]
    min_bytes = int(args.min_size * 2**20)
    plan_a = []   # (path, 命中名, size, has_target)
    plan_b = []   # (path, leaf, size) 仅提示
    scanned = 0
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
            # 跳过系统目录与 reparse
            skip = {rf"{root.rstrip(chr(92)).lower()}\windows",
                    rf"{root.rstrip(chr(92)).lower()}\$recycle.bin",
                    rf"{root.rstrip(chr(92)).lower()}\system volume information"}
            dirnames[:] = [d for d in dirnames
                           if not is_reparse_safe(os.path.join(dirpath, d))
                           and os.path.join(dirpath, d).lower() not in skip]
            scanned += 1
            for d in list(dirnames):
                full = os.path.join(dirpath, d)
                is_snap, hit = looks_like_snapshot(full)
                if is_snap:
                    size, has_marker = dir_usage(full)
                    if size >= min_bytes:
                        plan_a.append((full, hit, size, has_marker))
                    dirnames.remove(d)   # 已判定为快照，不再深入
                elif d.lower() in BUILD_MARKERS:
                    # dist/build 里可能藏着日期快照（这正是最容易漏的坑）
                    snaps = inner_snapshot_children(full)
                    if snaps:
                        others = [x for x in os.listdir(full)
                                  if os.path.join(full, x) not in snaps] \
                            if os.path.isdir(full) else []
                        if not others:
                            # 整个目录就是快照集合 → A 档整删
                            size, has_marker = dir_usage(full)
                            if size >= min_bytes:
                                plan_a.append((full, f"{d}/<日期快照>", size, has_marker))
                            dirnames.remove(d)
                            continue
                        # 混装：只把里面的快照列为 A 档
                        for s in snaps:
                            size, has_marker = dir_usage(s)
                            if size >= min_bytes:
                                plan_a.append((s, os.path.basename(s), size, has_marker))
                    size, _ = dir_usage(full)
                    if size >= min_bytes:
                        plan_b.append((full, d, size))
                    dirnames.remove(d)
    plan_a.sort(key=lambda x: -x[2])
    plan_b.sort(key=lambda x: -x[2])
    total_a = sum(x[2] for x in plan_a)
    total_b = sum(x[2] for x in plan_b)
    mode = "实际删除" if args.yes else "dry-run 预览（加 --yes 执行）"
    print(f"== buildgarbage {mode}：扫描 {scanned} 个目录 ==\n")
    print(f"【A 档】带日期的构建快照 — 可安全删除（只影响重新构建）")
    print(f"  共 {len(plan_a)} 项，合计 {human(total_a)}")
    if not plan_a:
        print("  （无）")
    for p, hit, sz, has_target in plan_a:
        tag = "含编译缓存" if has_target else "无编译缓存"
        print(f"  {human(sz):>9}  [{tag}]  {p}")
    if args.yes and plan_a:
        freed = 0
        ok = fail = 0
        for p, _, sz, _ in plan_a:
            try:
                shutil.rmtree(p)
                freed += sz
                ok += 1
            except OSError:
                fail += 1
        print(f"\n  已删除 {ok} 项，释放 {human(freed)}" + (f"，失败 {fail} 项（被占用）" if fail else ""))
        log_line("buildgarbage.log", f"deleted={ok} freed={freed} failed={fail}")
    print(f"\n【B 档】项目构建缓存 — 建议保留（删了下次编译要重来）")
    print(f"  共 {len(plan_b)} 项，合计 {human(total_b)}")
    for p, leaf, sz in plan_b[:args.max_items]:
        print(f"  {human(sz):>9}  [{leaf}]  {p}")
    if len(plan_b) > args.max_items:
        print(f"  ... 还有 {len(plan_b) - args.max_items} 项")
    print(f"\n合计可回收（A 档）: {human(total_a)}")
    if not args.yes and total_a > 0:
        print("确认无误后执行：python sweep.py buildgarbage --yes")
    ensure_dirs()
    with open(os.path.join(REPORTS, f"buildgarbage_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.md"),
              "w", encoding="utf-8") as f:
        f.write(f"# 构建垃圾报告\n\n- 时间：{datetime.datetime.now():%Y-%m-%d %H:%M}\n")
        f.write(f"- A 档（可删）：{len(plan_a)} 项，{human(total_a)}\n\n")
        for p, hit, sz, has_target in plan_a:
            f.write(f"- {human(sz)}  `{p}`  (命中 `{hit}`)\n")
        f.write(f"\n## B 档（建议保留）{len(plan_b)} 项，{human(total_b)}\n\n")
        for p, leaf, sz in plan_b:
            f.write(f"- {human(sz)}  `{p}`  ({leaf})\n")
    return 0


# ---------------- 入口 ----------------


def main():
    setup_stdout()
    p = argparse.ArgumentParser(prog="sweep", description="disk-sweeper v2 磁盘管理 CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="各盘剩余空间体检，低于阈值退出码 1")
    d.add_argument("-t", "--threshold", type=float, default=None, help="绝对阈值 GB（默认读 sweep.ini，20）")
    d.add_argument("--threshold-pct", type=float, default=None, help="百分比阈值（默认读 sweep.ini，10）")
    d.add_argument("-d", "--drives", default=None, help="逗号分隔，如 C,E（默认读 sweep.ini）")
    d.add_argument("-q", "--quiet", action="store_true", help="健康时完全不输出")
    d.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("scan", help="磁盘占用分析并出 markdown 报告")
    s.add_argument("drive", nargs="?", default="C", help="盘符（默认 C）")
    s.add_argument("--path", default=None, help="只扫描该子目录（Python 引擎），如 C:\\Users\\me")
    s.add_argument("--engine", choices=["auto", "wiztree", "python"], default="auto")
    s.set_defaults(fn=cmd_scan)

    c = sub.add_parser("clean", help="白名单清理（默认 dry-run）")
    c.add_argument("--yes", action="store_true", help="真删（默认只预览）")
    c.add_argument("--only", default=None, help="只跑指定清理器，逗号分隔")
    c.add_argument("-q", "--quiet", action="store_true", help="不逐项列出文件")
    c.set_defaults(fn=cmd_clean)

    u = sub.add_parser("dups", help="重复文件检测（只报告不删除）")
    u.add_argument("dir", help="要查重的目录")
    u.add_argument("--min-size", type=float, default=20, help="忽略小于此 MB 的文件（默认 20）")
    u.add_argument("--max-groups", type=int, default=40)
    u.set_defaults(fn=cmd_dups)

    b = sub.add_parser("buildgarbage", help="查找带日期的构建快照（默认 dry-run）")
    b.add_argument("dirs", nargs="*", help="要扫描的目录（默认 sweep.ini 的 drives）")
    b.add_argument("--yes", action="store_true", help="真删 A 档（默认只预览）")
    b.add_argument("--min-size", type=float, default=100, help="忽略小于此 MB 的目录（默认 100）")
    b.add_argument("--max-items", type=int, default=20, help="B 档最多显示几项")
    b.set_defaults(fn=cmd_buildgarbage)

    t = sub.add_parser("schedule", help="注册/管理每周计划任务")
    t.add_argument("--remove", action="store_true")
    t.add_argument("--run", action="store_true")
    t.add_argument("--status", action="store_true")
    t.set_defaults(fn=cmd_schedule)

    args = p.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
