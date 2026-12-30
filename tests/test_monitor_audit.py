"""Owner-audit regression tests for monitor state (2026-12-30). Local synthetic fixtures only.

Finding 1: 150 unchanged links falsely reported as new because stored state caps links at 100.
Finding 2: removed networks (and removed links or brands) not detected in the change diff.
Finding 3: monitor state saved although rows were not delivered (failure, abort, timeout, charge limit, push failure).
"""
from __future__ import annotations

import pytest

from tests.monitor_harness import Harness

INTEL_STORE = "creator-affiliate-intel-state"
BD_STORE = "creator-commerce-finder-state"


@pytest.fixture
def h():
    x = Harness()
    yield x
    x.close()


def links(n, start=0, network="shopmy", brand="BrandA"):
    return [{"url": f"https://shop.example/p/{i:04d}", "network": network, "brand": brand} for i in range(start, start + n)]


def intel_inp(*handles, only_changes=True, key="default"):
    return {"mode": "creator_affiliate_intel", "creators": [f"https://shopmy.us/{x}" for x in handles],
            "sources": ["shopmy"], "onlyChanges": only_changes, "monitorKey": key, "maxCreators": 0,
            "maxItemsPerSource": 100}


def creator_rows(res):
    return [r for r in res["rows"] if r.get("rowType") != "status" and (r.get("rowType") == "creator" or r.get("creatorId"))]


def status_rows(res):
    return [r for r in res["rows"] if r.get("rowType") == "status"]


# ---------------------------------------------------------------- finding 1
def test_f1_intel_150_unchanged_links_not_reported_new(h):
    fx = {"shopmy:alice": {"name": "Alice", "links": links(150)}}
    r1 = h.run(intel_inp("alice"), fx)
    assert r1["code"] == 0 and len(creator_rows(r1)) == 1, r1["stderr"]
    r2 = h.run(intel_inp("alice"), fx)
    rows = creator_rows(r2)
    added = [a for r in rows for a in ((r.get("changes") or {}).get("addedLinks") or [])]
    assert rows == [], f"unchanged creator re-emitted with {len(added)} false new links: {added[:3]}"


def test_f1_brand_discovery_monitoring_has_no_link_truncation(h):
    creators = [{"id": f"c{i:03d}"} for i in range(150)]
    inp = {"brands": ["Glossier"], "platforms": ["shopmy"], "onlyNew": True, "monitorKey": "default",
           "includeProfileDetails": False, "maxCreatorsPerBrand": 0}
    fx = {"brand_discovery": {"shopmy": creators}}
    r1 = h.run(inp, fx)
    assert r1["code"] == 0 and len(creator_rows(r1)) == 150, r1["stderr"]
    st = h.state(BD_STORE)
    assert st is not None and len(st) == 150
    r2 = h.run(inp, fx)
    assert creator_rows(r2) == [], f"brand_discovery re-reported {len(creator_rows(r2))} known creators"


# ---------------------------------------------------------------- finding 2
def test_f2_removed_network_detected(h):
    base = links(3, network="shopmy") + [{"url": "https://rstyle.me/x1", "network": "ltk", "brand": "BrandB"}]
    fx1 = {"shopmy:bob": {"name": "Bob", "links": base}}
    r1 = h.run(intel_inp("bob"), fx1)
    assert len(creator_rows(r1)) == 1, r1["stderr"]
    fx2 = {"shopmy:bob": {"name": "Bob", "links": links(3, network="shopmy")}}
    r2 = h.run(intel_inp("bob"), fx2)
    rows = creator_rows(r2)
    assert len(rows) == 1, "removal of network ltk and its link was not emitted as a change"
    ch = rows[0]["changes"]
    assert ch.get("removedNetworks") == ["ltk"], f"removedNetworks missing: {ch}"
    assert ch.get("removedBrands") == ["BrandB"], f"removedBrands wrong: {ch}"
    assert len(ch.get("removedLinks") or []) == 1, f"removedLinks wrong: {ch}"


