"""(개발용) DeepFilterNet3 신경망 → ONNX (models/dfn3/dfn3.onnx, dfn3.json)

일반 사용자는 필요 없습니다. 변환된 파일이 저장소에 들어 있습니다.
복소수 연산(deep filtering)은 ONNX로 바꿀 수 없어 noise_cleaner.py 에서 numpy로 계산합니다.
필요한 것: pip install torch==2.0.1 torchaudio==2.0.2 deepfilternet==0.5.6 onnx onnxruntime "numpy<2"
"""
import json
import os
import sys

import numpy as np
import torch

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "models", "dfn3")


class Net(torch.nn.Module):
    """DfNet.forward 에서 복소수 deep filtering 직전까지"""

    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, spec, feat_erb, feat_spec):
        m = self.m
        feat_spec = feat_spec.squeeze(1).permute(0, 3, 1, 2)
        feat_erb = m.pad_feat(feat_erb)
        feat_spec = m.pad_feat(feat_spec)
        e0, e1, e2, e3, emb, c0, lsnr = m.enc(feat_erb, feat_spec)
        mask = m.erb_dec(emb, e3, e2, e1, e0)
        spec_m = m.mask(spec, mask)
        coefs = m.df_out_transform(m.df_dec(emb, c0))
        return spec_m, coefs


def main():
    import df.logger as dflog
    dflog.get_commit_hash = lambda: None          # git 없는 PC에서 init_df 가 죽는 문제 우회
    dflog.get_branch_name = lambda: None
    from df.enhance import df_features, enhance, init_df
    from df.model import ModelParams
    from df.utils import get_norm_alpha

    model, state, _ = init_df(log_level="ERROR")
    model.eval()
    p = ModelParams()
    meta = {"sr": state.sr(), "fft_size": state.fft_size(), "hop_size": state.hop_size(), "nb_erb": p.nb_erb,
            "min_nb_freqs": p.min_nb_freqs, "nb_df": model.nb_df, "alpha": float(get_norm_alpha(False)),
            "df_order": model.df_order, "df_lookahead": model.df_op.lookahead,
            "post_filter": bool(model.post_filter), "post_filter_beta": float(getattr(model, "post_filter_beta", 0.0))}
    assert not meta["post_filter"], "post filter 는 noise_cleaner.py 에 구현 안 됨"
    os.makedirs(OUT, exist_ok=True)
    json.dump(meta, open(os.path.join(OUT, "dfn3.json"), "w"))

    a = (np.random.default_rng(0).standard_normal(48000 * 4) * 0.05).astype(np.float32)
    x = torch.nn.functional.pad(torch.from_numpy(a)[None], (0, meta["fft_size"]))
    spec, erb_feat, spec_feat = df_features(x, state, model.nb_df)
    path = os.path.join(OUT, "dfn3.onnx")
    torch.onnx.export(Net(model).eval(), (spec.clone(), erb_feat, spec_feat), path, opset_version=17,
                      input_names=["spec", "erb_feat", "spec_feat"], output_names=["spec_m", "coefs"],
                      dynamic_axes={"spec": {2: "T"}, "erb_feat": {2: "T"}, "spec_feat": {2: "T"},
                                    "spec_m": {2: "T"}, "coefs": {2: "T"}})
    print("saved", path, round(os.path.getsize(path) / 1e6, 1), "MB")

    # 확인: 원래 DeepFilterNet 결과와 비교
    sys.path.insert(0, HERE)
    import noise_cleaner as nc
    ref = enhance(model, state, torch.from_numpy(a)[None], atten_lim_db=24.0)[0].numpy()
    got = nc.denoise_array(a, 24.0)
    print("최대 차이", float(np.abs(ref - got).max()))


if __name__ == "__main__":
    main()
