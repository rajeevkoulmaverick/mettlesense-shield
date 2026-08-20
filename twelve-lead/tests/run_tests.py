"""Phase-0 acceptance tests. Run from ecg12/:  python3 tests/run_tests.py"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, cv2
import pipeline as P

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
def load(name): return open(os.path.join(FIX, name), "rb").read()

def test_afib_images_no_false_vfib():
    passed = True
    for f in ["ECG-AFib-coarse.pdf", "ECG-AFib-12lead.pdf"]:
        r = P.interpret(load(f), f); fd = r.get("findings", {})
        rhythm_ok = "fib" in (fd.get("rhythm", "").lower()) or "irregular" in fd.get("rhythm", "").lower()
        no_vfib = not any(a["condition"] == "VFib" for a in fd.get("engine_alerts", []))
        hr_abstained = fd.get("heart_rate_bpm") is None      # classical never fakes HR
        ok = rhythm_ok and no_vfib and hr_abstained and not r["abstained"]
        print(f"  {f:26} rhythm={fd.get('rhythm')!r} vfib={not no_vfib} hr={fd.get('heart_rate_bpm')} -> {'PASS' if ok else 'FAIL'}")
        passed &= ok
    return passed

def test_bad_image_abstains():
    bad = cv2.GaussianBlur(np.full((400, 600, 3), 240, np.uint8), (51, 51), 0)
    _, enc = cv2.imencode(".png", bad)
    r = P.interpret(enc.tobytes(), "blur.png")
    ok = r["abstained"] is True
    print(f"  blurred image abstains -> {'PASS' if ok else 'FAIL'}")
    return ok

if __name__ == "__main__":
    print("Phase-0 acceptance tests")
    a = test_afib_images_no_false_vfib()
    b = test_bad_image_abstains()
    print("\nRESULT:", "ALL PASS" if (a and b) else "FAILURES PRESENT")
    sys.exit(0 if (a and b) else 1)
