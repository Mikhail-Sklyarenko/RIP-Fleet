"""Fixed-coordinate lobby prep. No match search, no GO click, no ink-ratio search."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from modules.fleet_agent.lobby_coords import (
    CLIENT_SIZE,
    INFERNO,
    LOBBY_READY,
    MAPS,
    PLAY,
    WINGMAN,
    WINGMAN_MAP_READY,
    map_checked,
    prepare_lobby_at_coords,
    wingman_tab_selected,
)
from modules.fleet_agent.lobby_create import LobbyDesk
from modules.fleet_agent.service import AgentService
from modules.ui_nav.menu_labels import CS2_LOADING, CS2_MENU_READY, CS2_MENU_SHELL, CS2_UNKNOWN

_GO = (1125, 691)


def _point(name):
    return next((x, y) for item, x, y in MAPS if item == name)


def _map_points():
    return {(x, y) for _name, x, y in MAPS}


def _paint(box, color, ratio):
    image = Image.new("RGB", CLIENT_SIZE, (18, 20, 24))
    crop_w = box[2] - box[0]
    crop_h = box[3] - box[1]
    total = crop_w * crop_h
    need = int(total * ratio)
    placed = 0
    for y in range(box[1], box[3]):
        for x in range(box[0], box[2]):
            if placed >= need:
                return image
            image.putpixel((x, y), color)
            placed += 1
    return image


def _run(state, *, search=None, follow=True):
    clicks = []
    esc = []
    found = []

    def activate(_hwnd):
        if state.get("activate_ok", True) is not True:
            raise RuntimeError("activate failed")
        state["activated"] = True

    def click(_hwnd, x, y):
        clicks.append((x, y))
        if not follow:
            return
        if (x, y) == PLAY:
            state["play"] = True
        if (x, y) == WINGMAN:
            state["wingman"] = True
        for name, mx, my in MAPS:
            if (x, y) == (mx, my):
                state["maps"][name] = not state["maps"][name]

    def find_hwnd():
        found.append("hwnd")
        if state.get("hwnd_error"):
            raise RuntimeError("no window")
        return state.get("hwnd", 11)

    result = prepare_lobby_at_coords(
        process_alive=lambda: state.get("alive", True),
        find_hwnd=find_hwnd,
        client_size=lambda _hwnd: state.get("size", CLIENT_SIZE),
        activate=activate,
        focused=lambda _hwnd: state.get("focused", True) is True,
        capture=lambda _hwnd: state,
        click=click,
        press_escape=lambda _hwnd: esc.append("esc"),
        boot=lambda _image: state.get("boot", CS2_MENU_READY),
        play_open=lambda _image: state.get("play", False) is True,
        wingman_open=lambda _image: state.get("wingman", False),
        map_open=lambda _image, name: None if state.get("ambiguous") == name else state["maps"][name],
        party_open=lambda _image: state.get("party", False) is True,
        go_visible=lambda _image: state.get("go", False) is True or state.get("play", False) is True,
        search_active=search,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    return result, clicks, esc, found


def _ready(**extra):
    state = {
        "alive": True,
        "boot": CS2_MENU_READY,
        "play": False,
        "wingman": False,
        "maps": {name: False for name, _x, _y in MAPS},
        "party": False,
        "go": False,
    }
    state.update(extra)
    return state


def test_missing_process_does_not_click():
    result, clicks, esc, found = _run({"alive": False, "maps": {}})
    assert clicks == []
    assert esc == []
    assert found == []
    assert "процесс" in result["error"].lower()
    assert result["ready"] is False


def test_wrong_resolution_does_not_click():
    result, clicks, _esc, _found = _run(_ready(size=(1920, 1080)))
    assert clicks == []
    assert "1280" in result["error"]


def test_focus_failure_does_not_click():
    result, clicks, _esc, _found = _run(_ready(focused=False))
    assert clicks == []
    assert "фокусе" in result["error"]
    failed, failed_clicks, _esc, _found = _run(_ready(activate_ok=False))
    assert failed_clicks == []
    assert "фокусе" in failed["error"]


def test_unconfirmed_menu_does_not_click():
    result, clicks, esc, _found = _run(_ready(boot=CS2_UNKNOWN))
    assert clicks == []
    assert esc == []
    assert result["step"] == "UNKNOWN"
    assert "главное меню" in result["error"].lower()
    loading, loading_clicks, loading_esc, _found = _run(_ready(boot=CS2_LOADING))
    assert loading_clicks == []
    assert loading_esc == []
    assert "загружается" in loading["error"].lower()


def test_confirmed_menu_clicks_play_once():
    result, clicks, esc, _found = _run(_ready(wingman=True, maps={**{name: False for name, _x, _y in MAPS}, INFERNO: True}))
    assert clicks[0] == PLAY
    assert clicks.count(PLAY) == 1
    assert esc == []
    assert result["ready"] is False


def test_selected_wingman_is_not_clicked_again():
    state = _ready(wingman=True, maps={name: name == INFERNO for name, _x, _y in MAPS})
    _result, clicks, _esc, _found = _run(state)
    assert WINGMAN not in clicks
    assert PLAY in clicks


def test_unselected_wingman_is_clicked_once():
    state = _ready(wingman=False, maps={name: name == INFERNO for name, _x, _y in MAPS})
    result, clicks, _esc, _found = _run(state)
    assert clicks.count(WINGMAN) == 1
    assert result["step"] == WINGMAN_MAP_READY


def test_selected_inferno_is_not_clicked_again():
    state = _ready(wingman=True, maps={name: name == INFERNO for name, _x, _y in MAPS})
    _result, clicks, _esc, _found = _run(state)
    assert _point(INFERNO) not in clicks


def test_other_selected_map_is_cleared_and_inferno_is_chosen_once():
    maps = {name: name == "Debris" for name, _x, _y in MAPS}
    _result, clicks, _esc, _found = _run(_ready(wingman=True, maps=maps))
    assert clicks.count(_point("Debris")) == 1
    assert clicks.count(_point(INFERNO)) == 1
    assert _point("El Dorado") not in clicks
    assert _point("Poseidon") not in clicks


def test_ambiguous_checkbox_stops_without_map_clicks():
    state = _ready(wingman=True, ambiguous="Poseidon")
    result, clicks, _esc, _found = _run(state)
    assert result["ready"] is False
    assert "выделение карты" in result["error"].lower()
    assert all(point not in _map_points() for point in clicks)


def test_go_and_search_are_never_clicked():
    state = _ready(
        wingman=False,
        maps={name: name == "Nuke" for name, _x, _y in MAPS},
        party=True,
        go=True,
    )
    result, clicks, _esc, _found = _run(state)
    assert _GO not in clicks
    assert all(not (1022 <= x <= 1222 and 667 <= y <= 703) for x, y in clicks)
    assert result["step"] == LOBBY_READY
    blocked, blocked_clicks, _esc, _found = _run(_ready(), search=lambda _image: True)
    assert blocked_clicks == []
    assert "ищет матч" in blocked["error"]


def test_unconfirmed_party_is_not_lobby_ready():
    state = _ready(wingman=True, maps={name: name == INFERNO for name, _x, _y in MAPS}, party=False, go=True)
    result, _clicks, _esc, _found = _run(state)
    assert result["ready"] is False
    assert result["step"] == WINGMAN_MAP_READY
    assert "панель партии" in result["error"]
    ready, _clicks, _esc, _found = _run(_ready(
        wingman=True, maps={name: name == INFERNO for name, _x, _y in MAPS}, party=True, go=True,
    ))
    assert ready["step"] == LOBBY_READY
    assert ready["ready"] is True
    assert ready["error"] == ""


def test_play_section_timeout_does_not_repeat_the_click():
    result, clicks, _esc, _found = _run(_ready(), follow=False)
    assert clicks == [PLAY]
    assert "не открылся" in result["error"]


def test_shell_escape_is_limited_and_loading_sends_none():
    boots = iter([CS2_MENU_SHELL, CS2_MENU_READY])
    state = _ready()
    state["boot_iter"] = boots

    def boot(_image):
        return next(state["boot_iter"])

    clicks = []
    esc = []
    prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: state,
        click=lambda _hwnd, x, y: clicks.append((x, y)) or state.__setitem__("play", True) or state.__setitem__("wingman", True) or state["maps"].__setitem__(INFERNO, True),
        press_escape=lambda _hwnd: esc.append("esc"),
        boot=boot,
        play_open=lambda _image: state.get("play") is True,
        wingman_open=lambda _image: True,
        map_open=lambda _image, name: name == INFERNO,
        party_open=lambda _image: False,
        go_visible=lambda _image: False,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert esc == ["esc"]
    assert clicks[0] == PLAY
    loading_boots = iter([CS2_MENU_SHELL, CS2_LOADING])
    esc2 = []
    clicks2 = []
    prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: state,
        click=lambda *_args: clicks2.append(_args),
        press_escape=lambda _hwnd: esc2.append("esc"),
        boot=lambda _image: next(loading_boots),
        play_open=lambda _image: False,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert esc2 == ["esc"]
    assert clicks2 == []


def test_reported_ratios_fall_inside_the_selected_band():
    """0.728 and 0.458 must be selected. A cutoff sitting on those values is too tight."""
    from modules.fleet_agent.lobby_coords import (
        AMBIGUOUS, SELECTED, UNSELECTED, WINGMAN_TAB, check_box, classify_ratio,
        map_check_ratio, wingman_tab_ratio, _BLUE_CLEAR, _BLUE_SELECTED,
        _WHITE_CLEAR, _WHITE_SELECTED,
    )

    assert _BLUE_SELECTED <= 0.45
    assert _BLUE_CLEAR <= 0.10
    assert _WHITE_SELECTED <= 0.25
    assert _WHITE_CLEAR <= 0.08

    tab = _paint(WINGMAN_TAB, (40, 90, 150), 0.728)
    tab_ratio = wingman_tab_ratio(tab)
    assert tab_ratio >= 0.70
    assert classify_ratio(tab_ratio, _BLUE_SELECTED, _BLUE_CLEAR) == SELECTED
    assert wingman_tab_selected(tab) is True

    between = _paint(WINGMAN_TAB, (40, 90, 150), 0.30)
    between_ratio = wingman_tab_ratio(between)
    assert _BLUE_CLEAR < between_ratio < _BLUE_SELECTED
    assert wingman_tab_selected(between) is None
    assert classify_ratio(between_ratio, _BLUE_SELECTED, _BLUE_CLEAR) == AMBIGUOUS

    idle = Image.new("RGB", CLIENT_SIZE, (18, 20, 24))
    assert wingman_tab_ratio(idle) == 0
    assert classify_ratio(wingman_tab_ratio(idle), _BLUE_SELECTED, _BLUE_CLEAR) == UNSELECTED
    assert wingman_tab_selected(idle) is False

    marked = _paint(check_box(*_point(INFERNO)), (236, 236, 236), 0.458)
    inferno_ratio = map_check_ratio(marked, INFERNO)
    assert inferno_ratio >= 0.40
    assert classify_ratio(inferno_ratio, _WHITE_SELECTED, _WHITE_CLEAR) == SELECTED
    assert map_checked(marked, INFERNO) is True

    muddy = _paint(check_box(*_point(INFERNO)), (236, 236, 236), 0.16)
    muddy_ratio = map_check_ratio(muddy, INFERNO)
    assert _WHITE_CLEAR < muddy_ratio < _WHITE_SELECTED
    assert map_checked(muddy, INFERNO) is None
    assert map_check_ratio(idle, INFERNO) == 0
    assert map_checked(idle, INFERNO) is False


def _fill(image, box, color, ratio):
    need = int((box[2] - box[0]) * (box[3] - box[1]) * ratio)
    placed = 0
    for y in range(box[1], box[3]):
        for x in range(box[0], box[2]):
            if placed >= need:
                return image
            image.putpixel((x, y), color)
            placed += 1
    return image


def _scene(*, wingman=0.0, checked=()):
    from modules.fleet_agent.lobby_coords import WINGMAN_TAB, check_box

    image = Image.new("RGB", CLIENT_SIZE, (12, 14, 18))
    if wingman:
        _fill(image, WINGMAN_TAB, (40, 90, 150), wingman)
    for name, x, y in MAPS:
        if name in checked:
            _fill(image, check_box(x, y), (236, 236, 236), 0.46)
    return image


def _run_pixels(image_holder, *, boot=CS2_MENU_READY, play=True):
    clicks = []

    def click(_hwnd, x, y):
        clicks.append((x, y))
        flags = {name: name in image_holder["checked"] for name, _x, _y in MAPS}
        wingman = image_holder["wingman"]
        if (x, y) == WINGMAN:
            wingman = 0.73
        for name, mx, my in MAPS:
            if (x, y) == (mx, my):
                flags[name] = not flags[name]
        image_holder["wingman"] = wingman
        image_holder["checked"] = {name for name, on in flags.items() if on}
        image_holder["image"] = _scene(wingman=wingman, checked=image_holder["checked"])

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: image_holder["image"],
        click=click,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: boot,
        play_open=lambda _image: play,
        party_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    return result, clicks


def test_pixel_reader_fixes_a_wrong_map_once():
    holder = {"wingman": 0.0, "checked": {"Debris"}, "image": _scene(checked={"Debris"})}
    result, clicks = _run_pixels(holder)
    assert clicks == [PLAY, WINGMAN, _point("Debris"), _point(INFERNO)]
    assert clicks.count(WINGMAN) == 1
    assert clicks.count(_point(INFERNO)) == 1
    assert result["step"] == WINGMAN_MAP_READY
    assert holder["checked"] == {INFERNO}


def test_pixel_reader_does_not_click_an_already_correct_selection():
    holder = {
        "wingman": 0.73,
        "checked": {INFERNO},
        "image": _scene(wingman=0.73, checked={INFERNO}),
    }
    first, first_clicks = _run_pixels(holder)
    assert first_clicks == [PLAY]
    assert WINGMAN not in first_clicks
    assert all(point not in _map_points() for point in first_clicks)
    assert first["step"] == WINGMAN_MAP_READY
    assert holder["checked"] == {INFERNO}
    second, second_clicks = _run_pixels(holder)
    assert second_clicks == [PLAY]
    assert holder["checked"] == {INFERNO}
    assert second["readings"][-1]["decision"] == "selected"


def test_ambiguous_wingman_ratio_is_recorded_and_not_clicked():
    from modules.fleet_agent.lobby_coords import WINGMAN_TAB, _BLUE_CLEAR, _BLUE_SELECTED

    image = _paint(WINGMAN_TAB, (40, 90, 150), 0.30)
    notes = []
    clicks = []
    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: image,
        click=lambda _hwnd, x, y: clicks.append((x, y)),
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: True,
        go_visible=lambda _image: True,
        record=notes.append,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks == [PLAY]
    assert result["step"] == "STOPPED"
    assert notes[-1]["decision"] == "ambiguous"
    assert notes[-1]["value"] is not None
    assert _BLUE_CLEAR < notes[-1]["value"] < _BLUE_SELECTED
    assert "Напарники" in notes[-1]["reason"]
    assert notes[-1]["step"] == "STOPPED"


def test_unknown_screen_records_the_stop_and_does_not_click():
    notes = []
    result, clicks, _esc, _found = _run(_ready(boot=CS2_UNKNOWN))
    assert clicks == []
    assert result["step"] == "UNKNOWN"
    direct = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: Image.new("RGB", CLIENT_SIZE, (8, 8, 8)),
        click=lambda *_args: clicks.append(_args),
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_UNKNOWN,
        play_open=lambda _image: False,
        record=notes.append,
        sleep=lambda _delay: None,
        clock=lambda: 0.0,
    )
    assert direct["clicks"] == ()
    assert notes[0]["step"] == "UNKNOWN"
    assert notes[0]["decision"] == ""
    assert notes[0]["value"] is None
    assert "не подтверждено" in notes[0]["reason"]


def test_clicks_are_client_points_inside_1280x720():
    import inspect

    from modules.ui_nav.actions import click_client

    source = inspect.getsource(click_client)
    assert "ClientToScreen" in source
    _result, clicks, _esc, _found = _run(_ready())
    assert clicks[0] == (657, 21)
    assert all(0 <= x < 1280 and 0 <= y < 720 for x, y in clicks)
    assert _GO not in clicks


def test_real_main_menu_frame_is_unselected_and_stops_without_map_clicks():
    from pathlib import Path

    from modules.ui_nav.menu_labels import classify_cs2_boot_frame, play_page

    path = Path("data/artifacts/02b5685faae6/0001_wait_main_menu_1.png")
    if not path.exists():
        path = Path("data/artifacts/10a268b5aada/0001_wait_main_menu_1.png")
    if not path.exists():
        raise AssertionError("real 1280x720 main menu frame is not in this tree")
    frame = Image.open(path).convert("RGB")
    assert frame.size == CLIENT_SIZE
    assert classify_cs2_boot_frame(frame) == CS2_MENU_READY
    assert play_page(frame) is False
    assert wingman_tab_selected(frame) is False
    for name, _x, _y in MAPS:
        assert map_checked(frame, name) is False, name
    clicks = []
    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: frame.size,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: frame,
        click=lambda _hwnd, x, y: clicks.append((x, y)),
        press_escape=lambda _hwnd: None,
        boot=classify_cs2_boot_frame,
        play_open=play_page,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks == [PLAY]
    assert result["step"] == "STOPPED"
    assert "не открылся" in result["error"]
    assert result["readings"][-1]["step"] == "STOPPED"
    assert result["readings"][-1]["reason"]


def test_real_wingman_grid_reads_every_selected_map():
    import hashlib
    from pathlib import Path

    from modules.fleet_agent.lobby_coords import (
        AMBIGUOUS, SELECTED, check_box, classify_ratio, map_check_ratio, wingman_tab_ratio,
        _BLUE_CLEAR, _BLUE_SELECTED, _WHITE_CLEAR, _WHITE_SELECTED, _crop_ratio, _near_white,
    )
    from modules.ui_nav.menu_labels import classify_cs2_boot_frame, play_page, start_button_available

    path = Path("tests/fixtures/lobby_coords/wingman_grid_real.png")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == "7fc3221fee60d18815d69aab54c85b28b435ee0ad11cf28b9108b0406100579c"
    frame = Image.open(path).convert("RGB")
    assert frame.size == CLIENT_SIZE
    assert classify_cs2_boot_frame(frame) == CS2_MENU_READY
    assert play_page(frame) is False
    assert start_button_available(frame) is True
    assert classify_ratio(wingman_tab_ratio(frame), _BLUE_SELECTED, _BLUE_CLEAR) == SELECTED
    assert wingman_tab_selected(frame) is True

    old_vertigo = _crop_ratio(frame, check_box(886, 144), _near_white)
    assert _WHITE_CLEAR < old_vertigo < _WHITE_SELECTED
    assert classify_ratio(old_vertigo, _WHITE_SELECTED, _WHITE_CLEAR) == AMBIGUOUS

    for name, _x, _y in MAPS:
        ratio = map_check_ratio(frame, name)
        assert ratio >= _WHITE_SELECTED, (name, ratio)
        assert classify_ratio(ratio, _WHITE_SELECTED, _WHITE_CLEAR) == SELECTED, name
        assert map_checked(frame, name) is True, name

    clicks = []
    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: frame.size,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: frame,
        click=lambda _hwnd, x, y: clicks.append((x, y)),
        press_escape=lambda _hwnd: None,
        boot=classify_cs2_boot_frame,
        play_open=play_page,
        go_visible=start_button_available,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks == [PLAY] + [(x, y) for name, x, y in MAPS if name != INFERNO]
    assert WINGMAN not in clicks
    assert _point(INFERNO) not in clicks
    assert _GO not in clicks
    assert result["step"] == "STOPPED"
    assert result["error"] == "Выбрана не только Inferno."


def test_real_wingman_grid_reads_only_inferno_selected():
    import hashlib
    from pathlib import Path

    from modules.fleet_agent.lobby_coords import map_check_ratio, _WHITE_CLEAR, _WHITE_SELECTED

    path = Path("tests/fixtures/lobby_coords/wingman_grid_inferno_only_real.png")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == "516fb437513fb707f3facc308a8a548c9006e0024f6ebe3d0c5f9ae419631571"
    frame = Image.open(path).convert("RGB")
    assert frame.size == CLIENT_SIZE
    for name, _x, _y in MAPS:
        ratio = map_check_ratio(frame, name)
        checked = map_checked(frame, name)
        assert checked is (name == INFERNO), (name, ratio, checked)
        if name == INFERNO:
            assert ratio >= _WHITE_SELECTED
        else:
            assert ratio <= _WHITE_CLEAR
            assert checked is False
        assert checked is not None


def test_real_deathmatch_page_is_open_and_selects_wingman_once():
    import hashlib
    from pathlib import Path

    from modules.ui_nav.menu_labels import play_page, start_button_available

    path = Path("tests/fixtures/lobby_coords/play_page_deathmatch_real.png")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == "84e984cac65abcf42d7b32ede2114c0356e95a71d5a2d1190edbb531ea85f506"
    deathmatch = Image.open(path).convert("RGB")
    wingman = Image.open("tests/fixtures/lobby_coords/wingman_grid_real.png").convert("RGB")
    assert deathmatch.size == CLIENT_SIZE
    assert play_page(deathmatch) is False
    assert start_button_available(deathmatch) is True
    assert wingman_tab_selected(deathmatch) is False
    for name, _x, _y in MAPS:
        assert map_checked(deathmatch, name) is not True, name

    shown = {"frame": deathmatch}
    clicks = []

    def click(_hwnd, x, y):
        clicks.append((x, y))
        if (x, y) == WINGMAN:
            shown["frame"] = wingman

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: shown["frame"],
        click=click,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=play_page,
        go_visible=start_button_available,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks == [PLAY, WINGMAN] + [(x, y) for name, x, y in MAPS if name != INFERNO]
    assert clicks.count(WINGMAN) == 1
    assert _GO not in clicks
    assert "не открылся" not in result["error"]
    assert result["step"] == "STOPPED"
    assert result["error"] == "Выбрана не только Inferno."

    frozen = []
    stopped = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: deathmatch,
        click=lambda _hwnd, x, y: frozen.append((x, y)),
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        go_visible=start_button_available,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert frozen == [PLAY, WINGMAN]
    assert "не открылся" not in stopped["error"]
    assert "не подтвердилась" in stopped["error"]
    assert stopped["readings"][-1]["decision"] == "unselected"


def test_all_selected_maps_turn_off_except_inferno():
    maps = {name: True for name, _x, _y in MAPS}
    result, clicks, _esc, _found = _run(_ready(wingman=True, maps=maps))
    assert WINGMAN not in clicks
    for name, x, y in MAPS:
        if name == INFERNO:
            assert (x, y) not in clicks
        else:
            assert clicks.count((x, y)) == 1
    assert result["step"] == WINGMAN_MAP_READY
    assert maps[INFERNO] is True
    assert all(maps[name] is False for name, _x, _y in MAPS if name != INFERNO)


def test_all_clear_maps_enable_only_inferno():
    maps = {name: False for name, _x, _y in MAPS}
    result, clicks, _esc, _found = _run(_ready(wingman=True, maps=maps))
    assert WINGMAN not in clicks
    assert clicks.count(_point(INFERNO)) == 1
    assert [point for point in clicks if point in _map_points()] == [_point(INFERNO)]
    assert result["step"] == WINGMAN_MAP_READY
    assert maps == {name: name == INFERNO for name, _x, _y in MAPS}


def test_second_real_wingman_run_does_not_change_the_selection():
    frame = _scene(wingman=0.73, checked={INFERNO})
    runs = []
    for _repeat in range(2):
        clicks = []
        result = prepare_lobby_at_coords(
            process_alive=lambda: True,
            find_hwnd=lambda: 11,
            client_size=lambda _hwnd: CLIENT_SIZE,
            activate=lambda _hwnd: None,
            focused=lambda _hwnd: True,
            capture=lambda _hwnd: frame,
            click=lambda _hwnd, x, y: clicks.append((x, y)),
            press_escape=lambda _hwnd: None,
            boot=lambda _image: CS2_MENU_READY,
            play_open=lambda _image: False,
            go_visible=lambda _image: True,
            record=lambda _item: None,
            sleep=lambda _delay: None,
            clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
        )
        runs.append((result, clicks))
    for result, clicks in runs:
        assert clicks == [PLAY]
        assert result["step"] == WINGMAN_MAP_READY
        assert result["ready"] is False
        assert _GO not in clicks


def test_no_saved_wingman_inferno_frame_is_substituted():
    """The 1024×599 competitive fixture is not evidence for the Wingman row."""
    other_mode = Image.open("tests/fixtures/ai_pc/1280x720/main_menu_play.png")
    assert other_mode.size != CLIENT_SIZE
    from pathlib import Path

    candidates = list(Path("data/logs/fleet").glob("**/*.png")) if Path("data/logs/fleet").exists() else []
    wingman_frames = [
        path for path in candidates
        if "wingman" in path.name.lower() or "inferno" in path.name.lower()
    ]
    assert wingman_frames == []


def _switch_run(*, wingman_open, map_open, focused=None, go=True, save=None):
    clicks = []
    sleeps = []
    notes = []

    def click(_hwnd, x, y):
        clicks.append((x, y))

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=focused or (lambda _hwnd: True),
        capture=lambda _hwnd: object(),
        click=click,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        wingman_open=wingman_open,
        map_open=map_open,
        party_open=lambda _image: False,
        go_visible=lambda _image: go,
        save_frame=save,
        record=notes.append,
        sleep=sleeps.append,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    return result, clicks, sleeps, notes


def test_wingman_already_selected_does_not_enter_the_switch_wait():
    result, clicks, sleeps, _notes = _switch_run(
        wingman_open=lambda _image: True,
        map_open=lambda _image, name: name == INFERNO,
    )
    assert clicks == [PLAY]
    assert WINGMAN not in clicks
    assert all(point not in _map_points() for point in clicks)
    assert 0.2 not in sleeps
    assert result["step"] == WINGMAN_MAP_READY


def test_ambiguous_switch_frames_continue_when_the_tab_becomes_selected():
    seen = {"n": 0}

    def wingman_open(_image):
        if WINGMAN not in seen["clicks"]:
            return False
        seen["n"] += 1
        if seen["n"] <= 2:
            return None
        return True

    seen["clicks"] = []

    def click(_hwnd, x, y):
        seen["clicks"].append((x, y))

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: object(),
        click=click,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        wingman_open=wingman_open,
        map_open=lambda _image, name: name == INFERNO,
        party_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert seen["clicks"] == [PLAY, WINGMAN]
    assert seen["n"] >= 3
    assert result["step"] == WINGMAN_MAP_READY
    assert result["ready"] is False


def test_switch_clears_six_checked_maps_and_keeps_inferno():
    phase = {"clicked": False, "n": 0}
    flags = {name: True for name, _x, _y in MAPS}
    clicks = []

    def wingman_open(_image):
        if not phase["clicked"]:
            return False
        phase["n"] += 1
        if phase["n"] <= 2:
            return None
        return True

    def click(_hwnd, x, y):
        clicks.append((x, y))
        if (x, y) == WINGMAN:
            phase["clicked"] = True
        for name, mx, my in MAPS:
            if (x, y) == (mx, my):
                flags[name] = not flags[name]

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: object(),
        click=click,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        wingman_open=wingman_open,
        map_open=lambda _image, name: flags[name],
        party_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks.count(WINGMAN) == 1
    for name, x, y in MAPS:
        if name == INFERNO:
            assert (x, y) not in clicks
        else:
            assert clicks.count((x, y)) == 1
    assert flags[INFERNO] is True
    assert all(flags[name] is False for name, _x, _y in MAPS if name != INFERNO)
    assert result["step"] == WINGMAN_MAP_READY
    assert _GO not in clicks


def test_unconfirmed_switch_stops_once_after_three_seconds():
    from modules.fleet_agent.lobby_coords import WINGMAN_TAB

    dark = Image.new("RGB", CLIENT_SIZE, (12, 14, 18))
    partial = _paint(WINGMAN_TAB, (40, 90, 150), 0.225)
    shown = {"frame": dark}
    clicks = []
    saved = []
    notes = []
    sleeps = []

    def click(_hwnd, x, y):
        clicks.append((x, y))
        if (x, y) == WINGMAN:
            shown["frame"] = partial

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: shown["frame"],
        click=click,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        go_visible=lambda _image: True,
        save_frame=lambda image, step: saved.append((step, image)),
        record=notes.append,
        sleep=sleeps.append,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks == [PLAY, WINGMAN]
    assert result["step"] == "STOPPED"
    assert "не подтвердилась" in result["error"]
    assert notes[-1]["decision"] == "ambiguous"
    assert notes[-1]["value"] == 0.225
    assert saved[-1][0] == "STOPPED"
    assert saved[-1][1] is partial
    assert sleeps.count(0.2) >= 1
    assert _GO not in clicks


def test_lost_focus_during_the_switch_stops_without_another_click():
    clicks = []

    def focused(_hwnd):
        return WINGMAN not in clicks

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=focused,
        capture=lambda _hwnd: object(),
        click=lambda _hwnd, x, y: clicks.append((x, y)),
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        wingman_open=lambda _image: False if WINGMAN not in clicks else None,
        map_open=lambda _image, name: False,
        party_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert clicks == [PLAY, WINGMAN]
    assert result["step"] == "STOPPED"
    assert "фокусе" in result["error"]


def test_hover_frame_stays_ambiguous_and_selected_frame_continues():
    import hashlib
    import inspect
    from pathlib import Path

    from modules.fleet_agent.lobby_coords import NEUTRAL, classify_ratio, wingman_tab_ratio
    from modules.fleet_agent.lobby_coords import _BLUE_CLEAR, _BLUE_SELECTED
    from modules.ui_nav.actions import move_client

    path = Path("tests/fixtures/lobby_coords/wingman_hover_ambiguous_real.png")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == "99772bdf217ae074b8156b298e43e4b7ef487c7d7c0a046370cfb8a270ab5870"
    hover = Image.open(path).convert("RGB")
    selected = Image.open("tests/fixtures/lobby_coords/wingman_inferno_real.png").convert("RGB")
    dark = Image.new("RGB", CLIENT_SIZE, (12, 14, 18))
    ratio = wingman_tab_ratio(hover)
    assert hover.size == CLIENT_SIZE
    assert _BLUE_CLEAR < ratio < _BLUE_SELECTED
    assert classify_ratio(ratio, _BLUE_SELECTED, _BLUE_CLEAR) == "ambiguous"
    assert wingman_tab_selected(hover) is not True
    assert wingman_tab_selected(selected) is True
    source = inspect.getsource(move_client)
    assert "ClientToScreen" in source
    assert "SetCursorPos" in source
    assert "mouse_event" not in source

    trace = []
    phase = {"wing": False, "post": 0}

    def capture(_hwnd):
        if not phase["wing"]:
            return dark
        phase["post"] += 1
        if phase["post"] <= 2:
            return hover
        return _scene(wingman=0.73, checked={INFERNO})

    def click(_hwnd, x, y):
        trace.append(("click", x, y))
        if (x, y) == WINGMAN:
            phase["wing"] = True

    def move(_hwnd, x, y):
        trace.append(("move", x, y))

    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=capture,
        click=click,
        move=move,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    wingman_at = trace.index(("click", *WINGMAN))
    assert trace[wingman_at + 1] == ("move", *NEUTRAL)
    reads_before = trace[:wingman_at]
    assert ("move", *NEUTRAL) in reads_before
    assert all(tuple(point) not in _map_points() for kind, *point in trace if kind == "click")
    assert _GO not in [item[1:] for item in trace if item[0] == "click"]
    assert result["step"] == WINGMAN_MAP_READY
    assert result["ready"] is False

    stuck = []
    held = {"frame": dark}

    def stuck_click(_hwnd, x, y):
        stuck.append((x, y))
        if (x, y) == WINGMAN:
            held["frame"] = hover

    stopped = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: held["frame"],
        click=stuck_click,
        move=lambda *_args: None,
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert stuck == [PLAY, WINGMAN]
    assert stopped["step"] == "STOPPED"
    assert stopped["readings"][-1]["decision"] == "ambiguous"
    assert stopped["readings"][-1]["value"] == round(ratio, 4)
    assert "не подтвердилась" in stopped["error"]


def test_selected_tab_moves_the_pointer_without_a_wingman_click():
    from modules.fleet_agent.lobby_coords import NEUTRAL

    trace = []
    result = prepare_lobby_at_coords(
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        client_size=lambda _hwnd: CLIENT_SIZE,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=lambda _hwnd: object(),
        click=lambda _hwnd, x, y: trace.append(("click", x, y)),
        move=lambda _hwnd, x, y: trace.append(("move", x, y)),
        press_escape=lambda _hwnd: None,
        boot=lambda _image: CS2_MENU_READY,
        play_open=lambda _image: False,
        wingman_open=lambda _image: True,
        map_open=lambda _image, name: name == INFERNO,
        party_open=lambda _image: False,
        go_visible=lambda _image: True,
        record=lambda _item: None,
        sleep=lambda _delay: None,
        clock=lambda ticks={"n": 0.0}: ticks.__setitem__("n", ticks["n"] + 0.25) or ticks["n"],
    )
    assert ("click", *WINGMAN) not in trace
    assert ("move", *NEUTRAL) in trace
    assert all(item[1:] != _GO for item in trace if item[0] == "click")
    assert result["step"] == WINGMAN_MAP_READY


def test_ink_detector_is_not_used_for_coordinate_prep():
    def explode(*_args, **_kwargs):
        raise AssertionError("searching ink detector was used")

    with patch("modules.ui_nav.menu_labels.wingman_label_present", side_effect=explode):
        result, clicks, _esc, _found = _run(_ready(wingman=True, maps={name: name == INFERNO for name, _x, _y in MAPS}))
    assert clicks[0] == PLAY
    assert result["step"] == WINGMAN_MAP_READY


def test_agent_prepare_uses_the_coordinate_runner():
    agent = AgentService.__new__(AgentService)
    with (
        patch("modules.fleet_agent.lobby_coords.prepare_lobby_at_coords", return_value={
            "step": WINGMAN_MAP_READY, "error": "панель партии", "ready": False,
        }) as coords,
        patch.object(agent, "_create_lobby_now") as visual,
        patch.object(agent, "_start_steam_client") as steam,
        patch.object(agent, "_start_cs2_client") as cs2,
    ):
        result = agent._prepare_saved_lobby("saved_login", "op-new")
    coords.assert_called_once()
    visual.assert_not_called()
    steam.assert_not_called()
    cs2.assert_not_called()
    assert result["lobby_step"] == WINGMAN_MAP_READY
    assert "status" not in result


def test_new_lobby_press_starts_a_new_operation_and_clears_the_old_error():
    from panel.rip.computers_page import ComputersPage

    seen = []
    page = ComputersPage(None, None, None, None, on_lobby=lambda _agent, operation, _login: seen.append(operation))
    page._selected = "pc2"
    page._built = False
    page.directory = None
    page.result = SimpleNamespace(configure=lambda **_kwargs: None)
    page._card = lambda: SimpleNamespace(reachable=True, vault="ok")
    page._prepare_lobby("saved_login")
    page.show_lobby_result("pc2", {
        "login": "saved_login", "lobby_step": "STOPPED", "lobby_error": "старая ошибка",
    })
    assert page._lobby_overlay["pc2:saved_login"][0] != "Готовится"
    page._prepare_lobby("saved_login")
    assert len(seen) == 2
    assert seen[0] != seen[1]
    assert page._lobby_overlay["pc2:saved_login"][0] == "Готовится"

    desk = LobbyDesk()
    calls = []

    def runner(login, operation):
        calls.append(operation)
        return {"lobby_step": "STOPPED", "lobby_error": "один", "login": login}

    desk.accept({"operation_id": "same", "login": "saved_login"}, runner)
    for _ in range(30):
        if desk.unsent():
            break
        time.sleep(0.02)
    desk.accept({"operation_id": "same", "login": "saved_login"}, runner)
    desk.accept({"operation_id": "next", "login": "saved_login"}, runner)
    for _ in range(30):
        if calls.count("next") == 1:
            break
        time.sleep(0.02)
    assert calls == ["same", "next"]
