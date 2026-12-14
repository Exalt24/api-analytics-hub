from conftest import run_factory, write_csv

GOOD = [
    "web-tier,web-01;web-02;web-03,300,48,43200,net-recovery-web",
    "app-tier,app-01;app-02,300,48,43200,net-recovery-app",
    "db-tier,db-01;db-02,60,168,43200,net-recovery-db",
]


# ---- the stand-in's own rules ---------------------------------------------------

def test_stand_in_refuses_a_call_without_a_session(zvm):
    code, _, _ = zvm.raw("GET", "/v1/vpgs")
    assert code == 401


def test_stand_in_refuses_wrong_credentials(zvm):
    code, _, _ = zvm.raw("POST", "/v1/session/add", {"AuthenticationMethod": "1"}, {"Authorization": "Basic YWRtaW46bm9wZQ=="})
    assert code == 401


def test_commit_without_a_known_recovery_site_is_a_400_with_the_reason(zvm):
    h = {"x-zerto-session": zvm.session()}
    _, body, _ = zvm.raw("POST", "/v1/vpgsettings", {}, h)
    sid = __import__("json").loads(body)
    zvm.raw("PUT", f"/v1/vpgsettings/{sid}", {"Basic": {"Name": "x", "RpoInSeconds": 300, "JournalHistoryInHours": 24, "RecoverySiteIdentifier": "nope"}, "Vms": [{"VmIdentifier": "id-web-01"}]}, h)
    code, body, _ = zvm.raw("POST", f"/v1/vpgsettings/{sid}/commit", {}, h)
    assert code == 400 and b"not a known peer site" in body


def _commit(zvm, basic, vm_ids):
    import json
    h = {"x-zerto-session": zvm.session()}
    _, body, _ = zvm.raw("POST", "/v1/vpgsettings", {}, h)
    sid = json.loads(body)
    cfg = {"Basic": {"JournalHistoryInHours": 24, "RecoverySiteIdentifier": "site-peer", "RpoInSeconds": 300, **basic},
           "Vms": [{"VmIdentifier": v} for v in vm_ids]}
    zvm.raw("PUT", f"/v1/vpgsettings/{sid}", cfg, h)
    code, body, _ = zvm.raw("POST", f"/v1/vpgsettings/{sid}/commit", {}, h)
    return code, body.decode()


def test_commit_enforces_the_rpo_and_journal_ranges(zvm):
    assert _commit(zvm, {"Name": "a", "RpoInSeconds": 59}, ["id-web-01"])[0] == 400
    assert _commit(zvm, {"Name": "a", "RpoInSeconds": 86401}, ["id-web-01"])[0] == 400
    assert _commit(zvm, {"Name": "a", "JournalHistoryInHours": 0}, ["id-web-01"])[0] == 400
    assert _commit(zvm, {"Name": "a", "JournalHistoryInHours": 721}, ["id-web-01"])[0] == 400
    assert _commit(zvm, {"Name": "a", "RpoInSeconds": 60, "JournalHistoryInHours": 1}, ["id-web-01"])[0] == 200


def test_commit_refuses_a_second_group_with_the_same_name_or_machine(zvm):
    assert _commit(zvm, {"Name": "a"}, ["id-web-01"])[0] == 200
    code, text = _commit(zvm, {"Name": "a"}, ["id-web-02"])
    assert code == 400 and "already exists" in text
    code, text = _commit(zvm, {"Name": "b"}, ["id-web-01"])
    assert code == 400 and "already protected by VPG a" in text
    code, text = _commit(zvm, {"Name": "c"}, ["id-web-02", "id-web-02"])
    assert code == 400 and "twice" in text


