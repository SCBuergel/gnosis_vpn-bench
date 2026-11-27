"""Offline chart layout, style and PNG rendering checks."""

import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET

import pytest
from sample_result import sample_result

from gvpn_bench.results.charts import (
    FILE_THEME,
    NOT_MEASURED,
    OVERVIEW_HEAT,
    RUNG_GAP,
    PngChart,
    _heat_top,
    key_ink,
    nice_scale,
    overview_chart,
    rasterize,
    time_chart,
    total_series,
)
from gvpn_bench.results.collection import Collection, Recording
from gvpn_bench.results.report_model import Chart, build

NS = {"s": "http://www.w3.org/2000/svg"}


def lines(count):
    return [(f"client{i + 1}", [0, 1, 2, 3], [i + 1, None, i + 2, i + 3]) for i in range(count)]


@pytest.mark.parametrize("peak", [0.001, 1, 23.26, 40, 55.173, 59.999, 60, 1820])
def test_scale_ends_at_first_major_tick_strictly_above_peak(peak):
    top, step = nice_scale(peak)
    assert top - step <= peak < top
    assert top / step == pytest.approx(round(top / step))


def test_experiment_peak_needs_sixty_not_eighty():
    assert nice_scale(55.173) == (60, 20)


def test_overview_scale_includes_error_bar_maximum():
    recordings = []
    for index, value in enumerate((30, 55.173)):
        result = sample_result()
        result["concurrent"]["rungs"][0]["total_mbps"] = value
        recordings.append(Recording(str(index), result))
    root = ET.fromstring(overview_chart(Collection("t", recordings).series()))
    # One client alone at 30 and at 55.173 Mbit/s: the column is their mean, and the scale covers it.
    key = [node.text for node in root.findall("s:text[@class='key']", NS)]
    assert key[:9] == ["Mbit/s: 0", ">0", "6", "12", "18", "24", "30", "36", "≥42"]
    assert key[9:] == ["no sample", "rung not measured"]
    blocks = root.findall("s:rect[@class='scale']", NS)
    assert len(blocks) == len(key) and len({block.attrib["fill"] for block in blocks}) == len(key)
    assert (_heat_top(9.6), _heat_top(55.173), _heat_top(0)) == (12, 64, 8)


def test_large_ladder_styles_match_legend_and_have_unique_pairs():
    root = ET.fromstring(time_chart("Throughput", "Mbit/s", lines(12), FILE_THEME))
    paths = root.findall("s:path[@class='series-line']", NS)
    legend = root.findall("s:g[@class='legend-entry']", NS)
    pairs = []
    for path, entry in zip(paths, legend, strict=True):
        sample, marker, *_ = list(entry)
        assert path.attrib["stroke"] == sample.attrib["stroke"]
        assert path.attrib["stroke-dasharray"] == sample.attrib["stroke-dasharray"]
        shape = (marker.tag, len(marker.attrib.get("points", "").split()), "l" in marker.attrib.get("d", ""))
        pairs.append((sample.attrib["stroke-dasharray"], shape))
        assert path.attrib["d"].count("M") == 2  # missing values break lines
    assert len(paths) == len(legend) == 12
    assert len(set(pairs)) == 12
    # Shape and dash selection repeats only after twelve clients, independent of colour.
    shapes = [list(entry)[1].tag for entry in legend]
    assert len(set(shapes)) >= 4
    assert len({path.attrib["stroke-dasharray"] for path in paths}) == 4


def test_five_clients_keep_solid_lines():
    root = ET.fromstring(time_chart("Ping", "ms", lines(5), FILE_THEME))
    assert all(not path.attrib["stroke-dasharray"] for path in root.findall("s:path[@class='series-line']", NS))


