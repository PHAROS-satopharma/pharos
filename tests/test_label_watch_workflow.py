"""The weekly label watch is one job per label source (label-watch.yml, 13 Nov 2026).

Until then the seventeen sources shared the weekly collection's 78 minutes, about 4.6 each: on 9 Nov DailyMed, CIMA
and the MHRA spent all of it on their product lists and read no label. These tests hold the workflow, the list of
sources and the database's back-up timer together.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from collectors.spc.run import MODULES

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
TEXT = (WORKFLOWS / "label-watch.yml").read_text(encoding="utf-8")
FLOW = yaml.safe_load(TEXT)
ON = FLOW.get("on") or FLOW.get(True)          # YAML 1.1 reads the key "on" as true
JOB = FLOW["jobs"]["watch"]


def _crons(name: str) -> list[str]:
    flow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    on = flow.get("on") or flow.get(True)
    return [c["cron"] for c in on.get("schedule") or []]


def test_every_label_source_has_its_own_job():
    lists = [json.loads(m) for m in re.findall(r"fromJSON\('(\[\"spc-[^']*\])'\)", TEXT)]
    assert len(lists) == 2                      # the matrix, and the check of a source asked for by hand
    for sources in lists:
        assert sources == sorted(MODULES)
    assert JOB["strategy"]["fail-fast"] is False


def test_each_job_has_hours_and_stops_before_github_kills_it():
    budget = int(JOB["env"]["PHAROS_TIME_BUDGET_MIN"])
    assert budget >= 300                        # DailyMed's 1,911 labels take about 80 minutes
    assert JOB["timeout-minutes"] - budget >= 10
    assert JOB["timeout-minutes"] <= 360        # GitHub's limit for one job
    step = next(s for s in JOB["steps"] if s.get("name") == "Label watch")
    assert "--schedule weekly --spc-source" in step["run"]


def test_the_label_watch_never_holds_the_collection_queue():
    assert FLOW["concurrency"] == {"group": "label-watch", "cancel-in-progress": False}


def test_monday_is_the_label_watch_not_the_collection():
    assert _crons("label-watch.yml") == ["23 3 * * 1"]
    assert "23 3 * * 1" not in _crons("collect.yml")


def test_the_back_up_timer_starts_the_label_watch():
    assert ON["repository_dispatch"]["types"] == ["label-watch"]
    sql = (ROOT / "supabase" / "migrations" / "0112_label_watch_kick.sql").read_text(encoding="utf-8")
    assert "case when p_schedule = 'weekly' then 'label-watch' else 'collect' end" in sql
    assert "revoke all on function ops_kick_collect(text) from public, anon, authenticated" in sql


def test_the_daily_run_has_the_browser_a_new_ingredients_label_watch_needs():
    # 12 Nov 2026: ivy leaf, added the day before, got its first label watch in the daily run, and the MHRA's
    # reader (Playwright) failed: "BrowserType.launch: Executable doesn't exist"
    flow = yaml.safe_load((WORKFLOWS / "collect.yml").read_text(encoding="utf-8"))
    which = next(s for s in flow["jobs"]["collect"]["steps"] if s.get("id") == "which")["run"]
    browser = next(line for line in which.splitlines() if "browser=true" in line)
    assert "daily" in browser.split(")")[0].split("in ", 1)[1].split("|")


def test_the_late_github_timer_does_not_read_every_regulator_a_second_time(monkeypatch):
    # every Monday from 30 Nov to 28 Dec 2026 the database's timer ran the watch at 04:13 UTC and GitHub's own came
    # 6 to 15 hours later and ran all of it again
    from collectors import run as run_mod
    from collectors.core.memstore import MemoryStore

    store = MemoryStore()
    store.load_seed()
    monkeypatch.setattr("collectors.core.memstore.MemoryStore", lambda: store)
    monkeypatch.setattr(store, "load_seed", lambda: None)
    started: list[str] = []
    real = store.create_run
    monkeypatch.setattr(store, "create_run", lambda *a, **k: started.append("run") or real(*a, **k))
    argv = ["--no-db", "--schedule", "weekly", "--spc-source", "spc-cbg"]

    def week(error, ok=True):
        rid = real("cron", None, "weekly")
        sid = store.start_source_run(rid, "spc-cbg")
        store.finish_source_run(sid, error=error)
        store.finish_run(rid, ok)

    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    week("no label read: 3 error(s); first: x")
    assert not store.label_watch_done("spc-cbg")            # a failed job is tried again by the late timer
    week("out of time: 40 label(s) left for the next run")
    assert not store.label_watch_done("spc-cbg")            # and so is one that left labels unread
    week("8 product(s) without label text: the regulator publishes none for them", ok=False)
    assert not store.label_watch_done("spc-cbg")
    week("8 product(s) without label text: the regulator publishes none for them")
    assert store.label_watch_done("spc-cbg") and not store.label_watch_done("spc-mhra")
    assert run_mod.main(argv) == 0 and started == []        # nothing left to do: no run is even opened
    # by hand, or from the database's timer, the watch always runs
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    run_mod.main(argv)
    assert started == ["run"]
