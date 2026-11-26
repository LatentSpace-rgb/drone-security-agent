"""Part 10: evaluates the rule-based analyzer on a blind descriptions file
(same format as tests/data/heldout_descriptions.json) that the user
supplies separately and later -- this script does NOT read, create, or
fabricate that file on its own, and takes no default path. Reuses the
exact same TP/FP/FN scoring as scripts/compare_analyzers.py's text
dimension via scripts/_text_eval.score_descriptions_file, so there is one
matching implementation, not two.

Usage:
    python scripts/eval_blind.py --path tests/data/blind_descriptions.json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from _text_eval import score_descriptions_file  # noqa: E402 -- must follow the sys.path insert


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--path", type=Path, required=True,
        help="Path to a blind descriptions file (same format as tests/data/heldout_descriptions.json). "
             "Required, no default -- this script never reads or creates that file itself.",
    )
    args = parser.parse_args()

    if not args.path.exists():
        print(f"Error: {args.path} does not exist. This script never creates or fabricates it.", file=sys.stderr)
        return 1

    report = score_descriptions_file(args.path)
    print(f"--- BLIND EVAL: {args.path} ---")
    print(
        f"n={report['n']} TP={report['tp']} FP={report['fp']} FN={report['fn']} "
        f"precision={report['precision']:.3f} recall={report['recall']:.3f}"
    )
    if report["misses"]:
        print(f"\n{len(report['misses'])} entry/entries with a miss:")
        for miss in report["misses"]:
            print(f"  [{miss['index']}] description={miss['description']!r}")
            for exp in miss["missed_expected"]:
                print(f"      missed (expected but not found): {exp}")
            for act in miss["unexpected_actual"]:
                print(f"      unexpected (found but not in expected): {act}")
    else:
        print("\nNo misses -- every expected entry was found and nothing unexpected was detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
