# Comparison with other tools

metrikon is not the only way to read old handwriting. This page compares it with four other tools that people in the same field use: **Transkribus**, **eScriptorium** (with its engine **Kraken**), **Loghi** and **DeepHoard**.

!!! info "How to read this page"

    - It was compiled on 13 December 2026 from each project's own website or repository (see the [sources](#sources)). Products change. Check the linked pages before deciding.
    - Where a feature was not found in the official material, the cell says **unclear** or **not documented**. That is not the same as "does not exist".
    - These tools solve different problems. A table of ticks makes them look like competitors, and several are better described as neighbours. See [When to use what](#when-to-use-what).
    - metrikon is the project that hosts this page, so its column is the one the reader should check most critically.

## At a glance

| | metrikon | Transkribus | eScriptorium (+ Kraken) | Loghi | DeepHoard |
|---|---|---|---|---|---|
| **What it is** | Pipeline from scans to a sourced family tree, with a review queue | Hosted platform for handwritten and printed text recognition[^tk-home] | Web app for transcription campaigns, using Kraken as the engine[^es-docs] | Toolkit for layout analysis and handwriting recognition, output as PageXML[^lg-repo] | Finds surnames in scanned registers and shows candidate lines[^dh-repo] |
| **Licence / open source** | Apache-2.0 (dependencies keep their own, including AGPL ones) | Hosted service run by READ-COOP SCE.[^tk-home] No open-source licence is stated on the pages consulted | eScriptorium: MIT.[^es-repo] Kraken: Apache-2.0[^kr-home] | MIT (as reported by GitHub for the repository)[^lg-repo] | Apache-2.0 for the code. Model weights are not included and have their own licences[^dh-repo] |
| **Runs fully offline / locally** | Yes. A remote LLM is optional | No: the platform processes data on its own servers in Austria.[^tk-home] On-premises is listed as "coming soon"[^tk-biz] | Yes, self-hosted: Docker or full install[^es-repo] | Yes, via Docker images or source. Linux recommended, macOS not supported, GPU optional[^lg-repo] | Yes: scans stay on the machine, but the first run downloads about 8 GB of models. A WebGPU web version runs in the browser[^dh-repo] |
| **Cost** | Free software. Optional remote LLM is billed by whoever you choose | Free plan with 50 credits per month. Paid plans from about EUR 99 per year. Credits are per page[^tk-price] | No licence fee. You provide the server | No licence fee. You provide the hardware | Free |
| **Scripts and handwriting targeted** | Polish/Latin cursive, German Kurrent, Ukrainian cursive, plus print (Latin, Fraktur, Cyrillic). Tuned on 19th–20th century Galician material | Handwritten and printed text, "100+ languages", many community models[^tk-home] | Designed for historical documents, printed or handwritten, including right-to-left and non-Latin scripts. Depends on the Kraken models you load[^es-docs][^kr-home] | Handwritten and machine-printed historical documents. Language coverage: unclear, it depends on the model you use[^lg-repo] | Handwritten pre-reform Russian Cyrillic in Orthodox parish registers, 1780s–1920s[^dh-repo] |
| **Transcribes text?** | Yes | Yes | Yes | Yes | **No.** It searches for surnames and flags candidate lines[^dh-repo] |
| **Training custom models** | Yes: LoRA adapters on TrOCR bases, from lines your reviewers corrected | Yes, including on the Free plan (limited training runs per month)[^tk-price] | Yes: Kraken trains layout, reading order and recognition.[^kr-home] Models can be uploaded and shared in the app[^es-import] | Yes: scripts for training data, synthetic lines and HTR training[^lg-repo] | Not documented |
| **Multi-pass scan stitching** | Yes: SIFT + RANSAC, with a review card for uncertain pairs | Not documented | Not documented | Not documented | Not documented |
| **Human review workflow** | Yes: a web queue of cards for stitching, classes, orientation, transcriptions and identities, where human decisions override re-runs | Correction and collaborative annotation are offered.[^tk-home] A card-based review queue: unclear | A workspace in which transcription steps are manual or automatic[^es-docs] | Not documented. A Gradio demo shows results[^lg-repo] | Findings are candidates to check against the image. A resumable findings table, not a review queue[^dh-repo] |
| **Structured fact extraction** | Yes: facts, each grounded in a line, plus person mentions with roles and relations | Table recognition, trainable field models and entity tagging[^tk-ie] | Not found. Annotation is mentioned in the README[^es-repo] | Not found in the README | Surname search only[^dh-repo] |
| **Identity resolution** | Yes: rules, probabilistic linkage (Splink) and merge/split cards | Not found | Not found | Not found | Not found |
| **GEDCOM / Gramps export** | Yes: GEDCOM 5.5.1 with sources, citations and scan media, for Gramps Web | No: GEDCOM is not among the listed export formats (Word, PDF, TXT, PageXML, METS, Excel/CSV, ALTO, TEI)[^tk-exp] | No: plain text, PageXML and ALTO[^es-export] | No: PageXML output[^lg-repo] | No. Exports a table that opens in Excel[^dh-repo] |
| **Multi-user** | Yes: invite links or a trusted authenticating proxy | Yes on paid plans: multiple seats and shared projects[^tk-price] | A web application. Sharing and versioning are mentioned in the README, extent unclear[^es-repo] | Unclear. A `webservice` directory exists[^lg-repo] | Not documented. It is a desktop app with a web version |

## Notes on each tool

### Transkribus

A hosted platform run by READ-COOP, a European cooperative. It covers handwritten and printed text, offers public community models and lets you train your own.[^tk-home][^tk-price] Beyond transcription, its information-extraction page describes table recognition, field models for dates, names and amounts, and entity tagging that can be exported as TEI-XML.[^tk-ie] It exports to the formats listed in the table.[^tk-exp]

Its strengths are zero setup, a mature interface and a large pool of models. Its trade-offs are those of any hosted service: pages cost credits, and the data is processed on the vendor's servers (in Austria, according to the vendor).[^tk-home] The pricing page and its FAQ gave different figures for the Team plan when this page was compiled, so check the current price.[^tk-price]

### eScriptorium and Kraken

eScriptorium is a web application that provides a workspace for managing the steps of a transcription campaign, using Kraken for segmentation and transcription.[^es-docs] Kraken is an open-source engine for historical documents and non-Latin scripts. Layout analysis, reading order and recognition are all trainable.[^kr-home] Both are open-source and self-hostable.[^es-repo]

eScriptorium is a good place to correct and annotate transcriptions of a manuscript. Facts, persons and family trees are outside its scope. Kraken is also a component *inside* metrikon (line segmentation), so the two are related rather than rival.

### Loghi

An open-source toolkit made of Laypa (layout analysis), Loghi Tooling (pre- and post-processing, PageXML) and Loghi HTR (transcription), runnable as Docker images.[^lg-repo] It covers the step from scanned page to PageXML, with scripts for training. Its README focuses on that step. Review workflow, fact extraction and genealogical export were not found in it. macOS is not supported according to the README, which matters if your workstation is a Mac.

### DeepHoard

A free, open-source tool that **finds surnames** in handwritten Orthodox parish registers (Russian-language Cyrillic, roughly 1780s–1920s) and shows each candidate as a cropped line with the match marked. It does not produce a transcription.[^dh-repo] It runs locally on NVIDIA, Apple silicon or CPU, has a WebGPU version at deephoard.org, can take sources from folders and PDFs, Wikimedia Commons and FamilySearch (the latter in the desktop app), and exports a table that opens in Excel (CSV). It also has a local MCP server so that an AI agent can drive searches.[^dh-repo]

Its authors report, on held-out test films, recall of about 65–75% of true (page, surname) pairs at a 2% false-alarm rate, and about 82–87% at 5%. They also state that results are candidates to check against the image, not a finished family tree.[^dh-repo] It has no GEDCOM or Gramps export.

## What metrikon does not do (yet)

- It is a young project tuned on one Galician archive. The pretrained adapters will not read every hand. Measure them on your own ground truth.
- Setting it up is more work than signing in to a hosted service: several Python environments, optional Tesseract, Kraken and Docker.
- It has no hosted version. You run and secure the review site yourself ([Deployment](DEPLOY.md)).
- The life stories in the [documentary books](case-study.md#documentary-books) are written by a language model from the archive's own records. Read them before you share them.
- Its accuracy on handwriting is modest (see the CER figures in the [case study](case-study.md#fine-tuning-handwriting-recognition)), which is why every line stays reviewable.

## When to use what

| If you want to... | Consider |
|---|---|
| Transcribe a few manuscripts quickly without installing anything, and the data may leave your machine | **Transkribus** |
| Host your own transcription workspace for a research group, with Kraken models you control | **eScriptorium** with Kraken |
| Run layout analysis and HTR as a batch pipeline on a Linux server with a GPU and get PageXML | **Loghi** |
| Find out *which pages* of thousands of Russian-language Orthodox registers mention a surname, before transcribing anything | **DeepHoard** |
| Go from a mixed family archive (several scripts, multi-pass scans, forms) to a tree where every fact cites a line, with people confirming along the way | **metrikon** |

### Combining them

The tools exchange data more easily than the table suggests.

- **DeepHoard to locate, metrikon to build.** If your sources are large Orthodox register films, use DeepHoard to find the pages worth reading, then take the scans of those pages and ingest them into metrikon for transcription, facts, identity resolution and a tree. DeepHoard's own limits (candidates, not truth) are why a reviewing step afterwards matters.
- **Kraken inside metrikon.** metrikon already uses Kraken for segmentation and can route lines to Kraken recognition models.
- **PageXML / ALTO tools.** Transkribus, eScriptorium and Loghi speak PageXML or ALTO. metrikon's README and docs do not mention a PageXML or ALTO import or export, so moving transcriptions between them would need a converter. This is a gap rather than a feature.

## Sources

All pages were read on 13 December 2026.

[^tk-home]: Transkribus (READ-COOP SCE), home page: <https://www.transkribus.org/>. Claims used: run by a European cooperative, "100+ languages", handwritten and printed text, public and own models, collaborative annotation, data on own servers in Austria.
[^tk-price]: Transkribus pricing: <https://www.transkribus.org/pricing>. Claims used: Free plan with 50 credits per month, Scholar plan EUR 99 per year, Team plan with 5 seats and shared projects, custom model training included on all plans (training runs per month vary), credit cost per page. The page's pricing section and FAQ disagree on the Team price.
[^tk-biz]: Transkribus for businesses: <https://www.transkribus.org/for-businesses>. Claim used: "EU-hosted cloud or on-premises deployment (coming soon)".
[^tk-ie]: Transkribus information extraction: <https://www.transkribus.org/information-extraction>. Claims used: table recognition, field models, entity tagging, TEI-XML and spreadsheet export. The page gives no accuracy figures.
[^tk-exp]: Transkribus help center, downloading and exporting: <https://help.transkribus.org/downloading>. Formats listed: JPEG, DOCX, PDF, TXT, PageXML, METS, Excel/CSV, ALTO XML, TEI XML. No GEDCOM.
[^es-repo]: eScriptorium repository and README: <https://gitlab.com/scripta/escriptorium> (MIT licence in `LICENSE`, install with Docker or full install, stack, mention of sharing and versioning as goals).
[^es-docs]: eScriptorium documentation: <https://escriptorium.readthedocs.io/en/latest/>. Claims used: web application that provides a workspace for managing the steps of a transcription campaign, printed or handwritten, using Kraken.
[^es-import]: eScriptorium documentation, import: <https://escriptorium.readthedocs.io/en/latest/import/>. Claims used: Kraken `.mlmodel` import, a "My Models" page including models shared with the user.
[^es-export]: eScriptorium documentation, export: <https://escriptorium.readthedocs.io/en/latest/export/>. Formats: plain text, PageXML, ALTO XML (with METS).
[^kr-home]: Kraken documentation: <https://kraken.re/main/index.html>. Claims used: Apache 2.0 licence, trainable layout analysis, reading order and recognition, right-to-left, bidirectional and top-to-bottom support, output to ALTO, PageXML, abbyyXML and hOCR.
[^lg-repo]: Loghi repository and README: <https://github.com/knaw-huc/loghi>. Claims used: components Laypa, Loghi Tooling and Loghi HTR, PageXML output, Docker images, training scripts, Linux recommended and macOS unsupported, optional NVIDIA GPU, Gradio demo, `webservice` directory. The MIT licence is the one GitHub reports for the repository. The README itself only links to a LICENSE file.
[^dh-repo]: DeepHoard repository and README: <https://github.com/DenisGradov/DeepHoard> (Apache-2.0), and the web version at <https://deephoard.org>. Claims used: surname search rather than transcription, pre-reform Russian Cyrillic Orthodox registers from the 1780s to the 1920s, local operation, WebGPU web version, folder/PDF/Wikimedia Commons/FamilySearch sources, Excel-compatible table output, MCP server, reported recall figures on held-out test films. GEDCOM and Gramps export are not mentioned.
