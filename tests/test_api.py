import glob, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from backend.runner import execute_submission

def test_all_static_paper_solutions():
    files = sorted(glob.glob(os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "papers", "*.json")))
    assert len(files) >= 12, f"Expected 8 papers, found {len(files)}"
    passed = 0
    total = 0
    for fp in files:
        p = json.load(open(fp, encoding="utf-8"))
        for pr in p["problems"]:
            total += 1
            res = execute_submission(pr["solution_code"], pr["unit_tests"])
            assert res["passed"], f"FAILED {p['slug']}/{pr['problem_id']}: {res['output']}"
            passed += 1
            print(f"[PASS] {p['slug']}/{pr['problem_id']} ({res['runtime_ms']}ms)")
    print(f"All {passed}/{total} curated static paper solutions passed real Python execution!")

if __name__ == "__main__":
    test_all_static_paper_solutions()
