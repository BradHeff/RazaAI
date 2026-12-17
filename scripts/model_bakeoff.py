"""Compare candidate models for a RazaAI profile on persona, rules, tools, answers and speed."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import time


def _stop_requested(signum, frame):
    raise KeyboardInterrupt


def install_stop_handlers():
    """Make SIGINT and SIGTERM stop the run cleanly, keeping the partial report.

    A job started with `nohup ... &` from a script inherits SIGINT as ignored,
    and Python keeps an inherited ignore, so Ctrl+C or `kill -INT` did nothing.
    """
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, _stop_requested)


def wait_until_cool(read_temp, limit, *, timeout=1200, interval=15, sleep=time.sleep, clock=time.monotonic):
    """Wait until read_temp() is at or below limit; return the last reading (None off a Jetson)."""
    deadline = clock() + timeout
    temp = read_temp()
    while temp is not None and temp > limit and clock() < deadline:
        print(f"  cooling: {temp} °C, waiting for {limit} °C", flush=True)
        sleep(interval)
        temp = read_temp()
    return temp


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("jetson", "8g"), default="jetson")
    parser.add_argument("--candidates", default="evals/bakeoff/candidates.json")
    parser.add_argument("--only", default="", help="comma-separated candidate names (includes disabled ones)")
    parser.add_argument("--all", action="store_true", help="include candidates marked disabled")
    parser.add_argument("--runs", type=int, default=2, help="a case passes only if it passes every run")
    parser.add_argument("--seed", type=int, default=3407)
    parser.add_argument("--quick", action="store_true", help="one run, persona/rules/tools only")
    parser.add_argument("--no-capability", action="store_true", help="skip the existing answer-quality suite")
    parser.add_argument("--coding", action="store_true", help="also run the coding tasks on a coder tag")
    parser.add_argument("--skip-build", action="store_true", help="use tags already built by an earlier run")
    parser.add_argument("--ollama-url", default=None)
    parser.add_argument("--output-dir", default="output/model-bakeoff")
    parser.add_argument("--cooldown", type=float, default=0, metavar="C",
                        help="before each candidate after the first, wait (up to 20 min) until the hottest "
                             "Jetson sensor is at or below C degrees")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    # Long runs go to a log under nohup: write each line as it happens, so the
    # log shows progress and keeps every result if the run is stopped.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    install_stop_handlers()

    # Profile defaults must be in place before app modules are imported.
    os.environ["RAZAAI_PROFILE"] = args.profile
    from app.evaluation import bakeoff
    from app.evaluation.capabilities import _hermetic_state, _restore_state
    from app.profiles import get_profile

    profile = get_profile(args.profile)
    host = args.ollama_url or os.getenv("RAZAAI_OLLAMA_HOST", "http://127.0.0.1:11434")
    candidates = bakeoff.load_candidates(args.candidates)
    if args.only:
        wanted = {name.strip() for name in args.only.split(",") if name.strip()}
        unknown = wanted - {c.name for c in candidates}
        if unknown:
            print("unknown candidates: " + ", ".join(sorted(unknown)), file=sys.stderr)
            return 2
        candidates = [c for c in candidates if c.name in wanted]
    elif not args.all:
        candidates = [c for c in candidates if c.enabled]

    if args.list:
        for c in bakeoff.load_candidates(args.candidates):
            print(f"{c.name:22} {'enabled ' if c.enabled else 'disabled'} think={c.think:5} {c.source}")
        return 0

    runs = 1 if args.quick else max(1, args.runs)
    capability = not (args.quick or args.no_capability)
    print("=" * 78)
    print(f"RazaAI model bake-off  profile={profile.name}  ctx={profile.context}  batch={profile.batch}  "
          f"host={socket.gethostname()}")
    print(f"Candidates: {', '.join(c.name for c in candidates)}")
    print(f"Runs: {runs}  persona/rules/tools cases: {len(bakeoff.BAKEOFF_CASES)}  "
          f"answers suite: {'on' if capability else 'off'}  coding: {'on' if args.coding else 'off'}")
    print("=" * 78)

    previous_state = _hermetic_state()
    reports = []
    # One folder per run, rewritten after each candidate, so a stopped run keeps what finished.
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())

    def save():
        return bakeoff.write_report(reports, args.output_dir, profile=profile, host_label=socket.gethostname(),
                                    stamp=stamp, planned=len(candidates))

    interrupted = False
    try:
        for index, candidate in enumerate(candidates):
            if index and args.cooldown:
                wait_until_cool(bakeoff.hottest_c, args.cooldown)
            started = time.monotonic()
            print(f"\n## {candidate.name}  ({candidate.source}, thinking {candidate.think})")
            if not args.skip_build:
                ok, detail = bakeoff.build_candidate(profile, candidate, host=host, coding=args.coding)
                if not ok:
                    print(f"  build failed: {detail}")
                    reports.append(bakeoff.judge({
                        "candidate": bakeoff.asdict(candidate), "tag": candidate.tag, "think": candidate.think,
                        "errors": [detail], "cases": [], "categories": {}, "score": 0.0,
                    }))
                    save()
                    continue
            report = bakeoff.evaluate_candidate(candidate, profile=profile, host=host, runs=runs,
                                                seed=args.seed, capability=capability, coding=args.coding)
            report["elapsed_s"] = round(time.monotonic() - started, 1)
            reports.append(report)
            perf = report.get("performance") or {}
            print(f"  score {report['score']}  {'DISQUALIFIED' if report['disqualified'] else 'eligible'}  "
                  f"gen {perf.get('generation_tok_s')} tok/s  cold start {report.get('cold_start_s')} s  "
                  f"peak {report.get('peak_temp_c', 'n/a')} °C")
            for reason in report.get("reasons") or []:
                print(f"  - {reason}")
            save()
    except KeyboardInterrupt:
        interrupted = True
    finally:
        _restore_state(previous_state)

    json_path, md_path = save()
    if interrupted:
        print(f"\nStopped after {len(reports)} of {len(candidates)} candidate(s). Partial report: {md_path}")
        return 130
    ranked = bakeoff.rank(reports)
    winner = next((r for r in ranked if not r["disqualified"]), None)
    print("\n" + "=" * 78)
    print(f"Recommended: {winner['candidate']['name']} (score {winner['score']})" if winner
          else "No candidate passed every hard gate.")
    print(f"Markdown: {md_path}")
    print(f"JSON:     {json_path}")
    print("=" * 78)
    return 0 if winner else 1


if __name__ == "__main__":
    sys.exit(main())
