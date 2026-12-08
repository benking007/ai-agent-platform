import json

from scripts import check_task_inventory as inv


def test_signature_ignores_interpreter_windows_and_placeholders():
    builtin = ["/opt/venv/bin/python3", "scripts/open_market_runtime.py", "rt-feed", "--kind", "a"]
    manifest = ["python", "scripts/open_market_runtime.py", "rt-feed", "--kind", "a"]
    assert inv.signature(builtin) == inv.signature(manifest) == "scripts.open_market_runtime rt-feed --kind a"

    windowed = ["python", "-m", "open_products.tail_worker", "cb-daily", "--start", "{start}",
                "--end", "{end}", "--code", "{code}"]
    assert inv.signature(windowed) == "open_products.tail_worker cb-daily"


def test_inline_python_argv_list_and_shell_words():
    code = ("import subprocess, sys; d = '2026-11-10'; "
            "sys.exit(subprocess.call([sys.executable, 'scripts/open_market_runtime.py', 'screen', '--date', d]))")
    assert inv.signature(["/usr/bin/python3", "-c", code]) == "scripts.open_market_runtime screen"

    module = ("import sys, subprocess; sys.exit(subprocess.call([sys.executable, '-m', "
              "'open_products.economy_runtime', '--kind', 'yield-curve', '--start', '2020-01-01', '--end', d]))")
    assert inv.signature(["python3", "-c", module]) == "open_products.economy_runtime --kind yield-curve"

    shell = "cd x && for t in a b; do python3 crawl/crawl_xtick.py --task $t --start-date $(date +%F) || true; done"
    assert inv.signature(["/bin/bash", "-lc", shell]) == "crawl.crawl_xtick --task"


def test_overlaps_separate_confirmed_gated_and_product():
    tasks = [
        inv._task("apscheduler_builtin", "rt", ["python3", "w.py", "feed"], "*/2 * * * *", products=[1]),
        inv._task("runtime_manifest", "m-rt", ["python", "w.py", "feed"], "every 60s", products=[1, 2]),
        inv._task("apscheduler_builtin", "basic", ["python3", "crawl/b.py"], "10 16 * * 0-4", products=[]),
        inv._task("ops_sync_definition", "event_basic@1", ["python3", "crawl/b.py"], "10 16 * * 0-4",
                  products=[]),
        inv._task("runtime_manifest", "solo", ["python", "other.py"], "every 60s", products=[3]),
    ]
    found = inv.overlaps(tasks)
    by_sig = {o["signature"]: o for o in found["collector"]}
    assert set(by_sig) == {"w feed", "crawl.b"}
    assert by_sig["w feed"]["gated_by_db_activation"] is False
    assert by_sig["crawl.b"]["gated_by_db_activation"] is True
    assert [o["product"] for o in found["product"]] == ["api-001"]


def test_manifest_and_crontab_loaders(tmp_path):
    manifest = tmp_path / "x-runtime.json"
    manifest.write_text(json.dumps({"service": "findata", "jobs": [{
        "id": "j1", "command": ["python", "-m", "open_products.text_catalog_worker", "news"],
        "interval_seconds": 60, "ttl_seconds": 600, "products": [160],
    }]}), encoding="utf-8")
    [task] = inv.load_manifests([manifest])
    assert task["signature"] == "open_products.text_catalog_worker news"
    assert task["products"] == [160]

    crontab = tmp_path / "crontab.txt"
    crontab.write_text(
        "# comment\nSHELL=/bin/bash\n"
        "0 20 * * 1-5 cd /srv && venv/bin/python3 scripts/daily_nav_sync.py --round noon >> logs/x.log 2>&1\n",
        encoding="utf-8",
    )
    [line] = inv.load_crontab(crontab)
    assert line["trigger"] == "0 20 * * 1-5"
    assert line["signature"] == "scripts.daily_nav_sync --round noon"


def test_systemd_loader_reads_timers_and_loops(tmp_path):
    (tmp_path / "loop.service").write_text(
        "[Service]\nExecStart=/srv/services/fin_data/.venv/bin/python3 -u -m sync.rt_snapshot loop "
        "--kind minute --interval 60\n",
        encoding="utf-8",
    )
    (tmp_path / "daily.service").write_text(
        "[Service]\nExecStart=/bin/bash /srv/services/fin_data/scripts/run_metals_daily.sh\n", encoding="utf-8",
    )
    (tmp_path / "daily.timer").write_text("[Timer]\nOnCalendar=Mon..Fri *-*-* 18:16:00\n", encoding="utf-8")
    tasks = {t["id"]: t for t in inv.load_systemd([tmp_path])}
    assert tasks["loop"]["trigger"] == "long-running"
    assert tasks["loop"]["signature"] == "sync.rt_snapshot loop --kind minute --interval 60"
    assert tasks["daily"]["trigger"] == "Mon..Fri *-*-* 18:16:00"
    assert tasks["daily"]["signature"] == "scripts.run_metals_daily"


def test_repository_inventory_covers_every_plane():
    report = inv.inventory()
    assert set(report["planes"]) >= {
        "apscheduler_builtin", "inprocess_hardcoded", "ops_sync_definition", "system_crontab",
        "systemd_unit",
    }
    assert "runtime_manifest" not in report["planes"]
    assert report["task_definitions"] == len(report["tasks"])
    assert all(t["signature"] for t in report["tasks"])


def test_disabled_builtin_takes_no_part_in_overlaps():
    builtin = {"plane": "apscheduler_builtin", "id": "rt_a", "trigger": "*/2", "signature": "x run",
               "enabled_default": False, "products": [29]}
    manifest = {"plane": "runtime_manifest", "id": "market-rt", "trigger": "every 60s", "signature": "x run",
                "enabled_default": True, "products": [29]}
    assert inv.overlaps([builtin, manifest]) == {"collector": [], "product": []}


def test_repository_schedules_every_collector_from_one_plane():
    report = inv.inventory()
    assert (report["collector_overlaps"], report["product_overlaps"]) == (0, 0)


def test_cls_realtime_builtin_belongs_to_the_existing_collector():
    from cron.task_decisions import disabled_builtin_reason

    assert disabled_builtin_reason("rt_cls_concept_feed") == "D1: scheduled by the independent collector"


def test_chain_snapshot_schedule_is_removed():
    from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
    from cron.task_decisions import REMOVED_SOURCES

    assert "text_chain_and_proposals" not in BUILTIN_CRON_TASKS
    assert "text_chain_and_proposals" not in SOURCE_COMMANDS
    assert "text_chain_and_proposals" in REMOVED_SOURCES
    assert "open_chain_snapshot" not in "".join(
        " ".join(cmd) for cmd in SOURCE_COMMANDS.values()
    )