def test_f2_removed_network_only_without_link_change(h):
    # Same links, but one link is now classified under a different network.
    fx1 = {"shopmy:carol": {"links": [{"url": "https://shop.example/p/1", "network": "impact", "brand": "BrandA"}]}}
    fx2 = {"shopmy:carol": {"links": [{"url": "https://shop.example/p/1", "network": "cj", "brand": "BrandA"}]}}
    h.run(intel_inp("carol"), fx1)
    r2 = h.run(intel_inp("carol"), fx2)
    rows = creator_rows(r2)
    assert len(rows) == 1
    ch = rows[0]["changes"]
    assert ch.get("addedNetworks") == ["cj"]
    assert ch.get("removedNetworks") == ["impact"], f"removedNetworks missing: {ch}"


# ---------------------------------------------------------------- finding 3
def _baseline_then(h, handle, second_fx, hooks, inp_extra=None):
    fx1 = {f"shopmy:{handle}": {"links": links(3)}}
    r1 = h.run(intel_inp(handle), fx1)
    assert len(creator_rows(r1)) == 1, r1["stderr"]
    before = h.state(INTEL_STORE)
    inp = intel_inp(handle)
    inp.update(inp_extra or {})
    r2 = h.run(inp, second_fx, hooks)
    after = h.state(INTEL_STORE)
    return before, r2, after


def test_f3_intel_push_failure_keeps_previous_state(h):
    changed = {"shopmy:dan": {"links": links(3) + links(1, start=50, brand="BrandNew")}}
    before, r2, after = _baseline_then(h, "dan", changed, {"fail_push_creator_rows": True})
    assert creator_rows(r2) == []
    assert after == before, "state advanced although the changed row was never delivered"
    r3 = h.run(intel_inp("dan"), changed)
    assert len(creator_rows(r3)) == 1, "change lost: next run skipped a change that was never delivered"


def test_f3_intel_charge_limit_keeps_previous_state(h):
    changed = {"shopmy:erin": {"links": links(3) + links(1, start=50, brand="BrandNew")}}
    before, r2, after = _baseline_then(h, "erin", changed, {"charge_limit_zero_for": "creator-footprint"})
    assert creator_rows(r2) == []
    assert after == before, "state advanced although the charge limit dropped the changed row"
    r3 = h.run(intel_inp("erin"), changed)
    assert len(creator_rows(r3)) == 1, "change lost after charge limit"


def test_f3_intel_abort_keeps_previous_state(h):
    changed = {"shopmy:finn": {"links": links(3) + links(1, start=50, brand="BrandNew")}}
    before, r2, after = _baseline_then(h, "finn", changed, {"abort_after_pushes": 1})
    assert after == before, "state advanced on abort"


def test_f3_intel_source_error_does_not_overwrite_state(h):
    failed = {"shopmy:gina": {"status": "error"}}
    before, r2, after = _baseline_then(h, "gina", failed, {})
    assert after == before, "partial/failed source snapshot overwrote the previous state"
    recovered = {"shopmy:gina": {"links": links(3)}}
    r3 = h.run(intel_inp("gina"), recovered)
    rows = creator_rows(r3)
    assert rows == [], f"recovered unchanged creator reported as changed: {[r.get('changes') for r in rows]}"


def test_f3_intel_deadline_stop_reports_state_not_committed(h):
    fx1 = {"shopmy:hank": {"links": links(3)}}
    h.run(intel_inp("hank"), fx1)
    before = h.state(INTEL_STORE)
    changed = {"shopmy:hank": {"links": links(3) + links(1, start=50)}}
    r2 = h.run(intel_inp("hank"), changed, {"deadline_passed": True})
    assert h.state(INTEL_STORE) == before
    assert any("state" in (s.get("note") or "").lower() for s in status_rows(r2)), \
        f"no free status row says the monitor state was not updated: {status_rows(r2)}"


def _bd(creators_shopmy, creators_ltk=None):
    return {"brand_discovery": {"shopmy": creators_shopmy, "ltk": creators_ltk if creators_ltk is not None else []}}


BD_INP = {"brands": ["Glossier"], "platforms": ["shopmy", "ltk"], "onlyNew": True, "monitorKey": "default",
          "includeProfileDetails": False, "maxCreatorsPerBrand": 0}


def test_f3_brand_discovery_push_failure_keeps_previous_state(h):
    h.run(BD_INP, _bd([{"id": "a"}]))
    before = h.state(BD_STORE)
    r2 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}]), {"fail_push_creator_rows": True})
    assert creator_rows(r2) == []
    after = h.state(BD_STORE)
    assert after == before, f"state advanced although new creator b was never delivered: {after}"
    r3 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}]))
    assert [r["creatorId"] for r in creator_rows(r3)] == ["b"], "new creator b lost after push failure"


