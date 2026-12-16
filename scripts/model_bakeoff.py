"""Compare candidate models for a RazaAI profile on persona, rules, tools, answers and speed."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time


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
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)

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
    try:
        for candidate in candidates:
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
                    continue
            report = bakeoff.evaluate_candidate(candidate, profile=profile, host=host, runs=runs,
                                                seed=args.seed, capability=capability, coding=args.coding)
            report["elapsed_s"] = round(time.monotonic() - started, 1)
            reports.append(report)
            perf = report.get("performance") or {}
            print(f"  score {report['score']}  {'DISQUALIFIED' if report['disqualified'] else 'eligible'}  "
                  f"gen {perf.get('generation_tok_s')} tok/s  cold start {report.get('cold_start_s')} s")
            for reason in report.get("reasons") or []:
                print(f"  - {reason}")
    finally:
        _restore_state(previous_state)

    json_path, md_path = bakeoff.write_report(reports, args.output_dir, profile=profile,
                                              host_label=socket.gethostname())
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
