import sys
from collections import defaultdict
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR, WORK_DIR
import fd_load
rows = fd_load.load(CSV_DIR)
cov = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0]))
for r in rows:
    c = cov[r["div"]][r["season"]]
    c[0] += 1; c[1] += r["ref"] is not None; c[2] += r["hf"] is not None; c[3] += r["oh"] is not None
print("partite con i gialli:", len(rows))
for div in sorted(cov):
    seasons = sorted(cov[div])
    print(f"{div:4s} {seasons[0]}-{seasons[-1]} partite {sum(v[0] for v in cov[div].values()):5d}"
          f"  arbitro dal {min((s for s in seasons if cov[div][s][1] > 0.9 * cov[div][s][0]), default='-')}"
          f"  falli dal {min((s for s in seasons if cov[div][s][2] > 0.9 * cov[div][s][0]), default='-')}")
