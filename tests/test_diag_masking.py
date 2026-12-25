from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cogs.admin import _mask_id, _mask_url


def test_mask_id_shows_only_first_and_last_four() -> None:
    assert _mask_id(356079648725008394) == "3560…8394"
    assert _mask_id(1495028436509655092) == "1495…5092"


def test_mask_id_short_ids_fully_hidden() -> None:
    assert _mask_id(123) == "***"
    assert _mask_id(0) == "***"


def test_mask_url_hides_host_keeps_scheme_and_path() -> None:
    assert _mask_url("https://strata.truenas.lan/v1") == "https://***.lan/v1"
    assert _mask_url("http://192.168.0.250:30081/v1") == "http://***.250/v1"
    assert _mask_url("http://localhost:11434") == "http://***:11434" or _mask_url("http://localhost:11434") == "http://***"
