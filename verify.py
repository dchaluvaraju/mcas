"""Replay recorded model helpers on synthetic fixtures without inference."""
import hashlib
import json
from pathlib import Path
import sys
from collections import defaultdict
from statistics import mean
from demo import ARMS, ROOT, audit, index


def verify(path):
    result = json.loads(path.read_text())
    fixture, expected = [json.loads((ROOT/"fixtures"/(f+".json")).read_text()) for f in ("export","expected")]
    stats = defaultdict(list)
    if not result["rounds"]:
        raise ValueError("empty benchmark")
    for runs in result["rounds"]:
        assert sorted(r["arm"] for r in runs) == sorted(ARMS)
        for run in runs:
            assert [a["agent"] for a in run["agents"]] == list("ABC")
            assert run["correct"] == sum(a["correct"] for a in run["agents"]) == 3
            for metric in ("input_tokens", "output_tokens"):
                assert run[metric] == sum(c[metric] for a in run["agents"] for c in a["model_calls"])
            for agent in run["agents"]:
                code = agent["helper"]
                assert hashlib.sha256(code.encode()).hexdigest() == agent["helper_sha256"]
                actual = audit(agent["agent"],index(code,fixture["sources"]),fixture["drafts"])
                assert actual == agent["report"] == expected[agent["agent"]]
                if run["arm"] == "mcas" and "acquire" in agent["operations"]:
                    assert agent["revision"] == run["agents"][0]["revision"]
            stats[run["arm"]].append(run)
    print("arm | rounds | correct tasks | mean seconds | mean input tokens | mean output tokens | reuse decisions")
    for arm in ARMS:
        runs = stats[arm]
        print(arm,len(runs),sum(r["correct"] for r in runs),
              *(round(mean(r[key] for r in runs),1) for key in ("seconds","input_tokens","output_tokens")),
              sum("acquire" in a["operations"] for r in runs for a in r["agents"]),sep=" | ")


if __name__ == "__main__":
    verify(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/"results/verified.json")
