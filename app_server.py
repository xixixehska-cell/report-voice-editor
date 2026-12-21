"""리포트 음성 편집기 - 새 화면(web/)과 편집 엔진(report_editor.py) 사이의 연결
화면은 무엇을 고칠지만 보내고, 자르고 붙이는 계산은 모두 엔진이 함. 그래서 들은 소리와 저장한 파일이 같음.
이 PC 안(127.0.0.1)에서만 열리고, 실행할 때마다 바뀌는 열쇠가 있어야 응답함."""
import copy
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np

import report_editor as core

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
PEAK = 60                                  # 파형 한 점이 되는 소리 조각 수 (48000/60 = 1초에 800점)
PROJ_EXT = ".편집정보.json"
EDIT_KEYS = ("take", "ds", "de", "keep", "gap", "xcuts")
JOBS_KEPT = 10
JOBS_LOCK = threading.Lock()               # 창마다 작업이 따로라 목록은 차례로 고쳐 씀
CUTS_MAX = 5400                            # 바로 다시 들을 수 있게 메모리에 두는 녹음 길이(초)


def data_dir():
    """지난 작업 목록을 두는 자리 (녹음은 복사하지 않고 파일 위치만 기억)"""
    base = os.environ.get("RVE_DATA") or (os.path.join(os.environ["APPDATA"], "ReportVoiceEditor")
                                          if os.environ.get("APPDATA") else os.path.expanduser("~/.report-voice-editor"))
    os.makedirs(base, exist_ok=True)
    return base


def stem_of(path):
    return os.path.splitext(os.path.basename(path))[0]


def work_dir(id):
    """자동 편집 결과를 두는 작업 폴더. 녹음 폴더에는 저장을 눌러야 씀"""
    return os.path.join(data_dir(), "작업", id)


def title_of(script, fallback):
    """창 제목·지난 작업 이름: 원고 첫 문장 앞부분"""
    try:
        items = core.parse_script(script or "")
    except Exception:
        items = []
    first = next((it["text"].strip(' "“”') for it in items if it["text"].strip()), "")
    return (first[:22] + "…" if len(first) > 23 else first) or fallback


def clean_name(s):
    return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\r\n\t]', " ", s or "")).strip()


def reporter_name(script):
    """원고 끝 인사 'OO뉴스 홍길동입니다' / '홍길동 기자입니다'에서 기자 이름"""
    tail = [x.strip() for x in (script or "").split("\n") if x.strip()][-6:]     # 끝 인사·바이라인은 원고 끝에
    for l in reversed(tail):
        m = re.search(r"(?:TV|tv|뉴스|방송|경제|일보|미디어)\s+([가-힣]{2,4})입니다[.!]?\s*$", l) or \
            re.search(r"(?:^|\s)([가-힣]{2,4})\s*기자입니다[.!]?\s*$", l) or \
            re.search(r"^[\[(【]\s*([가-힣]{2,4})\s*기자\b", l)                 # [ 홍길동 기자 / 메일 ]
        if m:
            return m[1]
    return ""


def duration(path):
    """파일 길이(초). 못 읽으면 None"""
    try:
        import soundfile as sf
        i = sf.info(path)
        return i.frames / i.samplerate
    except Exception:
        pass
    try:
        r = subprocess.run([core.find_ffmpeg(), "-hide_banner", "-i", path], capture_output=True,
                           creationflags=core.NO_WINDOW)
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr.decode("utf-8", "replace"))
        return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None
    except Exception:
        return None


def peaks(audio):
    n = len(audio) // PEAK
    if not n:
        return b""
    a = audio[:n * PEAK].reshape(n, PEAK)          # 한 시간짜리도 메모리를 더 쓰지 않게 사본 없이
    env = np.maximum(a.max(1), -a.min(1))
    ref = max(float(np.percentile(env, 99.5)), 1e-4)
    return (np.clip(env / ref, 0, 1) * 255).astype(np.uint8).tobytes()


def wav_bytes(audio):
    import soundfile as sf
    b = io.BytesIO()
    sf.write(b, np.clip(audio, -1, 1), core.SR, format="WAV", subtype="PCM_16")
    return b.getvalue()


def script_lines(text):
    """원고 줄 목록. 문장 나누기는 엔진과 같고, 화면에 보일 소속만 덧붙임"""
    items = core.parse_script(text)
    roles = []
    for l in text.replace("\r", "").split("\n"):
        if l.strip().startswith("▶"):
            p = re.split(r"[/,]", l.strip().lstrip("▶ "), maxsplit=1)
            roles.append(p[1].strip() if len(p) > 1 else "")
    out, no, iv = [], 0, 0
    for it in items:
        if it["type"] == "reporter":
            no += 1
            out.append({"kind": "dub", "no": no, "text": it["text"]})
        else:
            iv += 1
            out.append({"kind": "interview", "no": iv, "text": it["text"], "name": it["speaker"],
                        "role": roles[iv - 1] if iv <= len(roles) else ""})
    return out


