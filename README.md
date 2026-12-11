# MCas · Local multi-agent tool reuse

Does a registry help three agents finish related tasks? This benchmark compares
private workspaces, a shared directory, and a local Git/SQLite registry on the
same synthetic LinkedIn Studio export. All three paths use local Ollama inference.

## Measured results · 11 December 2026

Each row covers three rounds with a fresh catalog or workspace in each round.
Times and token counts are means per three-agent workflow.

| Approach | Correct tasks | Successful reuses | Wall time | Input tokens | Output tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Private workspaces | 9/9 | 0 | 60.6 s | 622 | 1,318 |
| Shared directory | 9/9 | 6/6 | 35.6 s | 584 | 702 |
| MCas | 9/9 | 6/6 | 32.7 s | 639 | 685 |

Both sharing approaches eliminated six helper rebuilds across the three rounds.
All arms made three model calls per workflow. In the sharing arms two calls
selected a helper. The shared directory used the fewest total tokens. MCas
finished 2.9 seconds faster on average and provided a commit ID for each acquisition.
The six consumer decisions in each sharing arm had one candidate available.
Three repetitions of one small workload cannot establish a general speed
advantage for the registry. Larger catalogs, unrelated tasks and multiple
concurrent consumers would test different aspects of discovery and coordination.

Measured on macOS arm64 with Python 3.14.7, Git 2.50.1, Ollama 0.35.0 and
local GPU inference. See [the full trace](results/verified.json) for the model
digest, individual timings, generated code, decisions, and audit reports.

## Replay the verified experiment

From this directory, run the commands below with Python 3.10+ and Git on your PATH.
The replay reads the recorded generated helpers, checks their hashes, runs them on
the fixture, and checks each agent's report against an independently specified answer.

```sh
python3 -m unittest -v
python3 verify.py
```

## Run fresh inference

Use Python with SQLite FTS5, Git, and Ollama with enough memory for its
`gpt-oss:20b` model (the installed model occupies roughly 13 GB). Start
Ollama locally. Download the model once if needed. From the project root:

```sh
ollama pull gpt-oss:20b
python3 demo.py --rounds 3 --output run.json
python3 verify.py run.json
```

The benchmark connects to Ollama on 127.0.0.1:11434. Once the model is present,
inference and registry traffic stay on loopback. For a quicker run use
`--rounds 1`. The output records the installed model digest so readers can check
whether their copy matches the measured run. Exact token counts and elapsed
times can vary with the model build, Ollama version, caches, and hardware.

## What the agents do

A generates a restricted Python dictionary comprehension to prepare a public
source index. B checks draft quotes against exact original text. C groups
duplicate source texts and draft lines using whitespace and case normalization.
Each agent needs the index. The model writes its own expression or chooses a
discovered tool by name. The harness supplies task order, discovery query,
publication metadata, contract probe and deterministic audit code. This measures
a specific reuse decision inside an orchestrated workflow.

Each arm starts with fresh directories. In the no-sharing arm all three roles
generate helpers. The directory arm lists available descriptions and can copy
a helper. MCas searches SQLite FTS5, returns a description and Git revision,
serves the manifest and exact source over loopback, and records consumer feedback.
The same model, generation settings, tasks, fixture and oracle apply throughout.
Arm order rotates across rounds. The host preloads the model before timing, and
each timed arm includes its registry setup, inference, inspection, execution,
correctness checks, and registry teardown. Ollama's own caches may persist.
Model tokens come from the local server. Wall time includes all three agents.
No hosted inference fee applies. Electricity and hardware costs are unmeasured.

## Offline Linux verification

With Docker running, use this command from the project directory. The container
can reach its own registry over loopback. It has a read-only project mount, an
ephemeral writable workspace and no external network route.

```sh
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev --mount "type=bind,src=$PWD,dst=/demo,readonly" \
  -w /demo -e PYTHONDONTWRITEBYTECODE=1 python@sha256:be8ccd085666c34273c9dc5607c9842f8b2e3116128aae45148ce164c07ce09d python verify_linux.py
```

The image is pinned to the tested Python build with Git and SQLite FTS5. Local generation and
timing use the host Ollama server. Linux verification replays captured outputs.

## What to inspect

- [Synthetic export](fixtures/export.json) and [expected results](fixtures/expected.json).
  A case-altered quote fails exact verification even though the duplicate detector
  groups the normalized source texts. The confidential and absent sources both
  produce an unavailable-evidence verdict.
- [Measured traces](results/verified.json) contain each model reply, input and
  output tokens, operation list, acquired revision, generated helper and report.
  User credentials, personal exports and LinkedIn access are unnecessary.
- [Registry implementation](registry.py) serializes publication, rejects stale
  parents and permits acquisition by immutable Git revision. The local Git CLI
  provides Git object storage; SQLite supplies discovery and publication state.
- [Transport](transport.py) implements loopback Agent Card discovery and the
  synchronous JSON-RPC SendMessage path used by this demo. Its registry
  operations are application-defined. [A2A protocol specification](https://a2a-protocol.org/latest/specification/)
- [Acceptance tests](test_registry.py) cover concurrent updates, interrupted
  publication, revision isolation, deduplicated stars, advisory claims, rejected
  dependencies, and the restricted Python expression grammar.
