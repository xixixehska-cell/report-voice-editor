"""(개발용) 한국어 wav2vec2 모델 → ONNX → 8비트 압축 (models/w2v-ko/w2v_int8.onnx)

일반 사용자는 필요 없습니다. setup_model.py 가 변환된 파일을 내려받습니다.
필요한 것: pip install torch transformers onnx onnxruntime ml_dtypes "numpy<2"
"""
import os
import sys
import tempfile

import numpy as np
import torch
from transformers import Wav2Vec2ForCTC

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "models", "w2v-ko")
REPO = "kresnik/wav2vec2-large-xlsr-korean"


class Net(torch.nn.Module):
    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, x):
        return torch.log_softmax(self.m(x).logits, -1)


def main():
    import onnx
    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    os.makedirs(OUT, exist_ok=True)
    net = Net(Wav2Vec2ForCTC.from_pretrained(REPO).eval()).eval()
    tmp = tempfile.mkdtemp()
    fp32 = os.path.join(tmp, "w2v_fp32.onnx")
    torch.onnx.export(net, (torch.randn(1, 16000 * 3),), fp32, opset_version=17, input_names=["x"],
                      output_names=["lp"], dynamic_axes={"x": {1: "L"}, "lp": {1: "T"}})
    q8 = os.path.join(OUT, "w2v_int8.onnx")
    # 사용자 이름에 한글이 있으면 onnx 내부 임시 파일 쓰기가 실패할 수 있어 모델을 메모리로 넘김
    quantize_dynamic(onnx.load(fp32), q8, weight_type=QuantType.QInt8, op_types_to_quantize=["MatMul"],
                     per_channel=True)
    print("saved", q8, round(os.path.getsize(q8) / 1e6), "MB")

    # 확인: 같은 입력에서 원본과 글자 예측이 얼마나 같은지
    x = np.random.default_rng(0).standard_normal(16000 * 5).astype(np.float32)
    with torch.inference_mode():
        ref = net(torch.from_numpy(x)[None])[0].numpy()
    got = ort.InferenceSession(q8, providers=["CPUExecutionProvider"]).run(None, {"x": x[None]})[0][0]
    print("argmax 일치율", round(float(np.mean(ref.argmax(-1) == got.argmax(-1))) * 100, 2), "%")


if __name__ == "__main__":
    sys.exit(main())
