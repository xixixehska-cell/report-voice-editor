"""리포트 음성 편집기 - 파형 편집 화면
자동 편집본을 파형으로 보면서 마우스로 듣고 고침. 원본 녹음과 연결돼 있어서
잘라낸 소리를 되살리거나, 너무 짧게 자른 곳을 끌어서 다시 늘릴 수 있음."""
import copy
import os
import re
import tempfile
import threading
import time
import tkinter as tk
import winsound
from tkinter import ttk, messagebox, filedialog

import numpy as np

import report_editor as core

F = ("맑은 고딕", 10)
FS = ("맑은 고딕", 9)
FB = ("맑은 고딕", 10, "bold")
RULER, LABEL = 24, 24
TOP = RULER + LABEL           # 파형 시작 y
EDGE_PX = 6                   # 문장 경계를 잡는 거리
COL = {"bg": "#ffffff", "s1": "#e6f0ff", "s2": "#e7f6e7", "gap": "#efefef", "wave": "#2b5797",
       "edge": "#5b7fb5", "sel_s": "#1f6fd1", "cut": "#d22", "rest": "#1a9a3a", "cursor": "#f08000",
       "ph": "#e00000", "selr": "#7fb0ff", "mod": "#c25e00"}
HELP = ("클릭: 재생 위치 · 스페이스: 재생/멈춤 · 드래그: 구간 선택 → Delete로 지우기 · "
        "문장 양 끝 끌기: 시작/끝 늘이기·줄이기 · 회색 쉼 끌기: 쉼 길이(맨 끝 여백 포함) · ✂ 클릭: 잘라낸 곳 되살리기 · "
        "오른쪽 클릭: 다른 테이크·되돌리기 · 휠: 좌우 이동 · Ctrl+휠: 확대/축소 · Ctrl+Z: 되돌리기")


