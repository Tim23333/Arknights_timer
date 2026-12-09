"""Offline regressions for publishing and recovering preparation observations."""
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from backend.app.services import garrison_capture as capture
from backend.app.services.garrison_shop_history import ShopHistory


def inventory(seq=14):
    return dict(session="one", seat=2, round=9, phase=3, source="protocol_preparation",
                observedAt="2026-11-27T05:13:25.000Z", refreshSeq=seq, goodsType=0,
                hand=[dict(id=379, kind="equipment", templateId=32, slot=1)],
                board=[dict(id=114, kind="operator", templateId=220, area="board",
                            x=2, y=1, direction=0, equipmentTemplates=[310])])


def preparation(seq=14):
    return dict(stageId="stage", modeId="coop", round=9, phase=3, selfSeat=2, observedSeatCode=2,
                chessState={"hand": [], "sourceFrame": 73},
                shop=dict(refreshSeq=seq, goodsType=0, level=3, coin=4, freeRefreshRemaining=0, items=[]))


def test_live_inventory_keeps_observation_time_and_scope(monkeypatch):
    owner = capture.GarrisonCapture(Path("unused"))
    observation = inventory()
    monkeypatch.setattr(owner.protocol, "snapshot", lambda _: {"preparationInventory": observation})
    owner._forecast = Mock()
    owner._report = Mock()
    owner._set(0, "active", session="one", value=preparation())
    snapshot = owner.snapshot()
    assert snapshot["preparationInventory"] == observation
    assert snapshot["chessState"] == {"hand": [], "sourceFrame": 73}
    owner._set(0, "unavailable", reason="scene_pending")
    assert not owner.snapshot().get("preparationInventory")
    for session, changed in [("two", {}), ("one", {"round": 10}), ("one", {"selfSeat": 3}),
                             ("one", {"observedSeatCode": 1}), ("one", {"phase": 5})]:
        owner._set(0, "active", session=session, value={**preparation(), **changed})
        assert not owner.snapshot().get("preparationInventory")


def test_history_can_attach_an_independent_same_refresh_inventory_late():
    history = ShopHistory()
    sample = preparation()
    history.observe("one", sample)
    before = history.snapshot("one")
    observation = inventory()
    for changed in ({"refreshSeq": 13}, {"goodsType": 1}, {"seat": 1}):
        history.observe("one", {**sample, "preparationInventory": {**observation, **changed}})
        assert "preparationInventory" not in history.rows[0]
    history.observe("one", {**sample, "preparationInventory": observation})
    original_row, = history.rows
    observation["hand"].clear()
    observation["board"][0]["equipmentTemplates"].clear()
    assert "preparationInventory" not in before[0]
    assert original_row["hand"] == {"items": [], "sourceFrame": 73}
    assert original_row["preparationInventory"] == inventory()
    history.observe("one", {**sample, "preparationInventory": observation})
    assert history.rows == (original_row,)


def test_same_shelf_accepts_late_hand_equipment_without_pc_economy():
    history = ShopHistory()
    sample = preparation()
    sample.pop('chessState')
    history.observe('one', sample)
    baseline = history.snapshot('one')
    card = dict(id=9, chessId='chess_char_test', equipment=['chess_item_test'])
    late = {**sample, 'chessState': {'sourceFrame': 81, 'hand': [card]}}
    history.observe('one', {**late, 'shop': {**sample['shop'], 'items': [{'slotId':0,'chessId':'different'}]}})
    assert history.snapshot('one') == baseline
    history.observe('one', late)
    card['equipment'].clear()
    assert 'hand' not in baseline[0]
    assert history.rows[0]['hand']['sourceFrame'] == 81
    assert history.rows[0]['hand']['items'][0]['equipment'] == ['chess_item_test']


