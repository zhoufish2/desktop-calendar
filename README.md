# desktop-calendar

轻量 Windows 11 桌面悬浮日历与任务打卡工具，支持连接任意 `.ics` 订阅链接（`https://` / `http://` / `webcal://`）或导入本地 `.ics` 文件。

## 主要功能
- **日历同步与离线缓存**：解析 RFC 5545 `.ics` 文件及重复日程（`RRULE`），支持全天事件、时区转换与已取消事件过滤；每次同步一次缓存 **今天 + 后 3 天** 至本地 `ics_cache.json`，切日秒开且断网自动回退缓存。主界面内置 **`+ 导入 .ics`** 多选导入按钮，设置窗口支持添加/管理订阅链接与本地文件。
- **日期切换**：提供 **`◀ / 今天 / ▶`** 切换视图，离开今天时显示 **`回今天`** 按钮，方便提前查看后续安排。
- **任务打卡**：点击任意条目即可记录打卡时间；**已完成任务自动沉底**，取消勾选恢复原排序。
- **自定义待办**：支持快速添加「`+当日`」单次待办或「`+每日`」固定习惯。
- **悬浮窗体验**：无边框圆角深色 UI、高 DPI 自动适配、置顶开关、透明度切换、折叠为迷你胶囊条、**边缘/角落拖拽缩放与尺寸/位置记忆**。
- **系统托盘与开机自启**：关闭按钮或双击左上角「日程打卡」标题可最小化至系统托盘（左键/双击托盘图标切换显隐，右键提供完整菜单）；设置弹窗与托盘菜单均内置 **开机自动启动** 开关。
- **刷新频率设置**：设置窗口支持选择 **`仅手动` / `5分钟` / `10分钟` / `30分钟` / `60分钟`**，切换为「仅手动」后仅在手动点击 `↻`、托盘同步或切换日期/跨天时刷新。

## 快速开始
```powershell
pip install -r requirements.txt
python app.py
```

也可双击 `启动悬浮窗.vbs`（静默无黑框）或 `启动悬浮窗.bat` 启动。

## 运行测试
```powershell
python test_sync.py
```

## 打包为单文件 `.exe`
```powershell
pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name "今日打卡悬浮窗" `
  --distpath "." `
  --workpath ".\build" `
  --collect-data tzdata `
  --collect-data icalendar `
  --collect-data certifi `
  --hidden-import x_wr_timezone `
  --hidden-import pystray._win32 `
  --exclude-module numpy `
  app.py
```

> 隐私说明：所有打卡记录（`state.json`）、离线日程缓存（`ics_cache.json`）与日历源配置均仅保存在本地程序同级目录，已被 `.gitignore` 忽略。
