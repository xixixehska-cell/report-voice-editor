"""
통화/인터뷰 녹음 노이즈 제거기
- 엔진: DeepFilterNet3 (지하철·버스·차량·실내 웅성거림 등 변하는 소음 제거)
- 아무 형식(m4a, mp3, amr, wav, 3gp ...) 입력 → 원본 폴더에 "_clean" 파일로 저장
- 원본은 절대 덮어쓰지 않음

사용법
  GUI   : 바탕화면 '노이즈 제거' 바로가기 (또는 pythonw noise_cleaner.py)
  명령줄: python noise_cleaner.py --cli 파일1.m4a 폴더 ... [--strength 약|중|강] [--format wav|mp3]
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback

# 콘솔 없이(pythonw) 실행하면 stdout/stderr가 None이라 로그 라이브러리가 죽음 → 빈 출력으로 대체
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".amr", ".3gp", ".3ga", ".ogg",
              ".opus", ".flac", ".wma", ".webm", ".mp4", ".caf", ".awb"}

# 강도 = 최대 소음 감쇠량(dB). 너무 세게 지우면 목소리가 뭉개지므로 기본은 '중'
STRENGTH = {"약": 12.0, "중": 24.0, "강": None}   # None = 제한 없음

CHUNK_SEC = 30      # 긴 파일은 30초씩 나눠 처리 (8GB 메모리 대응)
WARMUP_SEC = 1.0    # 조각 경계에서 끊김 없도록 앞뒤 여유 구간

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # ffmpeg 콘솔창 숨김


# ---------------------------------------------------------------- ffmpeg
def find_ffmpeg():
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ffmpeg", "ffmpeg.exe")
    if os.path.isfile(here):
        return here
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    local = os.environ.get("LOCALAPPDATA", "")
    cands = [os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe")]
    cands += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages",
                                    "Gyan.FFmpeg*", "*", "bin", "ffmpeg.exe"))
    for c in cands:
        if os.path.isfile(c):
            return c
    raise RuntimeError("ffmpeg를 찾을 수 없습니다. 'winget install Gyan.FFmpeg'로 설치하세요.")


def run_ffmpeg(args):
    cmd = [find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y"] + args
    p = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg 오류: " + p.stderr.decode("utf-8", "replace")[-500:])


# ---------------------------------------------------------------- model
# DeepFilterNet3: 신경망은 ONNX(models/dfn3), 특징 계산·합성은 libdf(DeepFilterLib)
DFN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "dfn3")
_model = None
_lock = threading.Lock()


class _DFN:
    def __init__(self):
        import json
        import onnxruntime as ort
        from libdf import DF
        m = self.meta = json.load(open(os.path.join(DFN_DIR, "dfn3.json"), encoding="utf-8"))
        self.state = DF(sr=m["sr"], fft_size=m["fft_size"], hop_size=m["hop_size"], nb_bands=m["nb_erb"],
                        min_nb_erb_freqs=m["min_nb_freqs"])
        so = ort.SessionOptions()
        so.intra_op_num_threads = os.cpu_count() or 4
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(os.path.join(DFN_DIR, "dfn3.onnx"), so,
                                         providers=["CPUExecutionProvider"])

    def sr(self):
        return self.meta["sr"]

    def enhance(self, audio, atten_lim_db=None):
        """df.enhance.enhance(pad=True)와 같은 계산. audio: float32 1차원"""
        import numpy as np
        from libdf import erb, erb_norm, unit_norm
        m, st = self.meta, self.state
        n_fft, hop, nb_df, alpha = m["fft_size"], m["hop_size"], m["nb_df"], m["alpha"]
        orig = len(audio)
        x = np.pad(audio.astype(np.float32), (0, n_fft))[None]
        spec = st.analysis(x)                                                  # [1, T, F] 복소수
        erb_feat = erb_norm(erb(spec, st.erb_widths()), alpha)[:, None].astype(np.float32)
        sf_ = unit_norm(spec[..., :nb_df], alpha)
        spec_feat = np.stack([sf_.real, sf_.imag], -1)[:, None].astype(np.float32)
        spec_r = np.stack([spec.real, spec.imag], -1)[:, None].astype(np.float32)
        spec_m, coefs = self.sess.run(None, {"spec": spec_r, "erb_feat": erb_feat, "spec_feat": spec_feat})
        X = spec[0]                                                            # [T, F]
        C = coefs[0, ..., 0] + 1j * coefs[0, ..., 1]                           # [N, T, Fdf]
        N, la = m["df_order"], m["df_lookahead"]
        T = X.shape[0]
        Xp = np.pad(X[:, :nb_df], ((N - 1 - la, la), (0, 0)))
        Y = np.zeros((T, nb_df), np.complex64)
        for k in range(N):                                                     # deep filtering
            Y += Xp[k:k + T] * C[k]
        E = spec_m[0, 0, ..., 0] + 1j * spec_m[0, 0, ..., 1]
        E[:, :nb_df] = Y
        if atten_lim_db:
            lim = 10 ** (-abs(atten_lim_db) / 20)
            E = X * lim + E * (1 - lim)
        out = st.synthesis(E[None].astype(np.complex64))[0]
        d = n_fft - hop
        return out[d:orig + d]


def load_model(log=print):
    global _model
    with _lock:
        if _model is None:
            log("모델 불러오는 중... (처음 한 번만)")
            _model = _DFN()
    return _model


def denoise_array(audio, atten_lim_db, progress=None):
    """audio: float32 1차원 (48kHz). 긴 오디오는 조각 단위로 처리."""
    import numpy as np
    model = load_model()
    sr = model.sr()
    n = len(audio)
    chunk = int(CHUNK_SEC * sr)
    warm = int(WARMUP_SEC * sr)
    out = np.zeros_like(audio, dtype=np.float32)
    starts = list(range(0, n, chunk))
    for i, s in enumerate(starts):
        e = min(n, s + chunk)
        a, b = max(0, s - warm), min(n, e + warm)
        seg = model.enhance(audio[a:b], atten_lim_db)
        out[s:e] = seg[s - a: s - a + (e - s)]
        if progress:
            progress((i + 1) / len(starts))
    return out


# ---------------------------------------------------------------- pipeline
def output_path(src, fmt):
    base = os.path.splitext(src)[0] + "_clean"
    path, k = f"{base}.{fmt}", 2
    while os.path.exists(path):
        path, k = f"{base}({k}).{fmt}", k + 1
    return path


def process_file(src, strength="중", fmt="wav", log=print, progress=None):
    import soundfile as sf
    model = load_model(log)
    sr = model.sr()
    dst = output_path(src, fmt)
    with tempfile.TemporaryDirectory() as td:
        raw = os.path.join(td, "in.wav")
        cleaned = os.path.join(td, "clean.wav")
        # 1) 디코딩: 48kHz 모노, 80Hz 이하 웅웅거림(차량·지하철 저음) 제거
        run_ffmpeg(["-i", src, "-vn", "-ac", "1", "-ar", str(sr),
                    "-af", "highpass=f=80", "-c:a", "pcm_f32le", raw])
        data, _ = sf.read(raw, dtype="float32")
        log(f"  길이 {len(data) / sr / 60:.1f}분, 소음 제거 중...")
        # 2) DeepFilterNet 소음 제거
        enh = denoise_array(data.astype('float32'), STRENGTH[strength], progress)
        sf.write(cleaned, enh, sr, subtype="FLOAT")
        # 3) 음량 정리(듣기 편한 크기, 피크 방지) 후 저장
        af = "loudnorm=I=-16:TP=-1.5:LRA=11"
        codec = ["-c:a", "pcm_s16le", "-ar", str(sr)] if fmt == "wav" else \
                ["-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100"]
        run_ffmpeg(["-i", cleaned, "-af", af] + codec + [dst])
    return dst


def collect(paths):
    files = []
    for p in paths:
        p = p.strip().strip('"').strip("{}")
        if os.path.isdir(p):
            for root, _, names in os.walk(p):
                for nm in sorted(names):
                    if os.path.splitext(nm)[1].lower() in AUDIO_EXTS and "_clean" not in nm:
                        files.append(os.path.join(root, nm))
        elif os.path.isfile(p) and os.path.splitext(p)[1].lower() in AUDIO_EXTS:
            files.append(p)
    return list(dict.fromkeys(files))


# ---------------------------------------------------------------- GUI
def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    try:
        from tkinterdnd2 import TkinterDnD, DND_FILES
        root = TkinterDnD.Tk()
        dnd = True
    except Exception:
        root = tk.Tk()
        dnd = False

    root.title("녹음 노이즈 제거기")
    root.geometry("640x520")
    files = []
    busy = {"v": False}

    top = ttk.Frame(root, padding=10)
    top.pack(fill="both", expand=True)

    hint = "여기에 녹음 파일이나 폴더를 끌어다 놓으세요" if dnd else "아래 버튼으로 파일을 추가하세요"
    ttk.Label(top, text=hint, font=("맑은 고딕", 11, "bold")).pack(anchor="w")

    lst = tk.Listbox(top, height=10, selectmode="extended")
    lst.pack(fill="both", expand=True, pady=6)

    def add(paths):
        for f in collect(paths):
            if f not in files:
                files.append(f)
                lst.insert("end", f)

    if dnd:
        lst.drop_target_register(DND_FILES)
        lst.dnd_bind("<<Drop>>", lambda e: add(root.tk.splitlist(e.data)))

    btns = ttk.Frame(top)
    btns.pack(fill="x")
    ttk.Button(btns, text="파일 추가", command=lambda: add(filedialog.askopenfilenames(
        filetypes=[("오디오", " ".join("*" + x for x in AUDIO_EXTS)), ("모든 파일", "*.*")]))).pack(side="left")
    ttk.Button(btns, text="폴더 추가", command=lambda: add([filedialog.askdirectory()])).pack(side="left", padx=4)

    def clear():
        if not busy["v"]:
            files.clear()
            lst.delete(0, "end")
    ttk.Button(btns, text="목록 비우기", command=clear).pack(side="left")

    opt = ttk.Frame(top)
    opt.pack(fill="x", pady=8)
    ttk.Label(opt, text="제거 강도:").pack(side="left")
    strength = tk.StringVar(value="중")
    for s, tip in (("약", "약(목소리 보존 우선)"), ("중", "중(권장)"), ("강", "강(소음 심할 때)")):
        ttk.Radiobutton(opt, text=tip, value=s, variable=strength).pack(side="left", padx=3)
    ttk.Label(opt, text="   저장:").pack(side="left")
    fmt = tk.StringVar(value="wav")
    ttk.Radiobutton(opt, text="WAV", value="wav", variable=fmt).pack(side="left")
    ttk.Radiobutton(opt, text="MP3", value="mp3", variable=fmt).pack(side="left")

    pbar = ttk.Progressbar(top, maximum=1.0)
    pbar.pack(fill="x")
    logbox = tk.Text(top, height=8, state="disabled")
    logbox.pack(fill="both", expand=True, pady=6)

    def log(msg):
        def _():
            logbox.configure(state="normal")
            logbox.insert("end", msg + "\n")
            logbox.see("end")
            logbox.configure(state="disabled")
        root.after(0, _)

    def worker(todo, st, ft):
        ok = 0
        for i, f in enumerate(todo):
            log(f"[{i + 1}/{len(todo)}] {os.path.basename(f)}")
            try:
                dst = process_file(f, st, ft, log,
                                   lambda p, i=i: root.after(0, pbar.configure,
                                                             {"value": (i + p) / len(todo)}))
                log(f"  완료 → {os.path.basename(dst)}")
                ok += 1
            except Exception as e:
                log(f"  실패: {e}")
                traceback.print_exc()
        root.after(0, pbar.configure, {"value": 1.0})
        log(f"끝! {ok}/{len(todo)}개 처리됨 (원본과 같은 폴더에 저장)")
        busy["v"] = False
        root.after(0, start_btn.configure, {"state": "normal"})

    def start():
        if busy["v"]:
            return
        if not files:
            messagebox.showinfo("알림", "처리할 파일을 먼저 추가하세요.")
            return
        busy["v"] = True
        start_btn.configure(state="disabled")
        pbar.configure(value=0)
        threading.Thread(target=worker, args=(list(files), strength.get(), fmt.get()),
                         daemon=True).start()

    start_btn = ttk.Button(top, text="노이즈 제거 시작", command=start)
    start_btn.pack(fill="x", ipady=6)

    if len(sys.argv) > 1:
        add(sys.argv[1:])
    root.mainloop()


# ---------------------------------------------------------------- CLI
def run_cli(argv):
    ap = argparse.ArgumentParser(description="녹음 노이즈 제거")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--strength", choices=list(STRENGTH), default="중")
    ap.add_argument("--format", choices=["wav", "mp3"], default="wav")
    a = ap.parse_args(argv)
    todo = collect(a.paths)
    if not todo:
        print("처리할 오디오 파일이 없습니다.")
        return 1
    for i, f in enumerate(todo):
        print(f"[{i + 1}/{len(todo)}] {f}")
        print("  완료 →", process_file(f, a.strength, a.format))
    return 0


if __name__ == "__main__":
    if "--cli" in sys.argv:
        sys.argv.remove("--cli")
        sys.exit(run_cli(sys.argv[1:]))
    run_gui()
