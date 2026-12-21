# 리포트 음성 편집기

방송 리포트 원고를 붙여넣고 더빙·인터뷰 녹음 원본을 넣으면, **원고에 맞춰 녹음을 자동으로 잘라 붙여주는** 윈도우용 프로그램입니다.

- **더빙**: 문장마다 여러 번 다시 읽은 녹음에서 원고와 맞는 마지막 테이크만 골라, 자연스러운 쉼으로 이어 붙입니다.
- **인터뷰**: 원고에 들어간 인용구만 녹취에서 찾아 발췌합니다. 말 순서가 원고와 달라도 문장 단위로 찾아 붙이고, 중간의 추임새는 자연스러운 범위에서 남깁니다. 녹취에 없는 인용구(싱크)는 건너뜁니다.
- **소리 다듬기**: 인터뷰에 잡음 제거·목소리 또렷하게를 단계별(끄기/약/중/강)로 적용할 수 있습니다.
- **편집 화면**: 리포트마다 편집 창이 따로 열려, 원고와 파형을 나란히 보며 테이크·쉼·자른 곳을 고치고 저장합니다. 처리하는 동안 입력 창에 다음 리포트를 넣어 둘 수 있습니다.
- **다시 읽은 녹음 추가**: 문장을 따로 다시 녹음한 파일을 그 문장의 새 테이크로 넣을 수 있습니다.
- **숫자 확인**: 원고의 숫자·기호(4.00~4.25%, 3~4개월, 3명 등)는 읽는 방법이 여러 가지라 후보를 만들어 녹음과 가장 잘 맞는 읽기를 고릅니다. 숫자가 든 문장은 모두 '들어볼 곳'에 올리고, 원고와 다른 숫자로 읽은 것 같으면 녹음에서 들린 숫자와 함께 경고합니다.
- **더빙만 / 인터뷰만**: 둘 중 하나만 넣어도 됩니다. 인터뷰만 편집할 때는 원고 전체나 인용구만 붙여넣으면 됩니다.
- 모든 처리는 **내 PC 안에서만** 합니다. 녹음을 외부로 보내지 않습니다.

원본 녹음은 건드리지 않고, 결과는 더빙 원본(인터뷰만이면 인터뷰 원본)과 같은 폴더에 새 파일로 저장합니다.

## 바로 쓰기 (설치 없음)

1. [**report-voice-editor.zip** 내려받기](https://github.com/xixixehska-cell/report-voice-editor/releases/latest/download/report-voice-editor.zip) (약 440MB) — 또는 [Releases](https://github.com/xixixehska-cell/report-voice-editor/releases)에서
2. 압축을 풀면 나오는 `리포트 음성 편집기` 폴더를 문서 같은 곳에 둡니다 (바탕화면·Program Files는 피하기).
3. 폴더 안 `바탕화면에 바로가기 만들기.bat`을 실행하면 바탕화면에 아이콘이 생깁니다.

파이썬·ffmpeg·모델이 모두 들어 있어 따로 설치할 것은 없습니다.
처음 실행할 때 Windows가 '알 수 없는 앱' 경고를 띄우면 **추가 정보 → 실행**을 누르세요.

## 원고 형식

```
【 기자 】
첫 문장입니다.
둘째 문장입니다.

▶ (☎) 홍길동 / OO대 교수
- "인용구 내용..."

셋째 문장입니다.
```

- `【 기자 】` 아래부터 기자 멘트로 봅니다. 다음 `【 … 】`가 나오면 끝납니다.
- `▶ 이름 / 소속` 다음 줄이 그 사람의 인터뷰 인용구입니다. 전화 인터뷰 `(☎)` 표시는 이름에서 빠집니다.
- `[ … ]`, `영상편집`, `그래픽` 같은 줄은 무시합니다.

## 소스로 실행 (Windows)

1. [Python 3.11](https://www.python.org/downloads/) 설치 (*Add python.exe to PATH* 체크)
2. [ffmpeg](https://ffmpeg.org/download.html) 설치 — `winget install Gyan.FFmpeg` 로도 됩니다. (또는 `ffmpeg/ffmpeg.exe`에 두기)
3. 라이브러리 설치 (약 120MB)

   ```
   pip install -r requirements.txt
   ```

4. 한국어 음성인식 모델 내려받기 (약 360MB, 한 번만)

   ```
   python setup_model.py
   ```

5. 실행

   ```
   pythonw report_editor_app.py
   ```
   새 화면은 Edge WebView2를 씁니다(Windows 10/11에 대부분 깔려 있음). 없으면 예전 화면(`report_editor_gui.py`)이 열립니다.
   ```
   ```

## 가볍게 만든 방법

처음에는 PyTorch(850MB)와 원본 음성인식 모델(1.2GB)로 돌렸지만, 지금은 둘 다 [ONNX Runtime](https://onnxruntime.ai)으로 바꿨습니다.

| | 처음 | 지금 |
|---|---|---|
| 음성인식 모델 | 1.2GB | 358MB (8비트 압축) |
| 실행 엔진 | PyTorch 850MB | ONNX Runtime 52MB |
| 잡음 제거 모델 | PyTorch 안 | 9MB |
| 처리 시간 (3분 30초 더빙 + 인터뷰) | 6분 13초 | 1분 23초 |

리포트 4건으로 비교했을 때 고른 테이크·자른 위치가 모두 같았습니다(66문장, 위치 차 0.000초).
변환 방법은 `tools/`에 있습니다 (개발용, PyTorch 필요).

## 파일

| 파일 | 내용 |
|---|---|
| `report_editor_app.py` | 실행 파일 (새 화면 창) |
| `app_server.py` | 새 화면과 엔진을 잇는 부분 (이 PC 안에서만 열림) |
| `web/` | 새 화면 (HTML·CSS·JS) |
| `report_editor_gui.py` | 예전 화면 (WebView2가 없을 때) |
| `report_editor.py` | 원고 해석, 원고-음성 맞추기, 자르기·붙이기 |
| `review_window.py` | 예전 화면의 파형 편집 |
| `noise_cleaner.py` | 잡음 제거 (DeepFilterNet3, ONNX) |
| `vad.py` | 말소리 구간 찾기 (Silero VAD) |
| `models/` | 잡음 제거·말소리 구간 모델, 음성인식 글자표 (음성인식 모델 본체는 setup_model.py로) |
| `tools/` | 모델 변환 스크립트 (개발용) |

## 사용한 오픈소스

- 음성인식: [kresnik/wav2vec2-large-xlsr-korean](https://huggingface.co/kresnik/wav2vec2-large-xlsr-korean) — ONNX 변환·8비트 압축해 사용
- 잡음 제거: [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet) (MIT/Apache-2.0)
- 말소리 구간: [Silero VAD](https://github.com/snakers4/silero-vad) (MIT), [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT)의 vad.py 일부
- [ONNX Runtime](https://github.com/microsoft/onnxruntime) (MIT), NumPy, soundfile, tkinterdnd2
- 새 화면: [pywebview](https://github.com/r0x0r/pywebview) (BSD-3), [pythonnet](https://github.com/pythonnet/pythonnet) (MIT), 글꼴 [Pretendard](https://github.com/orioncactus/pretendard) (OFL)
- 배포 zip에 든 [ffmpeg](https://ffmpeg.org)는 GPL v3 빌드(gyan.dev)입니다.

각 프로젝트의 라이선스를 따릅니다.

## 라이선스

MIT
