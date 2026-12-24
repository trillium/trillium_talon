"""Headless tests for usage_feed_core (no Talon). Run: python3 test_usage_feed.py"""
import importlib.util, json, pathlib, sys, time

here = pathlib.Path(__file__).parent
spec = importlib.util.spec_from_file_location("core", here / "usage_feed_core.py")
core = importlib.util.module_from_spec(spec); spec.loader.exec_module(core)

NOW = 1_800_000_000.0
def iso(t): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
def report(five_left, seven_left, reset_in=3 * 86400 + 7200):
    return {"generatedAt": iso(NOW), "schemaVersion": 5, "providers": [{"provider": "claude", "windows": [
        {"id": "five_hour", "percentRemaining": five_left, "resetsAt": iso(NOW + 3600)},
        {"id": "seven_day", "percentRemaining": seven_left, "resetsAt": iso(NOW + reset_in)}]}]}
def hub(age_macbook=10, age_melanie=900):
    return {"macbook": {"source": "macbook", "receivedAt": iso(NOW - age_macbook), "report": report(60, 55)},
            "melanie": {"source": "melanie", "receivedAt": iso(NOW - age_melanie), "report": report(90, 40)}}

def make(fetch, clock=lambda: NOW):
    return core.Feed(lambda: "http://hub/fm_quota", lambda: "mini0,melanie", lambda: 300.0, fetch=fetch, clock=clock)

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)

# fresh
f = make(lambda url: hub()); check("refresh ok", f.refresh())
s = f.snapshot("macbook"); check("fresh macbook not stale", s and not s.stale and s.ok and 9 <= s.age <= 11)
# stale (melanie older than 5 min, still served)
m = f.snapshot("melanie"); check("stale melanie flagged but served", m and m.stale and m.report["providers"])
# missing source
check("missing source is None", f.snapshot("nobody") is None)
# hub down after a good read: last good kept, ok False
state = {"down": False}
def flaky(url):
    if state["down"]: raise OSError("connection refused")
    return hub()
f2 = make(flaky); f2.refresh(); state["down"] = True
check("refresh fails when hub down", f2.refresh() is False)
s2 = f2.snapshot("macbook"); check("last good kept while hub down", s2 is not None and s2.ok is False)
# hub down from the start
f3 = make(lambda url: (_ for _ in ()).throw(OSError("no route")))
check("hub down at start: no data, not ok", f3.refresh() is False and f3.snapshot("macbook") is None and not f3.ok)
# junk reply
f4 = make(lambda url: ["not", "an", "object"]); check("junk reply rejected", f4.refresh() is False)
# staleness follows the clock
t = {"now": NOW}
f5 = make(lambda url: hub(), clock=lambda: t["now"]); f5.refresh()
t["now"] = NOW + 301; check("ages into stale", f5.snapshot("macbook").stale)
# usage text matches the old poll_usage formula: "<7-day util>%  <N>c"
txt = core.usage_text(report(60, 55), now=NOW)       # 7-day util 45, 3d2h left = 74h /5 = 14c
check("usage text 45%  14c", txt == "45%  14c")
check("usage text no claude -> empty", core.usage_text({"providers": []}, now=NOW) == "")
check("usage text reset passed -> 0c", core.usage_text(report(60, 55, reset_in=-5), now=NOW) == "45%  0c")
# the core never shells out or reads credentials
src = (here / "usage_feed_core.py").read_text()
check("core has no subprocess/keychain/vendor host", not any(w in src for w in ("import subprocess", "from subprocess", "security find", "api.anthropic.com", "os.system")))

# real-hub shape: stale 'melanie' key plus a fresh key that says it was posted as melanie
def real_hub():
    return {"mini0": {"source": "mini0", "postedAs": "mini0", "receivedAt": iso(NOW - 30), "report": report(70, 60)},
            "melanie": {"source": "melanie", "receivedAt": iso(NOW - 12 * 86400), "report": report(97, 52)},
            "mbcurtin@gmail.com": {"source": "mbcurtin@gmail.com", "postedAs": "melanie", "receivedAt": iso(NOW - 60), "report": report(93, 98)}}
f6 = make(lambda url: real_hub()); f6.refresh()
mel = f6.snapshot("melanie")
check("melanie resolves to the fresh postedAs key", mel is not None and not mel.stale and mel.report["providers"][0]["windows"][1]["percentRemaining"] == 98)
check("mini0 read directly", f6.snapshot("mini0") and not f6.snapshot("mini0").stale)
check("old stale-only key still marks stale", make(lambda u: {"melanie": real_hub()["melanie"]}).__class__ is core.Feed and (lambda f: (f.refresh(), f.snapshot("melanie").stale)[1])(make(lambda u: {"melanie": real_hub()["melanie"]})))
check("source url encodes @ and dots", core.source_url("http://h/fm_quota/", "mbcurtin@gmail.com") == "http://h/fm_quota/mbcurtin%40gmail.com")
print("FAILED:", fails if fails else "none"); sys.exit(1 if fails else 0)