def test_a_failed_failover_test_is_a_finding(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", GOOD[:1]))
    h = {"x-zerto-session": zvm.session()}
    vid = zvm.vpg_id("web-tier")
    zvm.raw("POST", f"/v1/vpgs/{vid}/FailoverTest", {}, h)
    zvm.raw("POST", f"/v1/vpgs/{vid}/FailoverTestStop", {"FailoverTestSuccess": False}, h)
    _, data, _ = run_factory(zvm, "Assess", out=tmp_path / "o")
    assert data["ByKind"]["FAILOVER-TEST-FAILED"] == 1


def test_stop_without_a_start_is_a_409(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", GOOD[:1]))
    vid = zvm.vpg_id("web-tier")
    code, _, _ = zvm.raw("POST", f"/v1/vpgs/{vid}/FailoverTestStop", {"FailoverTestSuccess": True}, {"x-zerto-session": zvm.session()})
    assert code == 409


# ---- the factory ------------------------------------------------------------------

def test_a_bad_password_stops_the_run_with_exit_3(zvm, tmp_path):
    code, data, _ = run_factory(zvm, "Plan", write_csv(tmp_path / "p.csv", GOOD), password="wrong")
    assert code == 3 and data is None


def test_plan_lists_creates_and_changes_nothing(zvm, tmp_path):
    code, data, _ = run_factory(zvm, "Plan", write_csv(tmp_path / "p.csv", GOOD))
    assert code == 0
    assert (data["Create"], data["Exists"], data["Conflicts"]) == (3, 0, 0)
    assert zvm.get("/v1/vpgs") == []


def test_plan_names_every_kind_of_conflict(zvm, tmp_path):
    rows = [
        "ok-tier,web-01;web-02,300,48,43200,n1",
        "ok-tier,web-03,300,48,43200,n1",             # duplicate name
        "ghost-tier,ghost-99,300,48,43200,n1",        # unknown machine
        "fast-tier,app-01,10,48,43200,n1",            # RPO out of range
        "thin-tier,app-02,300,0,43200,n1",            # journal out of range
        "overlap-tier,db-01;web-01,300,48,43200,n1",  # web-01 is claimed by an earlier row
    ]
    code, data, _ = run_factory(zvm, "Plan", write_csv(tmp_path / "p.csv", rows))
    assert code == 2
    by = {}
    for r in data["Rows"]:
        by.setdefault(r["Vpg"], []).append(r)
    text = {k: " | ".join(" ".join(x["Reasons"]) for x in v) for k, v in by.items()}
    assert "more than once" in text["ok-tier"]
    assert "ghost-99 is not in the inventory" in text["ghost-tier"]
    assert "rpoSeconds" in text["fast-tier"]
    assert "journalHours" in text["thin-tier"]
    assert "web-01 is also in row ok-tier" in text["overlap-tier"]
    assert data["Create"] == 0 and data["Conflicts"] == 6


def test_missing_csv_column_is_refused(zvm, tmp_path):
    p = tmp_path / "p.csv"
    p.write_text("vpg,vms\nweb,web-01\n", encoding="utf-8")
    code, _, err = run_factory(zvm, "Plan", p)
    assert code != 0 and "missing columns" in err


def test_apply_creates_the_clean_rows_leaves_conflicts_and_verifies_by_read_back(zvm, tmp_path):
    rows = GOOD + ["bad-tier,mail-01,5,48,43200,n1"]
    code, data, _ = run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", rows))
    assert code == 2
    assert (data["Created"], data["Verified"], data["Conflicts"], data["Failed"]) == (3, 3, 1, 0)
    live = {v["VpgName"]: v for v in zvm.get("/v1/vpgs")}
    assert sorted(live) == ["app-tier", "db-tier", "web-tier"]
    assert live["db-tier"]["ConfiguredRpoSeconds"] == 60 and live["web-tier"]["VmsCount"] == 3
    assert live["web-tier"]["FailoverNetwork"] == "net-recovery-web"


def test_a_group_the_manager_stores_differently_is_created_but_not_verified(zvm, tmp_path):
    rows = ["drift-tier,web-01,300,48,43200,n1", "web-tier,web-02,300,48,43200,n1"]
    code, data, _ = run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", rows))
    assert (data["Created"], data["Verified"]) == (2, 1)
    by = {r["Vpg"]: r for r in data["Rows"]}
    assert by["drift-tier"]["Verified"] is False and by["web-tier"]["Verified"] is True
    assert code == 2


def test_a_second_apply_changes_nothing(zvm, tmp_path):
    csv = write_csv(tmp_path / "p.csv", GOOD)
    run_factory(zvm, "Apply", csv)
    before = zvm.get("/v1/vpgs")
    code, data, _ = run_factory(zvm, "Apply", csv)
    assert code == 0 and (data["Created"], data["Exists"]) == (0, 3)
    assert [v["VpgIdentifier"] for v in zvm.get("/v1/vpgs")] == [v["VpgIdentifier"] for v in before]


def test_a_machine_already_protected_by_another_group_is_a_conflict(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "a.csv", GOOD[:1]))
    code, data, _ = run_factory(zvm, "Apply", write_csv(tmp_path / "b.csv", ["other,web-01;mail-01,300,48,43200,n1"]))
    assert code == 2 and data["Conflicts"] == 1 and data["Created"] == 0
    assert "web-01 is already protected by web-tier" in data["Rows"][0]["Why"]


def test_assess_reports_each_finding_kind(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", GOOD + ["short-tier,mail-01,300,12,43200,n1"]))
    zvm.lab("/lab/rpo", {"vpg": zvm.vpg_id("db-tier"), "seconds": 400})
    code, data, _ = run_factory(zvm, "Assess", out=tmp_path / "out")
    assert code == 2
    kinds = data["ByKind"]
    assert kinds["RPO-OVER-TARGET"] == 1
    assert kinds["NO-FAILOVER-TEST"] == 4
    assert kinds["JOURNAL-SHORT"] == 1
    assert kinds["UNPROTECTED-VM"] == 4          # app-03, file-01, dc-01, dc-02
    text = (tmp_path / "out" / "assessment.md").read_text(encoding="utf-8")
    assert "db-tier: actual 400 s against a target of 60 s" in text
    assert "short-tier: 12 hours of journal history, under 24" in text
    assert (tmp_path / "out" / "findings.csv").exists()


def test_failover_tests_clear_the_findings_and_age_brings_them_back(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", GOOD))
    code, data, _ = run_factory(zvm, "FailoverTest")
    assert code == 0 and data["Tested"] == 3
    _, after, _ = run_factory(zvm, "Assess", out=tmp_path / "o1")
    assert "NO-FAILOVER-TEST" not in after["ByKind"] and "FAILOVER-TEST-OLD" not in after["ByKind"]
    _, again, _ = run_factory(zvm, "FailoverTest")
    assert again["Tested"] == 0 and again["SkippedRecent"] == 3
    zvm.lab("/lab/age", {"vpg": zvm.vpg_id("app-tier"), "days": 45})
    _, old, _ = run_factory(zvm, "Assess", out=tmp_path / "o2")
    assert old["ByKind"]["FAILOVER-TEST-OLD"] == 1
    _, redo, _ = run_factory(zvm, "FailoverTest")
    assert redo["Tested"] == 1 and redo["SkippedRecent"] == 2


def test_a_group_with_a_test_already_running_is_reported_busy_not_failed(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", GOOD[:1]))
    zvm.raw("POST", f"/v1/vpgs/{zvm.vpg_id('web-tier')}/FailoverTest", {}, {"x-zerto-session": zvm.session()})
    code, data, _ = run_factory(zvm, "FailoverTest")
    assert code == 0 and data["Busy"] == 1 and data["Failed"] == 0


def test_as_built_names_every_group_machine_and_runbook_step(zvm, tmp_path):
    run_factory(zvm, "Apply", write_csv(tmp_path / "p.csv", GOOD))
    run_factory(zvm, "FailoverTest")
    code, data, _ = run_factory(zvm, "AsBuilt", out=tmp_path / "ab")
    assert code == 0 and data["Groups"] == 3
    text = (tmp_path / "ab" / "as-built.md").read_text(encoding="utf-8")
    for needle in ("| db-tier | db-01, db-02 | 60 | 168 | net-recovery-db |", "## Runbook: web-tier", "Protects app-01, app-02.",
                   "Target RPO 300 seconds, journal 48 hours, recovery network net-recovery-app.", "log in to the recovery network net-recovery-app, check each of app-01, app-02",
                   "Roll back: reverse-protect", "(passed)"):
        assert needle in text, needle


def test_a_hundred_and_twenty_groups_at_once(zvm_big, tmp_path):
    rows = [f"grp-{i:03d},vm-{3 * i + 1:04d};vm-{3 * i + 2:04d};vm-{3 * i + 3:04d},900,72,43200,net-{i % 4}" for i in range(120)]
    code, data, _ = run_factory(zvm_big, "Apply", write_csv(tmp_path / "p.csv", rows))
    assert code == 0 and (data["Created"], data["Verified"]) == (120, 120)
    assert len(zvm_big.get("/v1/vpgs")) == 120
    _, assessed, _ = run_factory(zvm_big, "Assess", out=tmp_path / "o")
    assert assessed["ByKind"]["NO-FAILOVER-TEST"] == 120 and assessed["ByKind"]["UNPROTECTED-VM"] == 40
