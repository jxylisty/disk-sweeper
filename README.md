# Disk Sweeper 🧹

快速定位磁盘空间被什么占用，并输出**可直接照做**的可清理项目清单。

使用 **WizTree** 秒级导出文件清单 → 用 **Python** 流式解析 → 生成可清理清单 → 保守清理。

> **为什么用 Python？** PowerShell 逐行解析几十万行的导出 CBV 会超时卡死；Python 用 `csv` 标准库流式读取秒级完成。

## ✨ 特性

- **秒级扫描**：借助 WizTree 读取 MFT，几秒扫完整盘，无需自己遍历目录
- **一站式分析**：顶层目录 / 二层目录 / 最大文件 / 扩展名分布 四个维度聚合
- **极保守清理**：只清白名单缓存，绝不主动触碰系统文件，大规模删除前提示确认
- **跨盘支持**：一个命令同时分析 C/D/E… 任意多盘

## 🚀 快速开始

### 前提
- Windows + Python 3.8+
- [WizTree 便携版](https://diskanalyzer.com/download)（置于本地，如 `F:\wiztree_89334\WizTree64.exe`）

### 使用流程

1. 用 WizTree 导出目标盘文件清单（CSV）：

```powershell
# 用 Start-Process -Wait 的方式调用，普通 & 可能不生效
Start-Process -FilePath "F:\wiztree_89334\WizTree64.exe" -ArgumentList "C:", "/export=C:\wiztree_c.csv", "/quit" -Wait
Start-Sleep -Seconds 2
Get-Process -Name "WizTree*","WizTree64*" -EA SilentlyContinue | Stop-Process -Force -EA SilentlyContinue
```

2. 用分析脚本解析：

```powershell
$env:PYTHONIOENCODING="utf-8"; python scripts\analyze_wiztree.py
```

2'. 或作为 **TRAE / Agent skill** 使用：将 `SKILL.md` 放入 `.trae/skills/disk-space-analyzer/`，Agent 会在用户说"XX 盘满了"时自动按流程执行。

## 📦 项目结构

```
disk-sweeper/
├── SKILL.md                  # Skill 定义（含完整流程与脚本模板）
├── scripts/
│   └── analyze_wiztree.py    # 独立可运行的 CSV 分析脚本
├── LICENSE                   # MIT
└── README.md
```

## 📄 WizTree CSV 格式说明

```
文件名称, 大小, 分配, 修改时间, 属性, 文件数, 文件夹数
C:\, 233101771780, ...
```

- 目录行的"大小"已是**递归总大小**（含子项）
- 目录行 `文件夹数 > 0`；文件行 `文件夹数 == 0`

## 🔒 清理安全原则

- 只删**白名单缓存/垃圾目录内容**，保留目录本身，绝不动系统文件
- 删除前后各记录一次剩余空间用来对比
- 程序占用删不掉的自动跳过
- 删除后空间未立即反映属正常（系统延迟回收），**重启后通常释放**

## 📜 许可

[MIT](./LICENSE) © jxylisty