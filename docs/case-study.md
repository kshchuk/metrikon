# A Galician family archive, 1840–1944

metrikon grew out of a private project that digitised one family's archive. This page describes what that project looked like, what was measured, and what the numbers taught. The archive itself is private. This page shows two of its documents, from 1865 and 1924, and screenshots of the tree and of the documentary books in which surnames, addresses, life dates and source references are blurred. Nobody living is named or shown.

## The archive

A family archive from the Hutsul region of Galicia, covering the Austro-Hungarian, interwar Polish, Soviet and wartime periods, 1840–1944. It holds certificates, metrical extracts, receipts, letters and court papers. They are written in Polish and Latin cursive, German Kurrent, Ukrainian cursive and print.

That mixture is the whole difficulty. A single folder can contain a printed Austrian form filled in by hand in Polish, a Kurrent letter, a Ukrainian-language receipt and a Latin extract. No single recognition model reads all of them.

<!-- TODO image: a contact-sheet of the archive with every identifying detail blurred or replaced by synthetic text, to show the variety of scripts and document types -->

| Measure | Value |
|---|---|
| PDF documents | 363 |
| Scanned pages (scanner passes) | 788 |
| Sheets after stitching | 637 |
| Text lines found by segmentation | 30,317 |
| Of those, Polish/Latin cursive | about 13,940 |

## Stitching multi-pass scans

Many sheets were scanned in several overlapping passes. The 788 passes became **637 sheets**. **145 sheets** were stitched from several passes, and for **13** of them the decision was made by an operator rather than by the matcher.

The matcher was chosen by measurement, not by reputation:

- **SIFT + RANSAC** was adopted.
- **LoFTR**, a learned matcher, produced 1283–2049 "inliers" between the front and the back of the *same sheet*. Two sides of one sheet are not a real overlap, so those inliers are false confidence.
- **ORB** missed 18% of real overlaps.

Pairs the matcher is unsure about go to the review queue, where a person confirms or rejects the join.

![Two overlapping scanner passes of a letter and the sheet assembled from them](assets/stitching-synthetic.png)

*Stitching, shown on the fictitious letter from the synthetic test archive (`examples/make_synthetic_archive.py`); the archive's own multi-pass scans are not shown.*

## Printed form templates

Many documents were printed forms filled in by hand. Clustering by ruling grid found **27 clusters of printed forms over 127 sheets**.

## Line segmentation

Segmentation (Kraken) found **30,317 text lines**, about **13,940** of them in Polish/Latin cursive.

## Fine-tuning handwriting recognition

Reviewers corrected machine drafts on line cards. Lines shown *without* a draft form the held-out set. The model never trains on them, and every engine is measured on the same lines. Lines shown with a draft are used for training. The method is described in [Training HTR](TRAINING.md).

Three LoRA adapters were trained on top of public TrOCR bases. CER is measured on held-out lines:

| Line class | CER, base model | CER, with adapter | Lines (train / validation) |
|---|---|---|---|
| Latin cursive (Polish/Latin) | 0.452 | **0.331** | 388 / 67 |
| Kurrent | 0.420 | **0.369** | 57 / 35 |
| Ukrainian Cyrillic cursive | 0.210 | **0.183** | 133 / 20 |

Read the table with care:

- The validation sets are small (67, 35 and 20 lines). A difference of a few points of CER on 20 lines is a hint, not a result.
- The gain is largest where the training pool is largest. Kurrent had only 57 training lines from few hands.
- Character error rate hides what genealogy needs. Names and dates are whole words, so word error rate matters at least as much, and [Training HTR](TRAINING.md) reports that WER fell much more than CER on whole names and dates.
- CER of 0.18–0.37 is far from a clean transcription. That is why every line stays reviewable and why facts must be grounded in a line.

!!! warning "A larger model was rejected"

    A 3-billion-parameter vision-language model (churro) was fine-tuned the same way. It **overfit from the first epoch** and was rejected.

### What was fine-tuned

The three adapters are public on Hugging Face and can be used as drop-in engines or as a starting point for your own fine-tuning:

