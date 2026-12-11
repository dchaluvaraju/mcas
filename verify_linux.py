"""Check shared loopback transport and offline helper replay inside the demo container."""
from pathlib import Path
import json
from unittest.mock import patch
import tempfile
from demo import ROOT, run_arm
from transport import serve
from verify import verify


def main():
    # Linux may expose dormant tunnel devices even with --network none.
    routes = Path('/proc/net/route').read_text().splitlines()[1:]
    ipv6 = Path('/proc/net/if_inet6').read_text().splitlines()
    if any(row.split()[0] != 'lo' for row in routes) or any(row.split()[-1] != 'lo' for row in ipv6):
        raise RuntimeError('Run the documented Docker command with --network none')
    if not any(line.split()[1] == '/demo' and 'ro' in line.split()[3].split(',')
               for line in Path('/proc/mounts').read_text().splitlines()):
        raise RuntimeError('Mount project read-only at /demo')
    with tempfile.TemporaryDirectory() as temp, serve(Path(temp)/"registry") as client:
        rev = client.call("publish",name="probe",description="source index",source="# local\n")
        hit, = client.call("search",query="source")
        assert hit["revision"] == rev
        assert client.call("acquire",name="probe",revision=rev) == "# local\n"
    trace = ROOT/"results/verified.json"
    verify(trace)
    fixture, expected = [json.loads((ROOT/"fixtures"/(name+".json")).read_text())
                         for name in ("export","expected")]
    recorded = json.loads(trace.read_text())
    overhead = {}
    for round_runs in recorded["rounds"]:
        for measured in round_runs:
            calls = iter(call for agent in measured["agents"] for call in agent["model_calls"])
            def recorded_answer(model, prompt, log, seed, field):
                call = next(calls)
                log.append(call)
                answer = json.loads(call["reply"])
                if field not in answer:
                    raise ValueError("recorded response does not match requested schema")
                return answer
            with tempfile.TemporaryDirectory() as temp, patch("demo.ask",recorded_answer):
                run = run_arm(measured["arm"],Path(temp),"offline-replay",0,fixture,expected)
            overhead.setdefault(run["arm"], []).append(run["seconds"])
            assert next(calls,None) is None
            assert run["correct"] == 3
            for old,new in zip(measured["agents"],run["agents"]):
                assert old["operations"] == new["operations"]
                assert old["report"] == new["report"]
    print("Mean replay seconds excluding inference:", {arm:round(sum(times)/len(times),3) for arm,times in overhead.items()})
    print("All arm workflows replayed inside Linux with isolated networking and read-only inputs.")


if __name__ == "__main__":
    main()
