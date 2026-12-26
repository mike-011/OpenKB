# Document pack

Invented documents of one project, "Marauder", with questions and the facts a
correct answer must contain. Everything here is made up: names come from the
pools in `docs/golden-principles.md`.

- `core.yaml` holds the documents shared by every language: a rule and the
  newer one that replaces it.
- `<code>.yaml` holds one language: one page and three questions, always the
  same three kinds: `fact` (from that page), `cross-document` (from a core
  document written in English) and `unanswerable`.

**Adding a language** means adding one file. Copy `en.yaml`, translate it, and
change the service name, owner, port, address, limit and date. The values must
differ from every other file, or a model could answer from another language's
page. `tests/test_document_pack.py` checks this and picks the file up by itself.

`expect` holds text that must appear in the answer; give the word stem where
the language inflects names.