def nums_of(proj, k):
    """문장 k의 숫자들 [{expr, read, heard?}]"""
    st = proj["sentences"][k]
    if proj.get("kind") == "interview":
        return proj.get("nums", []) if k == 0 else []
    take = st["take"] if st.get("take") is not None else st.get("auto_take")
    return st["takes"][take].get("nums", []) if take is not None and st["takes"] else []


def issue_of(proj, k):
    """들어볼 곳인지 + 숫자 확인. 다르게 읽은 것 같은 숫자만 확인할 곳에 올림 (맞게 읽은 숫자는 원고 옆 표시만)"""
    base = _issue_of(proj, k)
    bad = [n for n in nums_of(proj, k) if n.get("heard")]
    if not bad:
        return base
    notes = [f"숫자 확인 · 원고 {n['expr']} / 녹음 {n['heard']}" for n in bad]
    return {"text": " ".join(([base["text"]] if base else []) + notes), "warn": True}


def _issue_of(proj, k):
    """들어볼 곳인지. 기준은 엔진의 편집 리포트와 같음: (이유, 주의 여부) 또는 None"""
    st = proj["sentences"][k]
    auto = st.get("auto_take")
    if proj.get("kind") == "interview":
        why = []
        if k:
            a, b = (proj["sentences"][j]["takes"][0] for j in (k - 1, k))
            why.append("원고 순서에 맞춰 녹음 앞쪽에서 가져왔습니다." if b["s"] < a["e"]
                       else f"앞말과 사이에 있던 {b['s'] - a['e']:.1f}초를 뺐습니다.")
        bad = k == 0 and st["takes"][0]["loss"] > core.IV_OK
        if bad:
            why.append("원고와 덜 맞습니다. 들어보세요.")
        return {"text": " ".join(why), "warn": bad} if why else None
    if auto is None:
        return {"text": "더빙 녹음에서 이 문장을 찾지 못했습니다.", "warn": True}
    t = st["takes"][auto]
    if t["loss"] > core.CTC_OK:
        return {"text": "원고와 덜 맞습니다. 들어보세요.", "warn": True}
    if t["drops"]:
        said = ", ".join(f"“{x}”" for x in t.get("drop_text", {}).values() if x)
        return {"text": "다시 읽은 앞쪽을 잘랐습니다" + (f": {said}" if said else "."), "warn": False}
    return None


class Cancelled(Exception):
    pass


def plain(e):
    """화면에 보여 줄 오류 문장. 엔진이 쓴 우리말은 그대로, 나머지는 할 일이 보이게"""
    msg = str(e).strip()
    if isinstance(e, RuntimeError) and re.search("[가-힣]", msg) and not msg.startswith("Error"):
        if msg.startswith("오디오를 읽을 수 없습니다"):
            return "소리를 읽을 수 없는 파일이 있습니다. 다른 파일로 바꿔 주세요."
        return msg.split("\n")[0]
    if isinstance(e, PermissionError) or msg.startswith("Error opening"):
        return "이 폴더에 파일을 쓸 수 없습니다. 폴더가 읽기 전용인지, 남은 공간이 있는지 확인해 주세요."
    if isinstance(e, OSError):
        return f"파일을 읽거나 쓰지 못했습니다. ({e.strerror or type(e).__name__})"
    return f"처리하지 못했습니다. ({type(e).__name__}: {msg[:120]})"


