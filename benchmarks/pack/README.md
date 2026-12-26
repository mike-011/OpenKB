# Document pack

Invented documents of one project, "Marauder", with questions and the facts a
correct answer must contain. Everything here is made up: names come from the
pools in `docs/golden-principles.md`.

- `core.yaml` holds the documents shared by every language: a rule and the
  newer one that replaces it. It also names real files from
  `benchmarks/thirdparty`, one per format and one long PDF, with questions.
- `<code>.yaml` holds one language: one page and three questions, always the
  same three kinds: `fact` (from that page), `cross-document` (from a core
  document written in English) and `unanswerable`.

**Adding a language** means adding one file. Copy `en.yaml`, translate it, and
change the service name, owner, port, address, limit and date. The values must
differ from every other file, or a model could answer from another language's
page. `tests/test_document_pack.py` checks this and picks the file up by itself.

`common_words` holds a dozen very frequent words; the benchmark uses them to see
in which language an answer is. For a language other than English, Russian,
Ukrainian and Polish, also add `refusal`: phrases that say "there is no such
information" in it.

`expect` holds text that must appear in the answer; give the word stem where
the language inflects names.
