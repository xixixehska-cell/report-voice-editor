"""
리포트 음성 편집기
원고(텍스트)와 원본 녹음(더빙, 인터뷰)을 받아
- 더빙: 원고 문장마다 가장 잘 읽은 테이크(비슷하면 마지막 테이크)를 골라 원고 순서대로 이어 붙임
- 인터뷰: 원고의 ▶ 인용구에 해당하는 구간을 녹취 원본에서 잘라냄
- 문장별로 어떤 테이크를 썼는지, 확인이 필요한 곳은 어디인지 편집 리포트로 남김
"""
import glob
import itertools
import json
import os
import re
import subprocess
import sys
import threading

import numpy as np

for _n in ("stdout", "stderr"):   # pythonw(콘솔 없음) 대응
    if getattr(sys, _n) is None:
        setattr(sys, _n, open(os.devnull, "w", encoding="utf-8"))

SR = 48000
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# 편집 감도
MIN_SCORE = 0.60        # 이보다 낮으면 그 문장의 테이크로 보지 않음
OK_SCORE = 0.85         # 이보다 낮으면 리포트에 '확인 필요' 표시
LATE_BONUS = 0.10       # 점수가 비슷하면 나중 테이크를 고르도록 주는 가산점
GAP_SEC = 1.20          # 문장 사이 추가 간격(룸톤). 앞뒤 여유 포함 실제 쉼은 약 1.35초 (손편집 16건 중앙값)
PRE_PAD, POST_PAD = 0.05, 0.10
EXTRA_SEP = 1.0                  # 나중에 넣은 녹음 앞에 두는 빈 자리(초)
END_PAD = 1.0                    # 마지막 인사 뒤 여백(초)
PAUSE_MAX = 1.8                 # 이어 읽은 곳의 원래 쉼은 살리되 이보다 길면 줄임
PAUSE_CUT_MIN, PAUSE_CUT_MAX = 1.1, 1.5   # 다시 읽느라 끊긴 곳의 쉼 범위
FADE = 0.008


# ============================================================ 공통 유틸
def find_ffmpeg():
    import shutil
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ffmpeg", "ffmpeg.exe")
    if os.path.isfile(here):                         # 배포본: 프로그램 폴더 안 ffmpeg
        return here
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    local = os.environ.get("LOCALAPPDATA", "")
    for c in glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages",
                                    "Gyan.FFmpeg*", "*", "bin", "ffmpeg.exe")):
        return c
    raise RuntimeError("ffmpeg를 찾을 수 없습니다.")


def speech_chunks(a16, min_gap=0.35, max_len=20.0):
    """16kHz 오디오에서 말하는 구간들 (쉼 min_gap초 이상이면 나눔)"""
    from vad import get_speech_timestamps
    ts = get_speech_timestamps(a16, min_silence_duration_ms=int(min_gap * 1000),
                               speech_pad_ms=120, min_speech_duration_ms=200)
    out = []
    for t in ts:
        s, e = t["start"] / 16000, t["end"] / 16000
        while e - s > max_len:
            out.append((s, s + max_len))
            s += max_len
        out.append((s, e))
    return out


