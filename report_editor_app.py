"""리포트 음성 편집기 - 새 화면으로 실행 (pythonw report_editor_app.py)
입력 창은 그대로 있고, 리포트마다 편집 창이 따로 열림."""
import os
import sys

if sys.stdout is None or sys.stderr is None:         # pythonw: 출력할 곳이 없음
    from app_server import data_dir                  # 오류 기록은 파일로 (켤 때마다 새로)
    sys.stdout = sys.stderr = open(os.path.join(data_dir(), "기록.txt"), "w", encoding="utf-8", buffering=1)



def unblock():
    """인터넷에서 받은 압축을 풀면 윈도우가 파일마다 '차단' 표시를 달아 창 부품(.dll)이 안 열림. 이 프로그램의 부품만 풂"""
    from importlib.util import find_spec
    for name in ("webview", "pythonnet", "clr_loader"):
        for root in find_spec(name).submodule_search_locations:
            for d, _, files in os.walk(root):
                for f in files:
                    if f.lower().endswith(".dll"):
                        try:
                            os.remove(os.path.join(d, f) + ":Zone.Identifier")
                        except OSError:                # 표시가 없음
                            pass


if os.name == "nt":
    unblock()

import json
import threading
import traceback

import webview
from webview.dom import DOMEventHandler

import app_server

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIO = "소리 파일 (*.wav;*.mp3;*.m4a;*.aac;*.amr;*.3gp;*.flac;*.ogg;*.wma;*.mp4;*.mov;*.mxf)"
TITLE = "리포트 음성 편집기"
MIN = (880, 540)


def work_area():
    """작업 표시줄을 뺀 화면 크기 (화면 배율을 나눈 값)"""
    if os.name != "nt":
        s = webview.screens[0]
        return s.width, s.height - 80
    import ctypes
    from ctypes import wintypes
    r, u = wintypes.RECT(), ctypes.windll.user32
    u.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)            # SPI_GETWORKAREA
    k = u.GetDpiForSystem() / 96
    return (r.right - r.left) / k, (r.bottom - r.top) / k


def window_size():
    try:
        w, h = work_area()
    except Exception:
        traceback.print_exc()
        w, h = 1280, 680
    ww, hh = max(MIN[0], int(min(1440, w - 20))), max(MIN[1], int(min(900, h - 10)))
    return {"width": ww, "height": hh, "x": max(0, int(w - ww) // 2), "y": max(0, int(h - hh) // 2)}


class WindowHost(app_server.Host):
    window = srv = None
    closing = hidden = False

    def __init__(self, main=None):
        self.main, self.desk = main or self, None

    def create(self, url, **kw):
        self.window = webview.create_window(TITLE, url, min_size=MIN, background_color="#131315", text_select=False,
                                            **window_size(), **kw)
        self.window.events.closing += self.on_closing
        return self.window

    # ------------------------------------------------------------ 편집 창
    def job_window(self):
        return WindowHost(self)

    def launch(self, srv):
        self.srv = srv
        self.create(srv.url).events.closed += self.on_closed

    def on_closed(self):
        desk = self.main.desk
        desk.closed(self.srv)
        if self.main.hidden and not desk.open_jobs:    # 입력 창을 먼저 닫았으면 마지막 창과 함께 끝냄
            self.main.closing = True
            threading.Thread(target=self.main.window.destroy, daemon=True).start()

    def wake(self):
        self.window.evaluate_js("window.dispatchEvent(new Event('focus'))")

    def front(self):
        self.hidden = False
        self.window.restore()
        self.window.show()

    def quit(self):
        """처리·저장이 멈춘 뒤 닫음 (쓰다 만 파일이 남지 않게)"""
        def close():
            ed = self.srv.editor
            if ed.thread and ed.thread.is_alive():
                self.window.evaluate_js("window.closing()")
            ed.finish()
            self.closing = True
            self.window.destroy()
        threading.Thread(target=close, daemon=True).start()

    def on_closing(self):
        if self.closing:
            return True
        if self is self.main:
            if not self.desk.open_jobs:
                return True
            self.hidden = True                         # 편집 창이 남아 있으면 숨기기만 함
            threading.Thread(target=self.window.hide, daemon=True).start()
            return False
        ed = self.srv.editor
        if ed.dirty:
            # 닫기를 멈추고 화면에서 물어봄. 창 스레드를 막지 않게 따로 부름
            threading.Thread(target=self.window.evaluate_js, args=("window.askQuit()",), daemon=True).start()
            return False
        if ed.run and ed.run["state"] == "running":
            self.quit()
            return False
        return True

    def pick(self, kind, multiple):
        types = ("편집 정보 (*.json)",) if kind == "project" else (AUDIO, "모든 파일 (*.*)")
        return list(self.window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=multiple, file_types=types) or [])


def old_screen():
    """새 화면을 못 띄우는 PC: 예전 화면으로 엶"""
    import runpy
    import ctypes
    ctypes.windll.user32.MessageBoxW(0, "새 화면을 띄우지 못해 예전 화면으로 엽니다.\n\n"
                                        "Microsoft Edge WebView2가 없으면 설치한 뒤 다시 켜 주세요.\n"
                                        f"자세한 기록: {os.path.join(app_server.data_dir(), '기록.txt')}", TITLE, 0x40)
    runpy.run_path(os.path.join(HERE, "report_editor_gui.py"), run_name="__main__")


def has_webview2():
    try:
        from webview.platforms import winforms
        return winforms.renderer == "edgechromium"     # 없으면 옛 인터넷 익스플로러로 열려 화면이 깨짐
    except Exception:
        traceback.print_exc()
        return False


def main():
    if os.name == "nt" and not has_webview2():
        return old_screen()
    host = WindowHost()
    host.desk = app_server.Desk(host)
    w = host.create(host.desk.server.url)

    def on_drop(e):
        paths = [f.get("pywebviewFullPath") for f in e.get("dataTransfer", {}).get("files", [])]
        paths = [p for p in paths if p]
        if paths:
            w.evaluate_js(f"window.StartScreen && StartScreen.dropped({json.dumps(paths)})")

    def on_loaded():
        w.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, False, debounce=500)
        w.dom.document.events.drop += DOMEventHandler(on_drop, True, False)

    w.events.loaded += on_loaded
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("report_editor.app")     # 작업 표시줄 아이콘
        webview.start(gui="edgechromium", icon=os.path.join(HERE, "app_icon.ico"))
    else:
        webview.start()


if __name__ == "__main__":
    main()
