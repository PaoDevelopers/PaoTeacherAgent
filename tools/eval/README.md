# Retrieval mode evaluation

Compares how long answers take and how many tokens they use when the agents get
their documents in three ways. The aim is to pick one mode for Pao AI.

| Mode | How the agent gets its documents | Stack | `--retrieval` |
|---|---|---|---|
| `full` | All documents go into every prompt (what the app does today, since they fit) | normal | `auto` |
| `agentic` | The model opens files itself with the `read_file` tool | normal | `forced` |
| `rag` | Vector search returns chunks of the agent's documents | RAG (`compose.rag.yaml`) | `forced` |

The runner talks to the OpenAI-compatible API (`/api/v1/chat/completions`), the
same one Pao AI will use. For each answer it records:
- total time and time to the first answer text, measured by the runner
- prompt and completion tokens, as the provider reports them, summed over every LLM call in the answer
- the number of LLM calls and citations

## 1. Normal stack: `full` and `agentic`

1. Start the stack (see the main README) with the agents' documents in `data/knowledge/`.
2. In the Admin Panel, go to **API Keys** and create a key.
3. Run:

```bash
export PAO_API_KEY=<that key>
python3 tools/eval/run_eval.py run --label full --base-url http://localhost --repeat 3 --save-answers
python3 tools/eval/run_eval.py run --label agentic --base-url http://localhost --retrieval forced --repeat 3 --save-answers
```

## 2. RAG stack: `rag`

The RAG stack runs beside the normal one, as its own project with its own
database and data folder (`data/rag/`). It needs a CPU with AVX and roughly
8 GB of extra RAM.

```bash
WEB_PORT=8081 docker compose -p pao-rag -f compose.yaml -f compose.rag.yaml up -d
```

1. Wait until the background worker has indexed the agents' files (about 40 minutes for the real set on a laptop CPU; the Admin Panel at `http://localhost:8081` shows the file status), then restart the API server once: `docker compose -p pao-rag -f compose.yaml -f compose.rag.yaml restart api_server`. Onyx offers the search tool only after a file is indexed, and the agents get it at start-up.
2. Create an API key on this stack. It has its own database, so the key from step 1 doesn't work here.
3. Run:

```bash
export PAO_API_KEY=<the RAG stack's key>
python3 tools/eval/run_eval.py run --label rag --base-url http://localhost:8081 --retrieval forced --repeat 3 --save-answers
```

Stop it afterwards with `docker compose -p pao-rag -f compose.yaml -f compose.rag.yaml down`.

## 3. Compare

```bash
python3 tools/eval/run_eval.py summary
```

This prints a table with the median and the 90th percentile for each mode. The
results are in `tools/eval/results/results.csv`, which git ignores. Run the modes
close together in time, against the same provider, because relay speed varies
during the day.

Time and tokens are only half the decision. With `--save-answers` the CSV keeps
every answer, so you can check them against the school's guidelines. A mode that
is cheap but cites the wrong policy is no good.

## Options

| Option | What it does |
|---|---|
| `--repeat N` | Asks each question N times. Relay speed varies, so use at least 3. |
| `--only p01,b03` | Asks only these question ids |
| `--save-answers` | Keeps the answer text in the CSV |
| `--api-prefix ""` | Calls the API server directly (for example `uvicorn` on port 8080) instead of through the web server's `/api` |
| `--timeout` | Seconds before an answer counts as failed. Default: 300. |

## What a first run showed

On 2026-12-10, a test with three small sample documents and 3 questions per mode, through the code.ykpao.com relay:
- **Agentic used about 1.7 times the tokens of full context and took about twice as long** (11 s against 6 s median). It makes 2 LLM calls (open the file, then answer) where full context makes 1.
- **Agentic answers had no citations.** Text the model opens with `read_file` isn't a citable document, so it names the policy in prose instead.
- **The relay's speed varies a lot.** One full-context answer took 73 s against a usual 4–6 s.

These were tiny documents. With the real policy and behaviour sets, full context sends every document with every question, so its token count grows with the set and agentic or RAG may come out ahead. Only a run on the real documents settles it.

## Run on the real documents (2026-12-11)

The real sets: Policy Assistant has 3 files (about 7k tokens), Behaviour Assistant 18 files (about 225k tokens; a `.doc` and a `.png` are skipped). All 12 questions, twice each, through the code.ykpao.com relay. Medians:

| Mode | Agent | Seconds | Seconds to first text | Tokens per answer | Of which cached | LLM calls | Citations |
|---|---|---|---|---|---|---|---|
| full | Policy | 15.1 | 13.1 | 11,586 | 10,624 | 1 | 2 |
| full | Behaviour | 36.3 | 31.9 | 290,377 | 288,896 | 1 | 4 |
| agentic | Policy | 22.5 | 6.4 | 19,211 | 2,944 | 3 | 0 |
| agentic | Behaviour | 58.6 | 43.0 | 102,805 | 31,104 | 6 | 0 |
| rag | Policy | 27.6 | 16.4 | 36,119 | 13,440 | 9 | 1 |
| rag | Behaviour | 44.8 | 37.9 | 136,290 | 4,736 | 16 | 3 |

- **Full context is faster for both agents and the only mode with citations.** Agentic takes 3 to 6 LLM calls per answer.
- **Full context sends far more tokens for Behaviour** (about 290k per answer). The table shows medians, where nearly all are cached, but 4 of the 12 full-context Behaviour answers got no cache, so on average about a third is uncached (about 97k). Agentic averages about 62k uncached, so it is the cheaper of the two for Behaviour.
- **For Policy, full context wins on every measure.**
- **RAG** (OpenSearch plus the nomic embedding model, run on 2026-12-12) is slower than full context and makes the most model calls: 9 to 16 per answer, because the model keeps searching before it answers. Its token use is lower than full context for Behaviour but higher than agentic, and few of its tokens are cached. It does cite documents, but fewer than full context.
- **Cost of running it:** RAG needs OpenSearch (2 GB of memory), two model servers and a background worker, about 4 GB of images, and indexing the 21 real files took about 40 minutes on a laptop CPU. Full context and agentic need none of that.
- Answer quality was not scored. `--save-answers` kept every answer in the CSV, to check against the school's guidelines.

## Questions

`questions.csv` has one row per question: `id`, `model` (`policy-assistant` or
`behaviour-assistant`) and `question`. Add questions teachers really ask. Keep
the ids stable, so runs stay comparable.
