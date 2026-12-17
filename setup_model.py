"""한국어 음성인식 모델 내려받기 (약 360MB, 처음 한 번만)

kresnik/wav2vec2-large-xlsr-korean 을 ONNX로 바꿔 8비트로 압축한 파일입니다 (tools/export_w2v.py 로 만듦).
"""
import os
import urllib.request

URL = "https://github.com/xixixehska-cell/report-voice-editor/releases/download/v1.0/w2v_int8.onnx"
DEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "w2v-ko", "w2v_int8.onnx")


def main():
    if os.path.exists(DEST):
        print("이미 있어요:", DEST)
        return
    print("한국어 음성인식 모델 내려받는 중... (약 360MB)")
    tmp = DEST + ".part"

    def hook(n, bs, total):
        if total > 0 and n % 200 == 0:
            print(f"  {min(100, n * bs * 100 // total)}%", flush=True)

    urllib.request.urlretrieve(URL, tmp, hook)
    os.replace(tmp, DEST)
    print("완료:", DEST)


if __name__ == "__main__":
    main()