class WaveEditor:
    def __init__(self, master, proj_path, at=None):
        self.path = proj_path
        self.at = at                   # 열자마자 보여줄 편집본 위치(초)
        self.proj = core.load_project(proj_path)
        for st in self.proj["sentences"]:
            st.setdefault("xcuts", [])
            st.setdefault("keep", [])
        self.auto = copy.deepcopy(self.proj["sentences"])
        for st in self.auto:
            st.update(take=st.get("auto_take", st["take"]), ds=0.0, de=0.0, keep=[], gap=None, xcuts=[])
        self.units = [tuple(u) for u in self.proj["units"]]
        self.iv = self.proj.get("kind") == "interview"
        self.U = "조각" if self.iv else "문장"
        self.gmin = 0.03 if self.iv else 0.2              # 쉼 최소 길이
        self.cut = None
        self.edited = np.zeros(1, np.float32)
        self.env = np.zeros(1, np.float32)
        self.info = []
        self.total = 1.0
        self.pps = 40.0                # 1초당 픽셀
        self.view0 = 0.0
        self.cursor = 0.0
        self.sel = None                # (t0, t1, 문장번호)
        self.cur = None                # 선택한 문장
        self.drag = None
        self.undo = []
        self.playing = None
        self.dirty = False
        self.tmp = os.path.join(tempfile.gettempdir(), "report_wave_play.wav")

        self.w = tk.Toplevel(master)
        name = os.path.basename(proj_path).replace(".편집정보.json", "")
        self.w.title(f"파형 편집 - {'인터뷰 ' if self.iv else ''}{name}")
        sw, sh = self.w.winfo_screenwidth(), self.w.winfo_screenheight()
        ww, hh = min(1250, sw - 60), min(600, sh - 100)
        self.w.geometry(f"{ww}x{hh}+{max(0, (sw - ww) // 2)}+{max(0, (sh - hh) // 3)}")
        self.w.minsize(800, 420)
        self.w.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(value="원본 녹음을 불러오는 중...")
        self._build()
        threading.Thread(target=self._load, daemon=True).start()
        self.w.after(100, self._poll)

    # ================================================================ 화면 구성
    def _build(self):
        w = self.w
        bar = ttk.Frame(w, padding=(8, 6))
        bar.pack(fill="x")
        self.play_btn = ttk.Button(bar, text="▶ 재생 (스페이스)", width=16, command=self.toggle_play)
        self.play_btn.pack(side="left")
        ttk.Button(bar, text="■ 처음으로", command=lambda: self._set_cursor(0, scroll=True)).pack(side="left", padx=4)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        ttk.Button(bar, text="확대 +", width=7, command=lambda: self.zoom(1.5)).pack(side="left")
        ttk.Button(bar, text="축소 −", width=7, command=lambda: self.zoom(1 / 1.5)).pack(side="left", padx=4)
        ttk.Button(bar, text="전체 보기", command=self.fit).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
        self.undo_btn = ttk.Button(bar, text="↶ 되돌리기 (Ctrl+Z)", command=self.do_undo, state="disabled")
        self.undo_btn.pack(side="left")
        self.del_btn = ttk.Button(bar, text="✂ 선택 구간 지우기 (Delete)", command=self.delete_sel, state="disabled")
        self.del_btn.pack(side="left", padx=4)
        self.save_btn = ttk.Button(bar, text="다시 저장", command=self.save, state="disabled")
        self.save_btn.pack(side="right", ipadx=12)
        ttk.Button(bar, text="전체 자동 편집대로", command=self.reset_all).pack(side="right", padx=6)
        if self.iv:
            ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
            self.dn_var = tk.StringVar(value=self.proj.get("denoise", "끄기"))
            self.cl_var = tk.StringVar(value=self.proj.get("clarity", "끄기"))
            ttk.Label(bar, text="잡음 제거").pack(side="left")
            self.dn_cb = ttk.Combobox(bar, textvariable=self.dn_var, values=core.LEVELS, width=5, state="readonly")
            self.dn_cb.pack(side="left", padx=(2, 8))
            ttk.Label(bar, text="목소리 또렷하게").pack(side="left")
            self.cl_cb = ttk.Combobox(bar, textvariable=self.cl_var, values=core.LEVELS, width=5, state="readonly")
            self.cl_cb.pack(side="left", padx=2)
            for cb in (self.dn_cb, self.cl_cb):
                cb.bind("<<ComboboxSelected>>", lambda e: self._reprocess())

        cf = ttk.Frame(w)
        cf.pack(fill="both", expand=True, padx=8)
        self.cv = tk.Canvas(cf, bg=COL["bg"], highlightthickness=1, highlightbackground="#bbb", cursor="arrow")
        self.cv.pack(fill="both", expand=True)
        self.hs = ttk.Scrollbar(cf, orient="horizontal", command=self._scroll_cmd)
        self.hs.pack(fill="x")

        info = ttk.Frame(w, padding=(8, 4))
        info.pack(fill="x")
        self.sent_lbl = ttk.Label(info, text="", font=F, wraplength=1200, justify="left")
        self.sent_lbl.pack(anchor="w")
        ttk.Label(info, text=HELP, font=FS, foreground="#666", wraplength=1200, justify="left").pack(anchor="w",
                                                                                                    pady=(4, 0))
        ttk.Label(info, textvariable=self.status, font=FS, foreground="#333").pack(anchor="w", pady=(2, 0))

        cv = self.cv
        cv.bind("<Configure>", lambda e: self.redraw())
        cv.bind("<Button-1>", self._down)
        cv.bind("<B1-Motion>", self._move)
        cv.bind("<ButtonRelease-1>", self._up)
        cv.bind("<Motion>", self._hover)
        cv.bind("<Double-Button-1>", self._double)
        cv.bind("<Button-3>", self._menu)
        cv.bind("<MouseWheel>", self._wheel)
        for seq, fn in (("<space>", lambda e: self.toggle_play()), ("<Delete>", lambda e: self.delete_sel()),
                        ("<BackSpace>", lambda e: self.delete_sel()), ("<Control-z>", lambda e: self.do_undo()),
                        ("<Control-Z>", lambda e: self.do_undo()), ("<Escape>", lambda e: self._escape()),
                        ("<Home>", lambda e: self._set_cursor(0, scroll=True)),
                        ("<Control-s>", lambda e: self.save())):
            w.bind(seq, lambda e, fn=fn: (fn(e), "break")[1])

    # ================================================================ 불러오기
    def _load(self):
        try:
            if not os.path.isfile(self.proj["dub"]):
                raise RuntimeError(f"원본 녹음을 찾을 수 없어요:\n{self.proj['dub']}")
            self._ready = core.Cutter(core.project_audio(self.proj, lambda m: None))
        except Exception as e:
            self._ready = e

    def _poll(self):
        r = getattr(self, "_ready", None)
        if r is None:
            self.w.after(100, self._poll)
        elif isinstance(r, Exception):
            self.status.set("불러오기 실패")
            messagebox.showerror("오류", str(r), parent=self.w)
        else:
            self.cut = r
            self.rerender()
            if not getattr(self, "_shown", False):
                self.pps = max(8.0, min(60.0, (self.cv.winfo_width() - 20) / 40.0))
                if self.iv:
                    self.fit()
                self._shown = True
                if self.at is not None:                    # 들어볼 곳으로 바로: 앞뒤 12초쯤 보이게
                    self.pps = max(20.0, (self.cv.winfo_width() - 20) / 12.0)
                    self.cursor = min(self.total, max(0.0, self.at))
                    self.view0 = self.cursor - 3.0
                    self._clamp_view()
                    k = self._sent_at(self.cursor + 1.0)
                    if k is not None:
                        self.cur = k
                        self._show_sentence()
            self.save_btn.configure(state="normal")
            self.status.set("준비됐어요. 파형을 클릭하고 스페이스로 들어보세요."
                            + ("  [다시 저장]을 눌러야 파일로 저장돼요." if self.dirty else ""))
            if self.iv:
                for cb in (self.dn_cb, self.cl_cb):
                    cb.configure(state="readonly")
            self.redraw()
            self.cv.focus_set()

    def _reprocess(self):
        dn, cl = self.dn_var.get(), self.cl_var.get()
        if (dn, cl) == (self.proj.get("denoise", "끄기"), self.proj.get("clarity", "끄기")) or self.cut is None:
            return
        self.stop()
        self.proj["denoise"], self.proj["clarity"] = dn, cl
        self.cut, self._ready = None, None
        for cb in (self.dn_cb, self.cl_cb):
            cb.configure(state="disabled")
        self.status.set(f"소리 다듬는 중 (잡음 제거 {dn} · 목소리 또렷하게 {cl})... 처음 고른 설정은 1분쯤 걸려요")
        self.dirty = True
        threading.Thread(target=self._load, daemon=True).start()
        self.w.after(100, self._poll)

    # ================================================================ 편집본 다시 만들기
    def rerender(self):
        self.edited, self.info = core.render_dub(self.proj, self.cut)
        self.total = max(0.5, len(self.edited) / core.SR)
        n = len(self.edited) // 480                      # 10ms 단위 최대 진폭
        env = np.abs(self.edited[:n * 480]).reshape(n, 480).max(1) if n else np.zeros(1, np.float32)
        ref = float(np.percentile(env, 99.5)) if n else 1.0
        self.env = np.clip(env / max(ref, 1e-4), 0, 1.0)
        self.cursor = min(self.cursor, self.total)

    def _push(self):
        self.undo.append((copy.deepcopy(self.proj["sentences"]), self.proj.get("tail")))
        self.undo = self.undo[-100:]
        self.undo_btn.configure(state="normal")

    def _changed(self, msg="", play=None):
        self.stop()
        self.dirty = True
        self.rerender()
        self.redraw()
        self._show_sentence()
        self.status.set((msg + "  ·  " if msg else "") + "[다시 저장]을 눌러야 파일로 저장돼요.")
        if play is not None:
            self.play(*play)

    def do_undo(self):
        if not self.undo:
            return
        self.proj["sentences"], self.proj["tail"] = self.undo.pop()
        if not self.undo:
            self.undo_btn.configure(state="disabled")
        self.sel = None
        self._changed("되돌렸어요")

    # ================================================================ 좌표
    def W(self):
        return max(100, self.cv.winfo_width())

    def H(self):
        return max(150, self.cv.winfo_height())

    def x2t(self, x):
        return self.view0 + x / self.pps

    def t2x(self, t):
        return (t - self.view0) * self.pps

    def _clamp_view(self):
        span = self.W() / self.pps
        self.view0 = max(0.0, min(self.view0, max(0.0, self.total - span * 0.9)))

    def zoom(self, f, at_x=None):
        if at_x is None:
            at_x = self.t2x(self.cursor) if 0 <= self.t2x(self.cursor) <= self.W() else self.W() / 2
        t = self.x2t(at_x)
        self.pps = max(self.W() / (self.total * 1.05), min(800.0, self.pps * f))
        self.view0 = t - at_x / self.pps
        self._clamp_view()
        self.redraw()

    def fit(self):
        self.pps = self.W() / (self.total * 1.02)
        self.view0 = 0.0
        self.redraw()

    def _scroll_cmd(self, *a):
        span = self.W() / self.pps
        if a[0] == "moveto":
            self.view0 = float(a[1]) * self.total
        elif a[0] == "scroll":
            step = span * (0.9 if a[2] == "pages" else 0.1)
            self.view0 += int(a[1]) * step
        self._clamp_view()
        self.redraw()

    def _wheel(self, e):
        if e.state & 0x0004:                         # Ctrl
            self.zoom(1.25 if e.delta > 0 else 0.8, at_x=e.x)
        else:
            self.view0 -= (e.delta / 120) * (self.W() / self.pps) * 0.15
            self._clamp_view()
            self.redraw()

    # ================================================================ 그리기
    def _sent_span(self, k):
        inf = self.info[k] if k is not None and k < len(self.info) else None
        if not inf:
            return None
        return inf["pieces"][0][0], inf["pieces"][-1][1]

    def redraw(self):
        cv = self.cv
        cv.delete("all")
        W, H = self.W(), self.H()
        t0, t1 = self.view0, self.x2t(W)
        wt, wb = TOP, H - 6
        mid, amp = (wt + wb) / 2, (wb - wt) / 2 - 4
        # 문장·쉼 블록
        for k, inf in enumerate(self.info):
            if not inf:
                continue
            if inf["gap_tl"]:
                g0, g1 = inf["gap_tl"]
                if g1 >= t0 and g0 <= t1:
                    cv.create_rectangle(self.t2x(g0), wt, self.t2x(g1), wb, fill=COL["gap"], outline="")
                    gx = self.t2x(g1) - self.t2x(g0)
                    if gx > 34:
                        st = self.proj["sentences"][k]
                        cv.create_text((self.t2x(g0) + self.t2x(g1)) / 2, wb - 10,
                                       text=f"{inf['gap']:.2f}초" + ("*" if st.get("gap") is not None else ""),
                                       font=FS, fill="#777")
            s0, s1 = self._sent_span(k)
            if s1 < t0 or s0 > t1:
                continue
            x0, x1 = self.t2x(s0), self.t2x(s1)
            cv.create_rectangle(x0, wt, x1, wb, fill=COL["s1"] if k % 2 == 0 else COL["s2"], outline="")
            mod = self._modified(k)
            txt = f"{k + 1}. {self.proj['sentences'][k]['text']}"
            maxc = int((x1 - x0 - 8) / 7.5)
            if maxc >= 2:
                cv.create_text(max(x0, 0) + 4, RULER + LABEL / 2, anchor="w", font=FS,
                               text=txt if len(txt) <= maxc else txt[:max(1, maxc - 1)] + "…",
                               fill=COL["mod"] if mod else "#222")
        # 끝 여백
        tl = self._tail()
        if tl:
            g0, g1 = tl["tail_tl"]
            cv.create_rectangle(self.t2x(g0), wt, self.t2x(g1), wb, fill=COL["gap"], outline="")
            if self.t2x(g1) - self.t2x(g0) > 44:
                cv.create_text((self.t2x(g0) + self.t2x(g1)) / 2, wb - 10, font=FS, fill="#777",
                               text=f"끝 {tl['tail']:.2f}초" + ("*" if self.proj.get("tail") is not None else ""))
            cv.create_line(self.t2x(g1), wt, self.t2x(g1), wb, fill="#999", width=2)
        # 선택 구간
        if self.sel:
            a, b, _ = self.sel
            cv.create_rectangle(self.t2x(a), wt, self.t2x(b), wb, fill=COL["selr"], outline="", stipple="gray50")
        # 파형
        env, n = self.env, len(self.env)
        xs = range(0, W)
        for x in xs:
            ta = self.x2t(x)
            i0, i1 = int(ta * 100), int((ta + 1 / self.pps) * 100) + 1
            if i0 >= n or i1 <= 0:
                continue
            v = float(env[max(0, i0):min(n, i1)].max()) * amp
            if v > 0.5:
                cv.create_line(x, mid - v, x, mid + v, fill=COL["wave"])
        cv.create_line(0, mid, W, mid, fill="#9ab")
        # 문장 경계, 잘라낸 곳
        for k, inf in enumerate(self.info):
            if not inf:
                continue
            s0, s1 = self._sent_span(k)
            sel_k = (k == self.cur)
            for t in (s0, s1):
                if t0 - 1 <= t <= t1 + 1:
                    cv.create_line(self.t2x(t), wt, self.t2x(t), wb, fill=COL["sel_s"] if sel_k else COL["edge"],
                                   width=2 if sel_k else 1)
            if sel_k and s1 >= t0 and s0 <= t1:
                cv.create_rectangle(self.t2x(s0), RULER + 1, self.t2x(s1), wb, outline=COL["sel_s"], width=2)
            for sm in inf["seams"]:
                if t0 <= sm["t"] <= t1:
                    x = self.t2x(sm["t"])
                    cv.create_line(x, wt, x, wb, fill=COL["cut"], dash=(3, 2))
                    cv.create_oval(x - 9, wt + 1, x + 9, wt + 19, fill="#fff", outline=COL["cut"], width=2)
                    cv.create_text(x, wt + 10, text="✂", fill=COL["cut"], font=("맑은 고딕", 9, "bold"))
            for rs in inf["restored"]:
                if rs["t1"] >= t0 and rs["t0"] <= t1:
                    xa, xb = self.t2x(rs["t0"]), self.t2x(rs["t1"])
                    cv.create_rectangle(xa, wt, xb, wt + 4, fill=COL["rest"], outline="")
                    cv.create_text((xa + xb) / 2, wt + 13, text="↺", fill=COL["rest"], font=FB)
        # 눈금자
        cv.create_rectangle(0, 0, W, RULER, fill="#f5f5f5", outline="")
        step = next(s for s in (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120) if s * self.pps >= 70 or s == 120)
        t = np.floor(t0 / step) * step
        while t <= t1:
            x = self.t2x(t)
            cv.create_line(x, RULER - 6, x, RULER, fill="#888")
            cv.create_text(x + 3, RULER / 2, anchor="w", text=core.fmt_t(max(0, t)), font=FS, fill="#555")
            t += step
        cv.create_line(0, RULER, W, RULER, fill="#ccc")
        # 커서·재생 위치
        x = self.t2x(self.cursor)
        cv.create_line(x, 0, x, H, fill=COL["cursor"], width=2)
        if self.playing:
            self._draw_ph()
        # 스크롤바
        span = W / self.pps
        self.hs.set(self.view0 / self.total, min(1.0, (self.view0 + span) / self.total))

    def _draw_ph(self):
        self.cv.delete("ph")
        pos = self._play_pos()
        if pos is None:
            return
        x = self.t2x(pos)
        self.cv.create_line(x, 0, x, self.H(), fill=COL["ph"], width=2, tags="ph")

    # ================================================================ 마우스
    def _hit(self, x, y):
        """마우스 아래 무엇이 있는지: (종류, 문장번호, 추가정보)"""
        t = self.x2t(x)
        if TOP <= y <= TOP + 22:
            for k, inf in enumerate(self.info):
                if not inf:
                    continue
                for sm in inf["seams"]:
                    if abs(self.t2x(sm["t"]) - x) <= 8:
                        return "seam", k, sm
                for rs in inf["restored"]:
                    if self.t2x(rs["t0"]) - 4 <= x <= self.t2x(rs["t1"]) + 4:
                        return "restored", k, rs
        if y < TOP:
            k = self._sent_at(t)
            return ("label", k, None) if k is not None else ("none", None, None)
        for k, inf in enumerate(self.info):
            if not inf:
                continue
            s0, s1 = self._sent_span(k)
            if abs(self.t2x(s0) - x) <= EDGE_PX:
                return "start", k, None
            if abs(self.t2x(s1) - x) <= EDGE_PX:
                return "end", k, None
        for k, inf in enumerate(self.info):
            if inf and inf["gap_tl"] and inf["gap_tl"][0] <= t <= inf["gap_tl"][1]:
                return "gap", k, None
        tl = self._tail()
        if tl and (tl["tail_tl"][0] <= t <= tl["tail_tl"][1] or abs(self.t2x(tl["tail_tl"][1]) - x) <= EDGE_PX):
            return "tail", None, None
        k = self._sent_at(t)
        return ("body", k, None) if k is not None else ("none", None, None)

    def _tail(self):
        return next((x for x in reversed(self.info) if x and x.get("tail_tl")), None)

    def _sent_at(self, t):
        for k, inf in enumerate(self.info):
            if inf:
                s0, s1 = self._sent_span(k)
                if s0 <= t <= s1:
                    return k
        return None

    def _hover(self, e):
        if self.cut is None:
            return
        kind = self._hit(e.x, e.y)[0]
        self.cv.configure(cursor={"start": "sb_h_double_arrow", "end": "sb_h_double_arrow",
                                  "gap": "sb_h_double_arrow", "tail": "sb_h_double_arrow", "seam": "hand2", "restored": "hand2",
                                  "body": "xterm"}.get(kind, "arrow"))
        tips = {"start": f"끌어서 {self.U} 시작을 앞뒤로 옮겨요", "end": f"끌어서 {self.U} 끝을 앞뒤로 옮겨요",
                "gap": f"끌어서 {self.U} 사이 쉼을 늘이거나 줄여요 (더블클릭: 자동)",
                "tail": "끌어서 맨 끝 여백을 늘이거나 줄여요 (더블클릭: 자동 1초)",
                "seam": "클릭하면 잘라낸 부분을 되살려요", "restored": "클릭하면 다시 잘라내요",
                "body": "클릭: 재생 위치 · 드래그: 구간 선택"}
        if kind in tips and not self.drag:
            self.status.set(tips[kind])

    def _down(self, e):
        self.cv.focus_set()
        if self.cut is None:
            return
        kind, k, extra = self._hit(e.x, e.y)
        self.drag = {"kind": kind, "k": k, "x0": e.x, "extra": extra, "moved": False}
        if k is not None and kind not in ("seam", "restored"):
            self._select_sentence(k)

    def _move(self, e):
        d = self.drag
        if not d:
            return
        if abs(e.x - d["x0"]) > 3:
            d["moved"] = True
        if not d["moved"]:
            return
        cv = self.cv
        cv.delete("drag")
        wt, wb = TOP, self.H() - 6
        dt = (e.x - d["x0"]) / self.pps
        if d["kind"] in ("start", "end"):
            cv.create_line(e.x, wt, e.x, wb, fill=COL["sel_s"], width=3, tags="drag")
            what = "시작" if d["kind"] == "start" else "끝"
            dirn = ("앞으로" if dt < 0 else "뒤로") if d["kind"] == "start" else ("일찍" if dt < 0 else "늦게")
            self.status.set(f"{d['k'] + 1}번 {self.U} {what}: {abs(dt):.2f}초 {dirn}")
        elif d["kind"] == "gap":
            g = self.info[d["k"]]["gap"] + dt
            cv.create_line(e.x, wt, e.x, wb, fill="#666", width=3, tags="drag")
            self.status.set(f"{d['k'] + 1}번 {self.U} 앞 쉼: {max(self.gmin, g):.2f}초")
        elif d["kind"] == "tail":
            g = self._tail()["tail"] + dt
            cv.create_line(e.x, wt, e.x, wb, fill="#666", width=3, tags="drag")
            self.status.set(f"끝 여백: {min(5.0, max(0.1, g)):.2f}초")
        elif d["kind"] in ("body", "label") and d["k"] is not None:
            s0, s1 = self._sent_span(d["k"])
            a, b = sorted((self.x2t(d["x0"]), self.x2t(e.x)))
            a, b = max(a, s0), min(b, s1)
            self.sel = (a, b, d["k"])
            self.redraw()
            self.status.set(f"선택: {b - a:.2f}초  ·  스페이스: 선택 구간 듣기 · Delete: 지우기")
            self.del_btn.configure(state="normal")

    def _up(self, e):
        d, self.drag = self.drag, None
        self.cv.delete("drag")
        if not d:
            return
        k = d["k"]
        dt = (e.x - d["x0"]) / self.pps
        if not d["moved"]:
            if d["kind"] == "seam":
                self._toggle_seam(k, d["extra"])
            elif d["kind"] == "restored":
                self._recut(k, d["extra"])
            else:
                self.sel = None
                self.del_btn.configure(state="disabled")
                was = self.playing is not None
                self._set_cursor(self.x2t(e.x))
                if was:
                    self.play()
            return
        st = self.proj["sentences"][k] if k is not None else None
        if d["kind"] == "start":
            self._push()
            st["ds"] = round(st.get("ds", 0.0) + dt, 3)
            s0, _ = self._sent_span(k)
            self._changed(f"{k + 1}번 {self.U} 시작을 옮겼어요", play=(max(0, s0 - 0.6), s0 + 2.5))
            s0, _ = self._sent_span(k)
            self.cursor = s0
        elif d["kind"] == "end":
            self._push()
            st["de"] = round(st.get("de", 0.0) + dt, 3)
            _, s1 = self._sent_span(k)
            self.cursor = max(0, s1 - 2.5)
            self._changed(f"{k + 1}번 {self.U} 끝을 옮겼어요", play=(max(0, s1 + dt - 2.5), s1 + dt + 0.8))
        elif d["kind"] == "tail":
            self._push()
            tl = self._tail()
            self.proj["tail"] = round(min(5.0, max(0.1, tl["tail"] + dt)), 2)
            g0 = tl["tail_tl"][0]
            self._changed(f"끝 여백 {self.proj['tail']:.2f}초", play=(max(0, g0 - 3.0), None))
        elif d["kind"] == "gap":
            self._push()
            st["gap"] = round(min(4.0, max(self.gmin, self.info[k]["gap"] + dt)), 2)
            g0, g1 = self.info[k]["gap_tl"]
            self._changed(f"{k + 1}번 {self.U} 앞 쉼 {st['gap']:.2f}초", play=(max(0, g0 - 2.0), g0 + st["gap"] + 1.5))

    def _double(self, e):
        kind, k, _ = self._hit(e.x, e.y)
        if kind == "gap" and self.proj["sentences"][k].get("gap") is not None:
            self._push()
            self.proj["sentences"][k]["gap"] = None
            self._changed(f"{k + 1}번 {self.U} 앞 쉼을 자동으로")
        elif kind == "tail" and self.proj.get("tail") is not None:
            self._push()
            self.proj["tail"] = None
            self._changed("끝 여백을 자동(" + ("없음" if self.iv else "1초") + ")으로")
        elif kind in ("body", "label") and k is not None:
            s0, s1 = self._sent_span(k)                # 문장에 맞춰 확대
            self.pps = max(20.0, min(400.0, self.W() / ((s1 - s0) + 2.0)))
            self.view0 = s0 - 1.0
            self._clamp_view()
            self.sel = None
            self.redraw()

    def _menu(self, e):
        kind, k, _ = self._hit(e.x, e.y)
        if k is None:
            return
        self._select_sentence(k)
        st = self.proj["sentences"][k]
        m = tk.Menu(self.w, tearoff=0, font=F)
        m.add_command(label=f"{k + 1}번 {self.U} 듣기", command=lambda: self.play(*self._sent_span(k)))
        s0, s1 = self._sent_span(k)
        m.add_command(label=f"앞 {self.U} 끝부터 이어 듣기", command=lambda: self.play(max(0, s0 - 3.0), s1))
        m.add_separator()
        if len(st["takes"]) > 1:
            sub = tk.Menu(m, tearoff=0, font=F)
            self._take_var = tk.IntVar(value=st["take"])
            for i, t in enumerate(st["takes"]):
                mark = "  (자동 선택)" if i == st.get("auto_take") else ""
                cut_n = f", 다시 읽은 곳 {len(t['drops'])}개" if t["drops"] else ""
                sub.add_radiobutton(label=f"테이크 {i + 1}/{len(st['takes'])}  원본 {core.fmt_t(t['s'])}~"
                                          f"{core.fmt_t(t['e'])}{cut_n}{mark}",
                                    value=i, variable=self._take_var,
                                    command=lambda i=i: self._set_take(k, i))
            m.add_cascade(label="다른 테이크로 바꾸기", menu=sub)
            m.add_command(label="이 테이크 원본 그대로 듣기",
                          command=lambda: self._play_raw(st["takes"][st["take"]]))
        else:
            m.add_command(label="다른 테이크 없음 (한 번만 끝까지 읽음)", state="disabled")
        m.add_separator()
        m.add_command(label=f"이 {self.U} 자동 편집대로 되돌리기", command=lambda: self._reset_one(k),
                      state="normal" if self._modified(k) else "disabled")
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    # ================================================================ 편집 동작
    def _select_sentence(self, k):
        if k != self.cur:
            self.cur = k
            self.redraw()
        self._show_sentence()

    def _show_sentence(self):
        k = self.cur
        if k is None or k >= len(self.proj["sentences"]):
            self.sent_lbl.configure(text="")
            return
        st = self.proj["sentences"][k]
        inf = self.info[k]
        if not inf:
            self.sent_lbl.configure(text=f"{k + 1}. {st['text']}   (녹음에서 못 찾음)")
            return
        b = inf["bounds"]
        extra = []
        if len(st["takes"]) > 1:
            extra.append(f"테이크 {st['take'] + 1}/{len(st['takes'])}")
        extra.append(f"원본 {core.fmt_t(b[0][0])}~{core.fmt_t(b[-1][1])}")
        if self._modified(k):
            extra.append("수정함")
        self.sent_lbl.configure(text=f"{k + 1}. {st['text']}    [{' · '.join(extra)}]")

    def _modified(self, k):
        a, b = self.proj["sentences"][k], self.auto[k]
        return (a.get("take") != b.get("take") or abs(a.get("ds", 0)) > 1e-6 or abs(a.get("de", 0)) > 1e-6
                or a.get("gap") is not None or bool(a.get("keep")) or bool(a.get("xcuts")))

    def _set_cursor(self, t, scroll=False):
        self.cursor = max(0.0, min(self.total, t))
        if scroll:
            span = self.W() / self.pps
            if not (self.view0 <= self.cursor <= self.view0 + span):
                self.view0 = self.cursor - span * 0.2
                self._clamp_view()
        if self.playing:
            self.stop()
        self.redraw()

    def _escape(self):
        if self.playing:
            self.stop()
        elif self.sel:
            self.sel = None
            self.del_btn.configure(state="disabled")
            self.redraw()

    def delete_sel(self):
        if not self.sel:
            return
        a, b, k = self.sel
        if b - a < 0.02:
            return
        inf = self.info[k]
        s0, s1 = self._sent_span(k)
        if a <= s0 + 0.01 and b >= s1 - 0.01:
            messagebox.showinfo("알림", f"{self.U} 전체는 지울 수 없어요. 일부만 선택해 주세요.", parent=self.w)
            return
        self._push()
        st = self.proj["sentences"][k]
        for t0, t1, p, q in inf["pieces"]:              # 편집본 시간 → 원본 시간
            xa, xb = max(a, t0), min(b, t1)
            if xb - xa > 0.005:
                st["xcuts"].append([round(p + (xa - t0), 4), round(p + (xb - t0), 4)])
        self.sel = None
        self.del_btn.configure(state="disabled")
        self.cursor = max(0, a - 1.5)
        self._changed(f"{k + 1}번 {self.U}에서 {b - a:.2f}초 지웠어요", play=(max(0, a - 1.5), a + 1.5))

    def _toggle_seam(self, k, sm):
        st = self.proj["sentences"][k]
        self._push()
        if sm["kind"] == "drop":
            st["keep"].append(sm["id"])
            msg = "잘라낸 곳을 되살렸어요"
        elif sm["id"] >= 0:
            st["xcuts"].pop(sm["id"])
            msg = "지운 곳을 되살렸어요"
        else:
            self.undo.pop()
            return
        t = sm["t"]
        self._changed(msg + " (↺ 표시를 누르면 다시 잘라요)", play=(max(0, t - 1.5), t + 3.0))
        self.cursor = max(0, t - 1.5)

    def _recut(self, k, rs):
        st = self.proj["sentences"][k]
        if rs["u"] in st["keep"]:
            self._push()
            st["keep"].remove(rs["u"])
            self._changed("다시 잘라냈어요", play=(max(0, rs["t0"] - 1.5), rs["t0"] + 1.5))

    def _set_take(self, k, i):
        st = self.proj["sentences"][k]
        if st["take"] == i:
            return
        self._push()
        st.update(take=i, keep=[], xcuts=[], ds=0.0, de=0.0)
        self.rerender()
        s0, s1 = self._sent_span(k)
        self.cursor = s0
        self._changed(f"{k + 1}번 {self.U}을 테이크 {i + 1}로 바꿨어요", play=(s0, s1))

    def _reset_one(self, k):
        self._push()
        self.proj["sentences"][k] = copy.deepcopy(self.auto[k])
        self._changed(f"{k + 1}번 {self.U}을 자동 편집대로 되돌렸어요")

    def reset_all(self):
        if messagebox.askyesno("되돌리기", f"모든 {self.U}을 자동 편집대로 되돌릴까요?\n(되돌리기 버튼으로 다시 취소할 수 있어요)",
                               parent=self.w):
            self._push()
            self.proj["sentences"] = copy.deepcopy(self.auto)
            self.proj["tail"] = None
            self._changed("전체를 자동 편집대로 되돌렸어요")

    # ================================================================ 재생
    def toggle_play(self):
        if self.playing:
            self.stop()
        elif self.sel and self.sel[1] - self.sel[0] > 0.05:
            self.play(self.sel[0], self.sel[1])
        else:
            self.play()

    def play(self, a=None, b=None):
        if self.cut is None:
            return
        self.stop()
        if a is None:
            a = self.cursor if self.cursor < self.total - 0.1 else 0.0
        b = self.total if b is None else min(b, self.total)
        if b - a < 0.05:
            return
        self._play_audio(self.edited[int(a * core.SR):int(b * core.SR)], a, b)

    def _play_audio(self, audio, a, b, track=True):
        core.save_wav(self.tmp, audio)
        winsound.PlaySound(self.tmp, winsound.SND_FILENAME | winsound.SND_ASYNC)
        self.playing = {"t0": time.time(), "a": a, "b": b, "track": track}
        self.play_btn.configure(text="■ 멈춤 (스페이스)")
        self._tick()

    def _play_raw(self, take):
        self.stop()
        a, b = max(0.0, take["s"] - 0.3), take["e"] + 0.3
        self._play_audio(self.cut._piece(a, b), a, b, track=False)
        self.status.set("원본 그대로 재생 중 (편집 전, 잘라낸 곳 포함)")

    def _play_pos(self):
        p = self.playing
        if not p or not p["track"]:
            return None
        return p["a"] + (time.time() - p["t0"])

    def _tick(self):
        p = self.playing
        if not p:
            return
        if time.time() - p["t0"] >= p["b"] - p["a"]:
            self.stop()
            return
        pos = self._play_pos()
        if pos is not None:
            span = self.W() / self.pps
            if pos > self.view0 + span * 0.95 and not self.drag:      # 재생 위치 따라 화면 이동
                self.view0 = pos - span * 0.1
                self._clamp_view()
                self.redraw()
            self._draw_ph()
        self.w.after(30, self._tick)

    def stop(self):
        if self.playing:
            try:
                winsound.PlaySound(None, 0)
            except Exception:
                pass
            self.playing = None
            self.cv.delete("ph")
            self.play_btn.configure(text="▶ 재생 (스페이스)")

    # ================================================================ 저장
    def save(self):
        if self.cut is None:
            return
        self.stop()
        base = re.sub(r"_수정(\(\d+\))?$", "", self.path.replace(".편집정보.json", ""))
        out = core.unique_path(base + "_수정.wav")
        try:
            core.save_wav(out, self.edited)
            core.save_project(self.proj, core.project_path(out))
        except Exception as e:
            messagebox.showerror("오류", str(e), parent=self.w)
            return
        self.dirty = False
        self.status.set(f"저장했어요 → {os.path.basename(out)}  ({self.total:.1f}초). 자동 편집본과 원본은 그대로예요.")
        messagebox.showinfo("저장함", f"새 편집본을 저장했어요.\n\n{os.path.basename(out)}  ({self.total:.1f}초)\n\n"
                                     f"자동 편집본과 원본 녹음은 그대로 있어요.", parent=self.w)

    def close(self):
        if self.dirty and not messagebox.askyesno("닫기", "저장하지 않은 수정이 있어요. 그냥 닫을까요?", parent=self.w):
            return
        self.stop()
        self.w.destroy()


def open_review(master, proj_path=None, at=None):
    if not proj_path:
        proj_path = filedialog.askopenfilename(parent=master, title="편집정보 파일 고르기",
                                               filetypes=[("편집 정보", "*.편집정보.json"), ("모든 파일", "*.*")])
        if not proj_path:
            return None
    return WaveEditor(master, proj_path, at)