def test_late_inventory_rotates_pinned_segment_without_revising_other_rounds(tmp_path, monkeypatch):
    from backend.app.services import garrison_shop_archive
    from backend.app.services.garrison_report_store import ArchiveVersionChanged, GarrisonReportStore

    monkeypatch.setattr(garrison_shop_archive, "CHUNK_ROWS", 1)
    store = GarrisonReportStore(tmp_path)
    session = "2" * 32
    earlier = {**preparation(), "round": 8}
    store.shop_history.observe(session, earlier)
    store.shop_history.observe(session, preparation())
    report = {"captureSessionId": session, "players": {}, "rounds": {"9": {}}, "capture": {}}
    store.save(store.with_shop_history(report), finished=False, revision=1)
    first = store.read(session, include_shop=False)["shopHistoryRef"]["token"]
    observed = {**inventory(), "session": session}
    store.shop_history.observe(session, {**preparation(), "phase": 2,
                                        "preparationInventory": {**observed, "phase": 2}})
    assert all("preparationInventory" not in r for r in store.shop_history.rows)
    store.shop_history.observe(session, {**preparation(), "preparationInventory": observed})
    store.save(store.with_shop_history(report), finished=False, revision=2)
    latest = store.read(session, include_shop=False)["shopHistoryRef"]["token"]
    assert latest != first
    with pytest.raises(ArchiveVersionChanged):
        store.shop_page(session, 0, 10, None, first)
    rows = store.shop_page(session, 0, 10, None, latest)["rows"]
    assert "preparationInventory" not in rows[0]
    assert rows[1]["preparationInventory"] == observed


def test_seed_verified_late_keeps_independent_inventory_on_existing_refresh():
    previous = ShopHistory()
    previous.observe("old", preparation(13))
    previous.observe("old", preparation())
    archive = {"capture": {"stageId": "stage", "stageSeed": 12},
               "shopHistory": {"schema": 1, "rows": previous.snapshot("old")}}
    current = ShopHistory()
    current.observe("one", {**preparation(), "preparationInventory": inventory()})
    current.resume("one", archive, "stage", 12)
    assert [row["seq"] for row in current.rows] == [13, 14]
    assert current.rows[1]["kind"] == previous.rows[1]["kind"]
    assert current.rows[1]["preparationInventory"] == inventory()


@pytest.mark.parametrize("same_shelf", [True, False])
def test_restart_keeps_complementary_evidence_only_on_identical_refresh(same_shelf):
    old = ShopHistory()
    earlier = preparation()
    del earlier["chessState"]
    earlier["shop"]["coin"] = None
    old.observe("old", earlier)
    archive = {"captureSessionId": "old", "capture": {"stageId": "stage", "stageSeed": 12},
               "shopHistory": {"schema": 1, "rows": old.rows}}
    resumed = ShopHistory()
    later = preparation()
    later["chessState"] = {"sourceFrame": 91, "hand": [{"chessId": "A", "equipment": ["gear"]}]}
    later["preparationLineup"] = {"sourceFrame": 92, "items": []}
    later["preparationInventory"] = inventory()
    later["shop"].update(coin=0, refreshPrice=2, economySource="pc_scene", economyObservedAt="captured-at")
    if not same_shelf:
        later["shop"]["items"] = [{"slotId": 0, "chessId": "B"}]
    resumed.observe("one", later)
    resumed.resume("one", archive, "stage", 12, seat=2)
    merged, = resumed.snapshot("one")
    if same_shelf:
        assert merged["hand"] == {"sourceFrame": 91, "items": later["chessState"]["hand"]}
        assert merged["lineup"] == {"sourceFrame": 92, "items": []}
        assert merged["preparationInventory"] == inventory()
        assert (merged["coin"], merged["price"], merged["economyObservedAt"]) == (0, 2, "captured-at")
    else:
        assert "preparationInventory" not in merged
        assert "hand" not in merged and "lineup" not in merged and merged["coin"] is None
    assert "hand" not in old.rows[0]