def test_f3_brand_discovery_charge_limit_reports_state(h):
    h.run(BD_INP, _bd([{"id": "a"}]))
    r2 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}]), {"charge_limit_zero_for": "creator"})
    assert creator_rows(r2) == []
    st = h.state(BD_STORE) or {}
    assert not any(k.endswith(":b") for k in st), "undelivered creator b recorded as seen"
    r3 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}]))
    assert [r["creatorId"] for r in creator_rows(r3)] == ["b"]


def test_f3_brand_discovery_source_error_reports_state_kept(h):
    h.run(BD_INP, _bd([{"id": "a"}]))
    r2 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}], "error"))
    # LTK failed: the run is partial. Whatever is delivered, the status must say whether state was committed.
    assert r2["code"] == 0
    r3 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}], [{"id": "z"}]))
    ids = sorted(r["creatorId"] for r in creator_rows(r3))
    assert "z" in ids, f"LTK creator z lost: {ids}"


# ---------------------------------------------------------------- extra coverage added with the fix
def _kept_status(res):
    return [s for s in status_rows(res) if s.get("status") == "monitor_state_not_updated" and s.get("charged") is False]


def test_f1_legacy_truncated_state_does_not_report_false_new_links(h):
    # State written by 0.1.12 kept only the first 100 of 150 links and had no linksComplete marker.
    fx = {"shopmy:ivy": {"name": "Ivy", "links": links(150)}}
    r1 = h.run(intel_inp("ivy"), fx)
    assert len(creator_rows(r1)) == 1, r1["stderr"]
    st = h.state(INTEL_STORE)
    key = next(iter(st))
    full = sorted(st[key]["links"])
    assert len(full) == 150, f"state stored {len(full)} links, expected the full 150"
    st[key]["links"] = full[:100]
    st[key].pop("linksComplete", None)
    path = h.dir / "key_value_stores" / INTEL_STORE / "default"
    if not path.exists():
        path = h.dir / "key_value_stores" / INTEL_STORE / "default.json"
    path.write_text(__import__("json").dumps(st))
    r2 = h.run(intel_inp("ivy"), fx)
    rows = creator_rows(r2)
    added = [a for r in rows for a in ((r.get("changes") or {}).get("addedLinks") or [])]
    assert rows == [], f"legacy truncated state re-emitted creator with {len(added)} false new links"
    after = h.state(INTEL_STORE)
    assert len(after[key]["links"]) == 150 and after[key].get("linksComplete") is True


def test_f3_partial_runs_emit_free_state_kept_status(h):
    changed_d = {"shopmy:dan": {"links": links(3) + links(1, start=50, brand="BrandNew")}}
    _, r2, _ = _baseline_then(h, "dan", changed_d, {"fail_push_creator_rows": True})
    assert _kept_status(r2), f"intel push failure wrote no free monitor_state_not_updated row: {status_rows(r2)}"

    changed_e = {"shopmy:erin": {"links": links(3) + links(1, start=50, brand="BrandNew")}}
    _, r2, _ = _baseline_then(h, "erin", changed_e, {"charge_limit_zero_for": "creator-footprint"})
    assert _kept_status(r2), f"intel charge limit wrote no free monitor_state_not_updated row: {status_rows(r2)}"

    failed = {"shopmy:gina": {"status": "error"}}
    _, r2, _ = _baseline_then(h, "gina", failed, {})
    assert _kept_status(r2), f"intel source error wrote no free monitor_state_not_updated row: {status_rows(r2)}"

    h.run(BD_INP, _bd([{"id": "a"}]))
    r2 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}]), {"fail_push_creator_rows": True})
    assert _kept_status(r2), f"brand_discovery push failure wrote no free monitor_state_not_updated row: {status_rows(r2)}"

    r2 = h.run(BD_INP, _bd([{"id": "a"}, {"id": "b"}], "error"))
    assert _kept_status(r2), f"brand_discovery source error wrote no free monitor_state_not_updated row: {status_rows(r2)}"
    assert h.state(BD_STORE) and not any(k.endswith(":b") for k in h.state(BD_STORE))
