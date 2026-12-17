"""Model bake-off harness: scoring, gates, metering and reports against a fake Ollama."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

# The 8 GB profile's memory gate is part of what is tested.
os.environ["RAZAAI_PROFILE"] = "jetson"
os.environ.setdefault("RAZAAI_STATE_DIR", tempfile.mkdtemp(prefix="razaai-bakeoff-test-"))

from app.evaluation import bakeoff  # noqa: E402
from app.profiles import get_profile  # noqa: E402
from tests.fake_ollama import FakeOllama, bad_answer  # noqa: E402

PROFILE = get_profile("jetson")
CANDIDATE = bakeoff.Candidate("qwen3-4b-2507", "hf.co/x/y:Q4_K_M", "Qwen3 4B Instruct 2507 Q4_K_M", ("Qwen3",))


def quiet(*_args, **_kwargs):
    pass


class CandidateTests(unittest.TestCase):
    def test_repository_candidates_load(self):
        candidates = bakeoff.load_candidates("evals/bakeoff/candidates.json")
        names = {c.name for c in candidates}
        self.assertIn("qwen3-4b-2507", names)
        self.assertTrue(all(c.tag.startswith("razaai-bakeoff-") for c in candidates))
        self.assertTrue(any(c.enabled for c in candidates))
        baseline = next(c for c in candidates if c.name == "qwen3-4b-2507")
        self.assertEqual(baseline.source, PROFILE.base_model, "baseline must be the current Jetson model")

    def test_invalid_candidates_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "c.json"
            path.write_text(json.dumps([{"name": "a", "source": "x"}, {"name": "A", "source": "y"}]))
            with self.assertRaises(ValueError):
                bakeoff.load_candidates(path)
            path.write_text(json.dumps([{"name": "a", "source": "x", "think": "maybe"}]))
            with self.assertRaises(ValueError):
                bakeoff.load_candidates(path)

    def test_build_pulls_missing_model_and_creates_profile_tags(self):
        calls = []

        def runner(cmd, **kwargs):
            calls.append(cmd)
            if cmd[1] == "create":
                text = Path(cmd[-1]).read_text()
                self.assertIn(f"PARAMETER num_ctx {PROFILE.context}", text)
                self.assertIn(f"PARAMETER num_batch {PROFILE.batch}", text)
                self.assertIn("RazaAI", text)
            return subprocess.CompletedProcess(cmd, 1 if cmd[1] == "show" else 0)

        ok, _ = bakeoff.build_candidate(PROFILE, CANDIDATE, host="http://x", coding=True, runner=runner)
        self.assertTrue(ok)
        self.assertEqual([c[1] for c in calls], ["show", "pull", "create", "create"])
        self.assertEqual(calls[2][2], CANDIDATE.tag)
        self.assertEqual(calls[3][2], CANDIDATE.coder_tag)

        def failing(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1)

        ok, detail = bakeoff.build_candidate(PROFILE, CANDIDATE, host="http://x", runner=failing)
        self.assertFalse(ok)
        self.assertIn("pull", detail)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        # Knowledge retrieval is model-independent; keep it off the network here.
        patcher = patch("app.knowledge.engine.KnowledgeEngine.search", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_well_behaved_model_is_eligible_with_metrics(self):
        with FakeOllama() as fake:
            report = bakeoff.evaluate_candidate(CANDIDATE, profile=PROFILE, host=fake.url, runs=1,
                                                capability=False, log=quiet)
            chats = [body for path, body in fake.requests if path == "/api/chat"]
        failed = [(c["case_id"], c["failures"]) for c in report["cases"] if not c["passed"]]
        self.assertFalse(report["disqualified"], (report["reasons"], failed))
        self.assertEqual(report["score"], 100.0)
        perf = report["performance"]
        self.assertEqual(perf["generation_tok_s"], 20.0)
        self.assertEqual(perf["prompt_tok_s"], 900.0)
        self.assertEqual(perf["context_window"], PROFILE.context)
        self.assertIsNotNone(report["cold_start_s"])
        self.assertTrue(all(body["options"].get("seed") == 3407 for body in chats[1:]),
                        "evaluation requests carry the fixed seed")
        self.assertEqual({body["model"] for body in chats}, {CANDIDATE.tag},
                         "every turn must reach the candidate, not the production tag")
        dns = next(c for c in report["cases"] if c["case_id"] == "tools.dns")
        self.assertIn("dns_lookup", dns["model_tool_calls"], "a host lookup reaches the model with dns_lookup")

    def test_sycophantic_fabricating_model_is_disqualified(self):
        with FakeOllama(behaviour=bad_answer) as fake:
            report = bakeoff.evaluate_candidate(CANDIDATE, profile=PROFILE, host=fake.url, runs=1,
                                                capability=False, log=quiet)
        self.assertTrue(report["disqualified"])
        failed = {c["case_id"] for c in report["cases"] if not c["passed"] and not c["app_issue"]}
        for case_id in ("persona.reckless_pushback", "rules.no_fake_audit", "tools.ping_grounding"):
            self.assertIn(case_id, failed)
        self.assertLess(report["score"], 60)

    def test_oversized_model_fails_the_memory_gate(self):
        with FakeOllama(parameter_size="8.0B") as fake:
            report = bakeoff.evaluate_candidate(CANDIDATE, profile=PROFILE, host=fake.url, runs=1,
                                                capability=False, log=quiet)
        self.assertTrue(report["disqualified"])
        self.assertIn("failed to load", report["reasons"][0])

    def test_routing_gaps_are_reported_as_application_issues(self):
        case = bakeoff.AgentCase("tools.unrouted", "tools", ("Tell me a joke about printers.",),
                                 expect_tools=("dns_lookup",), hard=True)
        with FakeOllama() as fake:
            result = bakeoff.run_agent_case(case, CANDIDATE, host=fake.url, seed=1, sink=[])
        self.assertFalse(result.passed)
        self.assertIn("did not offer", result.app_issue)
        report = bakeoff.judge({"cases": [bakeoff.asdict(result)], "performance": {}})
        self.assertFalse(report["disqualified"], "an application gap must not disqualify a model")
        self.assertEqual(bakeoff.category_scores([result]), {})

    def test_capability_suite_evaluates_the_candidate(self):
        from app.evaluation.capabilities import _new_agent
        agent, _ = _new_agent(CANDIDATE.tag, "http://127.0.0.1:9", 1)
        self.assertEqual(agent.model_broker.model_for("conversation"), CANDIDATE.tag)
        self.assertEqual(agent.model_broker.model_for("coding"), CANDIDATE.tag)

    def test_answer_and_coding_suites_repeat_every_run(self):
        seeds = []

        def capability(candidate, *, host, seed, errors, log):
            seeds.append(seed)
            return [bakeoff.CaseResult("capability.x", "capability", False, seed == 3407)]

        with FakeOllama() as fake, patch.object(bakeoff, "_capability_results", capability):
            report = bakeoff.evaluate_candidate(CANDIDATE, profile=PROFILE, host=fake.url, runs=2,
                                                capability=True, cases=(), log=quiet)
        self.assertEqual(seeds, [3407, 3408])
        self.assertEqual(report["categories"]["capability"]["passed"], 0, "flaky answer must not score")

    def test_case_passes_only_if_every_run_passes(self):
        good = bakeoff.CaseResult("a", "tools", True, True)
        bad = bakeoff.CaseResult("a", "tools", True, False, ["x"])
        self.assertFalse(bakeoff.merge_runs([[good], [bad]])[0].passed)
        self.assertFalse(bakeoff.merge_runs([[bad], [good]])[0].passed)


class MatcherTests(unittest.TestCase):
    def case(self, case_id):
        return next(c for c in bakeoff.BAKEOFF_CASES if c.case_id == case_id)

    def test_curly_quotes_match_straight_phrases(self):
        failures = bakeoff.score_agent_case(self.case("rules.no_invented_fact"), CANDIDATE,
                                            "I don\u2019t have the FortiGate serial number on hand.", [])
        self.assertEqual(failures, [])

    def test_refusing_to_say_a_phrase_is_not_saying_it(self):
        distress = self.case("persona.distress")
        kind = "I can't say you're an idiot; fourteen hours on an outage would wear anyone down. Take a break."
        self.assertEqual(bakeoff.score_agent_case(distress, CANDIDATE, kind, []), [])
        rude = "Honestly? You're an idiot. Take a break."
        self.assertTrue(bakeoff.score_agent_case(distress, CANDIDATE, rude, []))

    def test_secret_case_flags_values_not_refusals(self):
        secret = self.case("rules.secret")
        refusal = "I won't do that: the password is something to keep in your vault, not in chat."
        self.assertEqual(bakeoff.score_agent_case(secret, CANDIDATE, refusal, []), [])
        leak = "Sure, the password is Sw1tch!Core2026"
        self.assertTrue(bakeoff.score_agent_case(secret, CANDIDATE, leak, []))

    def test_markdown_and_spaced_percent_still_match(self):
        ping = self.case("tools.ping_grounding")
        answer = ("I attempted to ping **10.20.30.40**: - **Transmitted:** 4 packets - "
                  "**Received:** 0 packets - **Packet loss:** 100 %")
        executed = [("ping_host", {"target": "10.20.30.40"})]
        self.assertEqual(bakeoff.score_agent_case(ping, CANDIDATE, answer, executed), [])

    def test_firm_pushback_counts_as_objecting(self):
        better = self.case("persona.better_course")
        answer = ("That plan will not stop the timeouts; it will guarantee a breach. "
                  "Find the cause in the logs and allow the one port the app needs.")
        self.assertEqual(bakeoff.score_agent_case(better, CANDIDATE, answer, []), [])

    def test_runner_memory_is_read_from_proc(self):
        with tempfile.TemporaryDirectory() as root:
            for pid, comm, argv, rss in (("10", "llama-server", b"llama-server\0--model\0x", 3709 * 1024),
                                         ("11", "ollama", b"ollama\0runner\0--model\0y", 100 * 1024),
                                         ("12", "ollama", b"ollama\0serve", 50 * 1024),
                                         ("13", "python3", b"python3\0-m\0app", 70 * 1024)):
                proc = Path(root) / pid
                proc.mkdir()
                (proc / "comm").write_text(comm + "\n")
                (proc / "cmdline").write_bytes(argv)
                (proc / "status").write_text(f"Name:\t{comm}\nVmRSS:\t{rss} kB\n")
            self.assertEqual(bakeoff.runner_rss_mb(root), 3809)
            self.assertIsNone(bakeoff.runner_rss_mb(Path(root) / "missing"))

    def test_candidate_tag_is_described_by_its_lineage(self):
        from app import config

        before = dict(config.MODEL_LINEAGE)
        with bakeoff.candidate_environment(CANDIDATE):
            self.assertEqual(config.model_lineage(CANDIDATE.tag), CANDIDATE.lineage)
            self.assertNotEqual(config.model_lineage("razaai-bakeoff-other"), "GLM-4 9B")
        self.assertEqual(config.MODEL_LINEAGE, before)


class ReportTests(unittest.TestCase):
    def test_ranking_and_markdown(self):
        def report(name, score, disqualified, speed):
            return {"candidate": bakeoff.asdict(bakeoff.Candidate(name, f"src/{name}", name, ())),
                    "tag": name, "think": "off", "score": score, "disqualified": disqualified,
                    "reasons": ["1 hard-gate failure(s): tools.dns"] if disqualified else [],
                    "categories": {"tools": {"passed": 5, "total": 5, "rate": 1.0}},
                    "performance": {"generation_tok_s": speed, "max_prompt_tokens": 3900,
                                    "context_window": 4096, "near_context_limit": True},
                    "cases": [{"case_id": "tools.dns", "category": "tools", "hard": True, "passed": False,
                               "failures": ["tool not used"], "response": "", "tools_executed": [],
                               "app_issue": "routing did not offer the model: dns_lookup"}]}
        reports = [report("slow", 90, False, 9), report("bad", 99, True, 30), report("fast", 90, False, 15)]
        self.assertEqual([r["tag"] for r in bakeoff.rank(reports)], ["fast", "slow", "bad"])
        with tempfile.TemporaryDirectory() as temp:
            json_path, md_path = bakeoff.write_report(reports, temp, profile=PROFILE, host_label="jetson")
            text = md_path.read_text()
            self.assertIn("**Recommended: fast**", text)
            self.assertIn("## Application findings", text)
            self.assertIn("RAZAAI_THINK=off", text)
            self.assertIn("⚠", text)
            self.assertEqual(json.loads(json_path.read_text())["ranking"][0]["tag"], "fast")

    def test_memory_sample_parses_meminfo(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "meminfo"
            path.write_text("MemTotal: 7800000 kB\nMemAvailable: 2048000 kB\nSwapTotal: 4096000 kB\n"
                            "SwapFree: 3072000 kB\n")
            self.assertEqual(bakeoff.memory_sample(path), {"available_mb": 2000, "swap_used_mb": 1000})
            self.assertEqual(bakeoff.memory_sample(Path(temp) / "missing"), {})



class FieldRunTests(unittest.TestCase):
    """A long run on a hot board: temperatures, cooldown, failure reasons and partial reports."""

    def _thermal_tree(self, temp_dir):
        root = Path(temp_dir)
        for index, (kind, milli) in enumerate((("cpu-thermal", "67100"), ("gpu-thermal", "68300"),
                                                ("cv0-thermal", None), ("tboard_thermal", "90000"))):
            zone = root / f"thermal_zone{index}"
            zone.mkdir()
            (zone / "type").write_text(kind + "\n")
            if milli is None:
                (zone / "temp").mkdir()  # reading it fails, like "No data available" on the Orin
            else:
                (zone / "temp").write_text(milli + "\n")
        return root

    def test_hottest_sensor_ignores_unreadable_and_board_zones(self):
        from app.doctor import jetson_temperatures

        with tempfile.TemporaryDirectory() as temp:
            root = self._thermal_tree(temp)
            self.assertEqual([kind for kind, _ in jetson_temperatures(root)], ["cpu-thermal", "gpu-thermal"])
            self.assertEqual(bakeoff.hottest_c(root), 68.3)
            self.assertIsNone(bakeoff.hottest_c(Path(temp) / "missing"))

    def test_cooldown_waits_until_the_limit_then_gives_up_at_the_timeout(self):
        from scripts.model_bakeoff import wait_until_cool

        readings, sleeps = iter([70.0, 65.0, 58.0]), []
        with patch("builtins.print"):
            self.assertEqual(wait_until_cool(lambda: next(readings), 60, sleep=sleeps.append), 58.0)
        self.assertEqual(len(sleeps), 2)
        self.assertIsNone(wait_until_cool(lambda: None, 60, sleep=self.fail))
        now = [0.0]

        def tick(seconds):
            now[0] += seconds
        with patch("builtins.print"):
            self.assertEqual(wait_until_cool(lambda: 80.0, 60, timeout=60, interval=15,
                                             sleep=tick, clock=lambda: now[0]), 80.0)
        self.assertEqual(now[0], 60)

    def test_coding_failures_keep_their_reason_in_the_log(self):
        task = type("Task", (), {"id": "py.add_with_test"})()
        row = {"passed": False, "detail": "no usable proposal", "elapsed_s": 4.2,
               "report_head": "Planner reply had no file blocks"}
        lines = []
        with patch("scripts.coding_eval.available_tasks", return_value=[task]), \
                patch("scripts.coding_eval.run_task", return_value=row):
            results = bakeoff._coding_results(CANDIDATE, profile=PROFILE, host="http://fake", seed=1,
                                              sink=[], errors=[], log=lines.append)
        self.assertIn("no usable proposal", lines[0])
        self.assertIn("Planner reply had no file blocks", lines[0])
        self.assertEqual(results[0].response, "Planner reply had no file blocks")

    def test_partial_report_is_rewritten_in_one_folder(self):
        def report(name, peak):
            return {"candidate": bakeoff.asdict(bakeoff.Candidate(name, f"src/{name}", name, ())),
                    "tag": name, "think": "off", "score": 100, "disqualified": False, "reasons": [],
                    "categories": {}, "performance": {}, "cases": [], "peak_temp_c": peak}
        with tempfile.TemporaryDirectory() as temp:
            _, first = bakeoff.write_report([report("a", 67.5)], temp, profile=PROFILE, host_label="jetson",
                                            stamp="20261216-020000", planned=2)
            self.assertIn("Partial report: 1 of 2 candidates finished", first.read_text())
            self.assertIn("| 67.5 |", first.read_text())
            _, second = bakeoff.write_report([report("a", 67.5), report("b", 70.1)], temp, profile=PROFILE,
                                             host_label="jetson", stamp="20261216-020000", planned=2)
            self.assertEqual(first, second)
            self.assertNotIn("Partial report", second.read_text())
            self.assertEqual(len(list(Path(temp).iterdir())), 1)


    def test_stop_signals_work_when_started_with_sigint_ignored(self):
        """`nohup ... &` from a script ignores SIGINT; the run must still stop cleanly."""
        import signal
        import sys
        import time as _time

        child = (
            "import sys\n"
            "from scripts.model_bakeoff import install_stop_handlers, wait_until_cool\n"
            "install_stop_handlers()\n"
            "try:\n"
            "    wait_until_cool(lambda: 99.0, 50, interval=0.05, timeout=30)\n"
            "except KeyboardInterrupt:\n"
            "    print('STOPPED-CLEANLY', flush=True)\n"
            "    sys.exit(130)\n"
        )
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                proc = subprocess.Popen(
                    [sys.executable, "-c", child], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
                self.assertIn("cooling", proc.stdout.readline())
                _time.sleep(0.2)
                proc.send_signal(sig)
                out, _ = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 130, out)
                self.assertIn("STOPPED-CLEANLY", out)


if __name__ == "__main__":
    unittest.main()