class Editor:
    """지금 열어 둔 작업 하나"""

    def __init__(self):
        self.lock = threading.RLock()
        self.cuts = OrderedDict()          # 소리 묶음 (원본·설정·넣은 녹음이 같으면 다시 씀)
        self.job = None
        self.run = self.thread = None
        self.dirty, self.dirty_n = False, 0
        self.raw_peaks = OrderedDict()
        self.chosen = set()                # 화면에서 고른 파일: 처리 전에도 파형을 보여 줌

    # ------------------------------------------------------------ 처리
    def start(self, script, dub, ivs, denoise, clarity):
        for p in [dub, *ivs]:
            if p and not os.path.isfile(p):
                raise RuntimeError(f"파일을 찾을 수 없습니다: {os.path.basename(p)}")
        with self.lock:
            if self.run and self.run["state"] == "running" and not self.run["cancel"]:
                raise RuntimeError("이미 처리하고 있습니다.")
            before = self.thread
            run = self.run = {"state": "running", "step": 0, "text": "원고 읽는 중", "part": None, "unit": "",
                              "input": dub or (ivs[0] if ivs else None), "files": [p for p in [dub, *ivs] if p],
                              "script": script, "dub": dub, "t0": time.time(), "cancel": False, "error": ""}
            self.thread = threading.Thread(target=self._work, args=(before, run, script, dub, ivs, denoise, clarity),
                                           daemon=True)
            self.thread.start()

    def _work(self, before, run, script, dub, ivs, denoise, clarity):
        inputs = {os.path.basename(p): p for p in [dub, *ivs] if p}
        id = secrets.token_hex(6)
        folder, made = work_dir(id), []        # made: 이번 처리가 만든 파일 (엔진이 알려 준 이름)

        def check():
            if run["cancel"]:
                raise Cancelled()

        def progress(i, text):
            check()
            run.update(step=i, text=text, part=None)

        def log(msg):
            m = re.search(r"완료 → (.+\.wav) \(|편집 리포트: (.+\.txt)$", msg)
            if m:
                p = os.path.join(folder, m[1] or m[2])
                made.extend([p, core.project_path(p)] if m[1] else [p])
            check()
            m = re.search(r"(\d+)/(\d+) (조각|문장)", msg)
            if m:
                run.update(part=[int(m[1]), int(m[2])], unit=m[3])
            m = re.search(r"받아쓰는 중: (.+)$", msg)
            if m and m[1] in inputs:
                run.update(input=inputs[m[1]], part=None)

        try:
            if before:                         # 취소한 앞 작업이 멈출 때까지
                before.join()
            check()
            outs, _ = core.edit_report(script, dub, ivs, log, iv_denoise=denoise, iv_clarity=clarity, progress=progress,
                                       out_dir=folder)
            for o in outs:                     # 작업 폴더에는 편집 정보와 기록만: 소리는 저장할 때 만듦
                if o.endswith(".wav"):
                    os.remove(o)
            job = {"script": script, "dub": dub, "interviews": ivs, "denoise": denoise, "clarity": clarity,
                   "projects": [o for o in outs if o.endswith(PROJ_EXT)],
                   "report": next((o for o in outs if o.endswith(".txt")), None), "time": time.time(),
                   "id": id, "saved": {}}
            if not any(st["take"] is not None for p in job["projects"] for st in core.load_project(p)["sentences"]):
                shutil.rmtree(folder, ignore_errors=True)       # 방금 만든 빈 결과는 남기지 않음
                raise RuntimeError("녹음에서 원고와 맞는 말을 찾지 못했습니다. 원고와 파일이 같은 리포트인지 확인해 주세요.")
            with self.lock:                    # 취소와 완료가 겹치면 둘 중 하나만
                check()
                self.load(job)
                self.remember()
                run["state"] = "done"
        except Cancelled:
            shutil.rmtree(folder, ignore_errors=True)    # 취소한 처리의 작업 폴더는 통째로 치움
            run["state"] = "cancelled"
        except Exception as e:
            traceback.print_exc()
            shutil.rmtree(folder, ignore_errors=True)
            run.update(state="error", error=plain(e))

    def cancel(self):
        """취소. 이미 끝났으면 done=True → 화면이 결과를 엶"""
        with self.lock:
            r = self.run
            if r and r["state"] == "running":
                r["cancel"] = True
            return {"done": bool(r) and r["state"] == "done"}

    def finish(self, timeout=90):
        """창을 닫기 전: 처리는 취소하고, 저장 중이면 끝날 때까지 기다림"""
        self.cancel()
        if self.thread:
            self.thread.join(timeout)
        with self.lock:
            self.dirty = False

    def task(self):
        r = self.run
        if not r:
            return {"role": "job", "state": "done"}
        return {"role": "job", "state": r["state"], "script": r["script"], "dub": r["dub"],
                "interviews": [p for p in r["files"] if p != r["dub"]], "title": title_of(r["script"], stem_of(r["files"][0]))}

    def progress(self):
        r = self.run
        if not r:
            return {"state": "none"}
        return {k: r[k] for k in ("state", "step", "text", "part", "unit", "input", "error")} | {
            "elapsed": time.time() - r["t0"]}

    # ------------------------------------------------------------ 작업 열기
    def load(self, job):
        files, lines = OrderedDict(), script_lines(job["script"]) if job["script"].strip() else []
        ivl = [l for l in lines if l["kind"] == "interview"]
        for p in job["projects"]:
            proj = core.load_project(p)
            for q in [proj["dub"]] + [x["file"] for x in proj.get("extra", [])]:
                if not os.path.isfile(q):
                    raise RuntimeError(f"원본 녹음을 찾을 수 없습니다: {q}")
            if proj.get("kind") == "interview":
                ln = next((l for l in ivl if l["text"] == proj.get("quote") and "file" not in l), None)
                if ln is None:             # ▶ 표시 없이 인용구만 붙여넣었거나, 편집정보 파일만 연 경우
                    if job["script"].strip() and not ivl:
                        lines.clear()
                    ln = {"kind": "interview", "no": len(files) + 1, "text": proj.get("quote", ""),
                          "name": proj.get("speaker") or "인터뷰", "role": ""}
                    lines.append(ln)
                key = f"iv{ln['no']}"
                ln["file"] = key
            else:
                key = "dub"
                if not any(l["kind"] == "dub" for l in lines):
                    lines += [{"kind": "dub", "no": i + 1, "text": s["text"]} for i, s in enumerate(proj["sentences"])]
                for l in lines:
                    if l["kind"] == "dub":
                        l["file"] = "dub"
            files[key] = {"path": p, "proj": proj, "rev": 0, "audio": None}
        if not files:
            raise RuntimeError("원고와 맞는 녹음을 찾지 못했습니다. 원고와 파일이 맞는지 확인해 주세요.")
        with self.lock:
            self.job = {"checked": {}, "skip": [], "saved": {}, **job, "lines": lines, "files": files}
            self.dirty = False

    def open(self, id=None, path=None):
        if path:
            try:
                proj = core.load_project(path)
            except ValueError:
                proj = None
            if not isinstance(proj, dict) or "sentences" not in proj or "dub" not in proj:
                raise RuntimeError("편집정보 파일이 아닙니다. 이름이 ‘.편집정보.json’으로 끝나는 파일을 골라 주세요.")
            iv = proj.get("kind") == "interview"
            job = {"script": "", "dub": None if iv else proj["dub"], "interviews": [proj["dub"]] if iv else [],
                   "denoise": proj.get("denoise", "끄기"), "clarity": proj.get("clarity", "끄기"),
                   "projects": [path], "report": None, "time": time.time(), "id": secrets.token_hex(6)}
        else:
            job = next((j for j in self.jobs() if j["id"] == id), None)
            if not job:
                raise RuntimeError("지난 작업을 찾을 수 없습니다.")
        self.load(job)
        if path:                               # 저장해 둔 편집정보를 열면, 다시 저장할 때 그 소리 파일에 덮어씀
            wav = path[:-len(PROJ_EXT)] + ".wav"
            self.job["saved"] = {k: wav for k in self.job["files"]} if os.path.isfile(wav) else {}

    def cutter(self, proj):
        key = json.dumps([proj["dub"], proj.get("denoise"), proj.get("clarity"), proj.get("extra")])
        if key not in self.cuts:
            self.cuts[key] = core.project_cutter(proj, lambda m: None)
            while len(self.cuts) > 1 and sum(len(c.a) for c in self.cuts.values()) > CUTS_MAX * core.SR:
                self.cuts.popitem(last=False)
        self.cuts.move_to_end(key)
        return self.cuts[key]

    # ------------------------------------------------------------ 화면에 주는 모양
    def view(self):
        with self.lock:
            j = self.job
            if not j:
                raise RuntimeError("열린 작업이 없습니다.")
            main = j["dub"] or (j["interviews"] or [next(iter(j["files"].values()))["proj"]["dub"]])[0]
            return {"title": title_of(j["script"] or self.script_from(j["lines"]), stem_of(main)), "lines": j["lines"], "script": j["script"] or self.script_from(j["lines"]),
                    "inputs": {"dub": self.info(j["dub"]) if j["dub"] else None,
                               "interviews": [self.info(p) for p in j["interviews"]]},
                    "denoise": j["denoise"], "clarity": j["clarity"], "folder": self.folder(), "report": bool(j["report"]),
                    "skip": j["skip"],
                    "files": {k: self.file_view(k) for k in j["files"]}}

    def file_view(self, key):
        f = self.job["files"][key]
        p = f["proj"]
        iv = p.get("kind") == "interview"
        seen = self.job["checked"].get(key, [])
        sents = []
        for k, s in enumerate(p["sentences"]):
            sents.append({"text": s["text"], "auto_take": s.get("auto_take", s["take"]), "issue": issue_of(p, k),
                          "nums": [{"expr": n["expr"], "read": n["read"]} for n in nums_of(p, k) if not n.get("heard")],
                          "takes": [{"s": t["s"], "e": t["e"], "warn": t["loss"] > (core.IV_OK if iv else core.CTC_OK),
                                     "drops": [{"u": u, "s": p["units"][u][0], "e": p["units"][u][1],
                                                "text": t.get("drop_text", {}).get(str(u), "")} for u in t["drops"]],
                                     "name": os.path.basename(t["file"]) if t.get("file") else ""} for t in s["takes"]]})
        edits = {"tail": p.get("tail"), "denoise": p.get("denoise", "끄기"), "clarity": p.get("clarity", "끄기"),
                 "rows": [{"take": s.get("drop_take") if s.get("dropped") else s["take"], "ds": s.get("ds", 0.0),
                           "de": s.get("de", 0.0), "keep": s.get("keep", []), "gap": s.get("gap"),
                           "xcuts": s.get("xcuts", []), "dropped": bool(s.get("dropped")),
                           "confirmed": bool(seen[k] if k < len(seen) else s.get("confirmed"))}
                          for k, s in enumerate(p["sentences"])]}
        out = self.saved_path(key)
        return {"kind": "interview" if iv else "dub", "name": self.save_name(key), "source": os.path.basename(p["dub"]),
                "savedName": os.path.basename(out) if out else None,
                "sentences": sents, "edits": edits, "duration": len(self.cutter(p).a) / core.SR} | self.render(key, edits)

    @staticmethod
    def script_from(lines):
        """편집정보 파일만 연 경우: 다시 처리할 수 있게 원고를 되살림"""
        return "\n".join(l["text"] if l["kind"] == "dub" else f"\n▶ {l['name']}\n- \"{l['text']}\"\n" for l in lines).strip()

    @staticmethod
    def base(path):
        return re.sub(r"_수정(\(\d+\))?$", "", os.path.basename(path).replace(PROJ_EXT, ""))

    def info(self, path):
        self.chosen.add(path)
        return {"path": path, "name": os.path.basename(path), "duration": duration(path)}

    def folder(self):
        """저장할 곳: 녹음이 있는 폴더"""
        j = self.job
        main = j["dub"] or (j["interviews"] or [next(iter(j["files"].values()))["proj"]["dub"]])[0]
        return os.path.dirname(main)

    def save_name(self, key):
        """저장할 이름(확장자 없이): '기자 더빙', '이름 직함 인터뷰'. 같은 이름이 겹치면 번호"""
        j = self.job
        if key == "dub":
            who = reporter_name(j["script"] or self.script_from(j["lines"]))
            return clean_name(f"{who} 더빙")
        names = {}
        for k in j["files"]:
            if k == "dub":
                continue
            ln = next((l for l in j["lines"] if l.get("file") == k), {})
            n = clean_name(f"{ln.get('name') or ''} {ln.get('role') or ''} 인터뷰")
            same = sum(1 for v in names.values() if re.sub(r" \d+$", "", v) == n)
            names[k] = f"{n} {same + 1}" if same else n
        return names.get(key, "인터뷰")

    def saved_path(self, key):
        p = self.job.get("saved", {}).get(key)
        return p if p and os.path.isfile(p) else None

    # ------------------------------------------------------------ 편집
    def edited(self, key, edits):
        """화면에서 온 고친 값을 편집 정보에 입힘. 모르는 값은 받지 않음"""
        proj = copy.deepcopy(self.job["files"][key]["proj"])
        if len(edits["rows"]) != len(proj["sentences"]):
            raise RuntimeError("문장 수가 맞지 않습니다.")
        for st, r in zip(proj["sentences"], edits["rows"]):
            for k in EDIT_KEYS:
                st[k] = r[k]
            if st["take"] is not None and not 0 <= st["take"] < len(st["takes"]):
                raise RuntimeError("없는 녹음 번호입니다.")
            for k in ("dropped", "drop_take", "confirmed"):
                st.pop(k, None)
            if r.get("dropped"):
                st.update(dropped=True, drop_take=st["take"], take=None)
            if r.get("confirmed"):
                st["confirmed"] = True
        proj["tail"] = edits.get("tail")
        if proj.get("kind") == "interview":
            for k in ("denoise", "clarity"):
                if edits[k] not in core.LEVELS:
                    raise RuntimeError("없는 설정입니다.")
                proj[k] = edits[k]
        return proj

    def render(self, key, edits):
        with self.lock:
            f = self.job["files"][key]
            proj = self.edited(key, edits)
            audio, info = core.render_dub(proj, self.cutter(proj))
            f["rev"] += 1
            f["audio"] = audio
            return {"info": info, "total": len(audio) / core.SR, "rev": f["rev"]}

    def audio(self, key, rev):
        with self.lock:
            f = self.job["files"][key]
            if f["rev"] != rev:
                return None
            a = f["audio"]
        return wav_bytes(a)

    def source(self, key, edits=None):
        with self.lock:
            f = self.job["files"][key]
            return self.cutter(self.edited(key, edits) if edits else f["proj"])

    def add_recording(self, key, k, path):
        with self.lock:
            f = self.job["files"][key]
            proj = copy.deepcopy(f["proj"])
        take = core.add_recording(proj, k, path, lambda m: None)
        with self.lock:
            f["proj"] = proj
            return {"take": take, "file": self.file_view(key)}

    def add_interview(self, no, path):
        """건너뛴 인용구에 녹음을 넣음: 엔진의 '인터뷰만 편집'을 그 인용구 하나로 돌림"""
        ln = next(l for l in self.job["lines"] if l["kind"] == "interview" and l["no"] == no)
        outs, _ = core.edit_report(f"▶ {ln['name']}\n- \"{ln['text']}\"", None, [path], lambda m: None,
                                   iv_denoise=self.job["denoise"], iv_clarity=self.job["clarity"],
                                   out_dir=work_dir(self.job["id"]))
        proj = next((o for o in outs if o.endswith(PROJ_EXT)), None)
        for o in outs:                           # 소리와 인용구 하나짜리 리포트는 남기지 않음
            if not proj or not o.endswith(PROJ_EXT):
                os.remove(o)
        if not proj:
            raise RuntimeError("이 파일에서 인용구를 찾지 못했습니다.")
        with self.lock:
            j = self.job
            j["projects"] = j["projects"] + [proj]
            j["files"][f"iv{no}"] = {"path": proj, "proj": core.load_project(proj), "rev": 0, "audio": None}
            ln["file"] = f"iv{no}"
            if path not in j["interviews"]:
                j["interviews"] = j["interviews"] + [path]
            self.remember()
            return {"key": f"iv{no}", "file": self.file_view(f"iv{no}"), "interviews": [self.info(p) for p in j["interviews"]]}

    def check(self, checked, skip):
        """확인을 마친 곳을 기억. 소리는 그대로라 파일이 아니라 작업 목록에 둠"""
        with self.lock:
            self.job.update(checked=checked, skip=skip)
            self.remember()
        return {}

    def new_name(self, key, taken=()):
        """저장할 곳. 이 작업에서 이미 저장한 파일이면 그 파일에 덮어쓰고,
        처음이면 '기자 더빙.wav'처럼. 다른 리포트 파일과 이름이 겹치면 번호를 붙임"""
        out = self.saved_path(key)
        if out:
            return out
        base, k = os.path.join(self.folder(), self.save_name(key)), 2
        out = base + ".wav"
        while out in taken or os.path.exists(out) or os.path.exists(core.project_path(out)):
            out, k = f"{base} ({k}).wav", k + 1
        return out

    def save(self, files):
        """저장을 눌렀을 때만 녹음 폴더에 소리 파일과 편집정보를 씀. 원본은 그대로 둠.
        임시 이름으로 다 쓴 뒤 이름을 바꿈 → 도중에 실패해도 반쪽짜리 파일이 남지 않음"""
        done, ready, temp, moved = [], [], [], []
        with self.lock:
            try:
                for key, edits in files.items():
                    proj = self.edited(key, edits)
                    audio, _ = core.render_dub(proj, self.cutter(proj))
                    out = self.new_name(key, [r[2] for r in ready])
                    pair = [(out[:-4] + ".저장중.wav", out), (core.project_path(out) + ".저장중", core.project_path(out))]
                    temp += [t for t, _ in pair]
                    core.save_wav(pair[0][0], audio)
                    core.save_project(core.without_unused_recordings(proj), pair[1][0])
                    ready.append((key, proj, out, pair, len(audio) / core.SR))
                for *_, pair, _ in ready:
                    for t, p in pair:
                        os.replace(t, p)
                        moved.append(p)
            except BaseException:
                for p in moved:                  # 하나라도 실패하면 이번 저장은 없던 일로
                    os.remove(p)
                raise
            finally:
                for t in temp:
                    if os.path.exists(t):
                        os.remove(t)
            for key, proj, out, _, dur in ready:
                f = self.job["files"][key]
                f["proj"] = proj
                try:                             # 지난 작업으로 다시 열면 저장한 편집이 보이게
                    core.save_project(proj, f["path"])
                except OSError:
                    traceback.print_exc()
                self.job["saved"] = {**self.job.get("saved", {}), key: out}
                done.append({"key": key, "name": os.path.basename(out), "dur": dur})
            self.remember()
        return {"files": done, "folder": self.folder()}

    # ------------------------------------------------------------ 지난 작업
    def jobs(self):
        try:
            with open(os.path.join(data_dir(), "jobs.json"), encoding="utf-8") as fp:
                return [j for j in json.load(fp) if all(os.path.isfile(p) for p in j["projects"])]
        except (OSError, ValueError, KeyError):
            return []

    def remember(self):
        j = {k: self.job[k] for k in ("id", "script", "dub", "interviews", "denoise", "clarity", "projects", "report", "time",
                                       "checked", "skip", "saved")}
        path = os.path.join(data_dir(), "jobs.json")
        with JOBS_LOCK:
            js = [j] + [x for x in self.jobs() if x["id"] != j["id"]]
            try:
                with open(path + ".part", "w", encoding="utf-8") as fp:
                    json.dump(js[:JOBS_KEPT], fp, ensure_ascii=False)
                os.replace(path + ".part", path)
            except OSError:
                traceback.print_exc()          # 목록을 못 남겨도 편집은 계속됨
                return
            keep = {x["id"] for x in js[:JOBS_KEPT]}
            root = os.path.join(data_dir(), "작업")
            for d in os.listdir(root) if os.path.isdir(root) else []:
                p = os.path.join(root, d)          # 목록에서 밀려난 작업 폴더 (다른 창이 처리 중일 수 있어 하루 지난 것만)
                if d not in keep and re.fullmatch(r"[0-9a-f]{12}", d) and time.time() - os.path.getmtime(p) > 86400:
                    shutil.rmtree(p, ignore_errors=True)

    def recent(self):
        out = []
        for j in self.jobs()[:3]:
            main = j["dub"] or (j["interviews"] or j["projects"])[0]
            out.append({"id": j["id"], "title": title_of(j["script"], stem_of(main)), "time": j["time"]})
        return out


