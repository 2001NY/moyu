# 🐟 摸鱼阅读器 (Moyu Reader)

> 一款伪装成桌面背景的小说阅读器 —— 上班摸鱼神器

半透明无边框窗口 + 一键老板键，让你在工位上安心看小说。当前版本面向 Windows 10/11。

## ✨ 功能特性

| 功能 | 说明 |
|------|------|
| 📖 网页抓取 | 自动识别编码、重建段落、清理广告/导航、还原动态字体并识别「下一章」链接 |
| ⚡ 页面预取 | 当前页显示后再后台缓存后续两页，翻页时优先从缓存立即显示 |
| 🔄 翻页方式 | 默认滚动到边界自动翻页；可在右键菜单切换手动翻页并显示按钮 |
| 📂 TXT 导入 | 打开本地 TXT 文件，自动按章节标题分章，无章节时按字数分页 |
| 📚 书架 | TXT 导入后自动入库，记录章节进度，支持续读、移出和清理失效文件 |
| 🐟 摸鱼模式 | 白色半透明 + 无边框 + 窗口置顶，融入桌面背景 |
| 🚨 老板键 | 按 `Esc` 一键最小化，摸鱼模式下同样生效 |
| 🎨 外观调节 | 右键菜单调节字体、字号、行距、窗口/字体透明度（0-100% 无极滑块，独立调节） |
| ↔️ 窗口缩放 | 普通模式拖动系统边框；摸鱼模式拖动正文四边或四角，连续调节窗口大小 |
| 📌 窗口置顶 | 阅读窗口始终在最前面 |
| 🔧 工具栏隐藏 | 隐藏顶部地址栏，界面更极简 |

## 📸 快捷键

| 快捷键 | 功能 |
|--------|------|
| `Esc` | 老板键（最小化窗口） |
| `←` / `→` | 上一页 / 下一页 |
| `↑` / `↓` | 滚动正文 |
| `鼠标滚轮` | 滚动正文；滚到底/顶后继续滚动可翻页 |
| `Ctrl+O` | 打开 TXT 文件 |
| `Ctrl+B` | 打开书架 |
| `F2` | 在窗口中央弹出右键菜单 |
| `右键` | 打开设置菜单 |

## 🚀 快速开始

### 方式一：直接下载 exe（推荐）

前往 [Releases](https://github.com/gzg66/moyu-reader/releases) 下载最新版 `moyu-reader-v0.1.0.exe`，双击即可运行，无需安装 Python。

### 方式二：从源码运行

要求 Windows 10/11 和 Python 3.11 或更高版本。推荐使用仓库自带的启动脚本：它会创建项目专用的 `.venv`、在缺少依赖时安装依赖，再启动阅读器。这样即使同时使用 Conda，也不会误用 Conda 环境里的 Python。

在 PowerShell 中运行：

```powershell
# 克隆仓库
git clone https://github.com/gzg66/moyu-reader.git
cd moyu-reader

# 快速启动（首次运行会创建 .venv 并安装依赖）
.\启动.ps1
```

也可以手动安装并运行。请始终使用项目虚拟环境中的 Python：

```powershell
# 创建项目虚拟环境
py -3 -m venv .venv

# 安装项目及其依赖
.\.venv\Scripts\python.exe -m pip install .

# 启动 GUI
.\.venv\Scripts\python.exe main.py
# 或作为模块运行
.\.venv\Scripts\python.exe -m moyu_reader
```

也可以先激活虚拟环境，再使用简短命令：

```powershell
.\.venv\Scripts\Activate.ps1
python main.py
```

如果 PowerShell 阻止执行本地脚本，可只对这一次启动放宽限制：

```powershell
powershell -ExecutionPolicy Bypass -File .\启动.ps1
```

不要在没有激活项目虚拟环境时直接运行 `python main.py`；这可能调用系统或 Conda 的 Python，并报 `No module named 'ttkbootstrap'`。

## 🧩 项目结构

```text
moyu_reader/
  app.py          # 窗口交互、页面导航、缓存与业务编排
  overlay.py      # Pillow 正文渲染和透明浮层
  web.py          # 网页抓取、正文清洗、下一页识别、动态字体
  txt.py          # TXT 加载与章节分页
  bookshelf.py    # 书架数据持久化与阅读进度
  bookshelf_ui.py # 书架管理窗口
  win32.py        # Windows API 声明
  __main__.py     # python -m moyu_reader 入口
main.py        # 兼容入口，保持 python main.py 可用
启动.ps1       # Windows PowerShell 快速启动脚本
```

## 📚 书架数据

TXT 文件成功导入后会自动加入书架，并保存最近阅读章节。书架数据保存在：

```text
%APPDATA%\MoyuReader\bookshelf.json
```

书架窗口支持打开续读、移出书目以及清理已经失效的文件路径。

## 📦 依赖

- Python >= 3.11
- ttkbootstrap — 现代化 tkinter 主题
- beautifulsoup4 + lxml — 网页解析
- requests — HTTP 请求
- chardet — 文件编码检测
- Pillow — 高清晰度正文渲染与透明浮层

## 🛠️ 打包为 exe

```powershell
pip install pyinstaller

pyinstaller --noconfirm --onefile --windowed `
    --name "小说阅读器" `
    --collect-all ttkbootstrap `
    --hidden-import ttkbootstrap `
    --hidden-import lxml `
    --hidden-import chardet `
    --hidden-import requests `
    main.py
```

打包完成后，exe 文件在 `dist/` 目录下。

## 📄 License

[MIT](LICENSE)
