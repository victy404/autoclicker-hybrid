"""
AutoClicker Hybrid App — 基于 pywebview 的无边框混合架构桌面程序
Python 后端：窗口控制、输入驱动、图像识别、多线程执行引擎、PushPlus 推送
"""

import sys
import os
import json
import time
import gc
import random
import ctypes
import subprocess
import threading
import base64
import queue
import traceback
import re
import datetime

import math
import requests
import webview

# ============================================================
# Windows 原生拖拽 API 常量
# ============================================================
user32 = ctypes.windll.user32
WM_NCLBUTTONDOWN = 0x00A1
HTCAPTION = 2



# ============================================================
# 路径解析：兼容 PyInstaller --onefile 打包
# ============================================================
def resource_path(relative_path):
    """获取资源的绝对路径，支持开发环境和 PyInstaller --onefile"""
    if hasattr(sys, '_MEIPASS'):
        base = sys._MEIPASS
    else:
        base = os.path.abspath(".")
    return os.path.join(base, relative_path)


def config_file_path():
    """获取 app_config.json 的持久化路径（exe 同目录，不使用 PyInstaller 临时目录）"""
    if hasattr(sys, '_MEIPASS'):
        exe_dir = os.path.dirname(sys.executable)
    else:
        exe_dir = os.path.abspath(".")
    return os.path.join(exe_dir, 'app_config.json')


def _get_pp_dir():
    """获取截图保存目录 pp/，首次调用时自动创建"""
    if hasattr(sys, '_MEIPASS'):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.abspath(".")
    pp_dir = os.path.join(base, 'pp')
    os.makedirs(pp_dir, exist_ok=True)
    return pp_dir


_last_match_screenshot = None


def _save_match_screenshot(region, match_pos, tmpl_w, tmpl_h):
    """匹配成功时截图并标注匹配位置，保存到 pp/ 目录，返回文件路径"""
    global _last_match_screenshot
    try:
        from PIL import ImageGrab, ImageDraw

        if region:
            screen = ImageGrab.grab(bbox=region)
        else:
            screen = ImageGrab.grab()

        draw = ImageDraw.Draw(screen)
        cx, cy = match_pos
        x1 = cx - tmpl_w // 2
        y1 = cy - tmpl_h // 2
        x2 = x1 + tmpl_w
        y2 = y1 + tmpl_h
        draw.rectangle([x1, y1, x2, y2], outline='red', width=3)

        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        pp_dir = _get_pp_dir()
        path = os.path.join(pp_dir, f'{ts}.png')
        screen.save(path)
        screen.close()
        _last_match_screenshot = path
        emit_log('info', f'📸 匹配截图已保存: {path}')
        return path
    except Exception as e:
        emit_log('warn', f'📸 截图保存失败: {e}')
        return None


def _upload_to_img_host(image_path):
    """上传图片到图床，返回图片 URL"""
    try:
        with open(image_path, 'rb') as f:
            resp = requests.post(
                'https://img.remit.ee/api/upload',
                files={'file': ('screenshot.png', f, 'image/png')},
                headers={
                    'Referer': 'https://img.remit.ee/image-to-url',
                    'Origin': 'https://img.remit.ee',
                },
                timeout=30,
            )
        data = resp.json()
        if data.get('success') and data.get('url'):
            return 'https://img.remit.ee' + data['url']
    except Exception as e:
        emit_log('warn', f'📸 图片上传失败: {e}')
    return None


# ============================================================
# Win32 API 常量
# ============================================================
MOUSEEVENTF_MOVE       = 0x0001
MOUSEEVENTF_LEFTDOWN   = 0x0002
MOUSEEVENTF_LEFTUP     = 0x0004
MOUSEEVENTF_RIGHTDOWN  = 0x0008
MOUSEEVENTF_RIGHTUP    = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP   = 0x0040
MOUSEEVENTF_ABSOLUTE   = 0x8000

KEYEVENTF_KEYDOWN = 0x0000
KEYEVENTF_KEYUP   = 0x0002