- [`slawa188/trocr-polish-latin-cursive-galicia-lora`](https://huggingface.co/slawa188/trocr-polish-latin-cursive-galicia-lora)
- [`slawa188/trocr-kurrent-galicia-lora`](https://huggingface.co/slawa188/trocr-kurrent-galicia-lora)
- [`slawa188/trocr-ukrainian-cursive-galicia-lora`](https://huggingface.co/slawa188/trocr-ukrainian-cursive-galicia-lora)

Handwriting varies between parishes and decades, so measure them on your own ground truth before routing to them.

## What a read page looks like

Two documents as the pipeline left them: the lines found by segmentation, the transcription line by line, and the stored machine translation into the archive's working language, Ukrainian.

![A probate record of 1865 in a Kurrent hand: segmented lines, the transcription and its translation](assets/example-kurrent-1865.png)

*Probate record, 1865, German in a Kurrent hand. Every line was confirmed by a person in the review queue; surnames, the house number and the date of death are blurred here. In English: “No. 4890, presented 3 October 1865. Record of the death of Olexa, who died intestate at Jaworów. Declaration of inheritance by Paraska, Jurko and Olexa for the minors Maria and Katharina, and the unconditional renunciation of Eudokia.”*

![A Polish tax receipt of 1924: printed form filled in by hand, segmented lines, transcription and translation](assets/example-receipt-1924.png)

*Tax receipt, 1924, a Polish printed form filled in by hand. Lines marked ✓ were confirmed by a person; lines marked ● are machine readings still waiting for review. The printed text reads cleanly; the handwritten collector's and payer's names are where review is needed. Surnames are blurred.*

## Facts and identity resolution

Facts were extracted from the transcriptions, each value pointing to the line it came from. Mentions were then linked to persons. The same names recur across generations, so identity resolution is where mistakes are most expensive.

**28 groups of namesakes covering 76 person records** were reviewed. After review, **25 groups covering 67 persons** were confirmed as the same people. The remaining groups were different generations with different parents. Merging them blindly would have fused different people into one, which is why the review step exists.

<!-- TODO image: a review card for an identity decision, with names replaced by placeholders: candidate records side by side, evidence lines, merge / keep apart buttons -->

## The result

The output is a **Gramps Web family tree in which every fact cites the source page and the bounding box of the line it was read from**. Scans are attached as media. Anyone looking at a date can open the page and see the exact line.

![Gramps Web hourglass chart of one family across three generations](assets/gramps-tree.png)

![Gramps Web person page with parents and siblings](assets/gramps-person.png)

*One family in Gramps Web: an hourglass chart across three generations, and the person page of one of the sons with his parents and siblings. Given names are kept; surnames, life dates and source references are blurred.*

## Documentary books

The project then turned the finished tree into documentary books: **37 person books and 5 lineage books, the longest of 147 pages**. Each life story is written by a language model from a dossier of what the archive holds about that person, and nothing else; every document in the book appears with its transcription and translation, and every claim can be traced to a source. metrikon now includes this step (`person-books`, `lineage-books`, `directory`, `album`), rendered with Typst.

The books are not published: they are about real people, and they belong to the family. The three pages below are shown with surnames, addresses, life dates, source references and the scans blurred.

![Three pages of a documentary book: title page, the first chapter, a document with its translation](assets/books-pages.png)

*Title page, the opening of chapter 1, and a document of 1873 with its translation, from the book about a farmer of the 19th century. Given names are kept; surnames and everything that would identify a house are blurred.*

## Lessons

!!! note "Human decisions always win"

    Every automatic stage is wrong somewhere, and the wrong places are exactly the ones people spend time fixing. If a re-run could undo that work, nobody would trust the system, and nobody would spend that time. In metrikon reviewer decisions are append-only and are re-applied after every machine stage. Even in the hub + worker setup, human classes, orientation and transcriptions are skipped when a worker's results are imported ([Deployment](DEPLOY.md)).

!!! note "A fact must be grounded in a line"

    An extracted value that cannot be traced to a line is not a fact. It becomes a review card. This is what makes the tree auditable: a date in the tree can be checked against a rectangle on a scan, and a wrong one can be traced to its cause (a misread line, a wrong merge, a wrong join of two passes).

!!! note "Measure engines instead of trusting reputations"

    Two examples from this archive: the learned matcher that gave 1283–2049 "inliers" between two sides of one sheet, and the fine-tuned 3B model that overfit from the first epoch. Choosing an engine means running `metrikon bench` on held-out lines of your own material and writing the decision into the routing table by hand.

!!! note "A predictable TrOCR beats a VLM that writes fluent text"

    In the benchmark a 3B vision-language model scored about the same as TrOCR on Latin cursive, and better on clean print. But it fails differently. Where a TrOCR model cannot read, it produces garbage that is visible at a glance. Where a vision-language model cannot read, it writes fluent, plausible text that is not on the page. In this archive handwriting carries the surnames, dates and amounts, and an invented name slips into the facts and then into the tree as if it were real. For the bulk of the archive the predictable engine was therefore the better choice, and a vision-language model is used as a *second opinion*: where the two engines agree, the error was several times lower than where they disagree, which gives a free confidence signal.

!!! note "Small, measured steps"

    Correcting lines and fine-tuning a small adapter on them is the biggest single improvement available for a line class, and it did not require a bigger model. Even a few dozen Kurrent lines from a handful of pages moved the model noticeably.

See [Pipeline](pipeline.md) for how these rules are built into each stage.