class Host:
    """창 하나가 해 주는 일. 실제 창은 report_editor_app.py가 넣어 줌"""

    def pick(self, kind, multiple):
        return []

    def quit(self):
        pass

    def front(self):
        """이 창을 맨 앞으로"""

    def wake(self):
        """처리가 끝났다고 화면에 알림 (가려진 창은 시계가 멈춰 스스로 못 알아챔)"""

    def job_window(self):
        """리포트 하나를 열 새 창의 Host"""
        return Host()

    def launch(self, srv):
        """새 창에 srv.url을 띄움"""


class Desk:
    """입력 창 하나와, 리포트마다 하나씩 열리는 편집 창. 처리는 한 번에 하나만 함"""

    def __init__(self, host):
        self.host, self.lock = host, threading.RLock()
        self.open_jobs = []                    # 열려 있는 편집 창의 서버
        self.last = None                       # 마지막으로 처리를 시작한 편집기
        self.server = make_server(host, desk=self)

    def running(self):
        r = self.last and self.last.run
        return bool(r) and r["state"] == "running" and not r["cancel"]

    def status(self):
        r = self.last and self.last.run
        return {"running": self.running(), "error": r["error"] if r else ""}

    def show(self, ed):
        srv = make_server(self.host.job_window(), ed, self)
        self.open_jobs.append(srv)
        srv.host.launch(srv)

    def start(self, **o):
        with self.lock:
            if self.running():
                raise RuntimeError("앞 리포트를 아직 처리하고 있습니다.")
            ed = Editor()
            ed.thread = self.last and self.last.thread     # 취소한 앞 처리가 멈춘 뒤에 시작
            ed.start(**o)
            self.last = ed
            self.show(ed)
            threading.Thread(target=lambda: (ed.thread.join(), self.host.wake()), daemon=True).start()

    def open(self, id=None, path=None):
        with self.lock:
            for s in self.open_jobs:           # 이미 열려 있으면 그 창을 앞으로
                j = s.editor.job
                if j and (j["id"] == id if id else os.path.abspath(path) in map(os.path.abspath, j["projects"])):
                    return s.host.front()
            ed = Editor()
            ed.open(id, path)
            self.show(ed)

    def closed(self, srv):
        with self.lock:
            if srv in self.open_jobs:
                self.open_jobs.remove(srv)
            ed = srv.editor                    # 닫은 창의 소리는 메모리에서 내림
            ed.job = None
            ed.cuts.clear()
            ed.raw_peaks.clear()
        threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()), daemon=True).start()


