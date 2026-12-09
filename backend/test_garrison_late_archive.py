from pathlib import Path

import pytest

from backend.app.services.garrison_capture import GarrisonCapture
from backend.app.services.garrison_report_store import GarrisonReportStore


def test_emulator_snapshot_and_archive_agree_on_partial_and_zero_assists(tmp_path):
    store = GarrisonReportStore(tmp_path)
    capture = GarrisonCapture(Path("unused"), report_store=store)
    session = "e" * 32
    capture._session = session
    players = [dict(seat=i, name=str(i), hp=23, connectionCode=3 if i == 3 else 1) for i in range(1, 5)]

    def sample(number, phase, **evidence):
        capture._set(0, "active", session=session, value=dict(stageId="stage", modeId="coop",
                     stageSeed=12, selfSeat=1, round=number, phase=phase,
                     players=players, reportEvidence=evidence))

    def battle(seat):
        return dict(seat=seat, finished=True, total=30, killed=30, escaped=0, escapedIds=[])

    try:
        sample(3, 7)
        sample(4, 5, escapes=[dict(owner=1, instance=31, token=False, killer=2)])
        sample(4, 7)
        sample(6, 4, selfBattle=battle(1), selfBattles=[battle(2), battle(4)])
        sample(6, 7)
        live = capture.snapshot()["betaReport"]["rounds"]
        assert live[4]["assists_others"] == {2: 1}
        assert live[4]["assists_others_status"] == "observed"
        assert live[6]["assists_others"] == {1: 0, 2: 0, 4: 0}
        capture._set(0, "waiting", reason="scene_unbound")
        capture._archive_writer.flush()
        saved = store.read(session, strict=True)["rounds"]
        assert saved["4"]["assists_others"] == {"2": 1}
        assert saved["6"]["assists_others"] == {"1": 0, "2": 0, "4": 0}
    finally:
        capture.close()


@pytest.mark.parametrize("last_state", ["next_preparation", "old", "unbound"])
def test_late_boss_hits_reach_disk_without_another_memory_sample(tmp_path, last_state):
    store = GarrisonReportStore(tmp_path)
    capture = GarrisonCapture(Path("unused"), report_store=store)
    session = "1" * 32
    capture._session = session

    def sample(number, phase):
        capture._set(0, "active", session=session, value=dict(
            stageId="stage", modeId="coop", round=number, phase=phase, selfSeat=2,
            observedSeatCode=2, players=[], stageSeed=1,
        ))

    sample(14, 6)
    if last_state == "next_preparation":
        sample(15, 3)
    elif last_state == "old":
        capture._set(0, "unavailable", reason="scene_pending")
    else:
        capture._set(0, "waiting", reason="scene_unbound")

    hit = dict(player=2, damage=156)
    protocol = dict(session=session, capture={}, rounds={14: dict(boss_uplink_rows=[hit], boss_uplink={2:156})})
    capture._protocol_report_updated(session, protocol)
    capture._archive_writer.flush()
    report = store.read(session, strict=True)
    assert report["rounds"]["14"]["boss_uplink_rows"] == [hit]
    first_revision = report["archive"]["revision"]
    capture._protocol_report_updated(session, protocol)
    capture._protocol_report_updated("2" * 32, {**protocol, "session": "2" * 32})
    capture._archive_writer.flush()
    assert store.read(session, strict=True)["archive"]["revision"] == first_revision


def test_target_change_checkpoints_protocol_already_published_after_last_boss_sample(tmp_path, monkeypatch):
    store = GarrisonReportStore(tmp_path)
    capture = GarrisonCapture(Path("unused"), report_store=store)
    session = "a" * 32
    capture._session = session
    capture._target = ("adb", "old")
    capture._set(0, "active", session=session, value=dict(
        stageId="stage", modeId="coop", round=14, phase=6, selfSeat=2,
        observedSeatCode=2, players=[], stageSeed=1,
    ))
    hit = {"player": 2, "damage": 156}
    monkeypatch.setattr(capture.protocol, "snapshot", lambda _: {
        "session": session, "capture": {}, "rounds": {14: {"boss_uplink_rows": [hit], "boss_uplink": {2: 156}}},
    })
    capture.configure(None)
    capture._archive_writer.flush()
    assert store.read(session, strict=True)["rounds"]["14"]["boss_uplink_rows"] == [hit]