def load_audio(path, sr=SR):
    r = subprocess.run([find_ffmpeg(), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr),
                        "-f", "f32le", "-"], capture_output=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("오디오를 읽을 수 없습니다: " + r.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(r.stdout, np.float32).copy()


LEVELS = ["끄기", "약", "중", "강"]
# 목소리 또렷하게: 웅웅거리는 저음을 걷어내고, 발음이 들리는 2~5kHz를 살리고, 큰 소리·작은 소리 차이를 줄임
_CLARITY = {
    "약": "highpass=f=90,equalizer=f=250:t=q:w=1.0:g=-1.5,equalizer=f=3200:t=q:w=1.2:g=2.5,"
          "acompressor=threshold=-22dB:ratio=2:attack=8:release=120:makeup=1.5",
    "중": "highpass=f=110,equalizer=f=250:t=q:w=1.0:g=-3,equalizer=f=3200:t=q:w=1.2:g=4.5,"
          "equalizer=f=6500:t=q:w=1.5:g=1.5,acompressor=threshold=-24dB:ratio=3:attack=5:release=100:makeup=2.5",
    "강": "highpass=f=140,equalizer=f=250:t=q:w=1.0:g=-4.5,equalizer=f=3000:t=q:w=1.2:g=7,"
          "equalizer=f=6500:t=q:w=1.5:g=3,acompressor=threshold=-26dB:ratio=4:attack=4:release=80:makeup=3.5",
}


def _ffmpeg_filter(audio, af):
    r = subprocess.run([find_ffmpeg(), "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
                        "-af", af, "-f", "f32le", "-ar", str(SR), "-ac", "1", "-"],
                       input=audio.astype(np.float32).tobytes(), capture_output=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("소리 다듬기 실패: " + r.stderr.decode("utf-8", "replace")[-300:])
    out = np.frombuffer(r.stdout, np.float32).copy()
    if len(out) < len(audio):
        out = np.concatenate([out, np.zeros(len(audio) - len(out), np.float32)])
    return out[:len(audio)]


def voice_process(audio, denoise="끄기", clarity="끄기", log=print):
    """잡음 제거(DeepFilterNet, 약·중·강) → 목소리 또렷하게(EQ·압축) → 음량 맞춤. 길이는 그대로"""
    out = audio
    if denoise in ("약", "중", "강"):
        log(f"  잡음 제거({denoise}) 중...")
        import noise_cleaner as nc
        out = nc.denoise_array(out.copy(), nc.STRENGTH[denoise]).astype(np.float32)
    if clarity in _CLARITY:
        log(f"  목소리 또렷하게({clarity}) 중...")
        out = _ffmpeg_filter(out, _CLARITY[clarity])
    if out is not audio:                                   # 처리했으면 음량을 원본 말소리 크기에 맞춤(피크 -1dB 안)
        def level(x):
            hop = SR // 100
            n = len(x) // hop
            db = 10 * np.log10((x[:n * hop].reshape(n, hop) ** 2).mean(1) + 1e-10)
            return np.percentile(db, 90)
        g = 10 ** ((level(audio) - level(out)) / 20)
        peak = float(np.abs(out).max()) * g
        if peak > 0.89:
            g *= 0.89 / peak
        out = (out * g).astype(np.float32)
    return out


def processed_audio(path, denoise="끄기", clarity="끄기", log=print):
    """원본 파일 전체를 다듬은 소리 (설정별로 한 번 만들어 저장해 두고 다시 씀)"""
    audio = load_audio(path)
    if denoise not in ("약", "중", "강") and clarity not in _CLARITY:
        return audio
    cache = _cache_file(path, f"proc|{denoise}|{clarity}|1")[:-5] + ".wav"
    if os.path.exists(cache):
        try:
            import soundfile as sf
            a, _ = sf.read(cache, dtype="float32")
            if len(a) == len(audio):
                return a
        except Exception:
            pass
    out = voice_process(audio, denoise, clarity, log)
    try:
        save_wav(cache, out)
    except OSError:
        pass
    return out


def project_audio(proj, log=print):
    """편집 정보가 쓰는 소리 (인터뷰는 잡음 제거·또렷하게 설정 반영).
    나중에 넣은 녹음(extra)은 원본 뒤에 EXTRA_SEP초 띄워 이어 둠 → 테이크 시간이 한 줄로 이어짐"""
    audio = processed_audio(proj["dub"], proj.get("denoise", "끄기"), proj.get("clarity", "끄기"), log)
    parts = [audio]
    for x in proj.get("extra", []):
        parts += [np.zeros(int(EXTRA_SEP * SR), np.float32), load_audio(x["file"]) * np.float32(x.get("gain", 1.0))]
    return np.concatenate(parts) if len(parts) > 1 else audio


def project_cutter(proj, log=print):
    """편집 정보로 Cutter 만들기. 조용함 기준·룸톤은 넣은 녹음과 상관없이 원본에서만 잼"""
    audio = project_audio(proj, log)
    return Cutter(audio, proj["extra"][0]["at"] - EXTRA_SEP if proj.get("extra") else None)


def without_unused_recordings(proj):
    """저장할 편집 정보에서, 넣었다가 쓰지 않기로 한 녹음을 뺌 (뒤에서부터. 중간 것을 빼면 시간이 어긋남)"""
    p = json.loads(json.dumps(proj))
    while p.get("extra"):
        at = p["extra"][-1]["at"]
        picks = [(s, s["take"] if s["take"] is not None else s.get("drop_take")) for s in p["sentences"]]
        if any(k is not None and s["takes"][k]["s"] >= at for s, k in picks):
            break
        p["extra"].pop()
        p["units"] = [u for u in p["units"] if u[0] < at - EXTRA_SEP]
        for s in p["sentences"]:
            s["takes"] = [t for t in s["takes"] if t["s"] < at]
    return p


def add_recording(proj, k, path, log=print):
    """k번 문장에 다시 읽은 녹음을 테이크로 넣음. 반환: 넣은 테이크 번호 (편집 정보 proj를 고침)"""
    sent = proj["sentences"][k]
    new = load_audio(path)
    cut = Cutter(new)
    units = cut.units()
    if not units:
        raise RuntimeError("이 파일에는 말소리가 없습니다.")
    m = get_w2v(log)
    em = w2v_emissions(path, log)
    picks, _ = pick_readings(m, m.rel_table(em), units, [sent["text"]], len(new) / SR, log, em=em)
    s, e, loss, drops = picks[0][:4] if picks[0] else (units[0][0], units[-1][1], CTC_MAYBE + 1, ())
    nums = [{"expr": nm[0], "read": nm[1], "margin": ck[0], "heard": ck[1] if ck[0] > NUM_MARGIN else None}
            for nm, ck in zip(picks[0][4], picks[0][5])] if picks[0] else []
    main = project_audio(proj, log)
    at = len(main) / SR + EXTRA_SEP

    def level(x):
        hop = SR // 100
        n = len(x) // hop
        return np.percentile(10 * np.log10((x[:n * hop].reshape(n, hop) ** 2).mean(1) + 1e-10), 90)
    gain = 10 ** ((level(main) - level(new)) / 20)              # 크기를 원래 더빙에 맞춤 (피크 -1dB 안)
    gain = float(min(gain, 0.89 / max(float(np.abs(new).max()), 1e-4)))
    proj.setdefault("extra", []).append({"file": path, "at": at, "gain": gain})
    proj["units"].append([at - EXTRA_SEP * 0.6, at - EXTRA_SEP * 0.4])     # 사이 표시: 앞뒤 녹음의 쉼이 이어져 보이지 않게
    n0 = len(proj["units"])
    proj["units"] += [[a + at, b + at] for a, b in units]
    words = transcribe(path, "", log)
    sent["takes"].append({"s": s + at, "e": e + at, "loss": loss, "drops": [u + n0 for u in drops], "file": path,
                          "nums": nums,
                          "drop_text": {str(u + n0): "".join(w["w"] for w in words if w["e"] > units[u][0]
                                                             and w["s"] < units[u][1]).strip() for u in drops}})
    return len(sent["takes"]) - 1


def save_wav(path, audio):
    import soundfile as sf
    sf.write(path, np.clip(audio, -1, 1), SR, subtype="PCM_16")


def unique_path(path):
    base, ext = os.path.splitext(path)
    k = 2
    while os.path.exists(path):
        path, k = f"{base}({k}){ext}", k + 1
    return path


def fmt_t(t):
    return f"{int(t // 60)}:{t % 60:05.2f}"


# ============================================================ 텍스트 정규화
_DIG = "영일이삼사오육칠팔구"
_LAT = dict(a="에이", b="비", c="씨", d="디", e="이", f="에프", g="지", h="에이치", i="아이", j="제이",
            k="케이", l="엘", m="엠", n="엔", o="오", p="피", q="큐", r="알", s="에스", t="티", u="유",
            v="브이", w="더블유", x="엑스", y="와이", z="제트")


def _under10000(n):
    out = ""
    for unit, val in (("천", 1000), ("백", 100), ("십", 10)):
        d, n = divmod(n, val)
        if d:
            out += ("" if d == 1 else _DIG[d]) + unit
    if n:
        out += _DIG[n]
    return out


def num_ko(n):
    if n == 0:
        return "영"
    out = ""
    for unit, val in (("조", 10 ** 12), ("억", 10 ** 8), ("만", 10 ** 4)):
        d, n = divmod(n, val)
        if d:
            out += ("" if (d == 1 and unit == "만") else _under10000(d)) + unit
    return out + _under10000(n)


def norm(text):
    """비교용 정규화: 숫자·영문을 한글 읽기로, 공백·문장부호 제거"""
    t = text.lower()
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    t = re.sub(r"%\s*p(?![a-z])", "%포인트", t)
    # 범위: 4.00~4.25% → 4.00% 에서 4.25%  (뒤 숫자의 % 단위를 앞 숫자에도 붙여 읽음)
    t = re.sub(r"(\d+(?:\.\d+)?)\s*[~∼～〜]\s*(\d+(?:\.\d+)?)\s*(%?)",
               lambda m: f"{m.group(1)}{m.group(3)}에서{m.group(2)}{m.group(3)}", t)
    t = t.replace("%", "퍼센트")

    def dec(m):
        a, b = m.group(1), m.group(2).rstrip("0")          # 4.00 → 사, 4.50 → 사점오
        return num_ko(int(a)) + ("점" + "".join(_DIG[int(c)] for c in b) if b else "")
    t = re.sub(r"(\d+)\.(\d+)", dec, t)
    t = re.sub(r"\d+", lambda m: num_ko(int(m.group())), t)
    t = re.sub(r"[a-z]", lambda m: _LAT[m.group()], t)
    return re.sub(r"[^가-힣]", "", t)


# ============================================================ 숫자 읽기 후보
# 원고의 숫자 표기는 읽는 방법이 여러 가지(4.00 → 사/사점영영, 3~4개월 → 삼에서 사/삼사, 3명 → 삼/세).
# 한 가지로 정해 두지 않고 후보를 여러 개 만들어, 녹음과 가장 잘 맞는 읽기를 고름
_NAT1 = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
_NAT10 = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
_COUNTER = re.compile(r"\s*(명|개(?!월)|달|살|시간|시|마리|번|가지|곳|군데|사람|척|대|권|잔|병|벌|배|채|그루|분)")
_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT = r"%\s*p(?![a-zA-Z])|%\s*포인트|%"
_NUM_RE = re.compile(rf"({_NUM})(?:\s*({_UNIT}))?(?:\s*[~∼～〜]\s*({_NUM})(?:\s*({_UNIT}))?)?")
NUM_EXPR_MAX = 8          # 숫자 표기 하나당 후보 수
NUM_VARIANTS_MAX = 24     # 문장 하나당 후보 수 (넘으면 표기 하나씩만 바꿔 봄)
VARIANT_PAD = 3.0         # 숫자 후보를 맞춰 볼 범위: 기본 읽기로 찾은 자리 앞뒤 (초)
IV_NUM_VARIANTS = 6       # 인터뷰 인용구 후보 수 (인용구 찾기는 녹취 전체를 보므로 적게)


def _num_reads(x, counter):
    x = x.replace(",", "")
    if "." in x:
        a, b = x.split(".", 1)
        a, bs = num_ko(int(a)), b.rstrip("0")
        dig = "".join
        out = [a + ("점" + dig(_DIG[int(c)] for c in bs) if bs else ""), a + "점" + dig(_DIG[int(c)] for c in b)]
        if a == "영":
            out += [o.replace("영점", "공점", 1) for o in out]
    else:
        n = int(x)
        out = [num_ko(n)]
        if counter and 0 < n < 100:                     # 세 명, 두 달 (고유어)
            t, o = divmod(n, 10)
            out.append("스무" if n == 20 else _NAT10[t] + _NAT1[o])
    return list(dict.fromkeys(out))


def _unit_reads(u):
    if not u:
        return [""]
    return ["퍼센트", "프로"] if re.sub(r"\s", "", u) == "%" else ["퍼센트포인트", "포인트", "프로포인트"]


def _expr_reads(m, after):
    """숫자 표기 하나 → 읽기 후보 (앞의 것일수록 흔한 읽기)"""
    a, ua, b, ub = m.groups()
    counter = bool(_COUNTER.match(after))
    out = []                                            # (우선순위, 읽기)
    if b is None:
        for i, u in enumerate(_unit_reads(ua)):
            for j, x in enumerate(_num_reads(a, counter)):
                out.append((2 * i + j, x + u))
    else:
        U = _unit_reads(ub or ua)
        for i, u in enumerate(U):
            for j, x in enumerate(_num_reads(a, counter)):
                for k, y in enumerate(_num_reads(b, counter)):
                    forms = [f"{x}{u}에서 {y}{u}", f"{x}에서 {y}{u}", f"{x} {y}{u}"] if u else \
                        [f"{x}에서 {y}", f"{x} {y}"]
                    out += [(2 * i + j + k + f, r) for f, r in enumerate(forms)]
    out.sort(key=lambda p: p[0])
    return list(dict.fromkeys(r for _, r in out))[:NUM_EXPR_MAX]


def number_rivals(ex, rd, after=""):
    """숫자 표기에서 한 자리만 바꾼 경쟁 후보 {표기: 읽기} (같은 방식으로 읽음). 녹음이 이쪽과 더 맞으면 잘못 읽은 것"""
    m = _NUM_RE.fullmatch(ex)
    if not m:
        return {}
    reads = _expr_reads(m, after)
    idx = reads.index(rd) if rd in reads else 0
    out = {}
    for i, ch in enumerate(ex):
        if not ch.isdigit():
            continue
        for d in "0123456789":
            if d == ch:
                continue
            ex2 = ex[:i] + d + ex[i + 1:]
            m2 = _NUM_RE.fullmatch(ex2)
            if m2:
                r2 = _expr_reads(m2, after)
                if r2 and r2[min(idx, len(r2) - 1)] != rd:
                    out[ex2] = r2[min(idx, len(r2) - 1)]
    return out


def number_variants(text):
    """원고 문장 → [(숫자를 한글 읽기로 바꾼 문장, [(원고 표기, 읽기, 앞뒤 포함 확인용 글)])]. 첫째가 기본 읽기.
    숫자가 없으면 [(text, [])]"""
    ms = list(_NUM_RE.finditer(text))
    if not ms:
        return [(text, [])]
    opts = [_expr_reads(m, text[m.end():]) for m in ms]
    total = 1
    for o in opts:
        total *= len(o)
    if total <= NUM_VARIANTS_MAX:
        combos = list(itertools.product(*[range(len(o)) for o in opts]))
    else:
        combos = [(0,) * len(opts)] + [tuple(j if x == i else 0 for x in range(len(opts)))
                                       for i, o in enumerate(opts) for j in range(1, len(o))]
    out = []
    for c in combos:
        vt, pos, spans = "", 0, []
        for m, o, j in zip(ms, opts, c):
            vt += text[pos:m.start()]
            spans.append((m.group(0).strip(), o[j], len(vt), len(vt) + len(o[j]), text[m.end():m.end() + 6]))
            vt += o[j]
            pos = m.end()
        vt += text[pos:]
        info = []
        for ex, rd, a, b, after in spans:
            pre = re.sub(r"[^가-힣a-zA-Z0-9]", "", vt[:a])[-6:]          # 앞뒤 몇 글자를 붙여 자리를 잡음
            post = re.sub(r"[^가-힣a-zA-Z0-9]", "", vt[b:])[:4]
            info.append((ex, rd, pre, post, after))
        out.append((vt, info))
    return out


# ============================================================ 원고 해석
def jamo(s):
    """한글을 자음·모음으로 풀어 씀 ('이억' → ㅇㅣㅇㅓㄱ). 받아쓰기 오차에 덜 민감한 비교용"""
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out.append(chr(0x1100 + c // 588))
            out.append(chr(0x1161 + (c % 588) // 28))
            if c % 28:
                out.append(chr(0x11A7 + c % 28))
        else:
            out.append(ch)
    return "".join(out)


def parse_script(text):
    """원고 → [{'type':'reporter'|'interview', 'text', 'speaker'}]"""
    lines = [l.strip().lstrip("﻿") for l in text.replace("\r", "").split("\n")]
    if any(re.match(r"^【\s*기자\s*】", l) for l in lines):
        start = next(i for i, l in enumerate(lines) if re.match(r"^【\s*기자\s*】", l))
        lines = lines[start + 1:]
    items, speaker, quote = [], None, None

    def flush_quote():
        nonlocal quote
        if quote is not None:
            items.append({"type": "interview", "speaker": speaker or "인터뷰",
                          "text": quote.strip().strip('"“”')})
            quote = None

    for l in lines:
        if not l:
            continue
        if re.match(r"^(\[|【|영상편집|영상취재|그래픽|ⓒ|◈)", l):
            flush_quote()
            if l.startswith("【"):        # 다음 코너(앵커 멘트 등) 시작 → 기자 파트 끝
                break
            continue
        if l.startswith("▶"):
            flush_quote()
            speaker = re.split(r"[/,]", l.lstrip("▶ ").strip())[0]
            speaker = re.sub(r"\([^)]*\)|[^\w\s·]", "", speaker).strip()   # "(☎) 김용진" → "김용진"
            quote = ""
            continue
        if quote is not None and (l.startswith("-") or l.startswith('"') or l.startswith("“")
                                  or (quote and not re.search(r'["”]\s*$', quote))):
            quote += " " + l.lstrip("- ").strip()
            continue
        flush_quote()
        for s in re.split(r"(?<=[.?!])\s+", l):
            if norm(s):
                items.append({"type": "reporter", "text": s})
    flush_quote()
    return items


# ============================================================ 음성인식: 한국어 wav2vec2 모델
_wlock = threading.Lock()
# 받아쓰면서 말을 다듬지 않아 다시 읽기·말더듬이 그대로 남고, 원고 글자를 소리에 직접 맞춰볼 수 있음
APP_DIR = os.path.dirname(os.path.abspath(__file__))
W2V_DIR = os.path.join(APP_DIR, "models", "w2v-ko")
IV_OK, IV_MAYBE = 3.0, 5.0       # 인터뷰 조각 대조 손실: 1207 실측 맞는 인용 0.6~0.9, 없는 말 6.5~8.7
IV_MIN_PIECE = 5                 # 조각당 평균 글자 수가 이보다 적으면 낱말을 여기저기서 주워 맞춘 것(없는 말)
                                 # (실측: 맞는 인용 11~19자, 없는 말 3~6자)
CTC_OK, CTC_MAYBE = 9.5, 13.0   # 원고 대조 손실(글자당): 이하면 확실, 이하면 아마도
                                 # (1202·1207 실측: 맞는 문장 0~4, 이름 든 맺음말 6.3~7.8, 틀린 자리 15~24)
_w2v = None


W2V_ONNX = os.path.join(W2V_DIR, "w2v_int8.onnx")   # kresnik/wav2vec2-large-xlsr-korean 을 ONNX로 바꿔 8비트로 압축


def w2v_available():
    return os.path.exists(W2V_ONNX)


def ort_session(path):
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.intra_op_num_threads = os.cpu_count() or 4
    so.log_severity_level = 3
    return ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])


class _W2V:
    def __init__(self):
        self.sess = ort_session(W2V_ONNX)
        self.vocab = json.load(open(os.path.join(W2V_DIR, "vocab.json"), encoding="utf-8"))
        cfg = json.load(open(os.path.join(W2V_DIR, "config.json"), encoding="utf-8"))
        self.n_vocab = cfg["vocab_size"]
        self.inv = {v: k for k, v in self.vocab.items()}
        self.blank = cfg["pad_token_id"]
        self.delim = self.vocab.get("|", -1)

    def logits(self, a16, s, e, ctx=0.5):
        """[s, e] 구간의 프레임별 글자 확률(log). 조각 가장자리에선 모델 출력이 흔들리므로
        앞뒤 ctx초를 더 넣어(파일 끝이면 무음으로 채워) 계산한 뒤 잘라냄"""
        n = len(a16)
        i0, i1 = int(max(0.0, s) * 16000), int(min(n / 16000, e) * 16000)
        i1 = max(i1, i0 + 1600)
        c = int(ctx * 16000)
        left = a16[max(0, i0 - c):i0]
        right = a16[i1:min(n, i1 + c)]
        seg = np.concatenate([np.zeros(c - len(left), np.float32), left, a16[i0:min(n, i1)],
                              np.zeros(max(0, i1 - n), np.float32), right,
                              np.zeros(c - len(right), np.float32)])
        x = (seg - seg.mean()) / np.sqrt(seg.var() + 1e-7)           # 모델 입력 정규화
        lg = self.sess.run(None, {"x": x[None].astype(np.float32)})[0][0]   # 글자별 log 확률
        fr = len(seg) / 16000 / len(lg)
        k0, k1 = int(round(ctx / fr)), int(round((ctx + (i1 - i0) / 16000) / fr))
        return lg[k0:k1], i0 / 16000, fr

    FR = 0.02   # 모델 프레임 간격(초)

    def emissions(self, a16, chunks, log=print):
        """말 조각마다 받아쓰기 + 파일 전체 시간축의 글자 확률표(원고 대조 때 재사용)"""
        T = int(len(a16) / 16000 / self.FR) + 1
        full = np.full((T, self.n_vocab), -30.0, np.float16)
        full[:, self.blank] = 0.0
        words = []
        for n, (s, e) in enumerate(chunks, 1):
            # 짧은 조각(예: '홍길동입니다')은 앞뒤 1초 문맥을 같이 보여줘야 정확함 (결과는 조각 부분만 씀)
            lg, s0, fr = self.logits(a16, s - 0.15, e + 0.15, ctx=1.0 if e - s < 2.0 else 0.5)
            words += self.decode(lg, s0, fr)
            k = int(round(s0 / self.FR))
            m = min(len(lg), T - k)
            full[k:k + m] = lg[:m]
            if n % 5 == 0 or n == len(chunks):
                log(f"    {n}/{len(chunks)} 조각")
        return sorted(words, key=lambda w: w["s"]), full

    def decode(self, lg, s0, fr):
        ids = lg.argmax(-1)
        out, cur, prev = [], None, -1
        for t, i in enumerate(ids):
            if i == self.blank:
                pass
            elif i == self.delim:
                cur = None
            elif i != prev:
                if cur is None:
                    cur = {"w": " ", "s": round(s0 + t * fr, 3)}
                    out.append(cur)
                cur["w"] += self.inv[i]
            if cur is not None and i not in (self.blank, self.delim):
                cur["e"] = round(s0 + (t + 1) * fr, 3)
            prev = i
        return out

    def align(self, src, text, s, e):
        """원고 문장이 [s, e] 안에서 가장 잘 들어맞는 곳 → (시작, 끝, 글자당 손실). 글자가 없으면 None
        src: 16kHz 오디오(그 자리에서 계산) 또는 emissions()의 확률표(빠름)"""
        chars = norm(text)
        # 이 모델은 문장 끝 '다'(습니다·입니다)를 거의 받아쓰지 않음 → 대조에서 빼고, 끝에 그 길이만큼 더함.
        # 빼지 않으면 '다'를 찾아 바로 이어 말한 다음 시도('지난달'·'관건')까지 끌고 옴
        tail = 0.0
        if len(chars) > 3 and chars.endswith("니다"):
            chars, tail = chars[:-1], 0.17
        toks = [self.vocab[c] for c in chars if c in self.vocab]
        if len(toks) < 2:
            return None
        if src.ndim == 1:
            lg, s0, fr = self.logits(src, s, e)
        else:
            k0 = max(0, int(s / self.FR))
            k1 = min(len(src), max(k0 + 5, int(e / self.FR)))
            lg, s0, fr = src[k0:k1].astype(np.float32), k0 * self.FR, self.FR
        lg[:, self.blank] = np.logaddexp(lg[:, self.blank], lg[:, self.delim])   # 단어 구분자 = 쉼
        rel = lg - lg.max(1, keepdims=True)              # 그 순간 가장 그럴듯한 글자 대비 손실(≤0)
        ext = [self.blank]
        for t in toks:
            ext += [t, self.blank]
        S, NEG = len(ext), -1e9
        PEN = 0.1                    # 구간 안 프레임당 비용: 글자 사이 침묵을 끌어 구간을 늘리지 않게
                                     # (너무 크면 'OO방송 ⋯ 홍길동입니다'처럼 문장 안 긴 쉼을 못 건넘)
        em = rel[:, ext] - PEN
        skip = np.array([k >= 2 and ext[k] != self.blank and ext[k] != ext[k - 2] for k in range(S)])
        dp, st = np.full(S, NEG), np.zeros(S, int)
        best = (NEG, 0, 0)
        idx = np.arange(S)
        for t in range(len(lg)):
            c1 = np.concatenate([[NEG], dp[:-1]])
            c2 = np.where(skip, np.concatenate([[NEG, NEG], dp[:-2]]), NEG)
            cand = np.stack([dp, c1, c2])
            sts = np.stack([st, np.concatenate([[0], st[:-1]]), np.concatenate([[0, 0], st[:-2]])])
            k = cand.argmax(0)
            dp, st = cand[k, idx], sts[k, idx]
            if dp[1] < 0:                                  # 첫 글자에서 아무 때나 시작
                dp[1], st[1] = 0.0, t
            dp = dp + em[t]
            if dp[S - 2] > best[0]:                        # 마지막 글자에서 아무 때나 끝
                best = (dp[S - 2], st[S - 2], t + 1)
        loss = -(best[0] + PEN * (best[2] - best[1])) / len(toks)
        return s0 + best[1] * fr, s0 + best[2] * fr + tail, loss

    # ---------------- 원고 중심 탐색: 말 덩어리를 건너뛰며(다시 읽기) 문장을 읽은 곳 전부 찾기
    def rel_table(self, em):
        """확률표 → 프레임마다 '가장 그럴듯한 글자 대비 손실' 표 (단어 구분자는 쉼으로 합침)"""
        lg = em.astype(np.float32)
        lg[:, self.blank] = np.logaddexp(lg[:, self.blank], lg[:, self.delim])
        return lg - lg.max(1, keepdims=True)

    def readings(self, R, units, text, lo, hi, drop_pen=4.0, pen=0.1):
        """숫자 읽기 후보마다 찾아서 합침. 반환: [(시작초, 끝초, 글자당 손실, 건너뛴 덩어리, 숫자 [(표기, 읽기, 확인용 글)])]"""
        vs = number_variants(text)
        first = self._readings1(R, units, vs[0][0], lo, hi, drop_pen, pen, maxloss=2 * CTC_MAYBE)
        allc = [r + (vs[0][1],) for r in first if r[2] <= CTC_MAYBE]
        if len(vs) > 1:
            # 다른 후보는 숫자만 다르고 나머지 글자는 같음 → 기본 읽기로 찾은 자리 앞뒤만 맞춰 봄
            regions = []
            near = [r for r in first if r[2] <= CTC_MAYBE] or sorted(first, key=lambda r: r[2])[:1]   # 잘 맞은 자리만
            for r in near[:3]:
                a, b = max(lo, r[0] - VARIANT_PAD), min(hi, r[1] + VARIANT_PAD)
                for k, (x, y) in enumerate(regions):
                    if a <= y and b >= x:
                        regions[k] = (min(a, x), max(b, y))
                        break
                else:
                    regions.append((a, b))
            if not regions:                                  # 기본 읽기로 자리를 못 찾으면 전체에서
                regions = [(lo, hi)]
            for vt, info in vs[1:]:
                for a, b in regions:
                    allc += [r + (info,) for r in self._readings1(R, units, vt, a, b, drop_pen, pen)]
        allc.sort(key=lambda r: r[2])
        out = []
        for c in allc:                                      # 겹치지 않는 것만 (손실 낮은 것부터)
            if all(c[1] <= o[0] or c[0] >= o[1] for o in out):
                out.append(c)
        return out

    def num_check(self, em, nm, s, e):
        """테이크 [s, e]에서 숫자를 원고대로 읽었는지: 한 자리 바꾼 경쟁 후보와 비교.
        반환: (차이, 더 잘 맞는 경쟁 표기 또는 None). 차이 > NUM_MARGIN 이면 다르게 읽었을 가능성"""
        ex, rd, pre, post, after = nm
        s0, e0 = max(0.0, s - 0.2), e + 0.2

        def total(reading):
            txt = pre + reading.replace(" ", "") + post
            r = self.align(em, txt, s0, e0)
            n = len([c for c in norm(txt) if c in self.vocab])
            return r[2] * n if r else 1e9
        own = total(rd)
        best, best_ex = 1e9, None
        for ex2, rd2 in number_rivals(ex, rd, after).items():
            v = total(rd2)
            if v < best:
                best, best_ex = v, ex2
        return round(float(own - best), 2), best_ex

    def _readings1(self, R, units, text, lo, hi, drop_pen=4.0, pen=0.1, maxloss=None):
        """문장 text를 [lo, hi]초 안에서 읽은 곳들.
        units: 말 덩어리 [(시작초, 끝초)]. 덩어리를 통째로 건너뛸 수 있음(=멈췄다 다시 읽은 앞쪽).
        반환: [(시작초, 끝초, 글자당 손실, 건너뛴 덩어리 번호 tuple)] (겹치지 않게, 손실 낮은 순)"""
        FR = self.FR
        chars = norm(text)
        tail = 0.0
        if len(chars) > 3 and chars.endswith("니다"):      # 모델이 문장 끝 '다'를 거의 안 씀
            chars, tail = chars[:-1], 0.17
        toks = [self.vocab[c] for c in chars if c in self.vocab]
        if len(toks) < 2:
            return []
        ext = [self.blank]
        for t in toks:
            ext += [t, self.blank]
        S, NEG = len(ext), -1e9
        f_lo, f_hi = max(0, int(lo / FR)), min(len(R), int(hi / FR) + 1)
        if f_hi - f_lo < 5:
            return []
        em = R[f_lo:f_hi][:, ext] - pen
        skip = np.array([k >= 2 and ext[k] != self.blank and ext[k] != ext[k - 2] for k in range(S)])
        idx = np.arange(S)
        dp = np.full(S, NEG)
        st = np.zeros(S, int)
        dr = [()] * S                                       # 건너뛴 덩어리 (상태별)
        ends = []                                          # (점수, 시작프레임, 끝프레임, 건너뛴 것)

        def run(f0, f1):
            nonlocal dp, st, dr
            for t in range(f0, f1):
                c1 = np.concatenate([[NEG], dp[:-1]])
                c2 = np.where(skip, np.concatenate([[NEG, NEG], dp[:-2]]), NEG)
                cand = np.stack([dp, c1, c2])
                k = cand.argmax(0)
                src = idx - k
                dp = cand[k, idx]
                st = st[src]
                dr = [dr[x] for x in src]
                if dp[1] < 0:                               # 아무 때나 시작
                    dp[1], st[1], dr[1] = 0.0, t, ()
                dp = dp + em[t - f_lo]
                ends.append((dp[S - 2], st[S - 2], t + 1, dr[S - 2]))

        segs = []                                          # (프레임 시작, 끝, 덩어리 번호 or None)
        f = f_lo
        for u, (us, ue) in enumerate(units):
            u0, u1 = max(f_lo, int(us / FR)), min(f_hi, int(np.ceil(ue / FR)))
            if u1 <= f_lo or u0 >= f_hi:
                continue
            if u0 > f:
                segs.append((f, u0, None))
            segs.append((max(u0, f), u1, u))
            f = u1
        if f < f_hi:
            segs.append((f, f_hi, None))
        for f0, f1, u in segs:
            if u is None:
                run(f0, f1)
                continue
            d_in, s_in, r_in = dp.copy(), st.copy(), list(dr)
            run(f0, f1)
            dpen = drop_pen + 0.001 * u                    # 비슷하면 앞쪽 덩어리를 건너뜀(뒤에 다시 읽은 걸 살림)
            for s_ in range(2, S):                          # 이미 읽기 시작한 상태에서만 건너뛰기
                if d_in[s_] - dpen > dp[s_]:
                    dp[s_], st[s_], dr[s_] = d_in[s_] - dpen, s_in[s_], r_in[s_] + (u,)
        # 끝 후보 → 글자당 손실
        cands = []
        for sc, s0, e0, d in ends:
            if sc <= NEG / 2:
                continue
            dropped = sum(max(0, min(f_hi, int(np.ceil(units[u][1] / FR))) - max(f_lo, int(units[u][0] / FR)))
                          for u in d)
            kept = (e0 - s0) - dropped
            loss = -(sc + pen * kept + drop_pen * len(d)) / len(toks)
            cands.append((loss, s0 * FR, e0 * FR + tail, d))
        cands.sort(key=lambda c: c[0])
        out = []
        for c in cands:                                     # 겹치지 않는 것만
            if c[0] > (CTC_MAYBE if maxloss is None else maxloss):
                break
            if all(c[2] <= o[1] or c[1] >= o[2] for o in out):
                out.append(c)
        return [(s, e, l, d) for l, s, e, d in out]

    def splice(self, R, text, jump_pen=20.0, pen=0.1, late=3.0, back_pen=3.0,
               filler=0.4, short_pen=15.0, min_chars=10):
        """인용문을 녹취 전체에서 찾아 이어 붙임. 되도록 큰 덩어리(문장·구절)로.
        조각은 녹취 어디서든, 어떤 순서로든 가져올 수 있음 (전화 인터뷰처럼 기자가 앞뒤 말을
        바꿔 붙이거나 중간 말을 뺀 인용). 조각이 하나 늘 때마다 jump_pen만큼 손해,
        min_chars자보다 짧은 조각은 short_pen만큼 더 손해.
        단어 사이 원고에 없는 소리(추임새 '이제·좀·어')는 프레임당 filler만큼만 손해로 보고 그대로 둠
        → 1초 안팎 추임새는 남기고, 그보다 길게 딴 얘기를 한 곳만 잘라냄.
        반환: ([(시작초, 끝초, 글자 시작, 글자 끝)] 원고 순서, 글자당 손실, 정규화 글자) 또는 None"""
        FR = self.FR
        toks, wend, chars = [], [], ""
        for w in text.split():
            c = "".join(x for x in norm(w) if x in self.vocab)
            if c:
                chars += c
                toks += [self.vocab[x] for x in c]
                wend.append(len(toks))
        tail = 0.0
        if len(toks) > 3 and chars.endswith("니다"):       # 모델이 문장 끝 '다'를 거의 안 씀
            toks, chars, tail = toks[:-1], chars[:-1], 0.17
        if len(toks) < 2:
            return None
        N = len(toks)
        P = sorted(set([0, N] + [x for x in wend if 0 < x < N]))   # 조각을 나눌 수 있는 글자 경계
        B, E = P[:-1], P[1:]                       # 조각 시작 경계(행), 끝 경계(열)
        ext = [self.blank]
        for t in toks:
            ext += [t, self.blank]
        S, NEG, T = len(ext), -1e9, len(R)
        em = (R[:, ext] - pen).astype(np.float32)
        for b in P[1:-1]:                                    # 단어 사이 쉼 자리: 추임새를 품을 수 있음
            em[:, 2 * b] = np.maximum(em[:, 2 * b], -filler - pen)
        skip = np.array([k >= 2 and ext[k] != self.blank and ext[k] != ext[k - 2] for k in range(S)])
        nr, ne = len(B), len(E)
        rows = np.arange(nr)
        s0 = np.array([2 * b + 1 for b in B])                # 행마다 시작 글자 상태
        endst = np.array([2 * (e - 1) + 1 for e in E])       # 열마다 끝 글자 상태
        valid = np.array([[e > b for e in E] for b in B])
        dp = np.full((nr, S), NEG, np.float32)
        st = np.zeros((nr, S), np.int32)
        C = np.full((nr, ne), NEG, np.float32)               # 조각(행 경계~열 경계) 점수
        Cmax = np.full((nr, ne), NEG, np.float32)
        Cs = np.zeros((nr, ne), np.int32)
        Ce = np.zeros((nr, ne), np.int32)
        negc = np.full((nr, 1), NEG, np.float32)
        for t in range(T):
            c1 = np.concatenate([negc, dp[:, :-1]], 1)
            c2 = np.where(skip, np.concatenate([negc, negc, dp[:, :-2]], 1), NEG)
            k = np.argmax(np.stack([dp, c1, c2]), 0)
            dp = np.maximum(np.maximum(dp, c1), c2)
            st = np.take_along_axis(st, np.maximum(np.arange(S) - k, 0), 1)
            dp[rows, s0], st[rows, s0] = np.maximum(dp[rows, s0], 0.0), np.where(dp[rows, s0] < 0, t, st[rows, s0])
            dp += em[t]
            v = dp[:, endst]
            vs = st[:, endst]
            # 더 좋거나, 비슷한데 앞 것이 끝난 뒤 새로 읽은 것(말하다 멈추고 다시 한 것) → 뒤의 것
            new = valid & ((v > C) | ((v > Cmax - late) & (vs >= Ce)))
            if new.any():
                C[new], Cs[new], Ce[new] = v[new], vs[new], t + 1
                Cmax[new] = np.maximum(Cmax[new], v[new])
        # 원고 처음부터 끝까지 조각들로 덮기 (조각마다 jump_pen)
        f = [NEG] * len(P)
        back = [None] * len(P)
        f[0] = 0.0
        for j in range(1, len(P)):
            for i in range(j):
                if f[i] <= NEG / 2 or C[i, j - 1] <= NEG / 2:
                    continue
                v = f[i] + float(C[i, j - 1])
                if i:                                       # 앞 조각에서 건너옴. 시간을 거슬러 가면 조금 더 손해
                    prev_end = Ce[back[i], i - 1]
                    v -= jump_pen + (back_pen if Cs[i, j - 1] < prev_end else 0.0)
                if P[j] - P[i] < min_chars and not (i == 0 and j == len(P) - 1):
                    v -= short_pen                          # 너무 잘게 쪼갠 조각
                if v > f[j]:
                    f[j], back[j] = v, i
        if f[-1] <= NEG / 2:
            return None
        pieces, j = [], len(P) - 1
        while j:
            i = back[j]
            pieces.append((int(Cs[i, j - 1]), int(Ce[i, j - 1]), P[i], P[j]))
            j = i
        pieces.reverse()
        kept = sum(b_ - a_ for a_, b_, _, _ in pieces)
        loss = -(f[-1] + pen * kept + jump_pen * (len(pieces) - 1)) / N
        out = [(a_ * FR, b_ * FR, ca, cb) for a_, b_, ca, cb in pieces]
        out[-1] = (out[-1][0], out[-1][1] + tail, out[-1][2], out[-1][3])
        return out, loss, chars

    def search(self, a16, text, lo, hi, win=25.0, step=15.0):
        """긴 구간은 겹치는 창으로 나눠 찾기. 비슷하면 나중 것(다시 읽은 테이크)"""
        dur = len(a16) / 16000 if a16.ndim == 1 else len(a16) * self.FR
        lo, hi = max(0.0, lo), min(dur, hi)
        if a16.ndim == 2:                                  # 확률표는 창 크기 제한 없음
            win = max(win, hi - lo)
        starts = [lo] if hi - lo <= win + 5 else list(np.arange(lo, hi - win + step, step))
        found = []
        for a in starts:
            r = self.align(a16, text, a, min(hi, a + win + (5 if len(starts) == 1 else 0)))
            if r:
                found.append(r)
        if not found:
            return None
        m = min(f[2] for f in found)
        return max((f for f in found if f[2] <= m + 0.5), key=lambda f: f[0])


def get_w2v(log=print):
    global _w2v
    with _wlock:
        if _w2v is None:
            log("  한국어 음성인식 모델 불러오는 중...")
            _w2v = _W2V()
    return _w2v


_em_mem = {}   # 파일별 글자 확률표 (한 번 계산한 것 재사용)


def _mem_key(path):
    st = os.stat(path)
    return (os.path.abspath(path), st.st_size, st.st_mtime)


_words_mem = {}   # 받아쓰기 결과 (프로그램이 켜져 있는 동안만 기억, 디스크에 남기지 않음)


def w2v_emissions(path, log=print):
    """한국어 모델의 파일 전체 글자 확률표 (받아쓰기 때 만든 것을 다시 씀)"""
    k = _mem_key(path)
    if k not in _em_mem:
        transcribe(path, "", log)
    return _em_mem[k]


def _cache_file(path, tag):
    """오래 두지 않는 저장본 자리 (지금은 다듬은 인터뷰 소리만: 파형 편집 화면을 빨리 열려고)"""
    import hashlib
    import time
    st = os.stat(path)
    key = hashlib.md5(f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime}|{tag}".encode()).hexdigest()
    cdir = os.path.join(APP_DIR, "stt_cache")
    os.makedirs(cdir, exist_ok=True)
    for f in glob.glob(os.path.join(cdir, "*")):          # 3일 지난 것은 정리
        try:
            if time.time() - os.path.getmtime(f) > CACHE_DAYS * 86400:
                os.remove(f)
        except OSError:
            pass
    return os.path.join(cdir, key + ".json")


CACHE_DAYS = 3


def transcribe(path, hint="", log=print, mode=None):
    """단어별 시간 포함 받아쓰기 + 글자 확률표. 결과는 메모리에만 (한 번 돌리면 끝이라 저장 안 함)"""
    k = _mem_key(path)
    if k in _words_mem:
        return _words_mem[k]
    if not w2v_available():
        raise RuntimeError(f"한국어 음성인식 모델이 없어요: {W2V_DIR}")
    m = get_w2v(log)
    log(f"  받아쓰는 중: {os.path.basename(path)}")
    a16 = load_audio(path, 16000)
    words, full = m.emissions(a16, speech_chunks(a16), log)
    if len(_em_mem) >= 4:                                  # 메모리도 최근 몇 개만
        _em_mem.clear()
        _words_mem.clear()
    _em_mem[k], _words_mem[k] = full, words
    return words


# ============================================================ 자르는 위치 다듬기
class Cutter:
    def __init__(self, audio, base=None):
        """base: 원본이 끝나는 초. 뒤에 다른 녹음을 이어 둔 경우 기준은 앞부분에서만 잼"""
        self.a = audio
        hop = SR // 100                                     # 10ms
        n = len(audio) // hop
        fr = audio[:n * hop].reshape(n, hop)
        self.db = 10 * np.log10((fr ** 2).mean(1) + 1e-10)
        self.nb = len(self.db) if base is None else min(len(self.db), int(base * 100))
        floor = np.percentile(self.db[:self.nb], 10)
        peak = np.percentile(self.db[:self.nb], 98)
        self.thr = max(floor + 8, peak - 38)
        # 룸톤: 가장 조용한 0.5초 구간
        w = 50
        if self.nb > w:
            mov = np.convolve(self.db[:self.nb], np.ones(w) / w, "valid")
            k = int(np.argmin(mov))
            self.room = audio[k * hop:(k + w) * hop].copy()
        else:
            self.room = np.zeros(int(0.5 * SR), np.float32)

    def _silent(self, f):
        return f < 0 or f >= len(self.db) or self.db[f] < self.thr

    def units(self, min_sil=0.15):
        """말 덩어리: min_sil초 이상 쉬는 곳을 경계로 나눈 말소리 구간 [(시작, 끝)]"""
        sp = self.db >= self.thr
        out, start, sil = [], None, 0
        for f, v in enumerate(sp):
            if v:
                if start is None:
                    start = f
                sil = 0
            elif start is not None:
                sil += 1
                if sil >= int(min_sil * 100):
                    out.append((start / 100, (f - sil + 1) / 100))
                    start, sil = None, 0
        if start is not None:
            out.append((start / 100, (len(sp) - sil) / 100))
        return out

    def clip_span(self, s, e, drops, units, ds=0.0, de=0.0):
        """[s, e]를 잘라내되 건너뛴 말 덩어리(drops: 번호)는 빼고 이어 붙임.
        이음매의 쉼은 원래 쉼을 0.3초 안쪽으로 줄여 자연스럽게. ds/de: 시작·끝을 손으로 옮긴 양(초)"""
        dur = len(self.a) / SR
        a = min(dur, max(0.0, self.onset(s) - PRE_PAD + ds))
        b = max(a + 0.1, min(dur, self.offset(e) + POST_PAD + de))
        bounds = [(a, b)]
        for u in sorted(drops):
            us, ue = units[u]
            prev_end = max([x[1] for x in units[:u] if x[1] <= us] or [a])
            nxt = [x[0] for x in units[u + 1:] if x[0] >= ue and u + 1 + units[u + 1:].index(x) not in drops]
            nxt_start = nxt[0] if nxt else ue
            x0 = prev_end + min(us - prev_end, 0.30) * 0.8
            y0 = max(ue, nxt_start - 0.03)
            nb = []
            for p, q in bounds:
                if y0 <= p or x0 >= q:
                    nb.append((p, q))
                    continue
                if x0 - p > 0.05:
                    nb.append((p, x0))
                if q - y0 > 0.05:
                    nb.append((y0, q))
            bounds = nb or bounds
        return np.concatenate([self._piece(p, q) for p, q in bounds]), bounds

    def onset(self, t):
        """단어 시작 t 근처에서 실제 말이 시작되는 지점"""
        f = int((t + 0.10) * 100)
        lim = int((t - 0.5) * 100)
        while f > lim and not (self._silent(f) and self._silent(f - 1)):
            f -= 1
        return max(0.0, (f + 1) / 100 if f > lim else t - 0.03)

    def offset(self, t):
        """단어 끝 t 근처에서 실제 말이 끝나는 지점"""
        f = int((t - 0.10) * 100)
        # 받아쓰기의 끝 시간이 늦은 경우 → 실제 말끝까지 되돌아감
        # (바로 뒤 0.35초 안에 말소리가 이어지면 '있고'의 ㄱ 같은 짧은 막힘이므로 되돌아가지 않음)
        if all(self._silent(f + k) for k in range(35)):
            back = int((t - 0.45) * 100)
            while f > back and self._silent(f):
                f -= 1
            return (f + 1) / 100 if f > back else t
        lim = int((t + 0.6) * 100)
        while f < lim and not all(self._silent(f + k) for k in range(10)):   # 0.1초 이상 무음 = 말끝
            f += 1
        return min(len(self.a) / SR, f / 100 if f < lim else t + 0.05)

    def _piece(self, a, b):
        seg = self.a[int(a * SR):int(b * SR)].copy()
        nf = min(int(FADE * SR), len(seg) // 2)
        if nf:
            ramp = np.linspace(0, 1, nf, dtype=np.float32)
            seg[:nf] *= ramp
            seg[-nf:] *= ramp[::-1]
        return seg

    def bursts(self, a, b, min_len=0.05):
        """a~b초 사이 소리 나는 덩어리들 [(시작, 끝)]"""
        out, s = [], None
        f0, f1 = max(0, int(a * 100)), min(len(self.db), int(b * 100))
        for f in range(f0, f1):
            if not self._silent(f):
                s = f if s is None else s
            elif s is not None:
                out.append((s / 100, f / 100))
                s = None
        if s is not None:
            out.append((s / 100, f1 / 100))
        return [x for x in out if x[1] - x[0] >= min_len]

    def splice_clip(self, pieces):
        """원고 대조로 찾은 조각들 [(시작, 끝, ...)]을 잘라 이어 붙임.
        조각 사이는 원래 그 자리의 쉼 길이(0.08~0.35초)를 룸톤으로.
        반환: (오디오, [(원본 시작, 원본 끝, 글자 시작, 글자 끝)])"""
        dur = len(self.a) / SR
        n = len(pieces)
        bounds = []
        for i, (s, e, ca, cb) in enumerate(pieces):
            o = self.onset(s)
            a = o - PRE_PAD if i == 0 else (o if s - o < 0.12 else s - 0.03) - 0.02
            f = self.offset(e)
            b = f + POST_PAD if i == n - 1 else (f if f - e < 0.12 else e + 0.04) + 0.02
            a, b = max(0.0, a), min(dur, max(b, a + 0.05))
            if bounds and bounds[-1][0] < a <= bounds[-1][1]:   # 바로 이어지면(뺄 말이 없음) 한 덩어리
                bounds[-1] = (bounds[-1][0], b, bounds[-1][2], cb)
            else:
                bounds.append((a, b, ca, cb))
        parts, gaps = [], [None]
        for i, (a, b, _, _) in enumerate(bounds):
            if i:
                gaps.append(self.nat_gap(bounds[i - 1][1]))
                parts.append(self.gap(gaps[-1]))
            parts.append(self._piece(a, b))
        return np.concatenate(parts), bounds, gaps

    def nat_gap(self, t):
        """t초 뒤 원래 쉼 길이를 0.08~0.35초로 (인터뷰 조각 이음매 쉼)"""
        f0, k = int(t * 100), 0
        while k < 35 and self._silent(f0 + k):
            k += 1
        return round(min(max(k / 100, 0.08), 0.35), 2)

    def gap(self, sec):
        n = int(sec * SR)
        reps = int(np.ceil(n / max(1, len(self.room))))
        g = np.tile(self.room, reps)[:n].copy()
        nf = min(int(0.02 * SR), n // 2)
        if nf:
            ramp = np.linspace(0, 1, nf, dtype=np.float32)
            g[:nf] *= ramp
            g[-nf:] *= ramp[::-1]
        return g


# ============================================================ 전체 작업
LATE_MARGIN = 1.0   # 끝까지 읽은 시도들 중 손실이 최선+이 값 안이면 가장 나중 것을 고름


NUM_MARGIN = 2.0  # 한 자리 바꾼 숫자가 원고 숫자보다 이만큼 더 잘 맞으면 다르게 읽었을 수 있음 → 확인 필요


def r_has_num(rs):
    return any(r[4] for r in rs)


def pick_readings(m, R, units, texts, dur, log=print, em=None):
    """문장마다 '끝까지 제대로 읽은 마지막 시도'. 숫자가 있으면 숫자를 맞게 읽은 테이크를 먼저 봄
    반환: (고른 것 [(시작, 끝, 손실, 건너뛴 덩어리, 숫자, 숫자 손실들) 또는 None], 문장별 후보 테이크 목록(시간순))"""
    out, alts, lo = [], [], 0.0
    for k, t in enumerate(texts):
        hi = dur
        if k + 1 < len(texts):         # 다음 문장을 처음 끝까지 읽은 곳 전까지만
            nxt = [r for r in m.readings(R, units, texts[k + 1], lo, min(dur, lo + 150)) if r[2] <= CTC_OK]
            if nxt:
                hi = min(r[0] for r in nxt) + 0.3
        rs = m.readings(R, units, t, lo, min(hi, lo + 150))
        ok = [r for r in rs if r[2] <= CTC_OK] or [r for r in rs if r[2] <= CTC_MAYBE]
        ok = [r + ([m.num_check(em, nm, r[0], r[1]) for nm in r[4]] if em is not None else [],) for r in ok]
        good = [r for r in ok if all(x[0] <= NUM_MARGIN for x in r[5])]
        if r_has_num(ok) and good:                         # 숫자를 맞게 읽은 테이크가 있으면 그중에서 고름
            pick_from = good
        else:
            pick_from = ok
        if not ok:
            out.append(None)
            alts.append([])
            continue
        best = min(r[2] for r in pick_from)
        pick = max((r for r in pick_from if r[2] <= best + LATE_MARGIN), key=lambda r: r[0])
        out.append(pick)
        alts.append(sorted(ok, key=lambda r: r[0]))
        lo = pick[1] - 0.1
        if (k + 1) % 5 == 0 or k + 1 == len(texts):
            log(f"    {k + 1}/{len(texts)} 문장")
    return out, alts


# ============================================================ 편집 정보(검토·수정 화면에서 고치고 다시 만들기)
def _take_of(sent):
    if sent.get("take") is None or not sent["takes"]:
        return None
    return sent["takes"][sent["take"]]


def _pad_to(cut, seg, want):
    """쉼 조각 seg를 want초로: 길면 가운데를 덜어내고, 짧으면 가운데에 룸톤을 넣음"""
    n = max(int(0.3 * SR), int(want * SR))
    if len(seg) == n:
        return seg
    h = min(len(seg), n) // 2
    if len(seg) > n:
        return np.concatenate([seg[:h], seg[len(seg) - (n - h):]])
    return np.concatenate([seg[:h], cut.gap((n - len(seg)) / SR), seg[h:]])


def render_dub(proj, cut=None, only=None):
    """편집 정보 → (편집본, 문장별 [편집본 시작초, 원본 구간들, 앞 쉼초] 또는 None)
    only: 이 문장 번호들(0부터)만 이어 붙임(미리 듣기)"""
    if cut is None:
        cut = project_cutter(proj)
    units = [tuple(u) for u in proj["units"]]
    sents = proj["sentences"]
    iv = proj.get("kind") == "interview"     # 인터뷰: 조각은 찾은 구간 그대로, 이음매 쉼은 짧게(원래 쉼 0.08~0.35초)

    def nat_pause(p, q):
        e0, s1 = cut.offset(p["e"]), cut.onset(q["s"])
        if not 0 < s1 - e0 < 3.0:
            return None
        if any(u[0] > e0 + 0.05 and u[1] < s1 - 0.05 for u in units):
            return None
        return s1 - e0

    found = [_take_of(s) for s in sents if _take_of(s)]
    nat = [x for x in (nat_pause(a, b) for a, b in zip(found, found[1:])) if x]
    cut_pause = min(PAUSE_CUT_MAX, max(PAUSE_CUT_MIN, float(np.median(nat)) if nat else GAP_SEC + PRE_PAD + POST_PAD))
    pieces, info, prev, prev_b = [], [], None, None
    for k, st in enumerate(sents):
        tk = _take_of(st)
        if tk is None or (only is not None and k not in only):
            info.append(None)
            continue
        drops = [u for u in tk["drops"] if u not in st.get("keep", [])]
        if iv:
            dur = len(cut.a) / SR
            a_ = min(dur - 0.05, max(0.0, tk["s"] + st.get("ds", 0.0)))
            b_ = max(a_ + 0.05, min(dur, tk["e"] + st.get("de", 0.0)))
            seg, bounds = cut._piece(a_, b_), [(a_, b_)]
        else:
            seg, bounds = cut.clip_span(tk["s"], tk["e"], drops, units, st.get("ds", 0.0), st.get("de", 0.0))
        xcuts = [tuple(x) for x in st.get("xcuts", [])]           # 파형 화면에서 직접 지운 구간(원본 시간)
        if xcuts:
            nb = []
            for p_, q_ in bounds:
                parts_ = [(p_, q_)]
                for xa, xb in xcuts:
                    tmp = []
                    for s0, e0 in parts_:
                        if xb <= s0 or xa >= e0:
                            tmp.append((s0, e0))
                            continue
                        if xa - s0 > 0.02:
                            tmp.append((s0, xa))
                        if e0 - xb > 0.02:
                            tmp.append((xb, e0))
                    parts_ = tmp
                nb += parts_
            if nb:
                bounds = nb
                seg = np.concatenate([cut._piece(p_, q_) for p_, q_ in bounds])
        gap, gap_tl = None, None
        if pieces and iv:
            want = st.get("gap")
            if want is None:
                want = cut.nat_gap(prev_b)
            g = cut.gap(max(0.03, want))
            g0 = sum(len(x) for x in pieces) / SR
            pieces.append(g)
            gap, gap_tl = want, (g0, g0 + len(g) / SR)
        elif pieces:
            npz = nat_pause(prev, tk) if prev else None
            want = st.get("gap")
            if want is None:
                want = min(npz, PAUSE_MAX) if npz is not None else cut_pause
            # 이어 읽은 곳은 원래 쉼(숨소리 포함)을 바탕으로, 아니면 룸톤으로 길이를 맞춤
            pads = PRE_PAD + POST_PAD
            if npz is not None and bounds[0][0] > prev_b:
                g = _pad_to(cut, cut._piece(prev_b, bounds[0][0]), want - pads)
            else:
                g = cut.gap(max(0.3, want - pads))
            g0 = sum(len(x) for x in pieces) / SR
            pieces.append(g)
            gap, gap_tl = want, (g0, g0 + len(g) / SR)
        pos = sum(len(x) for x in pieces) / SR
        pieces.append(seg)
        # 편집본 시간 ↔ 원본 시간 대응 (파형 화면용)
        ptl, t = [], pos
        for p_, q_ in bounds:
            L = (int(q_ * SR) - int(p_ * SR)) / SR
            ptl.append((t, t + L, p_, q_))
            t += L
        seams = []
        for i_ in range(len(bounds) - 1):
            ra, rb = bounds[i_][1], bounds[i_ + 1][0]
            kind = next((("drop", u) for u in drops if units[u][0] < rb and units[u][1] > ra), None)
            if kind is None:
                kind = next((("x", j_) for j_, (xa, xb) in enumerate(xcuts) if xa < rb + 0.03 and xb > ra - 0.03),
                            ("x", -1))
            seams.append({"t": ptl[i_][1], "kind": kind[0], "id": kind[1], "a": ra, "b": rb})
        restored = []
        for u in st.get("keep", []):
            if u not in tk["drops"]:
                continue
            for t0_, t1_, p_, q_ in ptl:
                if p_ <= units[u][0] < q_:
                    restored.append({"u": u, "t0": t0_ + units[u][0] - p_,
                                     "t1": min(t1_, t0_ + units[u][1] - p_)})
                    break
        info.append({"pos": pos, "bounds": bounds, "gap": gap, "gap_tl": gap_tl, "pieces": ptl,
                     "seams": seams, "restored": restored})
        prev, prev_b = tk, bounds[-1][1]
    # 끝 여백: 마지막 인사 뒤 바로 끊기지 않게. 녹음에서 뒤가 조용하면 그 소리, 아니면 룸톤. 끝은 서서히 줄임
    want = proj.get("tail")
    want = (0.0 if iv else END_PAD) if want is None else want    # 인터뷰는 기본 여백 없음
    if pieces and prev_b is not None and only is None and want > 0:
        L = max(0.05, want - POST_PAD)
        f0, f1 = int(prev_b * 100), int((prev_b + L) * 100)
        quiet = f1 <= (cut.nb if f0 < cut.nb else len(cut.db)) and all(cut.db[f] < cut.thr for f in range(f0, f1))
        tail = cut._piece(prev_b, prev_b + L) if quiet else cut.gap(L)
        nf = min(len(tail), int(0.3 * SR))
        if nf:
            tail = tail.copy()
            tail[-nf:] *= np.linspace(1, 0, nf, dtype=np.float32)
        t0_ = sum(len(x) for x in pieces) / SR
        pieces.append(tail)
        last = max(k for k, x in enumerate(info) if x)
        info[last]["tail_tl"] = (t0_, t0_ + len(tail) / SR)
        info[last]["tail"] = want
    edited = np.concatenate(pieces) if pieces else np.zeros(SR // 2, np.float32)
    return edited, info


def project_path(wav_path):
    return os.path.splitext(wav_path)[0] + ".편집정보.json"


def save_project(proj, path):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(proj, fp, ensure_ascii=False, indent=1)


def load_project(path):
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


def dub_by_script(reporter, dub_path, words, log=print):
    """원고 중심 더빙 편집. 반환: (원본, 편집본, 리포트 줄, 확인 필요 수, 문장 안 자른 곳 수, 편집 정보)"""
    m = get_w2v(log)
    em = w2v_emissions(dub_path, log)
    R = m.rel_table(em)
    audio = load_audio(dub_path)
    cut = Cutter(audio)
    units = cut.units()
    log("  원고와 소리를 직접 맞추는 중...")
    picks, alts = pick_readings(m, R, units, [it["text"] for it in reporter], len(audio) / SR, log, em=em)

    def said(a, b):
        return "".join(w["w"] for w in words if w["e"] > a and w["s"] < b).strip()

    sents = []
    for it, p, al in zip(reporter, picks, alts):
        takes = [{"s": r[0], "e": r[1], "loss": r[2], "drops": list(r[3]),
                  "drop_text": {str(u): said(*units[u]) for u in r[3]},
                  "nums": [{"expr": nm[0], "read": nm[1], "margin": ck[0],
                            "heard": ck[1] if ck[0] > NUM_MARGIN else None}
                           for nm, ck in zip(r[4], r[5])]} for r in al]
        sents.append({"text": it["text"], "takes": takes,
                      "take": al.index(p) if p else None, "auto_take": al.index(p) if p else None,
                      "ds": 0.0, "de": 0.0, "keep": [], "gap": None, "xcuts": []})
    proj = {"version": 1, "dub": dub_path, "units": [list(u) for u in units], "sentences": sents}
    edited, info = render_dub(proj, cut)
    lines, warn, mids = ["■ 더빙 (문장별: 끝까지 읽은 마지막 시도)"], 0, 0
    pts = []                                          # 들어볼 곳: (편집본 초 또는 None, 설명, 주의 여부)
    for k, (st, inf) in enumerate(zip(sents, info), 1):
        tk = _take_of(st)
        if tk is None:
            pts.append((None, f"{k}번 문장 · 녹음에서 못 찾아 빠짐", True))
            warn += 1
            lines.append(f"{k:2d}. [확인 필요] 녹음에서 못 찾음 → 빠짐")
            lines.append(f"    원고: {st['text']}")
            continue
        loss = tk["loss"]
        flag = "OK" if loss <= CTC_OK else "확인 필요"
        warn += flag != "OK"
        b = inf["bounds"]
        how = f"테이크 {st['take'] + 1}/{len(st['takes'])}"
        lines.append(f"{k:2d}. [{flag}] {how}  원본 {fmt_t(b[0][0])}~{fmt_t(b[-1][1])}"
                     f"  → 편집본 {fmt_t(inf['pos'])}  원고 대조 {'좋음' if loss <= 3 else '보통' if loss <= CTC_OK else '낮음'}")
        lines.append(f"    원고: {st['text']}")
        for nm in tk.get("nums", []):                     # 숫자는 틀리면 안 되므로 늘 들어볼 곳에 올림
            bad = bool(nm.get("heard"))
            warn += bad
            if bad:
                lines.append(f"    숫자: [확인 필요] 원고는 {nm['expr']}, 녹음에서는 {nm['heard']}로 들림")
                pts.append((inf["pos"], f"{k}번 문장 · 숫자 확인: 원고는 {nm['expr']}, 녹음에서는 {nm['heard']}", True))
            else:
                lines.append(f"    숫자: {nm['expr']} → '{nm['read']}'")
                pts.append((inf["pos"], f"{k}번 문장 · 숫자 {nm['expr']} → '{nm['read']}'", False))
        if flag != "OK":
            lines.append(f"    인식: {said(tk['s'], tk['e'])}")
            pts.append((inf["pos"], f"{k}번 문장 · 원고와 덜 맞음", True))
        for sm in inf["seams"]:
            pts.append((max(0.0, sm["t"] - 1.0), f"{k}번 문장 · 다시 읽은 앞쪽 자름", False))
        for u in sorted(tk["drops"]):
            lines.append(f"    ✂ 다시 읽어서 앞쪽을 잘라냄: \"{tk['drop_text'][str(u)]}\" "
                         f"(원본 {fmt_t(units[u][0])}~{fmt_t(units[u][1])})")
            mids += 1
    return audio, edited, lines, warn, mids, proj, pts


def _edit_dub(reporter, dub_path, out_dir, stem, log, step):
    """더빙: 원고를 소리에 직접 맞춰 문장마다 마지막으로 끝까지 읽은 곳을 고름"""
    step(1, "더빙 받아쓰는 중")
    log("[1] 더빙 원본 분석")
    words = transcribe(dub_path, "", log)
    step(1, "원고와 더빙 맞추는 중")
    audio, edited, lines, warn, mids, proj, dpts = dub_by_script(reporter, dub_path, words, log)
    rep = list(lines)
    dub_out = unique_path(os.path.join(out_dir, f"{stem}_자동편집.wav"))
    save_wav(dub_out, edited)
    save_project(proj, project_path(dub_out))
    points = [{"proj": project_path(dub_out) if t is not None else None, "t": t, "text": "더빙 " + x, "warn": w}
              for t, x, w in dpts]
    log(f"  더빙 완료 → {os.path.basename(dub_out)} ({len(edited) / SR:.1f}초, 원본 {len(audio) / SR:.1f}초)")
    rep.append(f"→ {os.path.basename(dub_out)}  ({len(edited) / SR:.1f}초 / 원본 {len(audio) / SR:.1f}초)")
    rep.append("")
    return {"rep": rep, "outputs": [dub_out, project_path(dub_out)], "points": points, "warn": warn, "mids": mids}


def edit_report(script_text, dub_path, interview_paths=(), log=print, iv_denoise="끄기", iv_clarity="끄기",
                progress=None, points=None, out_dir=None):
    """dub_path·interview_paths 중 하나만 있어도 됨 (더빙만 / 인터뷰만 편집)
    out_dir: 결과를 둘 폴더. 없으면 녹음 옆 (새 화면은 작업 폴더에 두고, 저장을 눌러야 녹음 옆에 씀)
    progress(단계, 설명): 0 원고 · 1 더빙 · 2 인터뷰 · 3 저장
    points: 리스트를 주면 들어볼 곳을 채움 {"proj": 편집정보 경로 또는 None, "t": 편집본 초, "text", "warn"}"""
    step = progress or (lambda i, t: None)
    points = [] if points is None else points
    step(0, "원고 읽는 중")
    items = parse_script(script_text)
    reporter = [it for it in items if it["type"] == "reporter"]
    quotes = [it for it in items if it["type"] == "interview"]
    interview_paths = [p for p in interview_paths if p]
    if not dub_path and not interview_paths:
        raise RuntimeError("더빙 원본이나 인터뷰 원본 중 하나는 넣어주세요.")
    if dub_path and not reporter:
        raise RuntimeError("원고에서 기자 문장을 찾지 못했습니다.")
    if not dub_path and not quotes:
        # 인터뷰만 편집하는데 ▶ 표시가 없으면 붙여넣은 글 전체를 인용구 하나로 봄
        body = " ".join(it["text"] for it in items).strip().strip('"“”')
        if not norm(body):
            raise RuntimeError("인터뷰 인용구를 붙여넣어 주세요.")
        quotes = [{"type": "interview", "speaker": "", "text": body}]
    log(f"원고: 기자 문장 {len(reporter)}개, 인터뷰 {len(quotes)}개")
    if not w2v_available():
        raise RuntimeError(f"한국어 음성인식 모델이 없어요: {W2V_DIR}")
    base = dub_path or interview_paths[0]              # 결과는 이 파일 옆에 저장
    out_dir = out_dir or os.path.dirname(base)
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(base))[0]
    rep = [f"리포트 자동 편집 결과",
           f"더빙 원본: {os.path.basename(dub_path)}" if dub_path else "더빙: 넣지 않음 (인터뷰만 편집)", ""]
    outputs = []
    warn = mids = 0
    if dub_path:
        _dub_part = _edit_dub(reporter, dub_path, out_dir, stem, log, step)
        rep += _dub_part["rep"]
        outputs += _dub_part["outputs"]
        points += _dub_part["points"]
        warn, mids = _dub_part["warn"], _dub_part["mids"]
    else:
        step(1, "더빙 없음")
    step(2, "인터뷰 찾는 중" if quotes and interview_paths else "인터뷰 없음")

    # ---------- 인터뷰
    if quotes and interview_paths:
        # 이 PC: 인용구 글자를 녹취 전체에 직접 맞춤. 기자가 중간 말을 빼고 이어 붙인 인용도
        # 조각조각 찾아 이어 붙임. 넣은 파일에 없는 인용구는 싱크(영상) 인터뷰로 보고 건너뜀
        log("[2] 인터뷰 원본 분석")
        m = get_w2v(log)
        iv = []
        for p in interview_paths:
            w = transcribe(p, "", log, mode="fast")
            iv.append((p, w, m.rel_table(w2v_emissions(p, log))))
        rep.append("■ 인터뷰 (넣은 녹취 파일에 있는 인용구만 발췌)")
        if iv_denoise in LEVELS[1:] or iv_clarity in LEVELS[1:]:
            rep.append(f"  소리 다듬기: 잡음 제거 {iv_denoise} · 목소리 또렷하게 {iv_clarity}")
        n_out, proc = 0, {}
        for qn, q in enumerate(quotes, 1):
            best, qtext, qnums = None, q["text"], []
            qv = number_variants(q["text"])[:IV_NUM_VARIANTS]
            for p, w, R in iv:
                for vt, vinfo in qv:
                    res = m.splice(R, vt)
                    if res and (best is None or res[1] < best[1][1]):
                        best, qtext, qnums = (p, res, w), vt, vinfo
            if (best is None or best[1][1] > IV_MAYBE
                    or len(best[1][2]) / len(best[1][0]) < IV_MIN_PIECE):
                rep.append(f"{qn}. [건너뜀] {q['speaker']}: 넣은 녹취 파일에 없는 말 → 싱크 인터뷰로 보고 파일 안 만듦")
                rep.append(f"    원고: {q['text'][:40]}{'…' if len(q['text']) > 40 else ''}")
                log(f"  {q['speaker']} 인용구는 녹취 파일에 없어 건너뜀 (싱크)")
                points.append({"proj": None, "t": None, "text": (f"{q['speaker']} 인용구".strip() + (
                    " · 싱크로 보고 건너뜀" if dub_path else " · 녹취에서 못 찾음")),
                               "warn": False})
                continue
            p, (pcs, loss, chars), w = best
            if p not in proc:
                if iv_denoise in LEVELS[1:] or iv_clarity in LEVELS[1:]:
                    step(2, "인터뷰 소리 다듬는 중")
                proc[p] = Cutter(processed_audio(p, iv_denoise, iv_clarity, log))
            icut = proc[p]
            _, bounds, gaps = icut.splice_clip(pcs)
            # 파형 화면에서 고칠 수 있게 조각마다 편집 정보로 (더빙의 문장 자리에 조각)
            wl = [(x, len(norm(x))) for x in qtext.split()]

            def piece_text(ca, cb):
                out, pos = [], 0
                for x, n in wl:
                    if n and ca <= pos + n / 2 < cb:
                        out.append(x)
                    pos += n
                return " ".join(out).strip('"“”') or chars[ca:cb]
            sents = [{"text": piece_text(ca, cb), "takes": [{"s": a, "e": b, "loss": loss, "drops": [], "drop_text": {}}],
                      "take": 0, "auto_take": 0, "ds": 0.0, "de": 0.0, "keep": [], "gap": None, "xcuts": []}
                     for a, b, ca, cb in bounds]
            iproj = {"version": 1, "kind": "interview", "dub": p, "speaker": q["speaker"], "quote": q["text"],
                     "nums": [{"expr": ex, "read": rd} for ex, rd, *_ in qnums],
                     "denoise": iv_denoise, "clarity": iv_clarity, "units": [], "sentences": sents}
            seg, iinfo = render_dub(iproj, icut)
            name = re.sub(r'[\\/:*?"<>|]', "", q["speaker"]) or "인터뷰"
            o = unique_path(os.path.join(out_dir, f"{name}_자동발췌.wav" if len(quotes) == 1
                                         else f"{qn:02d}_{name}_자동발췌.wav"))
            save_wav(o, seg)
            outputs.append(o)
            save_project(iproj, project_path(o))
            outputs.append(project_path(o))
            for k in range(1, len(bounds)):
                what = "순서 바꿔 이어 붙임" if bounds[k][0] < bounds[k - 1][1] else \
                    f"중간 {bounds[k][0] - bounds[k - 1][1]:.1f}초 뺌"
                points.append({"proj": project_path(o), "t": max(0.0, iinfo[k]["gap_tl"][0] - 1.5),
                               "text": f"인터뷰 {q['speaker']}".strip() + f" · {what}", "warn": False})
            if loss > IV_OK:
                points.append({"proj": project_path(o), "t": 0.0, "text": f"인터뷰 {q['speaker']}".strip() + " · 원고와 덜 맞음",
                               "warn": True})
            for ex, rd, *_ in qnums:
                points.append({"proj": project_path(o), "t": 0.0,
                               "text": f"인터뷰 {q['speaker']}".strip() + f" · 숫자 {ex} → '{rd}'", "warn": False})
            n_out += 1
            flag = "OK" if loss <= IV_OK else "확인 필요"
            warn += flag != "OK"
            rep.append(f"{qn}. [{flag}] {q['speaker']}  {os.path.basename(p)}"
                       f" {fmt_t(min(x[0] for x in bounds))}~{fmt_t(max(x[1] for x in bounds))}"
                       f"  원고 대조 {'좋음' if loss <= 2 else '보통' if loss <= IV_OK else '낮음'}"
                       f"  → {os.path.basename(o)} ({len(seg) / SR:.1f}초)")
            if len(bounds) > 1:
                rep.append(f"    조각 {len(bounds)}개를 원고 순서대로 이어 붙임:")
                for k, (a, b, ca, cb) in enumerate(bounds):
                    rep.append(f"      {k + 1}) 원본 {fmt_t(a)}~{fmt_t(b)}  \"{sents[k]['text']}\"")
                    if k + 1 < len(bounds):
                        na = bounds[k + 1][0]
                        if na < b:
                            rep.append("         ↩ 다음 조각은 녹취 앞쪽에서 가져옴 (순서 바꿈)")
                        else:
                            gone = "".join(x["w"] for x in w if x["s"] >= b - 0.05 and x["e"] <= na + 0.05).strip()
                            rep.append(f"         ✂ 뺀 말: \"{gone or '(쉼·작은 소리)'}\" ({na - b:.1f}초)")
                mids += len(bounds) - 1
            log(f"  인터뷰 완료 → {os.path.basename(o)} ({len(seg) / SR:.1f}초, 조각 {len(bounds)}개)")
        if not n_out:
            rep.append("  ※ 인용구를 하나도 못 찾았어요. 녹취 파일이 맞는지 확인해 보세요.")
        rep.append("")
    elif quotes:
        rep.append("■ 인터뷰: 녹취 파일을 넣지 않음 → 모두 싱크 인터뷰로 보고 건너뜀")

    step(3, "저장하는 중")
    rep.insert(2, (f"확인 필요: {warn}곳" if warn else "확인 필요: 없음")
               + (f" / 문장 안에서 잘라낸 곳: {mids}곳 (한 번 들어보세요)" if mids else ""))
    rep_path = unique_path(os.path.join(out_dir, f"{stem}_편집리포트.txt"))
    open(rep_path, "w", encoding="utf-8-sig").write("\n".join(rep))
    outputs.append(rep_path)
    log(f"끝! 확인 필요 {warn}곳 — 편집 리포트: {os.path.basename(rep_path)}")
    return outputs, "\n".join(rep)


if __name__ == "__main__":
    # 명령줄: python report_editor.py 원고.txt 더빙원본(없으면 -) [인터뷰원본 ...]
    script = open(sys.argv[1], encoding="utf-8-sig").read()
    outs, report = edit_report(script, None if sys.argv[2] == "-" else sys.argv[2], sys.argv[3:])
    print(report)
