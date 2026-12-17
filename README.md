# 리포트 음성 편집기

방송 리포트 원고를 붙여넣고 더빙·인터뷰 녹음 원본을 넣으면, **원고에 맞춰 녹음을 자동으로 잘라 붙여주는** 윈도우용 프로그램입니다.

- **더빙**: 문장마다 여러 번 다시 읽은 녹음에서, 원고와 맞는 마지막 테이크만 골라 자연스러운 쉼으로 이어 붙입니다.
- **인터뷰**: 원고에 들어간 인용구만 녹취에서 찾아 발췌합니다. 말 순서가 원고와 달라도 문장 단위로 찾아 붙이고, 중간의 추임새는 자연스러운 범위에서 남깁니다. 녹취에 없는 인용구(싱크)는 건너뜁니다.
- **소리 다듬기**: 인터뷰에 잡음 제거·목소리 또렷하게를 단계별(끄기/약/중/강)로 적용할 수 있습니다.
- **파형 편집**: 결과를 파형으로 보며 문장 길이, 쉼, 자른 곳을 직접 고치고 다시 저장할 수 있습니다.
- 모든 처리는 **내 PC 안에서만** 이뤄집니다. 녹음이 외부로 전송되지 않습니다.

원본 녹음은 건드리지 않고, 결과는 더빙 원본과 같은 폴더에 새 파일로 저장합니다.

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

## 설치 (Windows)

1. [Python 3.11](https://www.python.org/downloads/) 설치 (설치할 때 *Add python.exe to PATH* 체크)
2. [ffmpeg](https://ffmpeg.org/download.html) 설치 — 명령 프롬프트에서 `winget install Gyan.FFmpeg` 로도 설치할 수 있습니다.
3. 이 폴더에서 필요한 라이브러리 설치

   ```
   pip install -r requirements.txt
   ```

4. 한국어 음성인식 모델 내려받기 (약 1.2GB, 한 번만)

   ```
   python setup_model.py
   ```

5. 실행

   ```
   pythonw report_editor_gui.py
   ```

   바탕화면에 바로가기를 만들려면 대상에 `pythonw.exe 경로` + `report_editor_gui.py 경로`를 넣고, 아이콘은 `app_icon.ico`를 고르면 됩니다.

## 파일

| 파일 | 내용 |
|---|---|
| `report_editor_gui.py` | 메인 화면 |
| `report_editor.py` | 원고 해석, 음성 정렬, 자르기·붙이기 |
| `review_window.py` | 파형 편집 화면 |
| `noise_cleaner.py` | 잡음 제거 (DeepFilterNet) |
| `setup_model.py` | 음성인식 모델 내려받기 |

## 사용한 오픈소스

- 음성인식: [kresnik/wav2vec2-large-xlsr-korean](https://huggingface.co/kresnik/wav2vec2-large-xlsr-korean)
- 잡음 제거: [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet)
- 음성 구간 찾기: [faster-whisper](https://github.com/SYSTRAN/faster-whisper)의 Silero VAD
- 그 밖에 PyTorch, Hugging Face Transformers, ffmpeg, tkinterdnd2

각 프로젝트의 라이선스를 따릅니다.

## 라이선스

MIT
