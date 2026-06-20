# AutoClicker Hybrid

基于 pywebview 的无边框混合架构桌面自动化工具，支持多种输入驱动、图像识别、流程编排和微信推送。

## 功能

- **可视化流程编排** — 拖拽式添加点击、按键、延时、图像识别、切换焦点等组件
- **多种输入驱动** — Win32 (普通)、DD、LJ 三种模式可选
- **图像识别** — 支持全屏/框选区域模板匹配，多尺度+边缘+轮廓多策略识别
- **仿生模拟** — 随机偏移点击坐标和延时，模拟真实人类操作
- **微信推送** — 通过 PushPlus 实现流程暂停/完成时的微信通知，支持匹配截图推送
- **热键控制** — 自定义全局热键一键启停
- **流程管理** — 多配置保存/切换/导入/导出
- **内存优化** — 一键释放系统物理内存

## 安装

### 环境要求

- Windows 10/11
- Python 3.10+

### 安装依赖

```bash
pip install -r requirements.txt
```

### 运行

```bash
python main.py
```

### 打包

```bash
pip install pyinstaller
pyinstaller main.spec
```

打包后的可执行文件在 `dist/main.exe`。

## 项目结构

```
├── main.py              # Python 后端（输入驱动、图像识别、执行引擎）
├── main.spec            # PyInstaller 打包配置
├── requirements.txt     # Python 依赖
├── app_icon.ico         # 应用图标
└── web/
    ├── index.html           # 前端 UI（React + Tailwind CSS）
    ├── react.production.min.js
    ├── react-dom.production.min.js
    ├── tailwind.js
    └── babel.min.js
```

## 输入驱动说明

| 模式 | 说明 |
|------|------|
| Win32 (普通) | 使用 Windows SendInput API，无需额外驱动 |
| DD | 使用 DD 键鼠驱动，需要管理员权限 |
| LJ | 使用 LJ 键鼠驱动，需要管理员权限 |

## 截图

匹配成功的截图保存在程序同目录的 `pp/` 文件夹下，文件名为日期时间格式。

## 许可证

本项目仅供个人学习使用，请勿用于商业用途或非法用途。
