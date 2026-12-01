"""Pure geometry checks for floating windows; no desktop or network needed."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from window_chrome import WindowChrome, clamp_bounds, initial_bounds, read_placement, scaled_size


def main():
    assert clamp_bounds((1450, 700, 400, 248), (0, 0, 1920, 1040), (360, 220)) == (1450, 700, 400, 248)
    assert clamp_bounds((1850, 1000, 400, 248), (0, 0, 1920, 1040), (360, 220)) == (1520, 792, 400, 248)
    assert clamp_bounds((-2500, -300, 400, 248), (-1920, 0, 0, 1040), (360, 220)) == (-1920, 0, 400, 248)
    assert clamp_bounds((1900, 1000, 1200, 900), (0, 0, 800, 600), (980, 720)) == (0, 0, 800, 600)
    assert scaled_size((400, 248), 96, 144) == (600, 372)
    assert scaled_size((600, 372), 144, 96) == (400, 248)
    assert initial_bounds((0, 0, 1920, 1040), 96) == (370, 130, 1180, 780)
    assert initial_bounds((0, 0, 1366, 728), 96) == (93, 16, 1180, 696)
    assert initial_bounds((0, 0, 1920, 1020), 144) == (75, 24, 1770, 972)
    assert initial_bounds((-720, -30, 0, 470), 144) == (-720, -30, 720, 500)
    with TemporaryDirectory(prefix='orca-window-profile-') as directory:
        path = Path(directory) / 'window-placement.json'
        assert read_placement(path) is None
        path.write_text('{invalid', encoding='utf-8')
        assert read_placement(path) is None
        chrome = WindowChrome(None, placement_path=path)
        chrome.installed = chrome._floating = True
        chrome._saved_main = {'bounds': (-1222, 50, 980, 700), 'dpi': 120, 'maximized': True, 'on_top': False}
        chrome.save_main_placement()
        assert read_placement(path) == {'bounds': [-1222, 50, 980, 700], 'dpi': 120, 'maximized': True}
    for work in [(0, 0, 1920, 1040), (-1920, -1200, 0, -160), (100, 50, 900, 650)]:
        for bounds in [(-5000, -5000, 400, 248), (5000, 5000, 400, 248), (100, 100, 20, 20), (50, 50, 5000, 5000)]:
            x, y, width, height = clamp_bounds(bounds, work, (360, 220))
            assert x >= work[0] and y >= work[1]
            assert x+width <= work[2] and y+height <= work[3]
    print("PASS: floating bounds fit work areas, negative monitors, minimum sizing, and DPI size conversion.")


if __name__ == "__main__":
    main()
