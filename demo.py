"""Run a controlled helper-reuse experiment using local Ollama inference."""
import argparse
import ast
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import tempfile
import time
import urllib.request
from urllib.error import URLError

from contextlib import nullcontext
from transport import serve

ROOT = Path(__file__).resolve().parent
BRIEF = "Index public source records by id, retaining exact original text and excluding confidential sources."
TASKS = {"A": "Prepare the source index.", "B": "Audit exact evidence quotations.",
         "C": "Find duplicate source texts and repeated draft lines."}
ARMS = ["no-sharing", "shared-folder", "mcas"]


def request(path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/" + path, body, timeout=240) as response:
            return json.load(response)
    except URLError as exc:
        raise SystemExit("Local Ollama request failed. Check ollama serve and ollama list: " + str(exc)) from exc


def ask(model, prompt, log, seed, field):
    value_type = ["string", "null"] if field == "choice" else "string"
    schema = {"type":"object", "properties":{field:{"type":value_type}},
              "required":[field], "additionalProperties":False}
    result = request("generate", dict(model=model, prompt=prompt+" Return an object matching "+json.dumps(schema), stream=False, format=schema,
                     options=dict(temperature=0, seed=seed, num_predict=1400, num_ctx=4096)))
    reply = result["response"]
    log.append(dict(prompt=prompt, reply=reply, input_tokens=result["prompt_eval_count"],
                    output_tokens=result["eval_count"], duration_ns=result["total_duration"]))
    return json.loads(reply)


def compile_helper(expression):
    # Accept a narrow source-index expression. There are no calls, attributes,
    # assignments to external objects, imports, or access to Python builtins.
    tree = ast.parse(expression.strip(), mode="eval")
    allowed = (ast.Expression, ast.DictComp, ast.Subscript, ast.Name, ast.Constant,
               ast.comprehension, ast.UnaryOp, ast.Not, ast.Load, ast.Store,
               ast.Compare, ast.Eq, ast.Is, ast.NotEq)
    loops = [node for node in ast.walk(tree) if isinstance(node, ast.comprehension)]
    if not isinstance(tree.body, ast.DictComp) or len(loops) != 1:
        raise ValueError("one dictionary comprehension required")
    gen = tree.body.generators[0]
    if not isinstance(gen.iter, ast.Name) or gen.iter.id != "sources" or not isinstance(gen.target, ast.Name):
        raise ValueError("iterate over sources")
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            raise ValueError("unsupported expression syntax")
        if isinstance(node, ast.Name) and node.id not in {"sources", gen.target.id}:
            raise ValueError("unexpected name")
    return compile(tree, "<generated-index>", "eval")


def index(source, records):
    prefix = "def index(sources):\n    return "
    if not source.startswith(prefix):
        raise ValueError("invalid helper format")
    code = compile_helper(source[len(prefix):])
    return eval(code, {"__builtins__": {}, "sources": records})


def audit(task, public, drafts):
    if task == "A":
        return public
    if task == "B":
        def verdict(ref):
            if ref["sourceId"] not in public:
                return "unavailable"
            return "supported" if ref["quote"] and ref["quote"] in public[ref["sourceId"]] else "unsupported"
        return {d["id"]: [verdict(e) for e in d["evidence"]] for d in drafts}
    groups, lines = defaultdict(list), defaultdict(set)
    def normalize(text):
        return " ".join(text.casefold().split())
    for key, text in public.items():
        groups[normalize(text)].append(key)
    for d in drafts:
        for line in d["body"].splitlines():
            if line.strip():
                lines[normalize(line)].add(d["id"])
    return dict(source_groups=[sorted(ids) for ids in groups.values() if len(ids)>1],
                repeated_lines={k:sorted(ids) for k,ids in lines.items() if len(ids)>1})


def run_arm(arm, root, model, seed, export, expected):
    start = time.perf_counter()
    with serve(root / "registry") if arm == "mcas" else nullcontext(None) as reg:
        result = run_agents(arm, root, model, seed, export, expected, reg)
    result["seconds"] = round(time.perf_counter()-start,3)
    return result


def run_agents(arm, root, model, seed, export, expected, reg):
    shared = root / "shared"
    shared.mkdir()
    agents = []
    for role, task in TASKS.items():
        workspace = root / role
        workspace.mkdir()
        log, ops = [], []
        entry = dict(agent=role, model_calls=log, operations=ops)
        agents.append(entry)
        source = revision = None
        candidates = []
        if role != "A" and arm != "no-sharing":
            ops.append("discover")
            if reg:
                candidates = reg.call("search",query="source index original text")
            else:
                candidates = [json.loads(f.read_text()) for f in shared.glob("*.json")]
            if candidates:
                prompt = (task+" You need this subtask: "+BRIEF+" Available tools: "+json.dumps(candidates)+
                          ' Choose an appropriate tool by its name, or choose null to build your own. Reply {"choice": name or null}.')
                choice = ask(model, prompt, log, seed, "choice").get("choice")
                entry["choice"] = choice
                selected = next((c for c in candidates if c["name"] == choice), None)
                if selected:
                    name, revision = selected["name"], selected.get("revision")
                    if reg:
                        ops.append("inspect")
                        manifest = json.loads(reg.call("inspect",name=name,revision=revision))
                        if manifest["dependencies"]:
                            raise ValueError("dependencies unavailable")
                    ops.append("acquire")
                    source = reg.call("acquire",name=name,revision=revision) if reg else (shared / (name+".py")).read_text()
        if source is None:
            prompt = (task+" Implement this Python subtask: "+BRIEF+
                      ' Input sources is a list of dictionaries with keys id, text, confidential (boolean). '
                      'Return JSON with key expression containing ONE Python dictionary comprehension over sources. '
                      """For syntax only, an unrelated inventory index would be {row['sku']: row['price'] for row in items if row['available']}. """
                      'Use square brackets to read fields, and not for the boolean filter. No method calls.')
            for attempt in range(3):
                try:
                    expression = ask(model, prompt, log, seed, "expression")["expression"]
                    source = "def index(sources):\n    return "+expression.strip()+"\n"
                    probe = [dict(id="test",text=" Raw ",confidential=False),dict(id="hide",text="x",confidential=True)]
                    if index(source, probe) != {"test":" Raw "}:
                        raise ValueError("contract probe failed")
                    break
                except (ValueError, SyntaxError, TypeError, KeyError, AttributeError) as error:
                    if attempt == 2:
                        entry.update(correct=False, report=None, revision=None, helper=None,
                                     error="generation contract failed: "+str(error))
                        ops.append("generation_failed")
                        source = None
                        break
                    prompt += "\nYour reply was "+log[-1]["reply"]+". Error: "+str(error)+". Correct the expression."
            if source is None:
                continue
            ops.append("generate")
        local = workspace / "helper.py"
        local.write_text(source)
        public = index(local.read_text(), export["sources"])
        report = audit(role, public, export["drafts"])
        passed = report == expected[role]
        entry.update(correct=passed, report=report, helper_sha256=hashlib.sha256(source.encode()).hexdigest())
        if role == "A" and passed and arm != "no-sharing":
            name = "public-index"
            if reg:
                revision = reg.call("publish",name=name,description=BRIEF,source=source)
            else:
                (shared / (name+".py")).write_text(source)
                (shared / (name+".json")).write_text(json.dumps(dict(name=name,description=BRIEF)))
            ops.append("publish")
        if reg and "acquire" in ops:
            reg.call("feedback",agent=role,revision=revision,success=passed)
            ops.append("feedback")
        entry["revision"] = revision
        entry["helper"] = source
    return dict(arm=arm, agents=agents,
                correct=sum(a["correct"] for a in agents),
                input_tokens=sum(c["input_tokens"] for a in agents for c in a["model_calls"]),
                output_tokens=sum(c["output_tokens"] for a in agents for c in a["model_calls"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model",default="gpt-oss:20b")
    parser.add_argument("--output",type=Path,default=Path("run.json"))
    parser.add_argument("--rounds",type=int,default=3)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    model = next((m for m in request("tags")["models"] if m["name"] == args.model), None)
    if model is None:
        parser.error("Model unavailable locally. Run ollama pull " + args.model + " first.")
    export, expected = [json.loads((ROOT/"fixtures"/(f+".json")).read_text()) for f in ["export","expected"]]
    result = dict(model=args.model,digest=model["digest"],rounds=[])
    # Warm the model once before timing; rotate order across rounds.
    request("generate",dict(model=args.model,prompt="",stream=False,keep_alive="10m"))
    for i in range(args.rounds):
        runs = []
        for j in range(3):
            arm = ARMS[(i+j)%3]
            with tempfile.TemporaryDirectory() as root:
                run = run_arm(arm,Path(root),args.model,42+i,export,expected)
            runs.append(run)
            print(arm,run["correct"],"/ 3",run["seconds"],"s",flush=True)
        result["rounds"].append(runs)
    args.output.write_text(json.dumps(result,indent=2)+"\n")
    if any(r["correct"] != 3 for runs in result["rounds"] for r in runs):
        raise SystemExit("correctness check failed")


if __name__ == "__main__":
    main()