# ── SendInput 注入引擎：真实 sizeof(INPUT) Union 对齐 ──
class _INPUT_MOUSE(ctypes.Structure):
    _fields_ = [
        ("dx",          ctypes.c_long),
        ("dy",          ctypes.c_long),
        ("mouseData",   ctypes.c_ulong),
        ("dwFlags",     ctypes.c_ulong),
        ("time",        ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_KEYS(ctypes.Structure):
    _fields_ = [
        ("wVk",         ctypes.c_ushort),
        ("wScan",       ctypes.c_ushort),
        ("dwFlags",     ctypes.c_ulong),
        ("time",        ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_HW(ctypes.Structure):
    _fields_ = [
        ("uMsg",    ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _INPUT_MOUSE),
        ("ki", _INPUT_KEYS),
        ("hi", _INPUT_HW),
    ]


class SEND_INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("u",    _INPUT_UNION),
    ]


_SI_SIZE = ctypes.sizeof(SEND_INPUT)

SI_MOUSE    = 0
SI_KEYBOARD = 1

_MOUSE_TAG_RAW   = ctypes.cast(ctypes.c_void_p(0x00000000), ctypes.POINTER(ctypes.c_ulong))
_MOUSE_TAG_TOUCH = ctypes.cast(ctypes.c_void_p(0xFF515700), ctypes.POINTER(ctypes.c_ulong))
_MOUSE_TAG_AT    = ctypes.cast(ctypes.c_void_p(0xA000000F), ctypes.POINTER(ctypes.c_ulong))

_KEY_TAG_REMOTE  = ctypes.cast(ctypes.c_void_p(0x1002),     ctypes.POINTER(ctypes.c_ulong))
_KEY_TAG_TOUCH   = ctypes.cast(ctypes.c_void_p(0xFF515700), ctypes.POINTER(ctypes.c_ulong))


def _init_uipi_filter():
    MSGFLT_ADD = 1
    messages = [0x0200, 0x0201, 0x0202, 0x0204, 0x0205, 0x0207, 0x0208, 0x020A, 0x020E]
    for msg in messages:
        try:
            ctypes.windll.user32.ChangeWindowMessageFilterEx(None, msg, MSGFLT_ADD, None)
        except Exception:
            try:
                ctypes.windll.user32.ChangeWindowMessageFilter(msg, MSGFLT_ADD)
            except Exception:
                pass


def _inject_mouse_move(x, y, tag=_MOUSE_TAG_RAW):
    sw = ctypes.windll.user32.GetSystemMetrics(0)
    sh = ctypes.windll.user32.GetSystemMetrics(1)
    si = SEND_INPUT()
    si.type = SI_MOUSE
    si.u.mi.dx = int(x * 65535 / sw)
    si.u.mi.dy = int(y * 65535 / sh)
    si.u.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
    si.u.mi.dwExtraInfo = tag
    ctypes.windll.user32.SendInput(1, ctypes.byref(si), _SI_SIZE)


def _inject_mouse_btn(down_flag, up_flag, tag=_MOUSE_TAG_RAW):
    si = SEND_INPUT()
    si.type = SI_MOUSE
    si.u.mi.dwFlags = down_flag
    si.u.mi.dwExtraInfo = tag
    ctypes.windll.user32.SendInput(1, ctypes.byref(si), _SI_SIZE)
    time.sleep(random.uniform(0.03, 0.06))
    si.u.mi.dwFlags = up_flag
    ctypes.windll.user32.SendInput(1, ctypes.byref(si), _SI_SIZE)


def _inject_key(vk_code, flag, tag=_KEY_TAG_REMOTE):
    si = SEND_INPUT()
    si.type = SI_KEYBOARD
    si.u.ki.wVk = vk_code
    si.u.ki.wScan = 0
    si.u.ki.dwFlags = flag
    si.u.ki.time = 0
    si.u.ki.dwExtraInfo = tag
    ctypes.windll.user32.SendInput(1, ctypes.byref(si), _SI_SIZE)


def _inject_key_press(vk_code, tag=_KEY_TAG_REMOTE, hold=False):
    try:
        _inject_key(vk_code, KEYEVENTF_KEYDOWN, tag)
        time.sleep(random.uniform(0.06, 0.15))
        if not hold:
            _inject_key(vk_code, KEYEVENTF_KEYUP, tag)
            time.sleep(random.uniform(0.02, 0.06))
    except Exception:
        ctypes.windll.user32.keybd_event(vk_code, 0, 0, 0)
        time.sleep(random.uniform(0.06, 0.15))
        if not hold:
            ctypes.windll.user32.keybd_event(vk_code, 0, 2, 0)
            time.sleep(random.uniform(0.02, 0.06))



# ============================================================
# 全局标志 & 窗口引用
# ============================================================
STOP_EVENT = threading.Event()
ALL_THREADS = []
ENGINE_LOCK = threading.Lock()
LOG_QUEUE = queue.Queue()
LOG_FLUSH_INTERVAL = 0.08  # 80ms 批量推送到前端

# DD / NC / KmInput 驱动全局引用
_dd_process = None
_dd_dll = None
_nc_dll = None
_dd_init_lock = threading.Lock()




# ============================================================
# 日志推送器（后台线程批量 flush 到 JS）
# ============================================================
def log_flusher():
    """后台线程：从队列取日志，批量通过 evaluate_js 推送到前端"""
    while True:
        try:
            batch = []
            # 取第一条，阻塞
            item = LOG_QUEUE.get()
            if item is None:
                break
            batch.append(item)
            # 尽量多取，不阻塞
            while True:
                try:
                    item2 = LOG_QUEUE.get_nowait()
                    if item2 is None:
                        break
                    batch.append(item2)
                except queue.Empty:
                    break
            if batch:
                _push_batch_to_js(batch)
        except Exception:
            traceback.print_exc()


def _push_batch_to_js(batch):
    """将一批日志推送到前端"""
    try:
        if webview.windows:
            payload = json.dumps(batch, ensure_ascii=False)
            js = f'window.__pyLogs__({payload});'
            webview.windows[0].evaluate_js(js)
    except Exception:
        pass  # 窗口可能已关闭


_LOG_ENABLED = False

def emit_log(level, message):
    """线程安全：将日志放入队列（_LOG_ENABLED=False 时跳过）"""
    if not _LOG_ENABLED:
        return
    LOG_QUEUE.put({"level": level, "message": message, "ts": time.time()})

def set_log_enabled(enabled):
    global _LOG_ENABLED
    _LOG_ENABLED = enabled


# ============================================================
# Win32 Virtual Key Code 映射
# ============================================================
VK_MAP = {
    'enter': 0x0D, 'return': 0x0D, 'space': 0x20, 'esc': 0x1B, 'escape': 0x1B,
    'tab': 0x09, 'backspace': 0x08, 'delete': 0x2E, 'insert': 0x2D,
    'home': 0x24, 'end': 0x23, 'pageup': 0x21, 'pagedown': 0x22,
    'up': 0x26, 'down': 0x28, 'left': 0x25, 'right': 0x27,
    'f1': 0x70, 'f2': 0x71, 'f3': 0x72, 'f4': 0x73, 'f5': 0x74,
    'f6': 0x75, 'f7': 0x76, 'f8': 0x77, 'f9': 0x78, 'f10': 0x79,
    'f11': 0x7A, 'f12': 0x7B,
    '0': 0x30, '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34,
    '5': 0x35, '6': 0x36, '7': 0x37, '8': 0x38, '9': 0x39,
    'a': 0x41, 'b': 0x42, 'c': 0x43, 'd': 0x44, 'e': 0x45,
    'f': 0x46, 'g': 0x47, 'h': 0x48, 'i': 0x49, 'j': 0x4A,
    'k': 0x4B, 'l': 0x4C, 'm': 0x4D, 'n': 0x4E, 'o': 0x4F,
    'p': 0x50, 'q': 0x51, 'r': 0x52, 's': 0x53, 't': 0x54,
    'u': 0x55, 'v': 0x56, 'w': 0x57, 'x': 0x58, 'y': 0x59, 'z': 0x5A,
    'ctrl': 0x11, 'control': 0x11, 'alt': 0x12, 'shift': 0x10,
    'lwin': 0x5B, 'rwin': 0x5C, 'apps': 0x5D,
    'printscreen': 0x2C, 'scrolllock': 0x91, 'pause': 0x13,
    'num0': 0x60, 'num1': 0x61, 'num2': 0x62, 'num3': 0x63,
    'num4': 0x64, 'num5': 0x65, 'num6': 0x66, 'num7': 0x67,
    'num8': 0x68, 'num9': 0x69,
}

MOUSE_MAP = {
    0x01: 'left', 0x02: 'right', 0x04: 'middle',
    0x05: 'x1', 0x06: 'x2',
}


def get_vk_code(key_name):
    return VK_MAP.get(str(key_name).lower(), 0x0D)


# ============================================================
# DD64.dll 驱动映射
# ============================================================
# DD 虚拟键盘码表（来源: github.com/66maer/pydd KeyCode 枚举）
DD_KEY_MAP = {
    # 功能键区 (1xx)
    'esc': 100, 'escape': 100,
    'f1': 101, 'f2': 102, 'f3': 103, 'f4': 104, 'f5': 105, 'f6': 106,
    'f7': 107, 'f8': 108, 'f9': 109, 'f10': 110, 'f11': 111, 'f12': 112,
    # 数字行 (2xx)
    '`': 200, '1': 201, '2': 202, '3': 203, '4': 204, '5': 205,
    '6': 206, '7': 207, '8': 208, '9': 209, '0': 210,
    '-': 211, '+': 212, '\\': 213, 'backspace': 214,
    # QWERTY 第一行 (3xx)
    'tab': 300, 'q': 301, 'w': 302, 'e': 303, 'r': 304, 't': 305,
    'y': 306, 'u': 307, 'i': 308, 'o': 309, 'p': 310,
    '[': 311, ']': 312, 'enter': 313, 'return': 313,
    # ASDF 行 (4xx)
    'caps': 400, 'capslock': 400,
    'a': 401, 's': 402, 'd': 403, 'f': 404, 'g': 405,
    'h': 406, 'j': 407, 'k': 408, 'l': 409,
    ';': 410, "'": 411,
    # ZXCV 行 (5xx)
    'shift': 500, 'z': 501, 'x': 502, 'c': 503, 'v': 504,
    'b': 505, 'n': 506, 'm': 507,
    ',': 508, '.': 509, '/': 510,
    # 修饰键 (6xx)
    'ctrl': 600, 'control': 600, 'win': 601, 'lwin': 601, 'rwin': 601,
    'alt': 602, 'space': 603,
    # 导航键 (7xx)
    'delete': 706, 'del': 706, 'insert': 712,
    'up': 709, 'left': 710, 'down': 711, 'right': 712,
    'home': 713, 'end': 714, 'pageup': 715, 'pagedown': 716,
    # 小键盘 (8xx)
    'num0': 800, 'num1': 801, 'num2': 802, 'num3': 803, 'num4': 804,
    'num5': 805, 'num6': 806, 'num7': 807, 'num8': 808, 'num9': 809,
    'num/': 811, 'num*': 812, 'num-': 813, 'num+': 814,
    'numenter': 815, 'num.': 816, 'numlock': 810,
}

DD_LEFT_DOWN    = 1
DD_LEFT_UP      = 2
DD_RIGHT_DOWN   = 4
DD_RIGHT_UP     = 8
DD_MIDDLE_DOWN  = 16
DD_MIDDLE_UP    = 32
DD_KEY_DOWN     = 1
DD_KEY_UP       = 2


def get_dd_code(key_name):
    return DD_KEY_MAP.get(str(key_name).lower(), 300)


import tempfile as _tempfile_mod



# ============================================================
# LJ 驱动 — 罗技旧版驱动输入（绕标准输入栈，走罗技硬件协议）
# ============================================================
_lj_dll = None
_lj_initialized = False

class LJInputDriver:
    """基于罗技旧版驱动的输入引擎 (lj.dll)
    鼠标走罗技硬件协议，键盘 a-z/0-9 走驱动，特殊键回退 keybd_event"""

    def __init__(self):
        self._dll = None
        self._ready = False
        self._key_delay = 0.01
        self._mouse_delay = 0.01

    # ── 特殊键 VK 映射 ──
    _vk_map = {
        'shift': 0x10, 'ctrl': 0x11, 'alt': 0x12,
        'tab': 0x09, 'enter': 0x0D, 'esc': 0x1B,
        'space': 0x20, 'backspace': 0x08,
        'up': 0x26, 'down': 0x28, 'left': 0x25, 'right': 0x27,
        'delete': 0x2E, 'insert': 0x2D, 'home': 0x24, 'end': 0x23,
        'pageup': 0x21, 'pagedown': 0x22,
        'f1': 0x70, 'f2': 0x71, 'f3': 0x72, 'f4': 0x73,
        'f5': 0x74, 'f6': 0x75, 'f7': 0x76, 'f8': 0x77,
        'f9': 0x78, 'f10': 0x79, 'f11': 0x7A, 'f12': 0x7B,
    }

    # ── Shift 符号映射 ──
    _shift_keys = {'!': '1', '@': '2', '#': '3', '$': '4', '%': '5',
                   '^': '6', '&': '7', '*': '8', '(': '9', ')': '0'}

    def _find_installer(self):
        """查找罗技驱动安装包：exe 同目录 > lj 目录"""
        locations = []
        if hasattr(sys, '_MEIPASS'):
            exe_dir = os.path.dirname(sys.executable)
            locations.append(os.path.join(exe_dir, '罗技旧版安装包.exe'))
            locations.append(os.path.join(exe_dir, 'lj', '罗技旧版安装包.exe'))
        locations.append(os.path.join(_get_driver_dir(), 'lj', '罗技旧版安装包.exe'))
        for p in locations:
            if os.path.isfile(p):
                return p
        return None

    def _run_installer(self, path):
        """启动罗技驱动安装包"""
        try:
            subprocess.Popen([path], creationflags=subprocess.CREATE_NO_WINDOW)
            return True
        except Exception as e:
            emit_log('error', f'[LJ] 无法启动安装包: {e}')
            return False

    def init(self, driver_dir=None):
        global _lj_dll, _lj_initialized
        if _lj_dll is not None and self._ready:
            return True

        if driver_dir is None:
            driver_dir = _get_driver_dir()

        dll_path = os.path.join(driver_dir, 'lj_files', 'lj.dll')
        if not os.path.isfile(dll_path):
            emit_log('error', '[LJ] lj.dll 未找到')
            return False

        try:
            self._dll = ctypes.CDLL(dll_path)
            _lj_dll = self._dll
        except OSError as e:
            emit_log('error', f'[LJ] DLL 加载失败: {e}')
            return False

        # 打开设备
        try:
            self._dll.device_close()
            r = self._dll.device_open()
            if r != 1:
                self._dll = None
                # 查找安装包
                installer = self._find_installer()
                if installer:
                    emit_log('warn', '[LJ] 未检测到罗技驱动，正在启动安装包...')
                    emit_log('info', f'[LJ] 安装包: {installer}')
                    if self._run_installer(installer):
                        emit_log('info', '[LJ] 安装包已启动，请完成安装后重新切换到 LJ 模式')
                    else:
                        emit_log('error', '[LJ] 安装包启动失败')
                else:
                    emit_log('error', '[LJ] 未检测到罗技驱动，请将 罗技旧版安装包.exe 放在程序同目录后重试')
                return False
            emit_log('success', '[LJ] 罗技设备已连接')
        except Exception as e:
            emit_log('error', f'[LJ] 设备打开失败: {e}')
            self._dll = None
            return False

        self._ready = True
        _lj_initialized = True
        emit_log('success', '[LJ] 驱动就绪 (罗技硬件协议)')
        return True

    def close(self):
        global _lj_dll, _lj_initialized
        if self._dll:
            try:
                self._dll.device_close()
            except Exception:
                pass
        self._ready = False
        self._dll = None
        _lj_dll = None
        _lj_initialized = False

    # ── 鼠标 ──
    def move_to(self, x, y):
        if not self._ready: return
        # 获取当前位置，计算相对偏移
        class P(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        pt = P()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        self._dll.moveR(int(x - pt.x), int(y - pt.y), 0)

    def click_left(self):
        if not self._ready: return
        self._dll.mouse_down(1)
        time.sleep(self._mouse_delay)
        self._dll.mouse_up(1)

    def click_right(self):
        if not self._ready: return
        self._dll.mouse_down(3)
        time.sleep(self._mouse_delay)
        self._dll.mouse_up(3)

    def left_down(self):
        if self._ready: self._dll.mouse_down(1)

    def left_up(self):
        if self._ready: self._dll.mouse_up(1)

    # ── 键盘 ──
    def _key_char_down(self, c):
        """驱动级按键 (仅 a-z, 0-9)"""
        if not self._ready: return
        cl = c.lower()
        if 'a' <= cl <= 'z' or '0' <= cl <= '9':
            self._dll.key_down(cl.encode())
        elif cl in self._shift_keys:
            self._dll.key_down(self._shift_keys[cl].encode())

    def _key_char_up(self, c):
        if not self._ready: return
        cl = c.lower()
        if 'a' <= cl <= 'z' or '0' <= cl <= '9':
            self._dll.key_up(cl.encode())
        elif cl in self._shift_keys:
            self._dll.key_up(self._shift_keys[cl].encode())

    def key_down(self, key_name):
        key = str(key_name).lower()
        # 优先查特殊键 VK 映射
        vk = self._vk_map.get(key, 0)
        if vk:
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        elif key in self._shift_keys:
            ctypes.windll.user32.keybd_event(0x10, 0, 0, 0)  # shift down
            self._key_char_down(key)
        else:
            self._key_char_down(key)

    def key_up(self, key_name):
        key = str(key_name).lower()
        vk = self._vk_map.get(key, 0)
        if vk:
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
        elif key in self._shift_keys:
            self._key_char_up(key)
            ctypes.windll.user32.keybd_event(0x10, 0, 2, 0)  # shift up
        else:
            self._key_char_up(key)

    def key_press(self, key_name, duration_ms=0):
        self.key_down(key_name)
        if duration_ms > 0:
            time.sleep(duration_ms / 1000.0)
        time.sleep(self._key_delay)
        self.key_up(key_name)


_lj_input = LJInputDriver()


def init_lj_driver():
    return _lj_input.init()


def shutdown_lj_driver():
    _lj_input.close()


# ============================================================
# 物理键鼠设备枚举（蓝牙 / 2.4G / USB 有线 / 笔记本自带）
# ============================================================
VID_MAP = {
    "3554": "VGN 蜻蜓 / 盛美瑞方案",
    "1A2C": "VGN / 中国产通用无线芯片",
    "DDHID": "DD官方驱动 (虚拟设备)",
    "046D": "罗技 (Logitech)",
    "1532": "雷蛇 (Razer)",
    "1B1C": "美商海盗船 (Corsair)",
    "2516": "酷冷至尊 (Cooler Master) / 迈从 (MCHOSE)",
    "04F2": "雷柏 (Rapoo)",
    "2A7A": "英菲克 (Inphic)",
    "320F": "狼蛛 (AULA)",
    "12C9": "新盟 (XINMENG) / 达优 (DAREU)",
    "22D4": "黑爵 (AJAZZ)",
    "0951": "金士顿 (Kingston/HyperX)",
    "1189": "红龙 (REDRAGON)",
    "342D": "迈从 (MCHOSE 专属ID)",
    "045E": "微软 (Microsoft)",
    "0B05": "华硕 (ASUS/ROG)",
    "03F0": "惠普 (HP)",
    "17EF": "联想 (Lenovo)",
    "103C": "戴尔 (DELL)",
    "0430": "富士通 (Fujitsu)",
    "093A": "双飞燕 (A4Tech)",
    "05AC": "苹果 (Apple)",
    "04B4": "赛普拉斯 (Cypress - 免驱机械键盘方案)",
    "054C": "索尼 (Sony PS4/PS5)",
    "2DC8": "八位堂 (8BitDo)",
}
# ============================================================
def enumerate_physical_devices():
    devices = []
    debug_log = []
    try:
        setupapi = ctypes.windll.setupapi

        DIGCF_PRESENT = 0x00000002
        SPDRP_FRIENDLYNAME = 0x0C
        SPDRP_DEVICEDESC = 0x00
        SPDRP_HARDWAREID = 0x01

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_ulong),
                ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        if ctypes.sizeof(ctypes.c_void_p) == 8:
            _ULONG_PTR = ctypes.c_ulonglong
        else:
            _ULONG_PTR = ctypes.c_ulong

        class SP_DEVINFO_DATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("ClassGuid", GUID),
                ("DevInst", ctypes.c_ulong),
                ("Reserved", _ULONG_PTR),
            ]

        GUID_LAYOUT = {
            '键盘': '{4d36e96b-e325-11ce-bfc1-08002be10318}',
            '鼠标': '{4d36e96f-e325-11ce-bfc1-08002be10318}',
        }

        for kind, guid_str in GUID_LAYOUT.items():
            clean = guid_str.strip('{}')
            p = clean.split('-')
            g = GUID()
            g.Data1 = int(p[0], 16)
            g.Data2 = int(p[1], 16)
            g.Data3 = int(p[2], 16)
            raw = bytes.fromhex(p[3] + p[4])
            g.Data4 = (ctypes.c_ubyte * 8)(*raw)

            setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
            hdi = setupapi.SetupDiGetClassDevsW(ctypes.byref(g), None, None, DIGCF_PRESENT)
            INVALID_HANDLE_VALUE = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1
            debug_log.append(f'{kind} guid={guid_str} hdi={hdi} INVALID_HV={INVALID_HANDLE_VALUE}')
            if hdi is None or hdi == 0 or hdi == INVALID_HANDLE_VALUE:
                debug_log.append(f'{kind}: hdi 无效，跳过')
                continue

            idx = 0
            hdi_ptr = ctypes.c_void_p(hdi)
            while True:
                dd = SP_DEVINFO_DATA()
                dd.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
                if not setupapi.SetupDiEnumDeviceInfo(hdi_ptr, idx, ctypes.byref(dd)):
                    break
                idx += 1

                name_buf = ctypes.create_unicode_buffer(128)
                ok_name = setupapi.SetupDiGetDeviceRegistryPropertyW(
                    hdi_ptr, ctypes.byref(dd), SPDRP_FRIENDLYNAME,
                    None, name_buf, ctypes.sizeof(name_buf), None)

                friendly = name_buf.value.strip() if ok_name and name_buf.value else ''

                desc_buf = ctypes.create_unicode_buffer(256)
                ok_desc = False
                device_desc = ''
                if not friendly:
                    ok_desc = setupapi.SetupDiGetDeviceRegistryPropertyW(
                        hdi_ptr, ctypes.byref(dd), SPDRP_DEVICEDESC,
                        None, desc_buf, ctypes.sizeof(desc_buf), None)
                    device_desc = desc_buf.value.strip() if ok_desc and desc_buf.value else ''

                hw_buf = ctypes.create_unicode_buffer(512)
                ok_hw = setupapi.SetupDiGetDeviceRegistryPropertyW(
                    hdi_ptr, ctypes.byref(dd), SPDRP_HARDWAREID,
                    None, hw_buf, ctypes.sizeof(hw_buf), None)

                hw_id = hw_buf.value.strip() if ok_hw and hw_buf.value else ''
                hw_id_str = hw_id.split('\x00')[0].strip() if hw_id else ''

                debug_log.append(f'  [{kind}] idx={idx} ok_name={ok_name} ok_hw={ok_hw} friendly={repr(friendly[:60] if friendly else "")} desc={repr(device_desc[:60] if device_desc else "")} hw={repr(hw_id_str[:60] if hw_id_str else "")}')

                if not friendly and not device_desc and not hw_id_str:
                    continue

                if 'ddhid' in hw_id_str.lower():
                    display_label = '🤖 [DD官方驱动] 虚拟键鼠设备'
                else:
                    vid_match = re.search(r'VID_([0-9A-Fa-f]{4})', hw_id_str)
                    vid_key = vid_match.group(1).upper() if vid_match else None
                    brand = VID_MAP.get(vid_key) if vid_key else None

                    vid_pid_match = re.search(r'VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}', hw_id_str)
                    tail = vid_pid_match.group(0) if vid_pid_match else (hw_id_str[-12:] if len(hw_id_str) > 12 else hw_id_str)

                    icon = '🖱️' if kind == '鼠标' else '⌨️'

                    if brand:
                        device_kind = '物理鼠标' if kind == '鼠标' else '物理键盘'
                        display_label = f"{icon} [{brand}] {device_kind} ({tail})"
                    else:
                        vid_display = f"VID_{vid_key}" if vid_key else "N/A"
                        display_label = f"🔌 [未知/免驱芯片] 输入设备 ({vid_display})"

                conn_type = '蓝牙' if ('bth' in hw_id_str.lower() or 'bluetooth' in friendly.lower() or 'bluetooth' in device_desc.lower()) else '有线/2.4G'

                devices.append({
                    'label': display_label,
                    'value': hw_id_str or display_label,
                    'kind': kind,
                    'conn_type': conn_type,
                })

            setupapi.SetupDiDestroyDeviceInfoList(hdi_ptr)

        debug_log.append(f'共枚举到 {len(devices)} 个设备')
        if not devices:
            devices.append({
                'label': '系统默认鼠标 (无物理键鼠可用)',
                'value': 'SYSTEM_DEFAULT_MOUSE',
                'kind': '鼠标',
                'conn_type': '默认',
            })

        return devices, debug_log

    except Exception as e:
        import traceback
        traceback.print_exc()
        emit_log('error', f'物理设备枚举失败: {e}')
        return [{
            'label': '系统默认鼠标 (枚举失败回退)',
            'value': 'SYSTEM_DEFAULT_MOUSE_FALLBACK',
            'kind': '鼠标',
            'conn_type': '默认',
        }], [f'异常: {e}']


# ============================================================
# DD 驱动自动内嵌释放与常驻
# ============================================================
# DD 驱动初始化：优先尝试 dd60300.dll（独立DLL无需内核服务）
# 其次尝试 2026 HID 驱动，最后回退到 dd202x.8 + dd63330.dll
# ============================================================
DD_SVC_NAME = 'ddhid63340'          # ddc.exe 安装的内核服务名（匹配 dd60300.dll）
_dd_dll_dir = None
DD_DEVICE_READY_TIMEOUT = 12.0
DD_DEVICE_POLL_INTERVAL = 0.5

def _get_driver_dir():
    if hasattr(sys, '_MEIPASS'):
        return sys._MEIPASS
    return os.path.abspath(".")


def _dd_temp_dir():
    global _dd_dll_dir
    if _dd_dll_dir is not None:
        return _dd_dll_dir
    _dd_dll_dir = os.path.join(os.environ.get('TEMP', os.path.abspath('.')), 'dd_driver')
    os.makedirs(_dd_dll_dir, exist_ok=True)
    return _dd_dll_dir


def _check_dd_service_installed(svc_name=None):
    name = svc_name or DD_SVC_NAME
    try:
        result = subprocess.run(
            ['sc', 'query', name],
            capture_output=True, text=True, timeout=5,
            encoding='gbk', errors='replace',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return result.returncode == 0
    except Exception:
        return False


def _get_dd_service_state(svc_name=None):
    name = svc_name or DD_SVC_NAME
    try:
        result = subprocess.run(
            ['sc', 'query', name],
            capture_output=True, text=True, timeout=5,
            encoding='gbk', errors='replace',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        output = result.stdout.lower() if result.stdout else ''
        if 'running' in output:
            return 'running'
        if 'stopped' in output:
            return 'stopped'
        if 'start_pending' in output:
            return 'starting'
        if 'stop_pending' in output:
            return 'stopping'
        return 'unknown'
    except Exception:
        return 'error'


def _stop_dd_service(svc_name=None):
    name = svc_name or DD_SVC_NAME
    try:
        result = subprocess.run(
            ['sc', 'stop', name],
            capture_output=True, text=True, timeout=10,
            encoding='gbk', errors='replace',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return result.returncode == 0
    except Exception:
        return False


def _wait_dd_service_running(svc_name=None, timeout=15.0):
    name = svc_name or DD_SVC_NAME
    start = time.time()
    while time.time() - start < timeout:
        state = _get_dd_service_state(name)
        if state == 'running':
            return True
        if state in ('stopped', 'error', 'unknown'):
            # 非运行终态，不再等待
            emit_log('info', f'[{name}] 服务状态: {state} (已终止)')
            return False
        emit_log('info', f'[{name}] 等待服务启动中: {state}')
        time.sleep(1.0)
    return False


def _copy_driver_files_to_temp(src_dir):
    """将驱动文件目录完整复制到可写临时目录，返回临时目录路径"""
    import shutil
    temp_dir = _dd_temp_dir()
    # 复制所有文件到临时目录
    if os.path.isdir(src_dir):
        for item in os.listdir(src_dir):
            s = os.path.join(src_dir, item)
            d = os.path.join(temp_dir, item)
            if os.path.isfile(s):
                try:
                    if not os.path.isfile(d) or os.path.getsize(d) != os.path.getsize(s):
                        shutil.copy2(s, d)
                except Exception:
                    pass
    return temp_dir


def _launch_ddc_and_wait(ddc_path, dd_files_dir, svc_name=None, wait_service=True):
    global _dd_process
    name = svc_name or DD_SVC_NAME
    if _dd_process is not None and _dd_process.poll() is None:
        try:
            _dd_process.terminate()
            _dd_process.wait(timeout=3)
        except Exception:
            pass

    # 将所有驱动文件复制到可写临时目录（解决 PyInstaller 打包后无法写入问题）
    work_dir = _copy_driver_files_to_temp(dd_files_dir)

    # 从临时目录运行 ddc.exe（该目录已有所有驱动文件）
    ddc_temp = os.path.join(work_dir, os.path.basename(ddc_path))
    if not os.path.isfile(ddc_temp):
        import shutil
        shutil.copy2(ddc_path, ddc_temp)

    _dd_process = subprocess.Popen(
        [ddc_temp],
        cwd=work_dir,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    emit_log('info', f'DDC.exe 已启动 (PID: {_dd_process.pid})')
    time.sleep(2.0)
    if wait_service and _check_dd_service_installed(name):
        return _wait_dd_service_running(name)
    return True


def _poll_dd_device_ready(svc_name=None, timeout=None):
    """轮询 DD 内核设备是否就绪
    服务 RUNNING 不代表驱动设备可访问
    需额外轮询确认内核设备路径存在
    """
    name = svc_name or DD_SVC_NAME
    timeout = timeout or DD_DEVICE_READY_TIMEOUT
    start = time.time()

    # DD 设备路径: \\.\ddhv0001 或其他 DD 控制设备
    # 具体路径取决于驱动版本
    device_paths = [
        rf"\.\ddhv0001",
        rf"\.\{name}",
        rf"\.\DDHELP",
        rf"\.\DD_HOOK",
    ]

    while time.time() - start < timeout:
        for dev_path in device_paths:
            try:
                h = ctypes.windll.kernel32.CreateFileA(
                    dev_path.encode(), 0x80000000, 0, None, 3, 0x80, None
                )
                invalid = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1
                if h and h != invalid:
                    ctypes.windll.kernel32.CloseHandle(h)
                    emit_log('info', f'[{name}] 设备 {dev_path} 已就绪 (用时 {time.time() - start:.1f}s)')
                    return True
            except Exception:
                pass
        time.sleep(DD_DEVICE_POLL_INTERVAL)

    emit_log('warn', f'[{name}] 等待 {timeout:.0f}s 设备仍未就绪，仍尝试加载 DLL')
    return False


def _load_dd_dll_quiet(dll_path):
    global _dd_dll
    if _dd_dll is not None:
        return True
    if not os.path.isfile(dll_path):
        emit_log('error', f'DD DLL 文件不存在: {dll_path}')
        return False

    # 尝试多种加载方式
    load_methods = [
        # 方式1: WinDLL (推荐)
        lambda p: ctypes.WinDLL(p),
        # 方式2: CDLL
        lambda p: ctypes.CDLL(p),
        # 方式3: windll.LoadLibrary
        lambda p: ctypes.windll.LoadLibrary(p),
    ]

    for idx, loader in enumerate(load_methods):
        try:
            _dd_dll = loader(dll_path)
            # 设置函数签名
            _dd_dll.DD_btn.argtypes = [ctypes.c_int]
            _dd_dll.DD_btn.restype  = ctypes.c_int
            _dd_dll.DD_mov.argtypes = [ctypes.c_int, ctypes.c_int]
            _dd_dll.DD_mov.restype  = ctypes.c_int
            _dd_dll.DD_movR.argtypes = [ctypes.c_int, ctypes.c_int]
            _dd_dll.DD_movR.restype  = ctypes.c_int
            _dd_dll.DD_key.argtypes = [ctypes.c_int, ctypes.c_int]
            _dd_dll.DD_key.restype  = ctypes.c_int
            # DD_btn(0) 初始化测试（注意：HID 版本可能返回 0 但功能正常）
            st = _dd_dll.DD_btn(0)
            if st == 1:
                if idx > 0:
                    emit_log('info', f'DD DLL 加载成功 (第 {idx + 1} 种方式)')
                return True
            if st != 1:
                emit_log('info', f'DD DLL 已加载但 DD_btn(0)={st} (非1, 可能为HID版本, 方式 {idx + 1})')
                # 不置 None — HID 版本 DD_btn(0) 返回 0 但实际功能正常
                return True
        except OSError as e:
            win_err = getattr(e, "winerror", "?")
            if idx == len(load_methods) - 1:
                emit_log('error', f'DD DLL 加载失败 (OS错误 {win_err}, 方式 {idx + 1}): {e}')
            _dd_dll = None
        except Exception as e:
            if idx == len(load_methods) - 1:
                emit_log('error', f'DD DLL 加载异常: {type(e).__name__}: {e}')
            _dd_dll = None

    return False


def _start_dd_service(svc_name):
    """通过 sc start 启动已安装的内核服务"""
    try:
        result = subprocess.run(
            ['sc', 'start', svc_name],
            capture_output=True, text=True, timeout=10,
            encoding='gbk', errors='replace',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode == 0 or 'already' in result.stdout.lower():
            return _wait_dd_service_running(svc_name)
        return False
    except Exception:
        return False


def _install_dd_service():
    """使用 ddc.exe或ddc_hid.exe安装DD HID内核服务，首次需重启"""
    driver_dir = _get_driver_dir()

    # 优先用 drv 子目录的官方文件
    ddc = os.path.join(driver_dir, 'dd_hid_files', 'drv', 'ddc.exe')
    if not os.path.isfile(ddc):
        ddc = os.path.join(driver_dir, 'dd_hid_files', 'ddc_hid.exe')
    if not os.path.isfile(ddc):
        ddc = os.path.join(driver_dir, 'dd_files', 'ddc.exe')

    if not os.path.isfile(ddc):
        emit_log('error', '[DD] 安装器未找到')
        return False

    work_dir = os.path.dirname(ddc)

    # 如果服务不存在, 用 ddc -i 安装 (需重启生效)
    if not _check_dd_service_installed(DD_SVC_NAME):
        emit_log('info', f'[DD] 首次安装 HID 驱动 {DD_SVC_NAME}...')
        try:
            subprocess.Popen([ddc, '-i'], cwd=work_dir,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            emit_log('warn', '[DD] 驱动已安装，重启后生效。请重启电脑然后重试。')
        except Exception as e:
            emit_log('error', f'[DD] ddc -i 失败: {e}')
        return False

    # 已安装但未运行
    if _get_dd_service_state(DD_SVC_NAME) != 'running':
        _start_dd_service(DD_SVC_NAME)
        time.sleep(1.0)
        if _get_dd_service_state(DD_SVC_NAME) != 'running':
            # 尝试 ddc 启动 (某些版本用 ddc 不带参数启动)
            _launch_ddc_and_wait(ddc, work_dir, DD_SVC_NAME, wait_service=False)
            _wait_dd_service_running(DD_SVC_NAME, timeout=10.0)

    return _get_dd_service_state(DD_SVC_NAME) == 'running'


def _init_dd_official_driver():
    """使用官方 ddhid.63340.dll (已验证可用, 需先 ddc -i 安装并重启)"""
    global _dd_dll

    driver_dir = _get_driver_dir()
    src_dll = os.path.join(driver_dir, 'dd_hid_files', 'ddhid.63340.dll')
    if not os.path.isfile(src_dll):
        emit_log('info', '[DD] ddhid.63340.dll 未找到')
        return False

    if not _install_dd_service():
        emit_log('error', '[DD] HID 驱动服务未就绪，请重启后重试')
        return False

    # 不需复制，直接从原始位置加载
    emit_log('info', '[DD] 加载官方 ddhid.63340.dll...')
    for retry in range(5):
        if retry > 0:
            time.sleep(1.5)
        if _load_dd_dll_quiet(src_dll):
            emit_log('success', '[DD] 官方驱动加载成功!')
            return True

    _dd_dll = None
    return False


def init_dd_driver():
    """DD 驱动初始化：官方 ddhid.63340.dll (需先 ddc -i 安装驱动并重启)"""
    global _dd_process, _dd_dll

    if _dd_dll is not None:
        return True

    with _dd_init_lock:
        if _dd_dll is not None:
            return True

        if not ctypes.windll.shell32.IsUserAnAdmin():
            emit_log('error', 'DD 驱动需要管理员权限，请以管理员身份运行')
            return False

        # 使用官方 ddhid.63340.dll (已验证可用)
        return _init_dd_official_driver()


def shutdown_dd_driver():
    """关闭 DD 驱动（含 HID 驱动）"""
    global _dd_process, _dd_dll
    try:
        if _dd_dll is not None:
            _dd_dll = None
            emit_log('info', 'DD 驱动 DLL 已释放')
    except Exception:
        pass
    # 停止 DD 内核服务
    for svc in [DD_SVC_NAME]:
        try:
            if _check_dd_service_installed(svc):
                _stop_dd_service(svc)
                emit_log('info', f'[{svc}] 驱动服务已停止')
        except Exception:
            pass
    try:
        if _dd_process is not None and _dd_process.poll() is None:
            _dd_process.terminate()
            _dd_process.wait(timeout=5)
            emit_log('info', 'DD 进程已终止')
    except Exception:
        try:
            if _dd_process is not None and _dd_process.poll() is None:
                _dd_process.kill()
        except Exception:
            pass
    _dd_process = None


# ============================================================
import threading as _threading_mod
# ============================================================
# InputDevice — 多模输入驱动（Win32反检测 / DD内核 / NC远控）
# ============================================================
class InputDevice:
    _MODE_MAP = {0: 'win32', 1: 'dd', 5: 'lj'}

    def __init__(self, mode=0):
        if isinstance(mode, int):
            self.mode = self._MODE_MAP.get(mode, 'win32')
        else:
            self.mode = mode

        if self.mode == 'dd':
            if not init_dd_driver():
                emit_log('warn', 'DD 驱动初始化失败，回退至普通模拟输入。')
                self.mode = 'win32'
        elif self.mode == 'lj':
            if not init_lj_driver():
                emit_log('warn', 'LJ 驱动初始化失败（需安装罗技 GHUB/LGS），回退至普通模拟输入。')
                self.mode = 'win32'

    def move_to(self, x, y):
        if self.mode == 'lj' and _lj_initialized:
            _lj_input.move_to(x, y)
        elif self.mode == 'dd' and _dd_dll is not None:
            _dd_dll.DD_mov(x, y)
        else:
            _inject_mouse_move(x, y)

    def click(self, x, y, button='left'):
        if self.mode == 'lj' and _lj_initialized:
            _lj_input.move_to(x, y)
            time.sleep(0.03)
            if button in ('left', 'double'):
                _lj_input.click_left()
                if button == 'double':
                    time.sleep(0.06)
                    _lj_input.click_left()
            elif button == 'right':
                _lj_input.click_right()
        elif self.mode == 'dd' and _dd_dll is not None:
            _dd_dll.DD_mov(x, y)
            time.sleep(0.03)
            if button == 'double':
                _dd_dll.DD_btn(DD_LEFT_DOWN)
                time.sleep(0.04)
                _dd_dll.DD_btn(DD_LEFT_UP)
                time.sleep(0.06)
                _dd_dll.DD_btn(DD_LEFT_DOWN)
                time.sleep(0.04)
                _dd_dll.DD_btn(DD_LEFT_UP)
            elif button == 'right':
                _dd_dll.DD_btn(DD_RIGHT_DOWN)
                time.sleep(0.04)
                _dd_dll.DD_btn(DD_RIGHT_UP)
            else:
                _dd_dll.DD_btn(DD_LEFT_DOWN)
                time.sleep(0.04)
                _dd_dll.DD_btn(DD_LEFT_UP)

        else:
            self.move_to(x, y)
            time.sleep(0.02)
            if button == 'double':
                _inject_mouse_btn(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
                time.sleep(0.05)
                _inject_mouse_btn(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
            elif button == 'right':
                _inject_mouse_btn(MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
            else:
                _inject_mouse_btn(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)

    def press_key(self, key_name, duration_ms, hold=False):
        vk_code = get_vk_code(key_name)
        if self.mode == 'lj' and _lj_initialized:
            _lj_input.key_press(key_name, duration_ms)
            if hold:
                time.sleep(0.03)
        elif self.mode == 'dd' and _dd_dll is not None:
            dd_code = get_dd_code(key_name)
            if dd_code == 300:
                emit_log('warn', f'[DD] 未知按键 "{key_name}"，无 DD 扫描码，跳过')
                return
            r1 = _dd_dll.DD_key(dd_code, DD_KEY_DOWN)
            emit_log('info', f'[DD] DOWN key="{key_name}" scanCode={dd_code} result={r1}')
            time.sleep(max(0.03, duration_ms / 1000.0))
            if not hold:
                r2 = _dd_dll.DD_key(dd_code, DD_KEY_UP)
                emit_log('info', f'[DD] UP   key="{key_name}" scanCode={dd_code} result={r2}')
            time.sleep(0.02)
        else:
            _inject_key_press(vk_code, hold=hold)

    def sleep(self, ms):
        time.sleep(ms / 1000.0)


# ============================================================
# 图像识别（OpenCV 模板匹配）
# ============================================================
def find_image_from_b64(b64_string, confidence=0.8, region=None):
    """模板匹配 — 多模板( | 分隔) + 多尺度 + 边缘 + 轮廓匹配 + 稳定确认"""
    try:
        import cv2
        import numpy as np
        from PIL import ImageGrab
    except ImportError:
        emit_log('error', '缺少图像识别依赖，请运行: pip install opencv-python numpy pillow')
        return None

    # 模块级缓存：模板轮廓（避免重复二值化+findContours）
    if not hasattr(find_image_from_b64, '_contour_cache'):
        find_image_from_b64._contour_cache = {}  # base64_prefix -> contour

    def _get_template_contour(tmpl_color):
        """从模板提取最大轮廓，缓存"""
        import hashlib
        # 用像素哈希做缓存 key
        h = hashlib.md5(tmpl_color.tobytes()).hexdigest()[:16]
        if h in find_image_from_b64._contour_cache:
            return find_image_from_b64._contour_cache[h]
        gray = cv2.cvtColor(tmpl_color, cv2.COLOR_BGR2GRAY)
        _, mask = cv2.threshold(gray, 127, 255, cv2.THRESH_BINARY)
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if cnts:
            # 取面积最大的轮廓
            best = max(cnts, key=cv2.contourArea)
            find_image_from_b64._contour_cache[h] = best
            return best
        return None

    def _match_one(screen_gray, tmpl_gray, tmpl_color, conf):
        """对单个模板尝试多种策略：形状优先 → 边缘 → 灰度(严格)"""
        th, tw = tmpl_gray.shape[:2]
        sh, sw = screen_gray.shape[:2]
        if th > sh or tw > sw:
            return None

        # 策略1: 轮廓形状匹配 (matchShapes) — 形状筛选 + 颜色验证
        tpl_contour = _get_template_contour(tmpl_color)
        tpl_area = cv2.contourArea(tpl_contour) if tpl_contour is not None else 0
        tmpl_var = float(cv2.meanStdDev(tmpl_gray)[1][0][0])
        # 低方差模板（均匀色块）的轮廓只是图片外框，跳过独立轮廓匹配
        contour_candidates = []
        if tpl_contour is not None and tmpl_var > 30:
            edge_screen2 = cv2.Canny(screen_gray, 50, 150)
            screen_cnts, _ = cv2.findContours(edge_screen2, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for sc in screen_cnts:
                area = cv2.contourArea(sc)
                if area < 20 or (area < tpl_area * 0.2 or area > tpl_area * 5):
                    continue
                score = cv2.matchShapes(sc, tpl_contour, cv2.CONTOURS_MATCH_I1, 0)
                if score < 0.05:
                    M = cv2.moments(sc)
                    if M["m00"] > 0:
                        contour_candidates.append((int(M["m10"] / M["m00"]), int(M["m01"] / M["m00"]), score))

        # 验证轮廓候选点：局部灰度相关必须 >= conf - 0.1
        for cx, cy, score in sorted(contour_candidates, key=lambda x: x[2]):
            x1 = max(0, cx - tw // 2)
            y1 = max(0, cy - th // 2)
            x2 = min(sw, x1 + tw)
            y2 = min(sh, y1 + th)
            if x2 - x1 < 8 or y2 - y1 < 8:
                continue
            patch = screen_gray[y1:y2, x1:x2]
            tmpl_patch = tmpl_gray[0:y2-y1, 0:x2-x1]
            corr = cv2.matchTemplate(patch, tmpl_patch, cv2.TM_CCOEFF_NORMED)[0][0]
            if corr >= conf - 0.15:
                return (cx, cy)

        # 策略2: Canny 边缘匹配（抗光照/背景，形状优先）
        best_edge_val = -1
        best_edge_loc = None
        best_edge_size = (tw, th)
        edge_tmpl = cv2.Canny(tmpl_gray, 50, 200)
        edge_screen = cv2.Canny(screen_gray, 50, 200)
        if np.count_nonzero(edge_tmpl) > 40:
            for scale in [0.9, 1.0, 1.1]:
                nw, nh = int(tw * scale), int(th * scale)
                if nw < 8 or nh < 8 or nw > sw or nh > sh:
                    continue
                scaled = cv2.resize(edge_tmpl, (nw, nh))
                result = cv2.matchTemplate(edge_screen, scaled, cv2.TM_CCOEFF_NORMED)
                _, mx, _, loc = cv2.minMaxLoc(result)
                if mx > best_edge_val:
                    best_edge_val = mx
                    best_edge_loc = loc
                    best_edge_size = (nw, nh)
        if best_edge_val >= conf + 0.05 and best_edge_loc is not None:
            return (best_edge_loc[0] + best_edge_size[0] // 2, best_edge_loc[1] + best_edge_size[1] // 2)

        # 策略3: 灰度模板匹配（严格阈值，仅作最后回退）
        best_gray_val = -1
        best_gray_loc = None
        best_gray_size = (tw, th)
        for scale in [0.85, 0.90, 0.95, 1.0, 1.05, 1.10, 1.15]:
            nw, nh = int(tw * scale), int(th * scale)
            if nw < 8 or nh < 8 or nw > sw or nh > sh:
                continue
            scaled = cv2.resize(tmpl_gray, (nw, nh))
            result = cv2.matchTemplate(screen_gray, scaled, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(result)
            if mx > best_gray_val:
                best_gray_val = mx
                best_gray_loc = loc
                best_gray_size = (nw, nh)
        if best_gray_val >= conf + 0.1 and best_gray_loc is not None:
            return (best_gray_loc[0] + best_gray_size[0] // 2, best_gray_loc[1] + best_gray_size[1] // 2)
        return None

    def _grab_screen():
        if region:
            img = ImageGrab.grab(bbox=region)
        else:
            img = ImageGrab.grab()
        np_img = np.array(img)
        img.close()
        bgr = cv2.cvtColor(np_img, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        del np_img, bgr
        return gray

    try:
        screen_gray = _grab_screen()

        templates = b64_string.split('|')
        for idx, tmpl in enumerate(templates):
            tmpl = tmpl.strip()
            if not tmpl:
                continue
            if tmpl.startswith("data:image"):
                tmpl = tmpl.split(",")[1]

            img_data = base64.b64decode(tmpl)
            nparr = np.frombuffer(img_data, np.uint8)
            tmpl_color = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            if tmpl_color is None:
                if idx == len(templates) - 1:
                    emit_log('error', '无法解码截图数据')
                    return None
                continue

            tmpl_gray = cv2.cvtColor(tmpl_color, cv2.COLOR_BGR2GRAY)
            result = _match_one(screen_gray, tmpl_gray, tmpl_color, confidence)
            if result is not None:
                # 稳定确认：二次截图验证
                time.sleep(0.15)
                confirm_gray = _grab_screen()
                confirm_result = _match_one(confirm_gray, tmpl_gray, tmpl_color, confidence)
                if confirm_result is not None:
                    # 两次匹配位置偏差不超过50px
                    dx = abs(result[0] - confirm_result[0])
                    dy = abs(result[1] - confirm_result[1])
                    if dx < 50 and dy < 50:
                        final = ((result[0] + confirm_result[0]) // 2, (result[1] + confirm_result[1]) // 2)
                        th2, tw2 = tmpl_gray.shape[:2]
                        _save_match_screenshot(region, final, tw2, th2)
                        return final
                    th2, tw2 = tmpl_gray.shape[:2]
                    _save_match_screenshot(region, result, tw2, th2)
                    return result
        return None
    except Exception as e:
        emit_log('error', f'图像识别失败: {e}')
        return None


# ============================================================
# 推送服务（PushPlus / Server酱 二选一）
# ============================================================
def pushplus_send(token, title, content):
    """发送 PushPlus 消息，返回 (success, message)"""
    if not token:
        return False, "Token 未配置"
    try:
        resp = requests.post(
            'http://www.pushplus.plus/send',
            json={
                "token": token,
                "title": title or "AutoClicker 通知",
                "content": content,
                "template": "html",
            },
            timeout=10,
        )
        data = resp.json()
        if data.get('code') == 200:
            return True, "推送成功"
        else:
            return False, data.get('msg', '未知错误')
    except Exception as e:
        return False, str(e)


def serverchan_send(sendkey, title, content):
    """发送 Server酱 消息，返回 (success, message)"""
    if not sendkey:
        return False, "SendKey 未配置"
    try:
        resp = requests.post(
            f'https://sctapi.ftqq.com/{sendkey}.send',
            data={"title": title or "AutoClicker 通知", "desp": content},
            timeout=10,
        )
        data = resp.json()
        if data.get('code') == 0:
            return True, "推送成功"
        else:
            return False, data.get('message', '未知错误')
    except Exception as e:
        return False, str(e)


def _do_push(token, title, content, screenshot_path=None):
    """统一推送入口：检测 token 类型自动选择 PushPlus 或 Server酱"""
    if not token:
        return False, "未配置推送"
    # 如果有截图且启用了截图推送，上传图片并附加到内容中
    if screenshot_path and _pp_screenshot_enabled:
        img_url = _upload_to_img_host(screenshot_path)
        if img_url:
            content = f'{content}<br><img src="{img_url}" style="max-width:100%;margin-top:10px;">'
    if token.upper().startswith('SCT'):
        return serverchan_send(token, title, content)
    return pushplus_send(token, title, content)


# ── 远行商人推送调度 ──
ROCOM_API_URL = 'https://wegame.shallow.ink/api/v1/games/rocom/merchant/info'
ROCOM_API_KEY = 'sk-ff14f964051a5c966564e29b5bd3a768'
_roco_enabled = False
_roco_token = ''
_pp_screenshot_enabled = False
_roco_thread = None
_roco_last_push = {}  # date_str -> set of hour-minute tuples already pushed

def _roco_fetch_and_push(token):
    """拉取远行商人数据并推送，失败返回 False"""
    ok, data = fetch_api_data(ROCOM_API_URL, ROCOM_API_KEY, timeout=15)
    if not ok:
        return False
    # 有的 API 返回 {"code":0, "data":{...}} 包裹，解一层
    if isinstance(data, dict) and 'data' in data and isinstance(data['data'], dict):
        inner = data['data']
        if 'merchantActivities' in inner or 'random_goods' in inner:
            data = inner
    # 日志：API 返回结构
    if isinstance(data, dict):
        acts = data.get('merchantActivities', [])
        emit_log('info', f'[远行商人] merchantActivities: {len(acts)} 个活动')
        if acts:
            a = acts[0]
            emit_log('info', f'[远行商人]   get_props: {len(a.get("get_props",[]))} 件')
            emit_log('info', f'[远行商人]   get_pets: {len(a.get("get_pets",[]))} 件')
            emit_log('info', f'[远行商人]   get_extra_props: {len(a.get("get_extra_props",[]))} 件')
        rgs = data.get('random_goods', [])
        emit_log('info', f'[远行商人] random_goods: {len(rgs)} 件')
    processed = process_merchant_data(data)
    if processed['count'] == 0:
        emit_log('info', '[远行商人] 当前暂无商品，跳过推送')
        return True
    title, content = build_monitor_message(processed)
    if not title:
        return True
    ok_p, msg_p = _do_push(token, title, content)
    if ok_p:
        emit_log('success', f'[远行商人] 推送成功: {msg_p} ({processed["count"]}件商品)')
    else:
        emit_log('error', f'[远行商人] 推送失败: {msg_p}')
    return ok_p


def _roco_scheduler():
    """后台线程：在 08:05, 12:05, 16:05, 20:05 触发推送"""
    global _roco_enabled, _roco_token, _roco_last_push
    emit_log('info', '[远行商人] 调度器已启动 (每日 08:05 12:05 16:05 20:05)')

    push_hours = [(8, 5), (12, 5), (16, 5), (20, 5)]

    while _roco_enabled:
        try:
            now = time.localtime()
            today = time.strftime('%Y%m%d', now)

            # 检查每个推送时间点
            for h, m in push_hours:
                slot_key = f'{h:02d}:{m:02d}'
                already_pushed = _roco_last_push.get(today, set())

                if slot_key not in already_pushed and now.tm_hour == h and now.tm_min >= m:
                    # 到了推送时间
                    emit_log('info', f'[远行商人] 到达推送时间 {slot_key}，开始推送...')
                    _roco_last_push.setdefault(today, set()).add(slot_key)

                    # 重试直到成功（间隔5分钟）
                    retry_count = 0
                    while _roco_enabled:
                        token = _roco_token
                        if not token:
                            emit_log('warn', '[远行商人] 未配置 PushPlus Token，跳过')
                            break
                        if _roco_fetch_and_push(token):
                            break
                        retry_count += 1
                        emit_log('warn', f'[远行商人] 推送失败，5分钟后重试 (第{retry_count}次)...')
                        # 等待5分钟，但检查是否被关闭
                        for _ in range(300):
                            if not _roco_enabled:
                                break
                            time.sleep(1)
                    else:
                        break  # _roco_enabled 被关了

            # 清理旧日期缓存
            for old_date in list(_roco_last_push.keys()):
                if old_date != today:
                    del _roco_last_push[old_date]

            time.sleep(30)  # 每30秒检查一次
        except Exception as e:
            emit_log('error', f'[远行商人] 调度异常: {e}')
            time.sleep(60)


def start_roco_scheduler(token):
    """启动远行商人推送调度"""
    global _roco_enabled, _roco_token, _roco_thread
    _roco_token = token
    if _roco_enabled:
        return
    _roco_enabled = True
    _roco_thread = threading.Thread(target=_roco_scheduler, daemon=True, name='roco-scheduler')
    _roco_thread.start()


def stop_roco_scheduler():
    """停止远行商人推送调度"""
    global _roco_enabled, _roco_thread
    _roco_enabled = False
    _roco_thread = None


def verify_roco_api():
    """启动时验证 API Key 是否可用"""
    ok, data = fetch_api_data(ROCOM_API_URL, ROCOM_API_KEY, timeout=10)
    if ok:
        emit_log('success', '[远行商人] API Key 验证成功')
    else:
        emit_log('error', f'[远行商人] API Key 验证失败: {data}')


def fetch_api_data(url, api_key='', timeout=30):
    """从 API 获取数据，返回 (success, data_or_error)"""
    try:
        headers = {}
        if api_key:
            headers['X-API-Key'] = api_key
        resp = requests.get(url, headers=headers, timeout=timeout)
        if resp.status_code >= 400:
            return False, f'HTTP {resp.status_code}'
        payload = resp.json()
        if isinstance(payload, dict) and 'code' in payload and payload['code'] != 0:
            return False, payload.get('message', f'API code={payload["code"]}')
        return True, payload
    except Exception as e:
        return False, str(e)


def process_merchant_data(data):
    """处理远行商人/通用商品数据，返回所有商品列表"""
    if not isinstance(data, dict):
        return {'title': '游戏数据', 'subtitle': '', 'count': 0, 'products': []}

    activities = data.get('merchantActivities', [])
    activity = activities[0] if activities else {}
    props = activity.get('get_props', [])
    pets = activity.get('get_pets', [])
    extra_props = activity.get('get_extra_props', [])
    trade_items = props + pets + extra_props

    # 随机商品 (random_goods)
    random_goods = data.get('random_goods', [])

    products = []
    seen = set()
    all_trade_names = set()  # 全部交易商品名（含过期，用于排除随机商品）

    def add_product(name, time_label):
        if name and name not in seen:
            seen.add(name)
            products.append({'name': name, 'time': time_label})

    # 解析交易商品（仅保留当前时段活跃商品）
    now_ts = time.time()
    for item in trade_items:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name', '')).strip()
        if name:
            all_trade_names.add(name)
        if not name:
            continue
        start = item.get('start_time')
        end = item.get('end_time')
        # 仅保留当前时段活跃的商品 (start <= now < end)
        keep = True
        if start:
            try:
                s_ts = int(start) / 1000 if isinstance(start, str) else int(start) / 1000
                if now_ts < s_ts:
                    keep = False  # 还没到开始时间
            except Exception:
                pass
        if end and keep:
            try:
                e_ts = int(end) / 1000 if isinstance(end, str) else int(end) / 1000
                if now_ts >= e_ts:
                    keep = False  # 已过期
            except Exception:
                pass
        if not keep:
            continue
        time_label = '全天供应'
        if start and end:
            try:
                from datetime import datetime, timezone, timedelta
                tz = timezone(timedelta(hours=8))
                s_str = datetime.fromtimestamp(s_ts, tz=tz).strftime('%H:%M')
                e_str = datetime.fromtimestamp(e_ts, tz=tz).strftime('%H:%M')
                time_label = f'{s_str} - {e_str}'
            except Exception:
                time_label = '限时'
        add_product(name, time_label)

    # 解析随机商品 — 排除已在交易商品中出现过的（包括已过期时段）
    for item in random_goods:
        if not isinstance(item, dict):
            continue
        name = str(item.get('goods_name', '')).strip()
        if not name or name in all_trade_names:
            continue
        add_product(name, '随机刷新')

    if products:
        emit_log('info', f'[远行商人] 解析到 {len(products)} 件商品: {", ".join(p["name"] for p in products[:10])}')
    else:
        emit_log('warn', '[远行商人] 未解析到任何商品')
    return {
        'title': activity.get('name', '游戏数据'),
        'subtitle': activity.get('start_date', '实时监控'),
        'count': len(products),
        'products': products
    }


def build_monitor_message(processed):
    """构建推送消息"""
    if processed['count'] == 0:
        return None, '当前暂无商品'

    lines = [processed['title'], processed['subtitle'], '',
             f'活跃商品: {processed["count"]} 件', '']
    for i, p in enumerate(processed['products'], 1):
        lines.append(f'{i}. {p["name"]}  ({p["time"]})')

    title = f'{processed["title"]} - {processed["count"]}件商品'
    content = '\n'.join(lines)
    return title, content


# ============================================================
# 流程执行引擎
# ============================================================
def execute_workflow(workflow_data, device_mode=0, bionic_level=0,
                     pp_token='', pp_title=''):
    """
    主执行入口 — 在独立线程中运行。
    workflow_data: dict { steps: [...], settings: {...} }
    """
    global ALL_THREADS, STOP_EVENT

    STOP_EVENT.clear()
    ALL_THREADS = []

    steps = workflow_data.get('steps', [])
    settings = workflow_data.get('settings', {})

    emit_log('info', f'📋 工作流包含 {len(steps)} 个步骤')

    if not steps:
        emit_log('info', '⚠️ 工作流为空，无需执行。')
        if _api_instance:
            _api_instance._on_engine_done()
        return

    device = InputDevice(mode=device_mode)

    # 分离普通步骤与隔离组件
    normal_steps = [s for s in steps if s.get('type') != 'parallel_group']
    parallel_groups = [s for s in steps if s.get('type') == 'parallel_group']

    # 构建 ID -> index 映射（用于 goto 跳转）
    def build_index_map(step_list):
        return {str(s.get('id', '')): idx for idx, s in enumerate(step_list)}

    # --------------------------------------------------------
    # 单步执行器
    # --------------------------------------------------------
    def process_step(step, thread_prefix, step_list, step_index_map):
        """执行单个步骤，返回下一个索引或 None（停止）"""
        if STOP_EVENT.is_set():
            return None

        s_type = step.get('type')
        s_label = step.get('label', s_type)
        s_params = step.get('params', {})

        bionic_wait_offset = 0

        if bionic_level > 0:
            intensity = bionic_level
            if s_type == 'click':
                x = s_params.get('x', 0)
                y = s_params.get('y', 0)
                s_params = dict(s_params)
                s_params['x'] = x + int((random.random() - 0.5) * intensity * 25)
                s_params['y'] = y + int((random.random() - 0.5) * intensity * 25)
                emit_log('info', f'{thread_prefix} 🧬 仿生偏移 → ({s_params["x"]}, {s_params["y"]})')
            elif s_type == 'keypress':
                duration = s_params.get('duration', 100)
                s_params = dict(s_params)
                s_params['duration'] = max(10, int(duration * (1 + (random.random() - 0.5) * 0.25 * intensity)))
                emit_log('info', f'{thread_prefix} 🧬 仿生按键时长: {s_params["duration"]}ms')
            elif s_type == 'delay':
                delay_val = s_params.get('value', s_params.get('ms', 1000))
                delay_unit = s_params.get('unit', 'ms')
                if delay_unit == 'hr':
                    delay_ms = delay_val * 3600000
                elif delay_unit == 'min':
                    delay_ms = delay_val * 60000
                elif delay_unit == 's':
                    delay_ms = delay_val * 1000
                else:
                    delay_ms = delay_val
                s_params = dict(s_params)
                jitter_factor = 1 + (random.random() - 0.5) * 0.3 * intensity
                s_params['value'] = max(10, int(delay_ms * jitter_factor))
                s_params['unit'] = 'ms'
                s_params['ms'] = s_params['value']
                emit_log('info', f'{thread_prefix} 🧬 仿生延迟抖动: {s_params["value"]}ms')
            bionic_wait_offset = (random.random() - 0.5) * intensity * 500

        emit_log('info', f'{thread_prefix} ▶️ 执行: {s_label}')

        try:
            if s_type == 'click':
                x = int(s_params.get('x', 0))
                y = int(s_params.get('y', 0))
                btn = s_params.get('button', 'left')

                if bionic_level > 0:
                    class POINT(ctypes.Structure):
                        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
                    pt = POINT()
                    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                    cur_x, cur_y = pt.x, pt.y
                    steps = 6 + bionic_level * 4
                    for i in range(1, steps + 1):
                        if STOP_EVENT.is_set():
                            break
                        t = i / steps
                        eased = 1 - (1 - t) ** 3
                        jx = int((random.random() - 0.5) * 4 * bionic_level)
                        jy = int((random.random() - 0.5) * 4 * bionic_level)
                        mid_x = int(cur_x + (x - cur_x) * eased) + jx
                        mid_y = int(cur_y + (y - cur_y) * eased) + jy
                        device.move_to(mid_x, mid_y)
                        STOP_EVENT.wait(0.003 + random.random() * 0.003 * bionic_level)
                    if STOP_EVENT.is_set():
                        emit_log('info', f'{thread_prefix} ⏹️ 仿生移动中断 — 停止信号')
                        return None
                    STOP_EVENT.wait(0.01 + random.random() * 0.04 * bionic_level)

                if STOP_EVENT.is_set():
                    emit_log('info', f'{thread_prefix} ⏹️ 点击前收到停止信号')
                    return None
                # 随机延迟
                rand_min = int(s_params.get('randMin', 0))
                rand_max = int(s_params.get('randMax', 0))
                if rand_min > 0 or rand_max > 0:
                    rand_ms = random.uniform(min(rand_min, rand_max), max(rand_min, rand_max))
                    if rand_ms > 0 and not STOP_EVENT.is_set():
                        STOP_EVENT.wait(max(0, rand_ms) / 1000.0)
                device.click(x, y, btn)
                wait_ms = max(0, min(500 + bionic_wait_offset, 2000))
                if wait_ms > 0 and not STOP_EVENT.is_set():
                    STOP_EVENT.wait(wait_ms / 1000.0)
                emit_log('success', f'{thread_prefix} ✅ 点击完成 ({x}, {y})')

            elif s_type == 'keypress':
                key = s_params.get('key', 'Enter')
                duration = int(s_params.get('duration', 100))
                hold = bool(s_params.get('hold', False))
                # 随机延迟
                rand_min = int(s_params.get('randMin', 0))
                rand_max = int(s_params.get('randMax', 0))
                if rand_min > 0 or rand_max > 0:
                    rand_ms = random.uniform(min(rand_min, rand_max), max(rand_min, rand_max))
                    if rand_ms > 0 and not STOP_EVENT.is_set():
                        STOP_EVENT.wait(max(0, rand_ms) / 1000.0)
                device.press_key(key, duration, hold=hold)
                emit_log('success', f'{thread_prefix} ✅ 按键完成: {key}' + (' (保持按下)' if hold else ''))

            elif s_type == 'focus_switch':
                hwnd_hex = s_params.get('hwnd', '')
                if not hwnd_hex:
                    emit_log('error', f'{thread_prefix} ❌ 切换焦点需要目标窗口句柄')
                    return None
                try:
                    hwnd = int(hwnd_hex, 16)
                    # 验证窗口有效性
                    if not ctypes.windll.user32.IsWindow(hwnd):
                        emit_log('error', f'{thread_prefix} ❌ 目标窗口已不存在 (0x{hwnd:X})')
                        return None
                    # 如果窗口最小化，先恢复
                    if ctypes.windll.user32.IsIconic(hwnd):
                        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        time.sleep(0.15)
                    # 模拟 Alt 键获取前台激活权限
                    ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)  # Alt down
                    ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)  # Alt up
                    # 多步强制前置
                    ctypes.windll.user32.BringWindowToTop(hwnd)
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
                    ctypes.windll.user32.SetActiveWindow(hwnd)
                    time.sleep(0.15)
                    # 验证是否真的切换成功
                    fg = ctypes.windll.user32.GetForegroundWindow()
                    if fg != hwnd:
                        # 再试一次，附加线程
                        fg_thread = ctypes.windll.user32.GetWindowThreadProcessId(fg, None)
                        our_thread = ctypes.windll.kernel32.GetCurrentThreadId()
                        ctypes.windll.user32.AttachThreadInput(our_thread, fg_thread, 1)
                        ctypes.windll.user32.BringWindowToTop(hwnd)
                        ctypes.windll.user32.SetForegroundWindow(hwnd)
                        ctypes.windll.user32.AttachThreadInput(our_thread, fg_thread, 0)
                        time.sleep(0.1)
                        fg = ctypes.windll.user32.GetForegroundWindow()
                    buf = ctypes.create_unicode_buffer(256)
                    ctypes.windll.user32.GetWindowTextW(hwnd, buf, 256)
                    if fg == hwnd:
                        emit_log('success', f'{thread_prefix} 🔄 切换焦点 → {buf.value} (0x{hwnd:X})')
                    else:
                        fg_buf = ctypes.create_unicode_buffer(256)
                        ctypes.windll.user32.GetWindowTextW(fg, fg_buf, 256)
                        emit_log('warn', f'{thread_prefix} ⚠️ 切换焦点未生效 → 目标: {buf.value}, 当前前台: {fg_buf.value}')
                except Exception as e:
                    emit_log('error', f'{thread_prefix} ❌ 切换焦点失败: {e}')
                    return None

            elif s_type == 'delay':
                value = s_params.get('value', s_params.get('ms', 1000))
                unit = s_params.get('unit', 'ms')
                rand_min = int(s_params.get('randMin', 0))
                rand_max = int(s_params.get('randMax', 0))
                if rand_min > 0 or rand_max > 0:
                    value = random.uniform(min(rand_min, rand_max), max(rand_min, rand_max))
                if unit == 'hr':
                    delay_ms = int(value * 3600000)
                elif unit == 'min':
                    delay_ms = int(value * 60000)
                elif unit == 's':
                    delay_ms = int(value * 1000)
                else:
                    delay_ms = int(value)
                delay_ms = max(0, delay_ms)
                # 分段延时，便于响应停止信号
                chunk = 200
                elapsed = 0
                while elapsed < delay_ms and not STOP_EVENT.is_set():
                    time.sleep(min(chunk, delay_ms - elapsed) / 1000.0)
                    elapsed += chunk
                emit_log('success', f'{thread_prefix} ✅ 延时完成: {delay_ms}ms')

            elif s_type == 'image_recognition':
                mode = s_params.get('mode', 'target')
                conf = float(s_params.get('confidence', 0.8))
                true_goto = s_params.get('trueGoto')
                false_goto = s_params.get('falseGoto')
                loop_count = int(s_params.get('loop_count', 0))  # 0=无限, N=最多N次

                # 区域识别: region = "x1,y1,x2,y2" 或空(全屏)
                region_str = s_params.get('region', '')
                region = None
                if region_str:
                    parts = region_str.split(',')
                    if len(parts) == 4:
                        region = tuple(int(p) for p in parts)

                # ── 模式1: 检测图像变化 ──
                if mode == 'change':
                    try:
                        import numpy as np
                        from PIL import ImageGrab
                    except ImportError:
                        emit_log('error', f'{thread_prefix} ❌ 缺少图像识别依赖')
                        return None

                    if region:
                        baseline = ImageGrab.grab(bbox=region)
                    else:
                        baseline = ImageGrab.grab()
                    baseline_np = np.array(baseline)
                    baseline.close()
                    changed = False
                    max_checks = 120  # 最多等待60秒
                    for check in range(max_checks):
                        if STOP_EVENT.is_set():
                            emit_log('info', f'{thread_prefix} ⏹️ 变化检测中断')
                            del baseline_np
                            return None
                        time.sleep(0.5)
                        if region:
                            current = ImageGrab.grab(bbox=region)
                        else:
                            current = ImageGrab.grab()
                        current_np = np.array(current)
                        current.close()

                        # 计算像素差异比例
                        diff = np.abs(baseline_np.astype(np.int16) - current_np.astype(np.int16))
                        changed_pixels = int(np.sum(np.max(diff, axis=2) > 30))
                        del diff, current_np  # 每轮释放
                        total_pixels = baseline_np.shape[0] * baseline_np.shape[1]
                        if total_pixels == 0:
                            emit_log('warn', f'{thread_prefix} ⚠️ 截图区域为空，跳过变化检测')
                            return None
                        ratio = changed_pixels / total_pixels
                        change_rate = float(s_params.get('changeRate', 0.01))

                        if ratio >= change_rate:
                            changed = True
                            emit_log('success', f'{thread_prefix} ✅ 检测到变化! (变化率: {ratio:.1%}, 第{check+1}次检测)')
                            break

                    if changed:
                        if true_goto == 'stop':
                            emit_log('info', f'{thread_prefix} 🛑 流程终止 (检测到变化)')
                            STOP_EVENT.set()
                            return None
                        elif true_goto == 'pause_push':
                            emit_log('info', f'{thread_prefix} ⏸️ 流程暂停并推送 (检测到变化)')
                            if pp_token:
                                _do_push(pp_token, pp_title, '【检测到变化】流程已暂停')
                            STOP_EVENT.set()
                            return None
                        elif true_goto and str(true_goto) in step_index_map:
                            emit_log('info', f'{thread_prefix} 🔀 跳转 → #{str(true_goto)[:4]}')
                            return step_index_map[str(true_goto)]
                    else:
                        if false_goto == 'stop':
                            STOP_EVENT.set()
                            return None
                        elif false_goto == 'pause_push':
                            if pp_token:
                                _do_push(pp_token, pp_title, '【变化超时】流程已暂停')
                            STOP_EVENT.set()
                            return None
                        elif false_goto and str(false_goto) in step_index_map:
                            return step_index_map[str(false_goto)]
                    del baseline_np
                    gc.collect()
                    return None  # 继续下一步

                # ── 模式2: 模板匹配 (target) ──
                # 支持1-3张图片：用 | 拼接
                b64_parts = [s_params.get('imageBase64', '')]
                for k in ['imageBase64_2', 'imageBase64_3']:
                    v = s_params.get(k, '')
                    if v:
                        b64_parts.append(v)
                b64 = '|'.join(b64_parts)
                if not b64_parts[0]:
                    # 未提供截图 → 按失败处理，不刷日志
                    if false_goto == 'stop':
                        emit_log('info', f'{thread_prefix} 🛑 流程终止 (匹配失败)')
                        STOP_EVENT.set()
                        return None
                    elif false_goto == 'pause_push':
                        emit_log('info', f'{thread_prefix} ⏸️ 流程暂停并推送 (匹配失败)')
                        if pp_token:
                            _do_push(pp_token, pp_title, f'【匹配失败】流程已暂停')
                        STOP_EVENT.set()
                        return None
                    elif false_goto and str(false_goto) in step_index_map:
                        emit_log('info', f'{thread_prefix} 🔀 跳转 → #{str(false_goto)[:4]}')
                        return step_index_map[str(false_goto)]
                else:
                    # 模板匹配循环: loop_count=0 无限重试, >0 最多N次
                    attempt = 0
                    while not STOP_EVENT.is_set():
                        attempt += 1
                        match_pos = find_image_from_b64(b64, conf, region)
                        gc.collect()
                        if match_pos:
                            emit_log('success', f'{thread_prefix} ✅ 匹配成功! 坐标: {match_pos}')
                            if true_goto == 'stop':
                                emit_log('info', f'{thread_prefix} 🛑 流程终止 (匹配成功)')
                                STOP_EVENT.set()
                                return None
                            elif true_goto == 'pause_push':
                                emit_log('info', f'{thread_prefix} ⏸️ 流程暂停并推送 (匹配成功)')
                                if pp_token:
                                    _do_push(pp_token, pp_title, '【匹配成功】流程已暂停', screenshot_path=_last_match_screenshot)
                                STOP_EVENT.set()
                                return None
                            elif true_goto and str(true_goto) in step_index_map:
                                emit_log('info', f'{thread_prefix} 🔀 跳转 → #{str(true_goto)[:4]}')
                                return step_index_map[str(true_goto)]
                            return None  # 继续下一步
                        # 未匹配: loop_count>0 且次数用完则退出循环
                        if loop_count > 0 and attempt >= loop_count:
                            break
                        time.sleep(0.2)
                    # 循环结束仍未匹配
                    if false_goto == 'stop':
                        emit_log('info', f'{thread_prefix} 🛑 流程终止 (匹配失败)')
                        STOP_EVENT.set()
                        return None
                    elif false_goto == 'pause_push':
                        emit_log('info', f'{thread_prefix} ⏸️ 流程暂停并推送 (匹配失败)')
                        if pp_token:
                            _do_push(pp_token, pp_title, '【匹配失败】流程已暂停')
                        STOP_EVENT.set()
                        return None
                    elif false_goto and str(false_goto) in step_index_map:
                        emit_log('info', f'{thread_prefix} 🔀 跳转 → #{str(false_goto)[:4]}')
                        return step_index_map[str(false_goto)]

        except Exception as e:
            emit_log('error', f'{thread_prefix} 💥 步骤执行异常: {e}')

        # 未匹配到任何类型 → 被跳过
        if s_type not in ('click', 'keypress', 'delay', 'image_recognition', 'focus_switch', 'parallel_group'):
            emit_log('warn', f'{thread_prefix} ⚠️ 未知步骤类型 "{s_type}" — 已跳过')

        return None  # 返回 None 表示顺序执行下一步

    # --------------------------------------------------------
    # 串行执行器（用于普通步骤列表或隔离组件的子步骤）
    # --------------------------------------------------------
    def run_sequential(step_list, thread_prefix, infinite_loop=False, loop_limit=0):
        """顺序执行步骤列表，支持循环"""
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        step_index_map = build_index_map(step_list)
        loop_count = 0

        while not STOP_EVENT.is_set():
            if loop_limit > 0 and loop_count >= loop_limit:
                emit_log('info', f'{thread_prefix} 达到循环次数限制 ({loop_limit})，线程结束')
                break

            loop_count += 1
            if loop_limit == 0 and loop_count > 1:
                emit_log('info', f'{thread_prefix} 🔄 第 {loop_count} 次循环...')
            elif loop_limit > 1:
                emit_log('info', f'{thread_prefix} 🔄 第 {loop_count}/{loop_limit} 次循环...')

            if not step_list:
                emit_log('info', f'{thread_prefix} 容器内无子节点，空转跳过')
                time.sleep(1)
                if loop_limit == 0 and not infinite_loop:
                    break
                continue

            i = 0
            while i < len(step_list) and not STOP_EVENT.is_set():
                step = step_list[i]
                emit_log('info', f'{thread_prefix} 📍 步骤 {i+1}/{len(step_list)}: {step.get("label", step.get("type"))}')
                result = process_step(step, thread_prefix, step_list, step_index_map)
                gc.collect()
                if result is None:
                    i += 1
                else:
                    i = result

            if loop_limit == 0 and not infinite_loop:
                break

    # --------------------------------------------------------
    # 启动线程
    # --------------------------------------------------------
    try:
        worker_threads = []

        # 主线程：执行普通步骤
        if normal_steps:
            t = threading.Thread(
                target=run_sequential,
                args=(normal_steps, '[主线程]', False, 1),
                daemon=True,
                name='main-worker',
            )
            t.start()
            worker_threads.append(t)
            ALL_THREADS.append(t)
            emit_log('info', '[主线程] 已启动 — 执行普通步骤')

        # 隔离组件线程
        for idx, group in enumerate(parallel_groups):
            group_children = group.get('children', [])
            group_params = group.get('params', {})
            loop_count = int(group_params.get('loop_count', 0))
            thread_name = f'[线程-{idx + 1}]'

            t = threading.Thread(
                target=run_sequential,
                args=(group_children, thread_name, loop_count == 0, loop_count),
                daemon=True,
                name=f'parallel-worker-{idx + 1}',
            )
            t.start()
            worker_threads.append(t)
            ALL_THREADS.append(t)
            emit_log('info', f'{thread_name} 已启动 — 循环: {"无限" if loop_count == 0 else str(loop_count) + " 次"} — 子步骤: {len(group_children)} 个')

        # 等待所有工作线程结束
        for t in worker_threads:
            while t.is_alive() and not STOP_EVENT.is_set():
                t.join(timeout=0.5)

        if STOP_EVENT.is_set():
            emit_log('info', '⏹️ 收到停止信号，正在终止所有线程...')
            for t in worker_threads:
                t.join(timeout=3)
            emit_log('info', '🛑 流程已被中断')
        else:
            emit_log('success', '🎉 所有流程执行完毕')
            if pp_token:
                _do_push(pp_token, pp_title, '✅ 自动化流程已全部执行完毕')

    except Exception as e:
        import traceback
        emit_log('error', f'💥 引擎线程崩溃: {e}')
        emit_log('error', traceback.format_exc()[-300:])

    finally:
        ALL_THREADS = []

        if _api_instance:
            time.sleep(0.3)
            _api_instance._on_engine_done()


# ============================================================
# 全局 Api 实例引用（供 execute_workflow 回调）
# ============================================================
_api_instance = None


# ============================================================
# PyWebView API 桥梁类
# ============================================================
class Api:
    """暴露给前端 JS 的 API（通过 window.pywebview.api 调用）"""

    def __init__(self):
        global _api_instance
        _api_instance = self
        self._window = None
        self._workflow_data = None
        self._tk_root = None
        self._is_running = False
        self._hotkey_vk = 0x4C
        self._hotkey_pressed = False
        self._last_toggle_time = 0
        self._start_persistent_hotkey()

    def set_window(self, window):
        self._window = window
        try:
            time.sleep(0.5)
            hwnd = ctypes.windll.user32.FindWindowW(None, 'AutoClicker · cheese泡茶')
            if not hwnd:
                emit_log('warn', f'⚠️ FindWindowW 未找到窗口句柄')
                return
            emit_log('info', f'🪟 窗口句柄: {hwnd}')
            ico_path = resource_path('app_icon.ico')
            emit_log('info', f'🖼️ 图标路径: {ico_path}')
            if not os.path.exists(ico_path):
                emit_log('warn', f'⚠️ 图标文件不存在: {ico_path}')
                return
            ico_big = ctypes.windll.user32.LoadImageW(0, ico_path, 1, 0, 0, 0x10 | 0x40)
            cx_sm = ctypes.windll.user32.GetSystemMetrics(49)
            cy_sm = ctypes.windll.user32.GetSystemMetrics(50)
            ico_small = ctypes.windll.user32.LoadImageW(0, ico_path, 1, cx_sm, cy_sm, 0x10)
            emit_log('info', f'🖼️ 大图标句柄: {ico_big}, 小图标句柄: {ico_small} ({cx_sm}x{cy_sm})')
            if ico_big:
                result = ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 1, ico_big)
                emit_log('info', f'📨 WM_SETICON(大) 结果: {result}')
            if ico_small:
                result = ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 0, ico_small)
                emit_log('info', f'📨 WM_SETICON(小) 结果: {result}')
        except Exception as e:
            emit_log('warn', f'⚠️ set_window 异常: {e}')

    def _start_persistent_hotkey(self):
        def listener():
            last_logged_vk = 0
            while True:
                try:
                    vk = self._hotkey_vk
                    if vk:
                        if vk != last_logged_vk:
                            emit_log('info', f'⌨️ 热键监听已切换 → VK={vk} (0x{vk:02X})')
                            last_logged_vk = vk
                        state = ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000
                        if state:
                            if not self._hotkey_pressed:
                                self._hotkey_pressed = True
                                now = time.time()
                                if now - self._last_toggle_time > 0.8:
                                    self._last_toggle_time = now
                                    emit_log('info', f'⌨️ 检测到热键按下 (VK=0x{vk:02X})')
                                    self._toggle_engine()
                        else:
                            self._hotkey_pressed = False
                except Exception:
                    pass
                time.sleep(0.03)

        t = threading.Thread(target=listener, daemon=True, name='persistent-hotkey')
        t.start()

    def _toggle_engine(self):
        now = time.time()
        engine_age = now - getattr(self, '_engine_start_time', 0)
        if self._is_running:
            if engine_age < 1.5:
                emit_log('info', f'🔒 引擎刚启动 {engine_age:.1f}s，热键停止被抑制 (免疫期)')
                return
            emit_log('info', '⌨️ 热键触发 → 停止引擎')
            self.stop_engine()
        elif self._workflow_data:
            emit_log('info', '⌨️ 热键触发 → 启动引擎')
            self.start_engine(self._workflow_data)
        else:
            emit_log('info', '⌨️ 热键触发 → 无可用工作流数据，忽略')

    def cache_workflow(self, data_json):
        """JS -> Python: 缓存工作流数据，供热键启动使用"""
        try:
            if isinstance(data_json, str):
                self._workflow_data = json.loads(data_json)
            else:
                self._workflow_data = data_json
            emit_log('info', '[热键] 工作流数据已缓存，热键可启动')
        except Exception as e:
            emit_log('error', f'[热键] 缓存工作流失败: {e}')

    def update_hotkey(self, hotkey):
        self._hotkey_vk = get_vk_code(hotkey)

    def get_app_config(self):
        """JS -> Python: read app_config.json, return { last_mode, current_config_name, saved_flow_configs }"""
        try:
            path = config_file_path()
            emit_log('info', f'[get_app_config] path={path}')
            if os.path.exists(path):
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.loads(f.read())
                lm = data.get('last_mode', '?')
                cn = data.get('current_config_name', '?')
                ks = list(data.get('saved_flow_configs', {}).keys())
                emit_log('info', f'[get_app_config] loaded: last_mode={lm}, current={cn}, configs={ks}')
                return data
            emit_log('info', f'[get_app_config] file not found, returning defaults')
            return {
                'last_mode': 0,
                'current_config_name': '默认配置',
                'saved_flow_configs': {'默认配置': []},
                'roco_enabled': 0,
                'pp_screenshot': 0,
                'ppToken': '',
            }
        except Exception as e:
            emit_log('error', f'[get_app_config] error: {e}')
            return {
                'last_mode': 0,
                'current_config_name': '默认配置',
                'saved_flow_configs': {'默认配置': []},
                'roco_enabled': 0,
                'pp_screenshot': 0,
                'ppToken': '',
            }

    def save_app_config(self, config_json):
        """JS -> Python: write app_config.json"""
        try:
            path = config_file_path()
            if isinstance(config_json, str):
                data = json.loads(config_json)
            else:
                data = config_json
            lm = data.get('last_mode', '?')
            cn = data.get('current_config_name', '?')
            payload = json.dumps(data, ensure_ascii=False, indent=2)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(payload)
            emit_log('info', f'[save_app_config] saved: last_mode={lm}, current={cn}, size={len(payload)}')
            return {'ok': True, 'path': path}
        except Exception as e:
            emit_log('error', f'[save_app_config] error: {e}')
            return {'ok': False, 'error': str(e)}

    def export_flow(self, flow_json):
        """JS -> Python: 弹出保存对话框，将流程 JSON 写入用户选择的文件"""
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes('-topmost', True)

            path = filedialog.asksaveasfilename(
                parent=root,
                title='导出流程配置',
                defaultextension='.json',
                filetypes=[('JSON 文件', '*.json'), ('所有文件', '*.*')],
                initialfile='autoflow_steps.json',
            )
            root.destroy()

            if not path:
                emit_log('info', '[export_flow] 用户取消了保存')
                return {'ok': False, 'cancelled': True}

            with open(path, 'w', encoding='utf-8') as f:
                f.write(flow_json)
            emit_log('info', f'[export_flow] 已导出 → {path} ({len(flow_json)} bytes)')
            return {'ok': True, 'path': path}
        except Exception as e:
            emit_log('error', f'[export_flow] 导出失败: {e}')
            return {'ok': False, 'error': str(e)}

    def change_mode(self, mode):
        """JS -> Python: 切换输入驱动模式
        mode: 0=win32, 1=dd, 5=lj
        """
        global _dd_dll, _dd_process

        mode = int(mode)
        mode_labels = {0: '普通', 1: 'DD', 5: 'LJ'}

        if mode not in (0, 1, 2, 5):
            emit_log('error', f'无效的模式编号: {mode}')
            return {'ok': False, 'mode': mode, 'message': f'无效的模式编号: {mode}'}

        emit_log('info', f'切换输入模式 → {mode_labels[mode]}')

        if mode == 1:
            if init_dd_driver():
                emit_log('success', f'已切换到 DD 内核驱动 (物理级输入)')
                return {'ok': True, 'mode': 'dd', 'message': 'DD 内核驱动已就绪'}
            else:
                emit_log('warn', 'DD 驱动未就绪，保持当前模式')
                return {'ok': False, 'mode': 'dd', 'message': 'DD 驱动初始化失败'}

        if mode == 5:
            if init_lj_driver():
                emit_log('success', '已切换到 LJ 驱动 (罗技硬件协议)')
                return {'ok': True, 'mode': 'lj', 'message': 'LJ 驱动已就绪'}
            else:
                emit_log('warn', 'LJ 驱动未就绪（需安装罗技 GHUB 或 LGS）')
                return {'ok': False, 'mode': 'lj', 'message': 'LJ 驱动初始化失败，请安装罗技驱动'}

        dd_was_running = _dd_dll is not None

        if dd_was_running:
            emit_log('info', f'[{DD_SVC_NAME}] 正在释放内核占用...')
            _dd_dll = None
            if _check_dd_service_installed():
                if _stop_dd_service():
                    emit_log('success', f'[{DD_SVC_NAME}] 内核服务已停止，资源已释放。')
                else:
                    emit_log('warn', f'[{DD_SVC_NAME}] 服务停止命令执行异常，请手动检查。')
            try:
                if _dd_process is not None and _dd_process.poll() is None:
                    _dd_process.terminate()
                    _dd_process.wait(timeout=5)
            except Exception:
                pass
            _dd_process = None

        if mode == 0:
            emit_log('success', '已切换到普通模拟输入 (系统 API + SendInput 反检测)')
            return {'ok': True, 'mode': 'win32', 'message': '已切换到普通模拟输入'}

        return {'ok': True, 'mode': mode_labels.get(mode, str(mode)), 'message': 'ok'}

    def _on_engine_done(self):
        self._is_running = False
        emit_log('info', '🏁 引擎线程已结束')
        if self._window:
            try:
                self._window.evaluate_js('if(typeof __onEngineDone==="function")__onEngineDone()')
            except Exception:
                pass

    def start_drag(self):
        """JS -> Python: Windows 原生拖拽接管"""
        hwnd = ctypes.windll.user32.FindWindowW(None, 'AutoClicker · cheese泡茶')
        if hwnd:
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, 0x0112, 0xF012, 0)

    def move(self, dx, dy):
        """JS -> Python: 相对移动窗口位置（鼠标跟踪兜底）"""
        hwnd = ctypes.windll.user32.FindWindowW(None, 'AutoClicker · cheese泡茶')
        if hwnd:
            try:
                dpi = ctypes.windll.user32.GetDpiForWindow(hwnd)
                scale = dpi / 96.0
            except Exception:
                scale = 1.0
            dx = int(dx * scale)
            dy = int(dy * scale)
            rect = ctypes.wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
            ctypes.windll.user32.MoveWindow(hwnd, rect.left + dx, rect.top + dy,
                rect.right - rect.left, rect.bottom - rect.top, True)

    def close_window(self):
        """关闭窗口"""
        webview.windows[0].destroy()

    def minimize_window(self):
        """最小化窗口"""
        webview.windows[0].minimize()

    def maximize_window(self):
        """切换全屏"""
        webview.windows[0].toggle_fullscreen()

    def toggle_log(self, enabled):
        """前端调用：开启/关闭日志输出"""
        set_log_enabled(enabled)
        return enabled

    def start_engine(self, data):
        global STOP_EVENT

        self._is_running = True
        self._workflow_data = data
        self._engine_start_time = time.time()
        self._hotkey_pressed = False

        # 通知前端引擎已启动
        if self._window:
            try:
                self._window.evaluate_js('if(typeof __onEngineStart==="function")__onEngineStart()')
            except Exception:
                pass

        settings = data.get('settings', {})
        stop_hotkey = settings.get('stopHotkey', 'L')
        self._hotkey_vk = get_vk_code(stop_hotkey)
        bionic_level = int(settings.get('bionicLevel', 0))
        pp_token = settings.get('ppToken', '')
        pp_title = settings.get('ppTitle', 'AutoClicker 通知')
        device_mode = data.get('mode', 0)

        if ALL_THREADS:
            STOP_EVENT.set()
            for t in ALL_THREADS:
                t.join(timeout=2)
            STOP_EVENT.clear()

        mode_labels = {0: '普通', 1: 'DD', 3: 'KM', 5: 'LJ (罗技驱动)'}
        emit_log('info', f'🚀 启动流程执行引擎 — 模式: {mode_labels.get(device_mode, device_mode)}')
        if bionic_level > 0:
            bionic_labels = {1: '低 (轻微抖动)', 2: '中 (平滑轨迹)', 3: '高 (拟人全开)'}
            emit_log('info', f'🧬 仿生模拟已激活 — {bionic_labels.get(bionic_level, str(bionic_level))}')
        else:
            emit_log('info', '🧬 仿生模拟已关闭 (等级: 0)')
        emit_log('info', '⚠️ 本工具仅供个人使用，禁止传播和贩卖。')

        if pp_token:
            emit_log('info', '🔔 PushPlus 推送已启用')

        t = threading.Thread(
            target=execute_workflow,
            args=(data, device_mode, bionic_level, pp_token, pp_title),
            daemon=True,
            name='engine-main',
        )
        t.start()
        ALL_THREADS.append(t)

    def stop_engine(self):
        """JS -> Python: 停止执行"""
        global STOP_EVENT
        self._is_running = False
        emit_log('info', '⏹️ 用户请求停止执行...')
        STOP_EVENT.set()

    def get_physical_devices(self):
        """JS -> Python: 枚举系统已连接的全部物理键鼠"""
        emit_log('info', '🔍 正在扫描物理键鼠设备...')
        devices, debug_log = enumerate_physical_devices()
        if devices:
            emit_log('success', f'✅ 发现 {len(devices)} 个物理键鼠设备')
        else:
            emit_log('info', '⚠️ 未发现物理键鼠设备')
        emit_log('info', '🐛 调试: ' + ' || '.join(debug_log[-10:]))
        return devices

    def start_region_capture(self):
        """启动双点框选：第一次点击=左上角，第二次=右下角"""
        self._tk_root = None
        threading.Thread(target=self._region_capture_tk, daemon=True, name='region-capture').start()

    def _region_capture_tk(self):
        emit_log('info', '🎯 按住鼠标左键拖动框选范围（右键取消）...')
        try:
            import tkinter as tk
            root = tk.Tk()
            self._tk_root = root
            root.overrideredirect(True); root.attributes('-topmost', True)
            root.attributes('-alpha', 0.25); root.configure(bg='black')
            root.config(cursor='crosshair')

            sw = ctypes.windll.user32.GetSystemMetrics(78)
            sh = ctypes.windll.user32.GetSystemMetrics(79)
            sx = ctypes.windll.user32.GetSystemMetrics(76)
            sy = ctypes.windll.user32.GetSystemMetrics(77)
            root.geometry(f'{sw}x{sh}+{sx}+{sy}')

            # 画布用于绘制选择矩形
            canvas = tk.Canvas(root, highlightthickness=0, bg='black')
            canvas.place(x=0, y=0, relwidth=1, relheight=1)

            hint = tk.Label(root, text='按住左键拖拽框选范围\n右键取消',
                font=('Microsoft YaHei', 14, 'bold'), fg='white', bg='#1a1a2e', padx=30, pady=15)
            hint.place(relx=0.5, rely=0.5, anchor='center')

            result = {'x1': None, 'y1': None, 'x2': None, 'y2': None}
            rect_id = [None]

            def on_down(e):
                result['x1'] = e.x_root; result['y1'] = e.y_root
                result['x2'] = e.x_root; result['y2'] = e.y_root
                hint.place_forget()
                if rect_id[0]:
                    canvas.delete(rect_id[0])
                rect_id[0] = canvas.create_rectangle(
                    e.x_root - sx, e.y_root - sy, e.x_root - sx, e.y_root - sy,
                    outline='#00FF00', width=2, dash=(6,3))

            def on_drag(e):
                result['x2'] = e.x_root; result['y2'] = e.y_root
                x1, y1 = min(result['x1'], e.x_root) - sx, min(result['y1'], e.y_root) - sy
                x2, y2 = max(result['x1'], e.x_root) - sx, max(result['y1'], e.y_root) - sy
                canvas.coords(rect_id[0], x1, y1, x2, y2)

            def on_up(e):
                result['x2'] = e.x_root; result['y2'] = e.y_root
                root.destroy()

            def on_cancel(e=None):
                result['x1'] = result['x2'] = None
                root.destroy()

            canvas.bind('<Button-1>', on_down)
            canvas.bind('<B1-Motion>', on_drag)
            canvas.bind('<ButtonRelease-1>', on_up)
            canvas.bind('<Button-3>', on_cancel)
            root.bind('<Escape>', on_cancel)
            root.mainloop()
            self._tk_root = None

            if result['x1'] is not None and result['x2'] is not None and result['x1'] != result['x2']:
                x1, y1 = min(result['x1'], result['x2']), min(result['y1'], result['y2'])
                x2, y2 = max(result['x1'], result['x2']), max(result['y1'], result['y2'])
                region_str = f'{x1},{y1},{x2},{y2}'
                emit_log('success', f'📌 框选区域: {region_str}')
                if self._window:
                    self._window.evaluate_js(
                        f'if(typeof __onRegionCaptured==="function")__onRegionCaptured("{region_str}")')
            else:
                emit_log('info', '🚫 框选已取消')
        except Exception as e:
            self._tk_root = None
            emit_log('error', f'框选异常: {e}')

    def capture_hwnd(self):
        """前端: 鼠标拖到目标窗口后调用 → 返回窗口句柄 (16进制字符串)"""
        threading.Thread(target=self._hwnd_capture, daemon=True, name='hwnd-capture').start()

    def enum_top_windows(self):
        """枚举所有顶层可见窗口，返回 [{hwnd, title}, ...]"""
        import ctypes
        user32 = ctypes.windll.user32
        results = []
        buf = ctypes.create_unicode_buffer(512)
        def enum_cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                user32.GetWindowTextW(hwnd, buf, 512)
                title = buf.value.strip()
                if title and len(title) > 1:
                    results.append({'hwnd': hex(hwnd).upper(), 'title': title})
            return True
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.EnumWindows(WNDENUMPROC(enum_cb), None)
        return results

    def start_coord_capture(self):
        self._tk_root = None
        threading.Thread(target=self._coord_capture_tk, daemon=True, name='coord-capture').start()

    def cancel_coord_capture(self):
        if self._tk_root:
            try:
                self._tk_root.after(0, self._tk_root.destroy)
            except Exception:
                pass
            self._tk_root = None
        if self._window:
            self._window.evaluate_js('if(typeof __onCoordCaptured==="function")__onCoordCaptured(null,null)')

    def _coord_capture_tk(self, hwnd_hex='0'):
        emit_log('info', '🎯 已开启全局坐标拾取遮罩...')
        try:
            import tkinter as tk

            root = tk.Tk()
            self._tk_root = root
            root.overrideredirect(True)
            root.attributes('-topmost', True)
            root.attributes('-alpha', 0.30)
            root.configure(bg='black')
            root.config(cursor='crosshair')

            sw = ctypes.windll.user32.GetSystemMetrics(78)
            sh = ctypes.windll.user32.GetSystemMetrics(79)
            sx = ctypes.windll.user32.GetSystemMetrics(76)
            sy = ctypes.windll.user32.GetSystemMetrics(77)

            root.geometry(f'{sw}x{sh}+{sx}+{sy}')

            hint_text = '点击目标窗口获取坐标\n右键 或 Esc 取消'
            if hwnd_hex and hwnd_hex != '0':
                hint_text = '在目标窗口内点击获取客户区坐标\n右键 或 Esc 取消'
            hint = tk.Label(
                root, text=hint_text,
                font=('Microsoft YaHei', 16, 'bold'),
                fg='white', bg='#1a1a2e',
                padx=40, pady=20,
            )
            hint.place(relx=0.5, rely=0.5, anchor='center')

            result = {'x': None, 'y': None}

            def on_left(e):
                result['x'] = e.x_root
                result['y'] = e.y_root
                root.destroy()

            def on_cancel(e=None):
                root.destroy()

            root.bind('<Button-1>', on_left)
            root.bind('<Button-3>', on_cancel)
            root.bind('<Escape>', on_cancel)

            root.mainloop()
            self._tk_root = None

            if result['x'] is not None:
                x, y = result['x'], result['y']
                emit_log('success', f'📌 坐标已捕获: ({x}, {y})')
                if self._window:
                    self._window.evaluate_js(
                        f'if(typeof __onCoordCaptured==="function")__onCoordCaptured({x},{y})')
            else:
                emit_log('info', '🚫 坐标捕获已取消')
                if self._window:
                    self._window.evaluate_js('if(typeof __onCoordCaptured==="function")__onCoordCaptured(null,null)')

        except Exception as e:
            self._tk_root = None
            emit_log('error', f'坐标拾取遮罩异常: {e}')
            if self._window:
                self._window.evaluate_js('if(typeof __onCoordCaptured==="function")__onCoordCaptured(null,null)')

    def test_pushplus(self, token):
        """JS -> Python: 测试推送（远行商人开启则推游戏数据，否则推测试消息）"""
        if not token:
            emit_log('error', '请先填写推送 Token/SendKey')
            return
        if _roco_enabled:
            emit_log('info', '[远行商人] 正在获取游戏数据并推送...')
            ok = _roco_fetch_and_push(token)
            if ok:
                emit_log('success', '✅ 远行商人数据推送已发送')
            else:
                emit_log('error', '❌ 远行商人推送失败，请检查 API 和 Token')
        else:
            emit_log('info', '🔔 正在测试推送...')
            ok, msg = _do_push(token, '测试消息', '🔔 推送配置测试。如果看到此消息，说明配置已成功！')
            if ok:
                emit_log('success', '✅ 测试推送已发送，请检查微信。')
            else:
                emit_log('error', f'❌ 推送测试失败: {msg}')

    def toggle_roco(self, enabled, token=''):
        """JS -> Python: 开关远行商人推送"""
        global _roco_enabled, _roco_token
        enabled = int(enabled)
        if enabled:
            if not token:
                emit_log('error', '[远行商人] 请先填写 PushPlus Token')
                return {'ok': False, 'message': '请先填写 PushPlus Token'}
            _roco_token = token
            start_roco_scheduler(token)
            emit_log('success', '[远行商人] 推送已开启 (每日 08:05 12:05 16:05 20:05)')
            return {'ok': True, 'enabled': True, 'message': '远行商人推送已开启'}
        else:
            stop_roco_scheduler()
            emit_log('info', '[远行商人] 推送已关闭')
            return {'ok': True, 'enabled': False, 'message': '远行商人推送已关闭'}

    def optimize_memory(self):
        """JS -> Python: 内存优化 — trim 所有进程的 working set，释放物理内存到页面文件"""
        import ctypes
        import ctypes.wintypes as wintypes

        psapi = ctypes.windll.psapi
        kernel32 = ctypes.windll.kernel32

        # 获取优化前可用内存
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ('dwLength', wintypes.DWORD),
                ('dwMemoryLoad', wintypes.DWORD),
                ('ullTotalPhys', ctypes.c_ulonglong),
                ('ullAvailPhys', ctypes.c_ulonglong),
                ('ullTotalPageFile', ctypes.c_ulonglong),
                ('ullAvailPageFile', ctypes.c_ulonglong),
                ('ullTotalVirtual', ctypes.c_ulonglong),
                ('ullAvailVirtual', ctypes.c_ulonglong),
                ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
            ]

        mem_before = MEMORYSTATUSEX()
        mem_before.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem_before))
        avail_before = mem_before.ullAvailPhys

        # 枚举所有进程
        MAX_PROCESSES = 4096
        arr = (wintypes.DWORD * MAX_PROCESSES)()
        cb = ctypes.sizeof(arr)
        bytes_returned = wintypes.DWORD()
        psapi.EnumProcesses(arr, cb, ctypes.byref(bytes_returned))
        count = bytes_returned.value // ctypes.sizeof(wintypes.DWORD)

        success = 0
        failed = 0
        for i in range(count):
            pid = arr[i]
            if pid == 0:
                continue
            h = kernel32.OpenProcess(0x1F0FFF, False, pid)  # PROCESS_ALL_ACCESS
            if h:
                psapi.EmptyWorkingSet(h)
                kernel32.CloseHandle(h)
                success += 1
            else:
                failed += 1

        # 获取优化后可用内存
        mem_after = MEMORYSTATUSEX()
        mem_after.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem_after))
        avail_after = mem_after.ullAvailPhys

        freed_mb = (avail_after - avail_before) / (1024 * 1024)
        total_mb = mem_after.ullTotalPhys / (1024 * 1024)
        avail_mb = avail_after / (1024 * 1024)

        emit_log('success', f'🧹 内存优化完成: 释放 {freed_mb:.0f} MB (可用 {avail_mb:.0f}/{total_mb:.0f} MB)')
        return {
            'ok': True,
            'freed_mb': round(freed_mb),
            'avail_mb': round(avail_mb),
            'total_mb': round(total_mb),
            'processes': success,
        }

    def get_roco_state(self):
        """JS -> Python: 获取远行商人推送状态"""
        return {'enabled': _roco_enabled, 'token': _roco_token}

    def toggle_pp_screenshot(self, enabled):
        """JS -> Python: 开关推送截图功能"""
        global _pp_screenshot_enabled
        _pp_screenshot_enabled = bool(int(enabled))
        emit_log('info', f'[推送截图] {"已开启" if _pp_screenshot_enabled else "已关闭"}')
        return {'ok': True, 'enabled': _pp_screenshot_enabled}

    def get_pp_screenshot_state(self):
        """JS -> Python: 获取推送截图状态"""
        return {'enabled': _pp_screenshot_enabled}

    def get_xy(self, step_id, x, y):
        """JS -> Python: 记录前端传入的坐标（供调试）"""
        emit_log('info', f'📌 步骤 #{step_id[:4]} 坐标已记录: ({x}, {y})')


# ============================================================
# 主入口
# ============================================================
def _check_testsigning():
    """检测 testsigning 是否开启，未开则自动开启（需重启生效）"""
    try:
        r = subprocess.run(['bcdedit', '/enum', '{current}'],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW)
        out = r.stdout or ''
        ts_on = 'testsigning' in out.lower() and 'yes' in out.lower()
        ni_on = 'nointegritychecks' in out.lower() and 'on' in out.lower()
        if ts_on and ni_on:
            return True
        emit_log('warn', '[系统] testsigning 未开启，正在自动配置（需重启生效）...')
        subprocess.run(['bcdedit', '/set', 'testsigning', 'on'],
            capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        subprocess.run(['bcdedit', '/set', 'nointegritychecks', 'on'],
            capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        emit_log('warn', '[系统] 已配置 testsigning，重启后自动生效。只需配置一次。')
        return False
    except Exception:
        emit_log('warn', '[系统] bcdedit 执行失败')
        return False


def main():
    if not ctypes.windll.shell32.IsUserAnAdmin():
        ctypes.windll.shell32.ShellExecuteW(
            None, 'runas', sys.executable, ' '.join([f'"{a}"' if ' ' in a else a for a in sys.argv]), None, 1)
        sys.exit(0)

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('AutoClicker.cheese')
    except Exception:
        pass

    flusher = threading.Thread(target=log_flusher, daemon=True, name='log-flusher')
    flusher.start()

    # 自动配置系统环境（只需一次，重启生效）
    _check_testsigning()
    # 验证远行商人 API
    verify_roco_api()

    html_path = resource_path(os.path.join('web', 'index.html'))

    if not os.path.exists(html_path):
        print(f"[FATAL] 找不到前端文件: {html_path}")
        print("请确保 web/index.html 与 main.py 位于同一目录下。")
        sys.exit(1)

    api = Api()

    window = webview.create_window(
        title='AutoClicker · cheese泡茶',
        url=html_path,
        js_api=api,
        width=1024,
        height=688,
        min_size=(720, 480),
        frameless=True,
        easy_drag=False,
        background_color='#1E1E1E',
        text_select=False,
    )

    ico_path = resource_path('app_icon.ico')
    if os.path.isfile(ico_path):
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('AutoClicker.cheese')
        except Exception:
            pass

    _init_uipi_filter()

    api.set_window(window)

    webview.start(
        gui='edgechromium' if sys.platform == 'win32' else None,
        debug=False,
        http_server=True,
    )

    shutdown_dd_driver()
    shutdown_lj_driver()
    LOG_QUEUE.put(None)
    flusher.join(timeout=2)


if __name__ == '__main__':
    main()