def test_resume_rebinds_only_valid_inventory_and_leaves_archived_provenance_intact():
    old_history = ShopHistory()
    old_history.observe("old", {**preparation(), "preparationInventory": {**inventory(), "session": "old"}})
    original, = old_history.rows
    conflicting = {**original, "seq": 15}
    foreign = {**original, "seq": 16, "preparationInventory": {**original["preparationInventory"],
                                                               "session": "foreign", "refreshSeq": 16}}
    archive = {"captureSessionId": "old", "capture": {"stageId": "stage", "stageSeed": 12},
               "shopHistory": {"schema": 1, "rows": [original, conflicting, foreign]}}
    current = ShopHistory()
    current.resume("next", archive, "stage", 12)
    assert current.rows[0]["preparationInventory"] == {**inventory(), "session": "next", "sourceSession": "old"}
    assert original["preparationInventory"] == {**inventory(), "session": "old"}
    assert not any(row.get("preparationInventory") for row in current.rows[1:])
    second = {**archive, "captureSessionId": "next", "shopHistory": {"schema": 1, "rows": current.rows}}
    current.resume("again", second, "stage", 12)
    assert current.rows[0]["preparationInventory"] == {**inventory(), "session": "again", "sourceSession": "old"}


@pytest.mark.parametrize("identity_checks, warm_layout, expected_calls, persistent", [
    ([True, True], "new", ["initial", "new"], False),
    ([False], "new", ["initial"], False),
    ([True, False], "new", ["initial"], False),
    ([True], None, ["initial"], False),
    ([True], None, ["initial"], True),
])
def test_recovery_checks_process_and_new_opening_proof(monkeypatch, identity_checks, warm_layout, expected_calls,
                                                      persistent):
    owner = capture.GarrisonCapture(Path("unused"))
    memory = Mock(pid=42, process_instance=("boot", 1))
    memory.channel.return_value.rust_credentials.return_value = (1, "stub")
    discovery = Mock(memory=memory, opening_loading=False)
    discovery.locate.return_value = "initial"
    discovery.locate_opening.return_value = (warm_layout, False)
    monkeypatch.setattr(capture, "GarrisonMemory", Mock(return_value=memory))
    monkeypatch.setattr(capture, "BindingDiscovery", Mock(return_value=discovery))
    monkeypatch.setattr(owner, "_same_opening_process", Mock(side_effect=identity_checks))
    reader = Mock(return_value=True)
    monkeypatch.setattr(owner, "_read_samples", reader)
    if persistent:
        owner._scene_pending_since = capture.monotonic() - 10
    assert owner._capture(0, ("adb", "serial")) is not persistent
    assert [call.args[2] for call in reader.call_args_list] == expected_calls
    assert memory.close.call_count == 1


@pytest.mark.parametrize("missing", ["preview", "chess"])
def test_last_verified_shop_publishes_before_optional_branch_retry(monkeypatch, missing):
    owner = capture.GarrisonCapture(Path("unused"))
    base = dict(identity="scene", sceneId="scene", round=9, phase=3, selfSeat=2,
                observedSeatCode=2, stageId="stage", modeId="mode", lineup=[],
                previewUnits=None if missing == "preview" else {"items": []},
                chessState=None if missing == "chess" else {"hand": []})
    samples = [
        dict(base, shop=dict(refreshSeq=seq, goodsType=0, freeRefreshRemaining=0, coin=6))
        for seq in (13, 14)
    ]
    process = Mock(stdin=io.StringIO(), stdout=io.StringIO("\n".join(map(json.dumps, samples)) + "\n"))
    published = []
    monkeypatch.setattr(owner, "_set", lambda *_, value, **__: published.append(value["shop"]["refreshSeq"]))
    monkeypatch.setattr(owner, "_decorate", lambda value: None)
    times = iter((1., 1. + capture._REDISCOVERY_INTERVAL))
    monkeypatch.setattr(capture, "monotonic", lambda: next(times))
    assert owner._poll_process(0, process, ("boot", 1), True)
    assert published == [13, 14]
