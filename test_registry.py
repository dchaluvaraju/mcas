from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import patch

from registry import Registry
from demo import ROOT, index, run_arm


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = Registry(Path(self.temp.name))
        self.addCleanup(self.registry.db.close)

    def test_version_isolation_and_stale_parent(self):
        reg = self.registry
        old = reg.publish("index","source index","v1\n")
        new = reg.publish("index","source index","v2\n",parent=old)
        with self.assertRaisesRegex(ValueError,"stale parent"):
            reg.publish("index","source index","lost update",parent=old)
        self.assertEqual(reg.search("source")[0]["revision"],new)
        self.assertEqual(reg.read("index",old,"helper.py"),"v1\n")
        self.assertEqual(reg.read("index",new,"helper.py"),"v2\n")
        for _ in range(2):
            reg.feedback("B",old,True,star=True)
        self.assertEqual(reg.db.execute("SELECT count(*) FROM stars").fetchone(),(1,))
        reg.feedback("C",new,False)
        self.assertEqual(reg.db.execute("SELECT success FROM feedback ORDER BY agent").fetchall(),[(1,),(0,)])

    def test_concurrent_updates_only_one_wins(self):
        reg = self.registry
        first = reg.publish("helper","source","original")
        barrier = Barrier(2)
        def publish(body):
            client = Registry(reg.root)
            try:
                barrier.wait(timeout=5)
                try:
                    return client.publish("helper","source",body,parent=first)
                except ValueError as exc:
                    if str(exc) != "stale parent":
                        raise
                    return None
            finally:
                client.db.close()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(publish, ["second","third"]))
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(reg.acquire("helper",first),"original")

    def test_interrupted_publication_is_invisible(self):
        git = self.registry.git
        def interrupt_after_ref(name, command, *args, **kwargs):
            value = git(name, command, *args, **kwargs)
            if command == "update-ref":
                raise RuntimeError("interrupted before catalog commit")
            return value
        with patch.object(self.registry,"git",side_effect=interrupt_after_ref):
            with self.assertRaises(RuntimeError):
                self.registry.publish("broken","source index","partial")
        self.assertEqual(self.registry.search("source"),[])
        self.assertEqual(self.registry.db.execute("SELECT count(*) FROM versions").fetchone(), (0,))
        revision = self.registry.publish("broken","source index","complete")
        self.assertEqual(self.registry.acquire("broken",revision),"complete")

    def test_unavailable_dependency(self):
        rev = self.registry.publish("helper","example","source",dependencies=["example==1.0"])
        with self.assertRaisesRegex(ValueError,"standard library"):
            self.registry.acquire("helper",rev)

    def test_claims(self):
        reg = self.registry
        with patch("registry.time.time",return_value=1):
            self.assertTrue(reg.claim("index","B"))
            self.assertFalse(reg.claim("index","C"))
            self.assertTrue(reg.renew("index","B"))
            self.assertFalse(reg.release("index","C"))
            reg.publish("index","source index","independent work")
        with patch("registry.time.time",return_value=602):
            self.assertFalse(reg.renew("index","B"))
            self.assertTrue(reg.claim("index","C"))
            self.assertTrue(reg.release("index","C"))

    def test_generated_expression_boundary(self):
        with self.assertRaises(ValueError):
            index('def index(sources):\n    return {s["id"]: open("file") for s in sources}',[])


class WorkflowTest(unittest.TestCase):
    def test_consumer_can_decline_reuse(self):
        fixture, expected = [json.loads((ROOT/"fixtures"/(name+".json")).read_text())
                             for name in ("export","expected")]
        def decide(model, prompt, log, seed, field):
            log.append(dict(input_tokens=0,output_tokens=0))
            if field == "choice":
                return {"choice": None if prompt.startswith("Audit") else "public-index"}
            return {"expression": "{s['id']: s['text'] for s in sources if not s['confidential']}"}

        with tempfile.TemporaryDirectory() as root, patch("demo.ask",decide):
            run = run_arm("shared-folder",Path(root),"test",42,fixture,expected)
        self.assertEqual(run["correct"],3)
        self.assertEqual(run["agents"][1]["operations"],["discover","generate"])
        self.assertEqual(run["agents"][2]["operations"],["discover","acquire"])


if __name__ == "__main__":
    unittest.main()
