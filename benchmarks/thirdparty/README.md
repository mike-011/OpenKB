# Third-party test documents

These documents were made by other people, and OpenKB is better tested because
they chose to share their work. Thank you!

## With thanks to

**Sinabis GmbH**, for the *Sinabis Green Energy – Synthetic Document Dataset*.
A whole invented business world in 24 languages, with exact data recorded for
every document, is a rare gift to anyone who tests multilingual software.

- Source: Sinabis GmbH (2026), *Sinabis Green Energy – Synthetic Document
  Dataset (10k PDFs)*,
  <https://huggingface.co/datasets/sinabis-group/sinabis-10k-synthetic-pdf>
- Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- Changes: we took 52 documents and shortened their file names. The `.pdf`
  files are unchanged. The `.txt` files hold the text of the original PDF. The
  questions are ours, not theirs.

**The organisers of the UNLP 2026 shared task**, and the Ukrainian NLP
community around the workshop, for collecting real Ukrainian documents and
writing careful questions with the exact page of each answer. Good open test
data for Ukrainian is scarce, and this is excellent.

- Source: *UNLP 2026 Shared Task on Multi-Domain Document Understanding*,
  <https://github.com/unlp-workshop/unlp-2026-shared-task>, development set
- Licence: the repository states none. We use five documents and 16 questions
  for testing only and claim no rights to them.
- Changes: none to the documents; we selected the questions.

**Uday Allu, Sonu Kedia and Tanmay Odapally**, for *RAG-Multi-Corpus*, where the
same company documents exist in several formats, so that formats can be compared
fairly.

- Source: <https://github.com/udayallu/RAG-Multi-Corpus>
- Licence: MIT, see `rag-multi-corpus/LICENSE`
- Changes: none to the documents. The questions are theirs; the short expected
  answers are ours.

## If this is your work

If you are an author and would like a different credit, a correction, or your
files removed, please
[open an issue](https://github.com/mike-011/OpenKB/issues). We will do it
promptly and with no hard feelings.

The medicine leaflets and sports rules are here to test software. They may be
out of date; please do not use them as advice.

## What is in here

`documents.yaml` lists every file with its source, its original path and its
questions. `expect` is text copied from the document, written as it is printed
there. UNLP questions keep their options, the letter of the right answer and
the page.

There are two documents for each of 24 languages, and more for Ukrainian,
Russian and English. The invented business
documents alternate between PDF and plain text. The Russian ones come from
companies in Kazakhstan and contain some English, as do several others. Scans are left out: OpenKB does not do text
recognition. One PDF is long enough for the PageIndex path.

To add a file, put it in the folder of its source, list it in `documents.yaml`,
and thank its authors above. `tests/test_thirdparty_documents.py` checks the list.
