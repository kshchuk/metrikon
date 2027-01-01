---
name: choose-reading-engines
description: Decide which HTR/OCR engine reads which kind of line in metrikon, and whether fine-tuning is worth it. Use when readings are poor, when setting up config/router.toml, when preparing ground truth, reading the output of `metrikon bench`, comparing a new model or adapter, planning `metrikon finetune`, or deciding how far to trust a line from the agreement of two engines.
---

# Choose reading engines

Goal: every kind of line goes to the engine that reads *this* archive best, proven on lines no engine
has drafted, and the numbers stand next to the decision in `config/router.toml`.

## Order of work

1. **Classes first.** An engine is chosen per line class, and lines are sampled by the class of their
   sheet. While classes are unknown there is nothing to measure: `metrikon gt --dry-run` shows how many
   lines each class can offer.
2. **The yardstick.** Cards *without* a draft are the only fair measure. Make them first:
   `metrikon gt --groups latin-cursive --per-group 50 --no-draft-share 1.0`, or
   `metrikon blocks --eval-unseen latin-cursive`, which takes documents nobody has labelled yet and is
   the better test. Aim at a few dozen lines per class, from as many hands and documents as there are.
3. **Measure.** `metrikon models --download --router`, then
   `metrikon bench --engines <a>,<b> --variants raw`. Always the new engine next to the present one.
4. **Decide** with the rules below. Write the engine into `config/router.toml` and keep the replaced
   engine, both numbers and the number of lines there. `bench` proposes, a person routes.
5. **Re-read only that class:** `metrikon htr --redo --kinds kurrent`, then
   `metrikon htr --second --kinds kurrent`. Human text is never re-read. Facts must follow:
   see "After a change" in [run-archive](../run-archive/SKILL.md).
6. **Then grow the training set.** Cards with a draft (`--no-draft-share 0.0`), drafted by the best
   engine so far (`[gt] draft_engines`), and `metrikon finetune`.

## Reading the bench

| Number | Meaning |
|---|---|
| `clean` (`soft_cer_clean`, `n_clean` in the JSON file) | errors on lines no engine drafted. Compare engines by this |
| `unseen-docs` (`soft_cer_unseen`, `n_unseen`) | errors on documents nothing was trained on. When it disagrees with `clean`, believe this one |
| `overall` (`soft_cer`) | includes lines this engine drafted: partly measures how often people agreed with it |
| `soft_wer`, `soft_wer_unseen` | words. For genealogy the better judge: names, dates and places are whole words |

Rules of thumb:

- **Under about 30 clean lines nothing is decided.** On 20 lines a difference of a few hundredths of CER is
  chance. Get more lines instead of a third engine.
- **30 to 50 lines:** switch only if the new engine makes at least a third fewer errors, in characters *and*
  words. Otherwise keep the present one and add lines.
- **50 lines or more:** switch when it is better in characters and words, and `unseen-docs` agrees.
- A difference of less than a tenth is a tie. A tie goes to the engine whose mistakes are visible. A TrOCR
  model that cannot read writes garbage; a
  vision-language model writes a plausible surname that is not on the page. On handwriting, which carries
  the names, prefer the first and use the second as the second opinion. On print a vision-language model is
  often better, but it must win by the rules above *and* invent nothing on twenty lines you look at.
- CER 0.2 to 0.4 is normal for old cursive. It means "a person checks the names", not "broken".
- With `--engines` the table goes to `data/htr/bench-<engines>.json`; `bench.json` is the full run.

If all engines are bad on one class, look at the crops before blaming them: wrong orientation, a wrong
class, several lines in one crop. `--variants raw,x2` shows whether the scan resolution is the limit.

## Is a fine-tune worth it?

Worth it when the class has hundreds of lines to read, a yardstick of some dozens exists, and about 100
lines with a draft are corrected. For a rare script even 50 to 60 lines helped. In the case study 388, 57
and 133 training lines took CER from 0.45 to 0.33, 0.42 to 0.37 and 0.21 to 0.18.

Not worth it for a class with a few dozen lines in all: let people type them
(`metrikon blocks --all-kind <class>`). Not for print either: change the Tesseract language first.

- Start from the public adapters if the material is similar, and measure them the same way.
- Commands, ranks and epochs that worked: [Training HTR](../../docs/TRAINING.md#4-training).
- Kurrent and Latin cursive are trained apart. Few lines: rank 8. Large models overfitted at once.
- Add `--pseudo` only as an experiment next to the plain adapter, and judge it on human lines.

## Agreement of two engines

`metrikon htr --second` stores for each line how far two readings are apart (0 = the same text).

- The second engine must come from another family than the first, otherwise they repeat each other's
  mistakes. Set it in `[second_pass]`.
- Up to 0.3 a line counts as reliable and goes on to normalisation and translation. Above that the engines
  read different words: this is where people's time pays.
- Check it on your own lines before you rely on it: `metrikon confidence --kind <class> --engine <engine>`.

## A remote model

`metrikon cloud --bench 40 --groups kurrent` compares it with the present text on ground truth, within
`[cloud] budget_usd`. Look at the column of lines that became much worse and at empty answers, not only at
the mean. Do it for hard classes, block by block (`cloud --run --blocks --kinds <class>`), and only if the
owner agreed that line images may leave the machine ([share-safely](../share-safely/SKILL.md)).

## Before you say "done"

- The chosen engine, the replaced one, clean CER, WER and the number of lines are in `config/router.toml`.
- `metrikon htr --dry-run --redo --kinds <class>` shows the new engine.
- After re-reading, ten lines of the class compared with the scan by eye: no invented words. If the models
  are on another machine, hand this over together with the commands.
- No held-out line was given a draft or used for training, and no model's answers stand in for people's.

Typical mistakes: choosing by the best `overall`; comparing numbers measured on different lines; trusting a
model card instead of a bench; re-reading the whole archive when one class changed; asking a model to answer
the evaluation cards (`cloud --answer-blocks`) and then calling the result ground truth.
