"""한국어 음성인식 모델 내려받기 (약 1.2GB, 처음 한 번만)"""
import os

from huggingface_hub import snapshot_download

DEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "w2v-ko")

if __name__ == "__main__":
    print("한국어 음성인식 모델 내려받는 중... (약 1.2GB)")
    snapshot_download(
        repo_id="kresnik/wav2vec2-large-xlsr-korean",
        local_dir=DEST,
        allow_patterns=["*.json", "model.safetensors"],
    )
    ok = os.path.exists(os.path.join(DEST, "model.safetensors"))
    print("완료:" if ok else "실패: 모델 파일이 없어요 →", DEST)
