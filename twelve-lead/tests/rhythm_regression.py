"""
Rhythm-engine GOLDEN regression suite.
Runs rhythm_engine.classify_csv on a fixed library of digitized ECGs with known ground
truth and asserts the CONTRACT. The contract is not "name every rhythm" — from a 12-lead
image the beat count is often too low for that — it is:
  * VT and complete heart block ALWAYS flag URGENT (robust, few beats needed).
  * A rhythm with ENOUGH beats is named confidently (AF with 18+ beats → AF).
  * A rhythm with TOO FEW beats is NEVER confidently wrong — it is low-confidence + REFER,
    and specifically: never a false "AF" and never cleared as benign (NORMAL).

This is the guard against the "fix one rhythm, break another" cycle. Run before every change:
  .venv/bin/python tests/rhythm_regression.py     (exit 0 = pass, 1 = regression)
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import rhythm_engine as R
FIX = os.path.join(HERE, "fixtures")

def is_vt(r): r = (r or "").lower(); return ("wide-complex" in r) or ("ventricular tach" in r) or ("treat as vt" in r)

# each: fixture, label, checker(dict)->None|errstr
def chk(**exp):
    def f(d):
        r = (d.get("rhythm") or "").lower(); tri = d.get("triage"); errs = []
        if "contains" in exp and exp["contains"] not in r: errs.append(f"'{exp['contains']}' not in rhythm")
        if "not_contains" in exp and exp["not_contains"] in r: errs.append(f"'{exp['not_contains']}' WRONGLY in rhythm")
        if "triage" in exp and tri not in exp["triage"]: errs.append(f"triage {tri} not in {exp['triage']}")
        if exp.get("not_vt") and is_vt(r): errs.append("FALSE VT")
        if exp.get("vt") and not is_vt(r): errs.append("expected VT-class")
        if exp.get("not_normal") and tri in ("NORMAL", "NONE"): errs.append("wrongly cleared as benign")
        return "; ".join(errs)
    return f

CASES = [
    ("ecgvt.csv",            "VT",                 chk(vt=True, triage={"URGENT"})),
    ("ecghb.csv",            "Complete heart block", chk(contains="av block", triage={"URGENT"})),
    ("ecgaf33.csv",          "AF (20 beats)",      chk(contains="fibrillation", triage={"REFER","URGENT"}, not_vt=True)),
    ("afib_rvr.csv",         "AF-RVR (21 beats)",  chk(contains="fibrillation", triage={"REFER","URGENT"}, not_vt=True)),
    ("ecgbc.csv",            "Brady (few beats)",  chk(not_vt=True, not_normal=True)),
    ("ecgbdc.csv",           "Brady (few beats)",  chk(not_vt=True, not_normal=True)),
    ("normal1.csv",          "Normal (4 beats)",   chk(not_vt=True)),
    ("flutter21.csv",        "Flutter",            chk(not_vt=True)),
    ("svt1.csv",             "SVT",                chk(not_vt=True)),
    # --- the images Rajeev caught failing: must NEVER be confidently wrong ---
    ("fail_ecbd3.csv",       "ecbd3 (3 beats)  [was false AF]",   chk(not_contains="fibrillation", triage={"REFER"})),
    ("fail_afib_std.csv",    "afib_std (6 beats) [was false sinus]", chk(triage={"REFER"}, not_normal=True)),
    ("fail_afib_flutter.csv","afib_flutter (4 beats) [was NORMAL]", chk(not_normal=True, triage={"REFER"})),
]

def main():
    fails = 0; lines = []
    for fx, lbl, checker in CASES:
        p = os.path.join(FIX, fx)
        if not os.path.exists(p):
            lines.append(f"SKIP  {lbl:36} (missing {fx})"); continue
        d = R.classify_csv(p)
        err = checker(d)
        status = "PASS" if not err else "FAIL"
        if err: fails += 1
        lines.append(f"{status}  {lbl:36} beats={d.get('usable_beats')} -> "
                     f"{str(d.get('rhythm'))[:40]:40} | {d.get('triage'):7} | {d.get('confidence')}"
                     + (("  << " + err) if err else ""))
    print("\n".join(lines))
    print(f"\n{'ALL PASS' if fails==0 else str(fails)+' FAILED'}  ({len(CASES)} cases)")
    sys.exit(1 if fails else 0)

if __name__ == "__main__":
    main()
