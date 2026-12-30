"""Local harness for monitor-state regression tests. Synthetic fixtures only: no network, no token, no Apify runs.

Each run executes the Actor in a subprocess against a persistent local storage dir, with the source
collectors replaced by in-memory fixtures. Optional hooks simulate push failures, charge limits and aborts.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RUNNER = r"""
import asyncio, json, os, sys
import httpx
from apify import Actor

cfg = json.loads(os.environ["HARNESS_CFG"])
fixture = cfg.get("fixture") or {}
hooks = cfg.get("hooks") or {}

from src import main as M
from src import intel as I
from src import shopmy as SM
from src import ltk as LTK

def _links(spec):
    out = []
    for l in spec:
        out.append({"url": l["url"], "domain": l.get("domain", ""), "network": l.get("network"),
                    "networkRuleVersion": "fixture", "brand": l.get("brand"), "retailer": l.get("retailer"),
                    "sourcePlatform": l.get("sourcePlatform", "shopmy"), "sourceUrl": "fixture", "title": None})
    return out

async def fake_source(c, profile, max_items):
    f = fixture.get(profile["key"])
    src = profile["platform"]
    if f is None:
        return {"source": src, "url": profile["url"], "status": "not_found", "note": "fixture missing",
                "creatorName": None, "discoveredProfiles": [], "links": [], "promoCodes": [], "truncated": False, "itemsFound": 0}
    if f.get("raise"):
        raise RuntimeError("fixture collector exception")
    if f.get("status", "ok") != "ok":
        return {"source": src, "url": profile["url"], "status": f["status"], "note": "fixture " + f["status"],
                "creatorName": None, "discoveredProfiles": [], "links": [], "promoCodes": [], "truncated": False, "itemsFound": 0}
    links = _links(f.get("links") or [])
    return {"source": src, "url": profile["url"], "status": "ok", "note": None, "creatorName": f.get("name"),
            "discoveredProfiles": [], "links": links, "promoCodes": [], "truncated": False, "itemsFound": len(links)}

I.fetch_shopmy_creator = fake_source
I.fetch_ltk_creator = fake_source

async def bd_collect(c, brand, max_creators, max_products, log=print):
    plat = bd_collect.plat
    spec = (fixture.get("brand_discovery") or {}).get(plat)
    if spec == "error":
        raise RuntimeError("fixture upstream error")
    found = {}
    for cr in spec or []:
        found[cr["id"]] = {"creatorId": cr["id"], "handle": cr["id"], "creatorName": cr["id"], "products": [],
                           "productsCount": 0, "brandMonthlyClicks": 0, "brandMatched": brand["input"], "postIds": []}
    return found, {"platform": plat, "input": brand["input"]}

def make_collect(plat):
    async def _c(c, brand, max_creators, max_products, log=print):
        bd_collect.plat = plat
        return await bd_collect(c, brand, max_creators, max_products, log)
    return _c

SM.collect = make_collect("shopmy")
LTK.collect = make_collect("ltk")

class OfflineClient(httpx.AsyncClient):
    def __init__(self, *a, **kw):
        kw["transport"] = httpx.MockTransport(lambda req: httpx.Response(599, text="offline test"))
        super().__init__(*a, **kw)
M.httpx.AsyncClient = OfflineClient
I.httpx.AsyncClient = OfflineClient

_orig_push = Actor.push_data
_push_count = {"n": 0}

async def push_hook(data, *a, **kw):
    items = data if isinstance(data, list) else [data]
    _push_count["n"] += 1
    if hooks.get("fail_push_creator_rows") and any(isinstance(x, dict) and x.get("rowType") != "status" for x in items):
        raise RuntimeError("fixture push failure")
    if hooks.get("fail_push_on_call") == _push_count["n"]:
        raise RuntimeError("fixture push failure on call %d" % _push_count["n"])
    return await _orig_push(data, *a, **kw)

if hooks.get("fail_push_creator_rows") or hooks.get("fail_push_on_call"):
    Actor.push_data = push_hook

if hooks.get("charge_limit_zero_for"):
    class FakeCM:
        def calculate_max_event_charge_count_within_limit(self, ev):
            return 0 if ev == hooks["charge_limit_zero_for"] else float("inf")
        def get_charged_event_count(self, ev):
            return 0
        def get_max_total_charge_usd(self):
            return 0
        def calculate_total_charged_amount(self):
            return 0
    Actor.get_charging_manager = staticmethod(lambda: FakeCM())

if hooks.get("abort_after_pushes"):
    _n = {"n": 0}
    _base_push = Actor.push_data
    async def abort_push(data, *a, **kw):
        res = await _base_push(data, *a, **kw)
        _n["n"] += 1
        if _n["n"] >= hooks["abort_after_pushes"]:
            raise asyncio.CancelledError()
        return res
    Actor.push_data = abort_push

if hooks.get("deadline_passed"):
    M.past_deadline = lambda d: True

try:
    asyncio.run(M.main())
except asyncio.CancelledError:
    sys.exit(130)
"""


class Harness:
    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def close(self):
        self._tmp.cleanup()

    def run(self, inp: dict, fixture: dict, hooks: dict | None = None) -> dict:
        kvs = self.dir / "key_value_stores" / "default"
        kvs.mkdir(parents=True, exist_ok=True)
        (kvs / "INPUT.json").write_text(json.dumps(inp))
        dsdir = self.dir / "datasets" / "default"
        if dsdir.exists():
            for f in dsdir.glob("*.json"):
                f.unlink()
        env = {k: v for k, v in os.environ.items() if not k.startswith("APIFY_TOKEN")}
        env.update({"CRAWLEE_STORAGE_DIR": str(self.dir), "APIFY_LOCAL_STORAGE_DIR": str(self.dir),
                    "HARNESS_CFG": json.dumps({"fixture": fixture, "hooks": hooks or {}})})
        p = subprocess.run([sys.executable, "-c", RUNNER], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        rows = []
        if dsdir.exists():
            for f in sorted(dsdir.glob("0*.json")):
                rows.append(json.loads(f.read_text()))
        return {"code": p.returncode, "rows": rows, "stderr": p.stderr[-3000:]}

    def state(self, store: str, key: str = "default"):
        for name in (key, f"{key}.json"):
            f = self.dir / "key_value_stores" / store / name
            if f.exists():
                return json.loads(f.read_text())
        return None
