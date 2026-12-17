"""리포트 음성 편집기 - 화면"""
import os
import re
import sys
import threading
import time
import traceback

for _n in ("stdout", "stderr"):   # pythonw(콘솔 없음) 대응
    if getattr(sys, _n) is None:
        setattr(sys, _n, open(os.devnull, "w", encoding="utf-8"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import report_editor as core  # noqa: E402

import tkinter as tk  # noqa: E402
from tkinter import ttk, filedialog, messagebox  # noqa: E402

try:   # 작업 표시줄에서 파이썬이 아니라 이 프로그램 아이콘으로 보이게
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("report_editor.app")
except Exception:
    pass

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    root = TkinterDnD.Tk()
    DND = True
except Exception:
    root = tk.Tk()
    DND = False

import review_window  # noqa: E402

# ---------------------------------------------------------------- 모양
BG, BORDER, LINE = "#ffffff", "#d6d6d6", "#ececec"
TEXT, SUB, MUTED = "#1f1f1f", "#6b6b6b", "#a0a0a0"
ACCENT, ACCENT_BG = "#1a5fb4", "#e4eefb"
OK, OK_BG = "#2e7d32", "#e5f3e7"
WARN, ERR, ERR_BG = "#c27400", "#c62828", "#fdeaea"
NEUTRAL_BG, HOVER = "#f0f0f0", "#f5f7fa"
F = ("맑은 고딕", 10)
FS = ("맑은 고딕", 9)
FB = ("맑은 고딕", 10, "bold")
FT = ("맑은 고딕", 11, "bold")
AUD = [("오디오", "*.m4a *.wav *.mp3 *.aac *.amr *.3gp *.ogg *.flac *.mp4"), ("모든 파일", "*.*")]
STEPS = ["원고", "더빙", "인터뷰", "저장"]
PLACEHOLDER = "【 기자 】 아래 원고를 붙여넣으세요"

root.title("리포트 음성 편집기")
root.configure(bg=BG)
_ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_icon.ico")
if os.path.exists(_ico):
    try:
        root.iconbitmap(default=_ico)          # 파형 편집 창 등 모든 창에 같은 아이콘
    except tk.TclError:
        pass
_sw, _sh = root.winfo_screenwidth(), root.winfo_screenheight()
_ww, _wh = min(1060, _sw - 40), min(660, _sh - 90)
root.geometry(f"{_ww}x{_wh}+{max(0, (_sw - _ww) // 2)}+{max(0, (_sh - 90 - _wh) // 2)}")
root.minsize(880, 540)
st = ttk.Style()
st.configure("TCombobox", padding=3)


def card(parent):
    f = tk.Frame(parent, bg=BG, highlightthickness=1, highlightbackground=LINE)
    inner = tk.Frame(f, bg=BG)
    inner.pack(fill="both", expand=True, padx=18, pady=16)
    return f, inner


def label(parent, text, font=FB, fg=TEXT, **kw):
    return tk.Label(parent, text=text, font=font, fg=fg, bg=kw.pop("bg", BG), anchor="w", **kw)


def button(parent, text, cmd, primary=False):
    """테두리 얇은 평평한 버튼 (primary: 검은 바탕)"""
    if primary:
        b = tk.Button(parent, text=text, command=cmd, font=FT, fg="#ffffff", bg=TEXT, activebackground="#3c3c3c",
                      activeforeground="#ffffff", relief="flat", bd=0, cursor="hand2", pady=8)
        b.bind("<Enter>", lambda e: b["state"] == "normal" and b.configure(bg="#3c3c3c"))
        b.bind("<Leave>", lambda e: b.configure(bg=TEXT if b["state"] == "normal" else "#9a9a9a"))
        return b, b
    wrap = tk.Frame(parent, bg=BORDER)
    b = tk.Button(wrap, text=text, command=cmd, font=F, fg=TEXT, bg=BG, activebackground=HOVER,
                  relief="flat", bd=0, cursor="hand2", padx=12, pady=5, disabledforeground=MUTED)
    b.pack(padx=1, pady=1, fill="both", expand=True)
    b.bind("<Enter>", lambda e: b["state"] == "normal" and b.configure(bg=HOVER))
    b.bind("<Leave>", lambda e: b.configure(bg=BG))
    return wrap, b


main = tk.Frame(root, bg=BG)
main.pack(fill="both", expand=True, padx=16, pady=16)
main.columnconfigure(0, weight=11, uniform="c")
main.columnconfigure(1, weight=9, uniform="c")
main.rowconfigure(0, weight=1)

# ================================================================ 왼쪽: 입력
lc, left = card(main)
lc.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

label(left, "리포트 원고 붙여넣기").pack(anchor="w")
script_box = tk.Text(left, wrap="word", font=F, undo=True, relief="flat", bd=0, highlightthickness=1,
                     highlightbackground=BORDER, highlightcolor=ACCENT, padx=10, pady=8, fg=MUTED, height=8)
script_box.pack(fill="both", expand=True, pady=(6, 14))
script_box.insert("1.0", PLACEHOLDER)
_ph = [True]


def _focus_in(_):
    if _ph[0]:
        script_box.delete("1.0", "end")
        script_box.configure(fg=TEXT)
        _ph[0] = False


def _focus_out(_):
    if not script_box.get("1.0", "end").strip():
        script_box.insert("1.0", PLACEHOLDER)
        script_box.configure(fg=MUTED)
        _ph[0] = True


script_box.bind("<FocusIn>", _focus_in)
script_box.bind("<FocusOut>", _focus_out)


def first_audio(paths):
    return [p.strip("{}") for p in paths if os.path.isfile(p.strip("{}"))]


class FileField:
    """한 줄 파일 칸: 파일 이름(여러 개면 '외 N개'), 찾기, 지우기"""

    def __init__(self, parent, title, multi):
        self.multi, self.files = multi, []
        label(parent, title).pack(anchor="w")
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(6, 14))
        self.box = tk.Frame(row, bg=BG, highlightthickness=1, highlightbackground=BORDER)
        self.box.pack(side="left", fill="x", expand=True)
        self.name = tk.Label(self.box, font=F, bg=BG, anchor="w", padx=10, pady=6, cursor="hand2")
        self.name.pack(side="left", fill="x", expand=True)
        self.x = tk.Label(self.box, text="×", font=("맑은 고딕", 12), fg=MUTED, bg=BG, padx=8, cursor="hand2")
        self.x.bind("<Button-1>", lambda e: self.set([]))
        self.name.bind("<Button-1>", lambda e: self.browse())
        w, _ = button(row, "찾기", self.browse)
        w.pack(side="left", padx=(8, 0), fill="y")
        if DND:
            for wd in (self.box, self.name):
                wd.drop_target_register(DND_FILES)
                wd.dnd_bind("<<Drop>>", lambda e: self.set(
                    (self.files if self.multi else []) + first_audio(root.tk.splitlist(e.data))))
        self.set([])

    def browse(self):
        if self.multi:
            got = list(filedialog.askopenfilenames(filetypes=AUD))
        else:
            one = filedialog.askopenfilename(filetypes=AUD)
            got = [one] if one else []
        if got:
            self.set(got)

    def set(self, files):
        self.files = list(dict.fromkeys(files)) if self.multi else files[-1:]
        if not self.files:
            self.name.configure(text="파일을 끌어다 놓거나 찾기", fg=MUTED)
            self.x.pack_forget()
        else:
            nm = os.path.basename(self.files[0])
            more = f"  외 {len(self.files) - 1}개" if len(self.files) > 1 else ""
            self.name.configure(text=nm + more, fg=TEXT)
            self.x.pack(side="right")


dub_field = FileField(left, "더빙 원본", multi=False)
iv_field = FileField(left, "인터뷰 원본", multi=True)

opt = tk.Frame(left, bg=BG)
opt.pack(fill="x", pady=(0, 14))
label(opt, "잡음 제거", font=F, fg=SUB).pack(side="left")
denoise_var = tk.StringVar(value="끄기")
ttk.Combobox(opt, textvariable=denoise_var, values=core.LEVELS, width=5, state="readonly", font=F).pack(
    side="left", padx=(6, 18))
label(opt, "목소리 또렷하게", font=F, fg=SUB).pack(side="left")
clarity_var = tk.StringVar(value="끄기")
ttk.Combobox(opt, textvariable=clarity_var, values=core.LEVELS, width=5, state="readonly", font=F).pack(
    side="left", padx=6)

_, run_btn = button(left, "편집 시작", lambda: start(), primary=True)
run_btn.pack(fill="x")

# ================================================================ 오른쪽: 진행·결과
rc, right = card(main)
rc.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

head = tk.Frame(right, bg=BG)
head.pack(fill="x")
title_lbl = label(head, "준비", font=FT)
title_lbl.pack(side="left")
open_old = label(head, "지난 편집 열기", font=FS, fg=ACCENT, cursor="hand2")
open_old.pack(side="right")
open_old.bind("<Button-1>", lambda e: review_window.open_review(root))

steps_cv = tk.Canvas(right, height=62, bg=BG, highlightthickness=0)
steps_cv.pack(fill="x", pady=(12, 0))
detail_row = tk.Frame(right, bg=BG)
detail_row.pack(fill="x", pady=(2, 12))
detail_lbl = label(detail_row, "", font=FS, fg=SUB)
detail_lbl.pack(side="left")
time_lbl = label(detail_row, "", font=FS, fg=SUB)
time_lbl.pack(side="right")

tk.Frame(right, bg=LINE, height=1).pack(fill="x")

res_head = tk.Frame(right, bg=BG)
res_head.pack(fill="x", pady=(12, 6))
res_title = label(res_head, "들어볼 곳", font=FB)
res_title.pack(side="left")
res_sum = label(res_head, "", font=FS, fg=SUB)
res_sum.pack(side="right")

# 들어볼 곳 목록 (스크롤)
lst_wrap = tk.Frame(right, bg=BG)
lst_wrap.pack(fill="both", expand=True)
lst_cv = tk.Canvas(lst_wrap, bg=BG, highlightthickness=0)
lst_sb = ttk.Scrollbar(lst_wrap, orient="vertical", command=lst_cv.yview)
lst = tk.Frame(lst_cv, bg=BG)
lst_win = lst_cv.create_window(0, 0, window=lst, anchor="nw")
lst_cv.configure(yscrollcommand=lst_sb.set)
lst_cv.pack(side="left", fill="both", expand=True)
lst.bind("<Configure>", lambda e: (lst_cv.configure(scrollregion=lst_cv.bbox("all")),
                                   lst_sb.pack(side="right", fill="y") if lst.winfo_height() > lst_cv.winfo_height()
                                   else lst_sb.pack_forget()))
lst_cv.bind("<Configure>", lambda e: lst_cv.itemconfigure(lst_win, width=e.width))
lst_cv.bind_all("<MouseWheel>", lambda e: lst_cv.yview_scroll(int(-e.delta / 120), "units")
                if str(e.widget).startswith(str(lst_cv)) and lst_sb.winfo_ismapped() else None)
empty_lbl = label(lst, "아직 결과 없음", font=F, fg=MUTED)
empty_lbl.pack(anchor="w", pady=4)

btns = tk.Frame(right, bg=BG)
btns.pack(fill="x", pady=(12, 0))
w1, review_btn = button(btns, "파형으로 고치기", lambda: open_editor())
w1.pack(side="left", fill="x", expand=True, padx=(0, 4))
w2, folder_btn = button(btns, "결과 폴더", lambda: os.startfile(os.path.dirname(state["dub"])))
w2.pack(side="left", fill="x", expand=True, padx=(4, 0))
review_btn.configure(state="disabled")
folder_btn.configure(state="disabled")

# ================================================================ 진행 단계 그리기
state = {"step": -1, "done": False, "err": False, "t0": None, "spin": 0, "running": False,
         "projs": [], "dub": "", "detail": "", "skip": set()}


def draw_steps():
    cv = steps_cv
    cv.delete("all")
    W = max(200, cv.winfo_width())
    n, r, cy = len(STEPS), 13, 18
    xs = [28 + i * (W - 56) / (n - 1) for i in range(n)]
    cur = state["step"]
    for i in range(n - 1):
        done = state["done"] or i < cur
        cv.create_line(xs[i] + r + 4, cy, xs[i + 1] - r - 4, cy, fill=OK if done else BORDER, width=1)
    for i, x in enumerate(xs):
        done = state["done"] or i < cur
        now = (i == cur) and not state["done"]
        if i in state["skip"] and (done or now):                  # 넣지 않아 건너뛴 단계
            cv.create_oval(x - r, cy - r, x + r, cy + r, fill=NEUTRAL_BG, outline="")
            cv.create_text(x, cy, text="–", fill=MUTED, font=FB)
            col = MUTED
        elif now and state["err"]:
            cv.create_oval(x - r, cy - r, x + r, cy + r, fill=ERR_BG, outline="")
            cv.create_text(x, cy, text="!", fill=ERR, font=FB)
            col = ERR
        elif done:
            cv.create_oval(x - r, cy - r, x + r, cy + r, fill=OK_BG, outline="")
            cv.create_text(x, cy, text="✓", fill=OK, font=FB)
            col = SUB
        elif now:
            cv.create_oval(x - r, cy - r, x + r, cy + r, fill=ACCENT_BG, outline="")
            cv.create_text(x, cy, text=str(i + 1), fill=ACCENT, font=FB)
            if state["running"]:                                  # 돌아가는 고리 = 일하는 중
                cv.create_arc(x - r - 4, cy - r - 4, x + r + 4, cy + r + 4, start=state["spin"], extent=100,
                              style="arc", outline=ACCENT, width=2)
            col = TEXT
        else:
            cv.create_oval(x - r, cy - r, x + r, cy + r, fill=NEUTRAL_BG, outline="")
            cv.create_text(x, cy, text=str(i + 1), fill=MUTED, font=FB)
            col = MUTED
        cv.create_text(x, cy + r + 13, text=STEPS[i], fill=col, font=FB if now else FS)


steps_cv.bind("<Configure>", lambda e: draw_steps())


def tick():
    if not state["running"]:
        return
    state["spin"] = (state["spin"] - 18) % 360
    draw_steps()
    el = int(time.time() - state["t0"])
    time_lbl.configure(text=f"{el // 60}:{el % 60:02d} 경과")
    root.after(60, tick)


# ================================================================ 결과 목록
def clear_points():
    for w in lst.winfo_children():
        w.destroy()


def show_points(points):
    clear_points()
    if not points:
        label(lst, "들어볼 곳 없음", font=F, fg=MUTED).pack(anchor="w", pady=4)
        return
    for p in points:
        click = p["proj"] is not None and p["t"] is not None
        row = tk.Frame(lst, bg=BG, cursor="hand2" if click else "")
        row.pack(fill="x")
        dot = tk.Label(row, text="●" if click else "○", font=FS, bg=BG,
                       fg=(ERR if p["warn"] else WARN) if click else MUTED, padx=4)
        dot.pack(side="left")
        txt = tk.Label(row, text=p["text"], font=F, bg=BG, fg=TEXT if click else SUB, anchor="w", pady=6)
        txt.pack(side="left", fill="x", expand=True)
        tm = tk.Label(row, text=core.fmt_t(p["t"]).split(".")[0] if p["t"] is not None else "", font=FS, bg=BG,
                      fg=SUB, padx=6)
        tm.pack(side="right")
        tk.Frame(lst, bg=LINE, height=1).pack(fill="x")
        if click:
            parts = (row, dot, txt, tm)
            for wd in parts:
                wd.bind("<Enter>", lambda e, ps=parts: [x.configure(bg=HOVER) for x in ps])
                wd.bind("<Leave>", lambda e, ps=parts: [x.configure(bg=BG) for x in ps])
                wd.bind("<Button-1>", lambda e, p=p: review_window.open_review(root, p["proj"], at=p["t"]))


def open_editor():
    projs = state["projs"]
    if len(projs) == 1:
        review_window.open_review(root, projs[0])
        return
    m = tk.Menu(root, tearoff=0, font=F)            # 더빙·인터뷰 중 고르기
    for p in projs:
        nm = os.path.basename(p).replace(".편집정보.json", "")
        m.add_command(label=("인터뷰  " if "_자동발췌" in nm else "더빙  ") + nm,
                      command=lambda p=p: review_window.open_review(root, p))
    try:
        m.tk_popup(review_btn.winfo_rootx(), review_btn.winfo_rooty() + review_btn.winfo_height())
    finally:
        m.grab_release()


def wav_len(path):
    try:
        import soundfile as sf
        i = sf.info(path)
        return i.frames / i.samplerate
    except Exception:
        return None


# ================================================================ 실행
def on_progress(i, text):
    def _():
        state["step"], state["detail"] = i, text
        detail_lbl.configure(text=text, fg=SUB)
        draw_steps()
    root.after(0, _)


def on_log(msg):
    m = re.search(r"(\d+)/(\d+) 조각", msg)
    if m:
        root.after(0, lambda: detail_lbl.configure(text=f"{state['detail']} · {m.group(1)}/{m.group(2)}"))


def worker(script, dub, ivs, denoise, clarity):
    points = []
    try:
        outs, _ = core.edit_report(script, dub, ivs, on_log, iv_denoise=denoise, iv_clarity=clarity,
                                   progress=on_progress, points=points)

        def done():
            state.update(running=False, done=True)
            title_lbl.configure(text="완료", fg=TEXT)
            el = int(time.time() - state["t0"])
            time_lbl.configure(text=f"{el // 60}:{el % 60:02d} 걸림")
            detail_lbl.configure(text="", fg=SUB)
            draw_steps()
            n = sum(1 for p in points if p["proj"])
            res_title.configure(text=f"들어볼 곳 {n}곳" if n else "들어볼 곳")
            wavs = [o for o in outs if o.endswith(".wav")]
            parts = []
            for o in wavs:
                L = wav_len(o)
                if L:
                    parts.append(("인터뷰 " if "_자동발췌" in o else "더빙 ") + core.fmt_t(L).split(".")[0])
            res_sum.configure(text=" · ".join(parts))
            show_points(points)
            state["projs"] = [o for o in outs if o.endswith(".편집정보.json")]
            review_btn.configure(state="normal" if state["projs"] else "disabled")
            folder_btn.configure(state="normal")
        root.after(0, done)
    except Exception as e:
        traceback.print_exc()
        msg = str(e)

        def fail():
            state.update(running=False, err=True)
            title_lbl.configure(text="오류", fg=ERR)
            detail_lbl.configure(text=msg[:120], fg=ERR)
            draw_steps()
        root.after(0, fail)
    finally:
        root.after(0, lambda: (run_btn.configure(state="normal", bg=TEXT, cursor="hand2")))


def start():
    if state["running"]:
        return
    script = "" if _ph[0] else script_box.get("1.0", "end").strip()
    if not script:
        messagebox.showinfo("알림", "원고를 붙여넣어 주세요.")
        return
    ivs = list(iv_field.files)
    if not dub_field.files and not ivs:
        messagebox.showinfo("알림", "더빙 원본이나 인터뷰 원본 중 하나는 넣어주세요.")
        return
    dub = dub_field.files[0] if dub_field.files else None
    skip = ({1} if not dub else set()) | ({2} if not ivs else set())
    state.update(step=0, done=False, err=False, t0=time.time(), running=True, projs=[], dub=dub or ivs[0],
                 detail="", skip=skip)
    run_btn.configure(state="disabled", bg="#9a9a9a", cursor="arrow")
    review_btn.configure(state="disabled")
    folder_btn.configure(state="disabled")
    title_lbl.configure(text="진행 중", fg=TEXT)
    res_title.configure(text="들어볼 곳")
    res_sum.configure(text="")
    clear_points()
    label(lst, "끝나면 여기에 나와요", font=F, fg=MUTED).pack(anchor="w", pady=4)
    tick()
    threading.Thread(target=worker, args=(script, dub, ivs, denoise_var.get(), clarity_var.get()),
                     daemon=True).start()


draw_steps()
root.mainloop()