def test_legend_wraps_inside_image_and_above_plot():
    root = ET.fromstring(time_chart("Ping", "ms", lines(12), FILE_THEME))
    labels = root.findall("s:g/s:text", NS)
    ys = {float(label.attrib["y"]) for label in labels}
    assert len(ys) >= 3
    for label in labels:
        assert float(label.attrib["x"]) + len(label.text) * 26 * 0.7 <= 868
    plot_top = min(
        float(path.attrib["d"].split(",")[1].split()[0])
        for path in root.findall("s:path", NS)
        if " H" in path.attrib.get("d", "")
    )
    assert max(ys) < plot_top
    assert root.attrib["font-size"] == "26"
    assert root.attrib["height"] == "550"


def test_long_legend_labels_wrap_without_changing_names():
    name = "A very long exit and package label " * 5
    root = ET.fromstring(time_chart("Ping", "ms", [(name, [0, 1], [1, 2])], FILE_THEME))
    labels = root.findall("s:g/s:text", NS)
    assert len(labels) > 1
    assert " ".join(label.text for label in labels) == name.strip()
    assert all(float(label.attrib["x"]) + len(label.text) * 26 * 0.7 <= 868 for label in labels)
    assert float(root.attrib["height"]) > max(float(label.attrib["y"]) for label in labels) + 160


def test_overview_of_eleven_series_fits_one_phone_screen_without_a_legend():
    recordings = []
    for index in range(11):
        result = sample_result()
        result["provenance"]["target"].update(exit_address=f"0x{index + 1:040x}", label=f"Exit {index + 1}")
        recordings.append(Recording(str(index), result))
    root = ET.fromstring(overview_chart(Collection("t", recordings).series()))
    _, _, width, height = map(float, root.attrib["viewBox"].split())
    # About one CSS pixel per unit on a phone: the whole chart is one screen tall.
    assert width == 340 and height <= 660
    titles = root.findall(".//s:text[@class='panel-title']", NS)
    assert {title.text for title in titles} == {f"Exit {index + 1}" for index in range(11)}
    assert len({title.attrib["x"] for title in titles}) == 3  # three panel columns
    assert not root.findall("s:g[@class='legend-entry']", NS)
    # White ground; every label on the data is solid black, regular weight and small.
    assert root.find("s:rect[@class='ground']", NS).attrib["fill"] == "#ffffff"
    assert not root.findall(".//s:clipPath", NS)
    assert len(root.findall(".//s:text[@class='value']", NS)) == 11  # each panel names its best rung's total
    for text in root.iter("{http://www.w3.org/2000/svg}text"):
        size = float(text.attrib.get("font-size", 0))
        assert 8 <= size <= 13
        assert "font-weight" not in text.attrib and "fill-opacity" not in text.attrib
        if text.attrib["class"] != "key":
            assert text.attrib["fill"] == "#000000"
        if text.attrib.get("text-anchor") == "start" and "x" in text.attrib:
            assert float(text.attrib["x"]) <= width


def two_client_result(second_rate, samples):
    result = sample_result()
    first, second = result["concurrent"]["rungs"]
    client = first["per_client"][0]
    second.update(status="measured", failure_status=None, total_mbps=30.0 + (second_rate or 0), overlap_s=90.0)
    second["per_client"] = [
        {**client, "client": "client1", "mbps": 30.0, "timeseries": {"t_s": [0.0, 1.0, 50.0], "mbps": samples}},
        {**client, "client": "client2", "mbps": second_rate, "timeseries": None},
    ]
    return result


def heat_cells(root):
    """(colour level, x, y) of every drawn cell run."""
    cells = []
    for path in root.findall(".//s:path[@class='heat']", NS):
        for move in path.attrib["d"].split("M")[1:]:
            x, y = move.split("h")[0].split(",")
            cells.append((int(path.attrib["data-level"]), float(x), float(y)))
    return cells


