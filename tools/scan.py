#!/usr/bin/env python3
"""Pre-push secret + PHI scanner for mettlesense-shield.
Exit 0 = clean. Any hit is a hard stop."""
import os, re, sys, json

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."

DENY = [
    ("OpenAI key",        rb"sk-[A-Za-z0-9_\-]{20,}"),
    ("OpenAI project key",rb"sk-proj-[A-Za-z0-9_\-]{20,}"),
    ("Google/Gemini key", rb"AIza[0-9A-Za-z_\-]{30,}"),
    ("AWS access key",    rb"AKIA[0-9A-Z]{16}"),
    ("AWS secret",        rb"(?i)aws_secret_access_key\s*[=:]\s*['\"]?[A-Za-z0-9/+=]{40}"),
    ("Slack token",       rb"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    ("GitHub PAT",        rb"gh[pousr]_[A-Za-z0-9]{36,}"),
    ("Private key block", rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("JWT",               rb"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\."),
    ("Bearer literal",    rb"(?i)authorization\s*:\s*bearer\s+[A-Za-z0-9._\-]{20,}"),
    ("Generic api_key",   rb"(?i)\b(api[_-]?key|secret|passwd|password|token)\b\s*[=:]\s*['\"][^'\"\s]{16,}['\"]"),
    ("Twilio SID",        rb"AC[0-9a-fA-F]{32}"),
    ("Stripe key",        rb"(?:sk|pk)_(?:live|test)_[0-9a-zA-Z]{20,}"),
]

# Names of real people whose health data must never appear.
# The list itself is NEVER committed — putting the names in the scanner would publish
# exactly what the scanner exists to protect. Supply them locally via either:
#   tools/phi_names.local   (one name per line, gitignored)
#   PHI_NAMES               (env var, comma-separated)
def _load_phi():
    names = []
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "phi_names.local")
    if os.path.exists(local):
        names += [l.strip().lower() for l in open(local) if l.strip() and not l.startswith("#")]
    names += [x.strip().lower() for x in os.environ.get("PHI_NAMES", "").split(",") if x.strip()]
    return names
PHI_NAMES = _load_phi()
PHI_PAT = [
    ("Date of birth field", rb"(?i)date of birth\s*:"),
    ("MRN",                 rb"(?i)\b(mrn|medical record (no|number))\b\s*[:#]"),
]

ALLOW_SUBSTR = [
    b"GEMINI_API_KEY=", b"OPENAI_API_KEY=", b"VISION_PROVIDER=",  # .env.example placeholders
]

TEXT_EXT = {".py",".js",".html",".css",".md",".txt",".json",".yml",".yaml",".sh",".cfg",".toml",".csv",".env",".example",".gitignore"}
SKIP_DIR = {".git","node_modules","__pycache__",".venv",".venv-dl","ptbxl","Open-ECG-Digitizer"}

hits, files, structural = [], 0, []

for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in SKIP_DIR]
    for fn in filenames:
        p = os.path.join(dirpath, fn)
        rel = os.path.relpath(p, ROOT)
        files += 1
        # filename-level PHI check
        low = fn.lower()
        for nm in PHI_NAMES:
            if nm in low:
                hits.append((rel, "PHI in filename", nm))
        try:
            raw = open(p, "rb").read()
        except Exception:
            continue
        for label, pat in DENY:
            for m in re.finditer(pat, raw):
                frag = m.group(0)
                if any(a in raw[max(0,m.start()-40):m.end()+2] and frag.endswith(b"=") for a in ALLOW_SUBSTR):
                    continue
                if label == "Generic api_key" and (b'""' in frag or b"''" in frag or b'placeholder' in frag.lower()):
                    continue
                hits.append((rel, label, frag[:34].decode("utf8","replace")))
        for label, pat in PHI_PAT:
            if re.search(pat, raw):
                hits.append((rel, label, ""))
        ext = os.path.splitext(fn)[1].lower()
        if ext in TEXT_EXT:
            try:
                txt = raw.decode("utf8","ignore").lower()
                for nm in PHI_NAMES:
                    if nm in txt:
                        hits.append((rel, "PHI name in content", nm))
            except Exception:
                pass

# structural checks
if os.path.exists(os.path.join(ROOT, ".env")):
    structural.append(".env is PRESENT in the tree — must not ship")
gi = os.path.join(ROOT, ".gitignore")
if not os.path.exists(gi):
    structural.append(".gitignore missing")
else:
    g = open(gi).read()
    for need in [".env", "__pycache__", ".venv", "ptbxl/"]:
        if need not in g:
            structural.append(f".gitignore does not cover {need}")
ex = os.path.join(ROOT, ".env.example")
if os.path.exists(ex):
    for line in open(ex):
        if "=" in line and line.split("=",1)[1].strip() not in ("", '""'):
            structural.append(f".env.example has a non-empty value: {line.split('=')[0]}")

print(f"scanned {files} files under {ROOT}  ·  PHI name list: {len(PHI_NAMES)} entries" + ("  [WARNING: empty — set tools/phi_names.local or $PHI_NAMES]" if not PHI_NAMES else ""))
if structural:
    print("\nSTRUCTURAL:")
    for s in structural: print("  ✗", s)
if hits:
    print(f"\n{len(hits)} SECRET/PHI HIT(S):")
    seen=set()
    for rel,label,frag in hits:
        k=(rel,label,frag)
        if k in seen: continue
        seen.add(k)
        print(f"  ✗ {rel}  [{label}]  {frag}")
if not hits and not structural:
    print("\nCLEAN — no secrets, no PHI, structure OK")
sys.exit(1 if (hits or structural) else 0)
