"""Can a line be trusted without ground truth?

Most lines of an archive have no ground truth and never will, and even the
best engine on hard handwriting may get a third of the characters wrong. The
question "which line exactly was read well" matters as much as the CER
itself: it decides which facts count as evidence, which lines to send to
people and what can be normalised at all.

The agreement of two engines answers it, and it works (a several-fold
difference between bands), but it costs a second full pass — many hours on
a large archive.

Here we measure a cheaper option: the model's OWN CONFIDENCE. It comes almost
for free during the main pass, because the model knows the probability of its
answer anyway. It is often said to be "poorly calibrated", but that is a claim
from the literature, not a measurement on this corpus — and the ground-truth
lines let us compare both signals directly.

Runs inside the HTR virtualenv (config.path("venv_htr")), next to hf_worker.py.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="trocr-pl-ft")
    ap.add_argument("--input", required=True, help="JSON: list of image paths")
    ap.add_argument("--output", required=True)
    ap.add_argument("--batch", type=int, default=8)
    a = ap.parse_args()

    import torch
    from PIL import Image
    from peft import PeftModel
    from transformers import TrOCRProcessor, VisionEncoderDecoderModel
    sys.path.insert(0, str(Path(__file__).parent))
    import hf_worker as w

    # Hub adapters are fetched on first use and may ship without processor files.
    adapter = w.ensure_adapter(a.engine)
    _, base_key = w.FINETUNED[a.engine]
    model_dir, _ = w.TROCR[base_key]
    dev = w.device()
    proc = TrOCRProcessor.from_pretrained(w.processor_dir(a.engine))
    base = VisionEncoderDecoderModel.from_pretrained(model_dir)
    model = PeftModel.from_pretrained(base, adapter).to(dev).eval()

    paths = json.loads(Path(a.input).read_text())
    kw = {"max_new_tokens": 96, "num_beams": 4, **w.TROCR_GENERATE.get(base_key, {})}
    out: dict[str, dict] = {}
    for i in range(0, len(paths), a.batch):
        chunk = paths[i:i + a.batch]
        px = proc(images=[Image.open(p).convert("RGB") for p in chunk],
                  return_tensors="pt").pixel_values.to(dev)
        with torch.no_grad():
            r = model.generate(px, output_scores=True, return_dict_in_generate=True,
                               **kw)
        # transition_scores is the log-probability of EVERY chosen token.
        # The mean over tokens gives a confidence independent of line length:
        # otherwise long lines would always look less certain.
        tr = model.compute_transition_scores(r.sequences, r.scores,
                                             getattr(r, "beam_indices", None),
                                             normalize_logits=True)
        texts = proc.batch_decode(r.sequences, skip_special_tokens=True)
        for k, p in enumerate(chunk):
            row = tr[k]
            row = row[torch.isfinite(row)]
            mean_lp = float(row.mean()) if row.numel() else -20.0
            min_lp = float(row.min()) if row.numel() else -20.0
            out[p] = {"text": texts[k].strip(),
                      "mean_logprob": round(mean_lp, 4),
                      "min_logprob": round(min_lp, 4),
                      "n_tokens": int(row.numel())}
        Path(a.output).write_text(json.dumps(out, ensure_ascii=False, indent=1))
        print(f"  {min(i + a.batch, len(paths))}/{len(paths)}", flush=True)
    Path(a.output).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