def test_rungs_are_equally_wide_and_each_client_is_a_share_of_its_rung():
    root = ET.fromstring(
        overview_chart(Collection("t", [Recording("a", two_client_result(10.0, [30.0, None, 0.0]))]).series())
    )
    one, two = root.findall("s:rect[@class='rung']", NS)
    rung_width = float(one.attrib["width"])
    assert float(two.attrib["width"]) == pytest.approx(rung_width, abs=0.02)
    assert float(two.attrib["x"]) - float(one.attrib["x"]) == pytest.approx(rung_width + RUNG_GAP, abs=0.02)
    pitch = rung_width / 2  # a client of the two-client rung is half as wide as the one of rung 1
    widths = {
        round(float(move.split("h")[1].split("v")[0]), 2)
        for path in root.findall(".//s:path[@class='heat']", NS)
        for move in path.attrib["d"].split("M")[1:]
    }
    assert widths == {round(rung_width, 2), round(pitch, 2)}
    in_two = [cell for cell in heat_cells(root) if cell[1] >= float(two.attrib["x"]) - 0.01]
    sampled = sorted(cell for cell in in_two if cell[1] < float(two.attrib["x"]) + pitch / 2)
    # The sampled client: a fast second, an unsampled second (no cell), then 0 Mbit/s at 50 s in the
    # zero colour. Time runs upwards, so the later cell is the higher one (smaller y).
    assert [level for level, _, _ in sorted(sampled, key=lambda cell: cell[2])] == [0, 8]
    # The client without samples shows its rung rate in one run along the whole column.
    assert len(in_two) - len(sampled) == 1
    assert {text.text for text in root.findall(".//s:text[@class='value']", NS)} == {"Σ 42.5", "Σ 40.0"}
    for path in root.findall(".//s:path[@class='heat']", NS):
        assert path.attrib["fill"] == OVERVIEW_HEAT[int(path.attrib["data-level"])]


@pytest.mark.parametrize(("exits", "rows"), [(5, 3), (9, 5), (10, 5)])
def test_up_to_ten_series_are_two_columns_on_one_phone_screen(exits, rows):
    recordings = []
    for index in range(exits):
        result = sample_result()
        result["provenance"]["target"].update(exit_address=f"0x{index + 1:040x}", label=f"Exit {index + 1}")
        recordings.append(Recording(str(index), result))
    root = ET.fromstring(overview_chart(Collection("t", recordings).series()))
    _, _, width, height = map(float, root.attrib["viewBox"].split())
    assert width == 340 and height <= 660
    titles = root.findall(".//s:text[@class='panel-title']", NS)
    assert len({title.attrib["x"] for title in titles}) == 2
    assert len({title.attrib["y"] for title in titles}) == rows


def test_every_label_on_the_data_has_a_half_transparent_white_plate():
    root = ET.fromstring(overview_chart(Collection("t", [Recording("a", sample_result())] * 2).series()))
    plates = root.findall(".//s:rect[@class='plate']", NS)
    labels = [t for t in root.findall(".//s:text", NS) if t.attrib["class"] != "key"]
    assert len(plates) == len(labels) > 0
    for plate in plates:
        assert plate.attrib["fill"] == "#ffffff" and plate.attrib["fill-opacity"] == "0.5"
    for label in labels:
        assert label.attrib["fill"] == "#000000" and "opacity" not in " ".join(label.attrib)


def test_page_layout_puts_four_panels_in_a_row_at_the_two_column_panel_size():
    recordings = []
    for index in range(9):
        result = sample_result()
        result["provenance"]["target"].update(exit_address=f"0x{index + 1:040x}", label=f"Exit {index + 1}")
        recordings.append(Recording(str(index), result))
    series = Collection("t", recordings).series()
    narrow = ET.fromstring(overview_chart(series))
    wide = ET.fromstring(overview_chart(series, 4))
    assert wide.attrib["class"] == "overview wide" and narrow.attrib["class"] == "overview"
    assert float(wide.attrib["viewBox"].split()[2]) == 680
    titles = wide.findall(".//s:text[@class='panel-title']", NS)
    assert len({title.attrib["x"] for title in titles}) == 4
    assert len({title.attrib["y"] for title in titles}) == 3

    def rung_width(root):
        return float(root.find("s:rect[@class='rung']", NS).attrib["width"])

    assert rung_width(wide) == pytest.approx(rung_width(narrow), rel=0.01)
    # Two series have nothing to spread over four columns.
    assert ET.fromstring(overview_chart(series[:2], 4)).attrib["class"] == "overview"