def reveal(path):
    """폴더나 리포트 파일을 이 PC의 기본 프로그램으로 열기"""
    if os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def make_server(host, editor=None, desk=None):
    """창 하나의 서버. editor가 없으면 입력 창"""
    ed, token = editor or Editor(), secrets.token_urlsafe(24)

    def api(name, b):
        if name == "task":                      # 이 창이 맡은 일
            return ed.task() if editor else {"role": "input"}
        if name == "status":
            return desk.status()
        if name == "desk":
            desk.host.front()
            return {}
        if name == "check":
            return ed.check(b["checked"], b["skip"])
        if name == "names":
            return {k: os.path.basename(ed.new_name(k)) for k in b["files"]}
        if name == "parse":
            ls = script_lines(b["script"])
            if b.get("full"):
                return {"lines": ls}
            return {"reporter": sum(l["kind"] == "dub" for l in ls),
                    "interviews": [l["name"] for l in ls if l["kind"] == "interview"]}
        if name == "pick":
            return [ed.info(p) for p in host.pick(b["kind"], bool(b.get("multiple")))]
        if name == "info":
            return [ed.info(p) for p in b["paths"] if os.path.isfile(p)]
        if name == "start":
            desk.start(script=b["script"], dub=b.get("dub"), ivs=b.get("interviews", []), denoise=b["denoise"],
                       clarity=b["clarity"])
            return {}
        if name == "progress":
            return ed.progress()
        if name == "cancel":
            return ed.cancel()
        if name == "recent":
            return ed.recent()
        if name == "open":
            desk.open(b.get("id"), b.get("path"))
            return {}
        if name == "job":
            return ed.view()
        if name == "render":
            return ed.render(b["file"], b["edits"])
        if name == "sound":                     # 잡음 제거·또렷하게를 바꿈 (처음 고른 설정은 오래 걸림)
            ed.source(b["file"], b["edits"])
            return ed.render(b["file"], b["edits"])
        if name == "add_recording":
            return ed.add_recording(b["file"], b["k"], b["path"])
        if name == "add_interview":
            return ed.add_interview(b["no"], b["path"])
        if name == "save":
            return ed.save(b["files"])
        if name == "dirty":
            with ed.lock:                       # 늦게 도착한 옛 소식은 무시 (n: 시각. 화면을 새로 열어도 커짐)
                if b["n"] > ed.dirty_n:
                    ed.dirty, ed.dirty_n = bool(b["dirty"]), b["n"]
            return {}
        if name == "quit":                      # 저장하지 않고 닫기로 한 경우
            host.quit()
            return {}
        if name == "reveal":
            reveal(ed.job["report"] if b["what"] == "report" else ed.folder())
            return {}
        raise KeyError(name)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def here(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def allowed(self):
            """다른 웹페이지나 프로그램이 이 주소로 녹음을 읽어 가지 못하게.
            열쇠는 쿠키에 두지 않음: 새 창을 열면 창 부품이 쿠키를 지워 먼저 연 창이 막힘"""
            return self.here() and hmac.compare_digest(self.headers.get("X-Key", "").encode(), token.encode())

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/":
                if not self.here() or not hmac.compare_digest(q.get("key", "").encode(), token.encode()):
                    return self.send(403, b"{}")
                with open(os.path.join(WEB, "index.html"), "rb") as fp:
                    return self.send(200, fp.read(), "text/html; charset=utf-8")
            if not (self.allowed() if u.path.startswith("/api/") else self.here()):      # 화면 파일에는 비밀이 없음
                return self.send(403, b"{}")
            try:
                if u.path == "/api/peaks":
                    if "input" in q:
                        return self.input_peaks(q["input"])
                    a = ed.source(q["file"]).a
                    return self.send(200, peaks(a), "application/octet-stream")
                if u.path == "/api/audio":
                    b = ed.audio(q["file"], int(q["rev"]))
                    return self.send(200, b, "audio/wav") if b else self.send(409, b"{}")
                if u.path == "/api/raw":
                    c = ed.source(q["file"])
                    return self.send(200, wav_bytes(c._piece(max(0.0, float(q["s"])), float(q["e"]))), "audio/wav")
            except Exception as e:
                traceback.print_exc()
                return self.send(500, json.dumps({"error": plain(e)}, ensure_ascii=False).encode())
            path = os.path.realpath(os.path.join(WEB, unquote(u.path).lstrip("/")))
            if not path.startswith(os.path.realpath(WEB) + os.sep) or not os.path.isfile(path):
                return self.send(404, b"{}")
            with open(path, "rb") as fp:
                body = fp.read()
            ctype = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}.get(
                os.path.splitext(path)[1]) or mimetypes.guess_type(path)[0] or "application/octet-stream"
            self.send(200, body, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))

        def input_peaks(self, path):
            j, r = ed.job, ed.run
            if path not in ed.chosen and not (r and path in r["files"]) and not (j and path in [j["dub"], *j["interviews"]]):
                return self.send(404, b"{}")
            if path not in ed.raw_peaks:
                ed.raw_peaks[path] = peaks(core.load_audio(path))
                while len(ed.raw_peaks) > 6:
                    ed.raw_peaks.popitem(last=False)
            self.send(200, ed.raw_peaks[path], "application/octet-stream")

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n)
            if not self.allowed() or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
                return self.send(403, b"{}")
            try:
                res = api(self.path[len("/api/"):], json.loads(body or b"{}"))
                out = json.dumps(res, ensure_ascii=False, default=lambda o: o.item()).encode()
                self.send(200, out)
            except Exception as e:
                if not isinstance(e, RuntimeError):
                    traceback.print_exc()
                self.send(400, json.dumps({"error": plain(e)}, ensure_ascii=False).encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    srv.editor, srv.host, srv.url = ed, host, f"http://127.0.0.1:{srv.server_port}/?key={token}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
