---
name: "disk-space-analyzer"
description: |
  快速分析磁盘空间占用并输出可清理项目清单的 skill。
  当用户提到系统盘/C/D/E 盘满了、磁盘空间不足、想清理垃圾文件、磁盘变红，
  或需要查看哪些文件夹/文件占用大时调用。核心流程：用 WizTree 秒级导出文件
  清单 → 用 Python csv 流式解析 → 生成可清理清单并保守清理。
  硬性约定：处理扫描数据一律用 Python，绝不使用 PowerShell 逐行遍历大 CSV。
version: "1.0.0"
license: MIT
---

# Disk Sweeper — 磁盘空间分析与清理 skill

快速定位磁盘空间被什么占用，并输出**可直接照做**的可清理项目清单。

<picture>
  <img alt="工作流" src="https://img.shields.io/badge/flow-WizTree_→_Python_→_Cleanup-blue">
</picture>

核心优势：**秒级扫描**、**用 Python 解析**（不做低效的 PowerShell 逐行遍历）、**删除极保守**（绝不误伤系统文件）。

## 触发时机

- 用户说"XX 盘满了 / 空间不足 / 有垃圾吗 / 清理一下 / 磁盘变红了"
- 用户问"哪些文件夹/文件占用大"
- 需要生成可清理项目清单

## 为什么用 Python 而不是 PowerShell？

> PowerShell 对几十万行的导出数据**解释执行极慢**，会超时卡死；Python 用 `csv` 标准库
> **流式解析，秒级完成**。这是本 skill 的核心性能约定。

## 完整流程

### 第 1 步：确认磁盘状态

用 PowerShell 快速看各盘剩余空间（这一小步很快，可用 Shell）：

```powershell
Get-PSDrive -PSProvider FileSystem | ForEach-Object { "$($_.Name): used=$([math]::Round($_.Used/1GB,1))GB free=$([math]::Round($_.Free/1GB,1))GB" }
```

### 第 2 步：用 WizTree 导出文件清单（秒级扫描）

查找 WizTree 便携版位置（通常在 U 盘或本地 `*wiztree*` 文件夹，含 `WizTree.exe` / `WizTree64.exe`）。若未找到，先向用户询问路径。

找到后对每个要分析的盘导出 CSV。**注意：要用 `Start-Process -ArgumentList ... -Wait` 的形式调用**（普通 `&` 可能不生效），导出完成后必须结束残留进程再读取文件：

```powershell
Start-Process -FilePath "F:\PATH\TO\WizTree64.exe" -ArgumentList "D:","/export=C:\wiztree_d.csv","/quit" -Wait
Start-Sleep -Seconds 2
Get-Process -Name "WizTree*","WizTree64*" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
```

**WizTree CSV 格式**（CSV 标准逗号分列，前两行是表头注释）：
- 列：`文件名称, 大小, 分配, 修改时间, 属性, 文件数, 文件夹数`
- 目录行的"大小"已经是该目录的**递归总大小**（含子项）
- 根目录行 `"C:\",总大小,...` 给出整盘大小

### 第 3 步：用 Python 流式分析（关键步骤）

推荐使用仓库里的 `scripts/analyze_wiztree.py`（多盘一键分析），或用下面骨架自研：

```python
import csv, os

def analyze(path, root):
    print(f"\n===== {root} 盘分析 =====")
    total = 0
    top, bigfiles, fext = {}, [], {}
    with open(path, 'r', encoding='utf-8', errors='replace', newline='') as f:
        for row in csv.reader(f):
            if len(row) < 7 or not row[0]:
                continue
            fname = row[0].rstrip('\\')
            if not fname.lower().startswith(root):  # 含 "C:" 前缀
                continue
            try:
                size = int(row[1] or 0); nfolders = int(row[6] or 0)
            except ValueError:
                continue
            if fname.lower() == root:   # 根行
                total = size; continue
            segs = fname.split('\\'); depth = len(segs) - 1
            if depth == 1:              # 顶层目录 segs[1]
                key = segs[1]
                top[key] = max(top.get(key, 0), size)
            if nfolders == 0:           # 文件行
                ext = os.path.splitext(fname)[1].lower() or '(none)'
                fext[ext] = fext.get(ext, 0) + size
                if size > 300 * 1024 * 1024:
                    bigfiles.append((size, '\\'.join(segs)))
    print(f"Total: {total/2**30:.1f} GB")
    for k, v in sorted(top.items(), key=lambda x: -x[1])[:25]:
        print(f"{v/2**30:8.2f} GB   {root}\\{k}")
    # bigfiles / fext 同理倒序输出
```

运行（PowerShell 里设 UTF-8 避免中文乱码）：

```powershell
$env:PYTHONIOENCODING="utf-8"; python scripts\analyze_wiztree.py
```

聚合输出维度：
1. **顶层目录**（`D:\X\` 一级，递归大小倒序）
2. **二层目录**（`D:\X\Y\`）
3. **最大文件**（阈值如 300MB）
4. **文件扩展名大小分布**

判断文件夹 vs 文件：目录行 `文件夹数(col6) > 0`；真正文件行 `文件夹数 == 0`。

### 第 4 步：检查常见可清理项

对每个盘单独查回收站和缓存：

```powershell
$rb = Get-ChildItem "D:\`$RECYCLE.BIN" -Recurse -File -Force -EA SilentlyContinue | Measure-Object Length -Sum
"Recycle Bin: $([math]::Round($rb.Sum/1GB,2)) GB"
```

常见可清理项（结合分析结果人工判断）：
- 各下载目录（`Downloads`、网盘下载）里的安装包/临时文件
- 系统补丁缓存（如 360 的"漏洞补丁目录"，单个 `.msu.P2P` 可能几 GB）
- 模拟器 / 虚拟机磁盘（`.vdi` / `.vmdk`，不用可卸载释放几十 GB）
- 浏览器缓存、着色器缓存、IDE 安装包缓存
- 回收站、`Temp`、`Windows.old`

### 第 5 步：清理与收尾

- 清理时必须非常保守：**只删白名单内的缓存/垃圾目录内容，不碰系统文件**
- 删除前/后各记录一次磁盘剩余空间做对比
- 程序占用删不掉的会自动跳过，保留目录本身
- 删除后如果空间未立即反映，属正常（系统延迟回收），重启后通常释放
- 分析结束删除所有临时脚本和 CSV，避免残留

## 重要约定

- 分析阶段一律 Python，禁止 PowerShell 遍历大 CSV
- 删除需高度谨慎，绝不误删系统文件；大规模/不可逆删除应先与用户确认
- skill 内容保持通用，不写入任何用户具体数据

## 许可

[MIT](./LICENSE)