def test_first_rung_label_is_centred_on_its_own_column():
    result = sample_result()
    template = result["concurrent"]["rungs"][0]
    result["concurrent"]["rungs"] = [{**template, "rung": clients} for clients in range(1, 11)]
    recordings = []
    for index in range(3):
        copy = {**result, "provenance": {**result["provenance"], "target": dict(result["provenance"]["target"])}}
        copy["provenance"]["target"].update(exit_address=f"0x{index + 1:040x}", label=f"Exit {index + 1}")
        recordings.append(Recording(str(index), copy))
    root = ET.fromstring(overview_chart(Collection("t", recordings).series()))
    firsts = [r for r in root.findall("s:rect", NS) if r.attrib.get("data-clients") == "1"]
    seconds = [r for r in root.findall("s:rect", NS) if r.attrib.get("data-clients") == "2"]
    ones = [t for t in root.findall("s:text[@class='clients']", NS) if t.text == "1"]
    assert len(firsts) == len(seconds) == len(ones) == 3
    for block, neighbour, label in zip(firsts, seconds, ones, strict=True):
        centre = float(block.attrib["x"]) + float(block.attrib["width"]) / 2
        assert float(label.attrib["x"]) == pytest.approx(centre, abs=0.06)
        # The digit's ink (about a quarter em either side of its centre) ends before rung 2 begins.
        reach = float(label.attrib["font-size"]) * 0.25
        assert centre - reach >= 0 and centre + reach < float(neighbour.attrib["x"])


def test_key_labels_are_black_or_white_by_block():
    assert key_ink(OVERVIEW_HEAT[1]) == "#000000"  # palest class
    assert key_ink(OVERVIEW_HEAT[8]) == "#ffffff"  # navy
    assert key_ink(OVERVIEW_HEAT[NOT_MEASURED]) == "#000000"


def test_unmeasured_rung_and_missing_sample_have_their_own_colours():
    svg = overview_chart(Collection("t", [Recording("a", sample_result())]).series())
    root = ET.fromstring(svg)
    (unmeasured,) = root.findall("s:rect[@class='unmeasured']", NS)
    (measured,) = root.findall("s:rect[@class='rung']", NS)
    zero, lowest = OVERVIEW_HEAT[0], OVERVIEW_HEAT[1]
    # A rung nobody measured stays white like the ground; a missing sample is grey.
    assert unmeasured.attrib["fill"] == "#ffffff"
    assert len({unmeasured.attrib["fill"], measured.attrib["fill"], zero, lowest}) == 4
    assert "×" not in svg


def test_client_without_data_has_an_empty_column_not_zero():
    root = ET.fromstring(
        overview_chart(Collection("t", [Recording("a", two_client_result(None, [30.0, 30.0, 30.0]))]).series())
    )
    two = root.findall("s:rect[@class='rung']", NS)[1]
    assert "per client 30.0, n/a" in two.find("s:title", NS).text
    second_column = float(two.attrib["x"]) + float(two.attrib["width"]) / 2
    assert not [cell for cell in heat_cells(root) if cell[1] >= second_column - 0.01]


@pytest.mark.skipif(shutil.which("rsvg-convert") is None, reason="optional PNG renderer is not installed")
def test_high_resolution_png_dimensions():
    png = rasterize(PngChart(time_chart("Ping", "ms", lines(12), FILE_THEME)))
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", png[16:24]) == (2700, 1650)


