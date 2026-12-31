# Speed of the shared local-model instance

Measured on 2026-12-28 (#980). The instance is a home machine with two Quadro
P4000 cards of 8 GB each. llama-swap serves the models behind an
OpenAI-compatible router. The address and the key are not in this repository;
ask the owner.

Use this page to tell what is normal on this instance and what is a fault.

## Rules of use

- **One model is loaded at a time.** A request for another model makes
  llama-swap unload the current one. While jobs still run on the loaded model,
  the switch does not start, and the new request waits.
- **Several agents share the instance.** A request can therefore wait for
  minutes without any fault. In one run a small `openkb add` did not finish in
  420 seconds only because of such a queue; the same command took 54 seconds
  when the instance was free.
- **Use `local_mimo-2.6-9b_256k` by default.** It is the model that is usually
  loaded, and the fastest of the three. Ask for another model only for a
  comparison, in one short batch, and go back to mimo afterwards.
- **One request after another.** Do not start several runs at once.
- **Time limits:** at least 5 minutes for a single request and at least
  20 minutes for one small `openkb add`. A shorter limit reports a queue as a
  failure.
- **gemma thinks before it answers.** Most of its output tokens are reasoning
  (see below). With a small `max_tokens` the answer itself comes back empty.
  Give it a few thousand tokens.

## How to tell a queue from a fault

- The model list (`GET /v1/models`) answers in well under a second even when
  the instance is busy. If it does not answer, the route to the machine is down.
- A request that waits and then answers at the usual speed was queued.
- A request that streams at a much lower speed than in the tables below, on a
  free instance, is worth a ticket.

## Running the model suite here

A full run of `benchmarks/model_suite.py` keeps the instance busy for hours. Run it
in slices, so that others can use the instance in between and a dropped connection
costs one step, not the run:

```bash
export LLM_API_KEY=...   # the key from the owner, for the `openkb` commands
python benchmarks/model_suite.py \
    --model local_mimo-2.6-9b_256k --provider openai \
    --api-base "$BENCH_API_BASE" --api-key-env LLM_API_KEY \
    --work ~/bench-work/mimo --max-seconds 900
```

- Put the address into a variable, as above. It is not stored in the results.
- Give the same command again for the next slice, until the report no longer says
  "not complete". Between two slices the instance is free.
- Finish one model before you start the next one: a switch costs time, and
  every model needs a `--work` folder of its own.
- A slice can end later than its budget, because the running step is finished.
  The longest step is `add`: ten documents, so about ten minutes for mimo by the
  table below, and more when there is a queue.
- If the instance cannot be reached, the slice stops and keeps the step open. Start it
  again later.

All options: `benchmarks/README.md`, "Running in slices".

## Direct requests

Two requests per model through `/v1/chat/completions` with streaming: a short
question, and a prompt of about 4,700 tokens to summarise. Speeds are those the
server reports. "First token" for the two other models includes the model
switch, because mimo was loaded before.

| Model | Request | Prompt tokens | Output tokens | First token | Total | Generation | Prompt reading |
|---|---|---|---|---|---|---|---|
| `local_mimo-2.6-9b_256k` | short, warm | 20 | 73 | 0.6 s | 3.3 s | 26 tok/s | 100 tok/s |
| `local_mimo-2.6-9b_256k` | long, warm | 4,711 | 92 | 7.6 s | 11.0 s | 26 tok/s | 645 tok/s |
| `local_mimo-2.6-9b_256k` | short, after a switch | 20 | 80 | 11.0 s | 14.5 s | 23 tok/s | — |
| `local_ministral-3-14b-q4km_70k` | short, after a switch | 548 | 69 | 19.6 s | 24.3 s | 15 tok/s | 215 tok/s |
| `local_ministral-3-14b-q4km_70k` | long, warm | 5,478 | 208 | 18.1 s | 34.1 s | 13 tok/s | 307 tok/s |
| `local_gemma-4-12b-qat_256k` | short, after a switch | 28 | 330 | 16.1 s | 35.3 s | 17 tok/s | 76 tok/s |
| `local_gemma-4-12b-qat_256k` | long, warm | 4,717 | 635 | 19.2 s | 69.9 s | 13 tok/s | 251 tok/s |

What the numbers say:

- **A model switch costs 11 to 20 seconds** before the first token.
- **mimo generates about twice as fast** as the two others (26 against 13 to
  17 tokens a second) and reads a long prompt two to three times as fast.
  It is also the smallest of the three: 9B parameters against 12B (gemma) and
  14B (ministral), so compare speeds within a size class, not across.
- **ministral adds about 530 prompt tokens of its own** to every request (its
  template), so a 20-token question is a 548-token prompt.
- **gemma spends most of its output on reasoning:** 1,122 characters of
  reasoning for 339 characters of answer in the short request, and 1,952 for
  264 in the long one. That is why it needs more tokens and more time for the
  same answer.

Each cell is a single request, so read the numbers as a guide, not as a
benchmark. The prompt-reading speed of a 20-token prompt says little.

## `openkb add` and `openkb query` with mimo

A document of three sentences, a new knowledge base, the instance free:

| Step of `openkb add` | Time | Tokens in / out |
|---|---|---|
| summary | 11.4 s | 878 / 279 |
| concepts plan | 7.7 s | 1,570 / 136 |
| concept 1 | 20.8 s | 1,368 / 340 |
| concept 2 | 21.7 s | 1,370 / 359 |
| summary rewrite | 10.1 s | 1,418 / 194 |
| **whole command** | **54 s** | |

The two concepts were written at the same time, and the instance works on them
in turn; each therefore took about twice as long as it would alone.

`openkb query` with one question on that knowledge base took 27 seconds and
gave the right answer.

Not measured: `openkb add` with the two other models, long documents, chat,
and more than one run per cell.
