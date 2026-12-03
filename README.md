# Disk Sweeper 🧹

快速定位磁盘空间被什么占用，并输出**可直接照做**的可清理项目清单。

v2 起从「分析工具」升级为「管理机制」：`sweep` CLI 提供体检、扫描、白名单清理、查重、计划任务五个子命令——磁盘低于阈值才打扰你，其余时间静默。

使用 **WizTree** 秒级导出文件清单（可选，未配置时退回内置 Python 扫描）→ 用 **Python** 流式解析 → 生成可清理清单 → 保守清理。

> **为什么用 Python？** PowerShell 逐行解析几十万行的导出 CBV 会超时卡死；Python 用 `csv` 标准库流式读取秒级完成。

## ✨ 特性

- **秒级扫描**：借助 WizTree 读取 MFT，几秒扫完整盘，无需自己遍历目录
- **一站式分析**：顶层目录 / 二层目录 / 最大文件 / 扩展名分布 四个维度聚合
- **极保守清理**：只清白名单缓存，绝不主动触碰系统文件，大规模删除前提示确认
- **跨盘支持**：一个命令同时分析 C/D/E… 任意多盘
- **阈值门调度**（v2）：`doctor` 健康时静默退出，计划任务每周静默体检，磁盘红了才自动清理并弹 toast
- **重复文件检测**（v2）：大小 → 部分哈希 → 全量哈希 三层漏斗，只报告不删除
- **构建垃圾识别**（v2）：找出 `release-20261122` 这类反复发版堆出来的快照目录，A 档快照可删、B 档项目缓存仅提示，避免误删正在用的增量编译缓存

## 🚀 快速开始（v2 CLI）

```powershell
# 体检：各盘剩余空间，低于阈值时退出码 1（供脚本/计划任务判断）
python sweep.py doctor -q

# 扫描分析：输出终端报表 + reports/ 下的 markdown 报告
python sweep.py scan C            # 配置 WizTree 后秒级；未配置用 Python 引擎
python sweep.py scan --path "C:\Users\me\Downloads"   # 只扫某个子目录

# 白名单清理：默认 dry-run 预览，--yes 才真删；规则在 cleaners.ini
python sweep.py clean
python sweep.py clean --yes --quiet

# 重复文件检测：只报告，删除由人工决定
python sweep.py dups "D:\Downloads" --min-size 20

# 构建垃圾：查找带日期的快照目录（发版反复构建堆出来的），默认 dry-run
python sweep.py buildgarbage D:\                  # 扫整个 D 盘
python sweep.py buildgarbage "D:\my-project"      # 只扫某个项目
python sweep.py buildgarbage D:\ --yes            # 真删 A 档

# 计划任务：每周日 19:00 静默体检，磁盘低于阈值才自动清理+弹窗
python sweep.py schedule          # 注册
python sweep.py schedule --status # 查看
python sweep.py schedule --run    # 手动触发一次
python sweep.py schedule --remove # 移除
```

配置文件（均有合理默认值，可不填）：

- `sweep.ini`：`threshold_gb` 阈值、`drives` 检查的盘、WizTree 路径
- `cleaners.ini`：清理白名单（pip/npm 缓存、Temp 等；含 `enabled`/`pattern`/`max_age_days`）

安全约定：`clean` 只动 `cleaners.ini` 白名单且默认 dry-run；计划任务自动清理同样只走白名单；清理前后记录剩余空间并写入 `logs/`。

### 已验证的白名单清理项

以下规则都在真机上验证过「删了不影响使用」：

| 规则 | 内容 | 为什么安全 |
|---|---|---|
| `user-temp` | `%TEMP%` 14 天前文件 | 系统临时文件 |
| `npm-cache` / `pip-cache` | 包管理器缓存 | 重新安装时自动下载 |
| `codex-runtime-cache` | Codex 旧版运行时 | 新版装好后旧目录无用 |
| `nvidia-shader-cache` | `DXCache` / `GLCache` | 游戏/桌面重新编译着色器 |
| `conda-pkgs` | `D:\anaconda\pkgs` 30 天前 | conda 包缓存，可再生 |
| `rust-target-cache` | Rust `target/`（默认关闭） | 源码在，删了重编译 |

手工清过一次但没进白名单的（需要人工判断，不适合自动化）：VS Code 升级失败的 UUID 扩展目录、`.git` 里未被引用的对象（`git gc`）、Electron 应用的旧版安装包、`Claude.exe.bak-*` 补丁备份。

## 🚀 快速开始（v1 分析流程）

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