def test_missing_renderer_is_a_clear_error(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(RuntimeError, match="requires rsvg-convert"):
        rasterize(PngChart("<svg/>"))


def test_total_aligns_timestamps_instead_of_array_positions():
    times, values = total_series(
        [
            ("a", [0, 1, 2, 3], [1, 2, None, 4]),
            ("b", [1, 2, 3, 4], [10, 20, 30, 40]),
        ]
    )
    assert times == [0, 1, 2, 3, 4]
    assert values == [None, 12, None, 34, None]


def test_total_keeps_measured_zero_and_missing_client_distinct():
    assert total_series([("a", [0, 1], [0, 2]), ("b", [0, 1], [0, 3])]) == ([0, 1], [0, 5])
    assert total_series([("a", [0, 1], [0, 2]), ("b", [], [])]) == ([0, 1], [None, None])
    assert total_series([]) == ([], [])
    assert total_series([("a", [0, 1], [2, 3])]) == ([0, 1], [2, 3])


def test_total_rejects_duplicate_or_mismatched_samples():
    with pytest.raises(ValueError, match="duplicate"):
        total_series([("a", [0, 0], [1, 2])])
    with pytest.raises(ValueError):
        total_series([("a", [0, 1], [1])])


def test_download_plot_has_independent_axes_and_matching_total_legend():
    data = [("a", [0, 1], [30, 40]), ("b", [0, 1], [50, 60])]
    root = ET.fromstring(time_chart("Download", "Mbit/s", data, FILE_THEME, total=True))
    total = root.find("s:path[@class='total-line']", NS)
    assert total is not None and total.attrib["data-axis"] == "right"
    assert root.findall("s:text[@class='time-tick']", NS)
    assert root.findall("s:text[@class='right-tick']", NS)[-1].text == "125"
    assert "80" in [node.text for node in root.findall("s:text[@text-anchor='end']", NS)]
    legend = root.findall("s:g[@class='legend-entry']", NS)[-1]
    assert "Total (right)" in "".join(legend.itertext())
    assert legend[0].attrib["stroke"] == total.attrib["stroke"]
    assert legend[0].attrib["stroke-dasharray"] == total.attrib["stroke-dasharray"]
    assert all(path.attrib["stroke-dasharray"] == "" for path in root.findall("s:path[@class='series-line']", NS))


def test_total_breaks_at_missing_samples_and_legend_stays_in_bounds():
    root = ET.fromstring(time_chart("Download", "Mbit/s", lines(12), FILE_THEME, total=True))
    assert root.find("s:path[@class='total-line']", NS).attrib["d"].count("M") == 2
    for label in root.findall("s:g/s:text", NS):
        assert float(label.attrib["x"]) + len(label.text) * 26 * 0.7 <= 790


def test_total_without_complete_samples_is_a_gap_not_zero():
    root = ET.fromstring(time_chart("Download", "Mbit/s", [("a", [0], [1]), ("b", [], [])], FILE_THEME, total=True))
    assert root.find("s:path[@class='total-line']", NS).attrib["d"] == ""
    assert "Total: no complete samples" in "".join(root.itertext())


def test_report_adds_total_only_to_download_charts_and_accounts_for_missing_client():
    result = sample_result()
    row = result["concurrent"]["rungs"][0]
    row["clients"].append("absent")
    collection = Collection("t", [Recording("r", result)])
    charts = [b for b in build(collection) if isinstance(b, Chart)]
    throughput = [b for b in charts if b.name.endswith("-mbps")]
    latency = [b for b in charts if b.name.endswith("-ping")]
    assert throughput and latency
    assert all('class="total-line"' in b.draw(FILE_THEME) for b in throughput)
    assert all('class="total-line"' not in b.draw(FILE_THEME) for b in latency)
    assert "Total: no complete samples" in throughput[0].draw(FILE_THEME)


def test_client_without_a_rate_stays_out_of_the_mean_over_repetitions():
    from gvpn_bench.results.charts import _client_columns

    recordings = [
        Recording("a", two_client_result(None, [30.0, 30.0, 30.0])),
        Recording("b", two_client_result(10.0, [30.0, 30.0, 30.0])),
    ]
    for recording in recordings:
        # Same total in both, so the recordings differ only in the second client's rate.
        recording.result["concurrent"]["rungs"][1]["total_mbps"] = 30.0 if recording.name == "a" else 40.0
    (series,) = Collection("t", recordings).series()
    first, second = _client_columns(series, 2, 9, 10.0)
    assert first[0] == pytest.approx(30.0)
    assert second[0] == pytest.approx(10.0)  # not (0 + 10) / 2
