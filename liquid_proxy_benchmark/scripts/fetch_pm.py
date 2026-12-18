import json, sys, time, subprocess
from datetime import datetime, timezone
out_dir = sys.argv[1]
tokens = {  # "Yes" token of each US-Canada deal market
 "aug31": "47945908176629211070955964388512944900045792986503538917734382046977453685797",
 "sep30": "38656634147663325893116151607319040147386824040680281599663936215877800472092",
 "oct31": "3744914449993005325749079011203856832959590637090139126457274332534195168230",
 "nov30": "53686683307408951543766485864781183219172568645324709141774850088630336655974",
 "dec31": "28113256511585450613794605209633071761164484907279616160298747300751984862461",
}
t0 = int(datetime(2026,8,18,tzinfo=timezone.utc).timestamp())
t1 = int(datetime(2026,12,16,tzinfo=timezone.utc).timestamp())
step = 14*86400
for name, tok in tokens.items():
    rows = []
    s = t0
    while s < t1:
        e = min(s+step, t1)
        url = f"https://data-api.polymarket.com/v2/prices-history?token_id={tok}&start={s}&end={e}&bucket_seconds=3600&limit=10000"
        d = json.loads(subprocess.run(["curl","-s","-m","60",url],capture_output=True,text=True,check=True).stdout)
        rows += d["data"]
        if d["pagination"].get("has_more"): print("has_more!", name, s)
        s = e
        time.sleep(0.3)
    json.dump(rows, open(f"{out_dir}/{name}_1h.json","w"))
    res = sorted(set(r.get("resolution_seconds") for r in rows))
    print(name, len(rows), res, rows[0] if rows else None, rows[-1] if rows else None)
