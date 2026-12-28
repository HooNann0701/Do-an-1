import itertools
import json

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import analyze
import dashboard

PAGES = ("overview_page", "platform_page", "effect_page", "resource_page")


def open_page(name):
    app = AppTest.from_string(f"import dashboard\ndashboard.{name}()", default_timeout=120).run()
    assert not app.exception
    return app


@pytest.fixture(scope="module")
def tables():
    return analyze.analyze()["tables"]


@pytest.mark.parametrize("name", PAGES)
def test_page_opens(name):
    app = open_page(name)
    assert app.title and app.dataframe


def test_overview_shows_the_analyzed_medians(tables):
    app = open_page("overview_page")
    expected = tables["summary"].query("metric == @analyze.TOTAL")["median_seconds"].tolist()
    assert app.dataframe[0].value["Trung vị (giây)"].tolist() == pytest.approx(expected)
    assert [metric.value for metric in app.metric] == ["240", "12 / 267", "199 giây", "367 giây"]


def test_platform_page_follows_every_filter(tables):
    app = open_page("platform_page")
    for cache, mode, metric in itertools.product((False, True), analyze.MODES, analyze.TEST_METRICS):
        app.button_group(key="platform_cache").set_value(cache)
        app.button_group(key="platform_mode").set_value(mode)
        app.button_group(key="platform_metric").set_value(metric)
        app.run()
        assert not app.exception
        expected = tables["platform_pairs"].query("cache == @cache and mode == @mode and metric == @metric")
        assert app.dataframe[0].value["Giảm (giây)"].tolist() == pytest.approx(expected["difference_seconds"].tolist())
        assert len(app.info) == (1 if metric == analyze.FORMULA and mode == "parallel" else 0)


def test_resource_page_opens_every_component():
    app = open_page("resource_page")
    for group in app.selectbox(key="resource_group").options:
        app.selectbox(key="resource_group").select(group).run()
        assert not app.exception


def text_encodings(node):
    if isinstance(node, dict):
        mark = node.get("mark")
        if mark == "text" or isinstance(mark, dict) and mark.get("type") == "text":
            yield node["encoding"]["text"]["field"]
        for value in node.values():
            yield from text_encodings(value)
    elif isinstance(node, list):
        for value in node:
            yield from text_encodings(value)


@pytest.mark.parametrize("name", PAGES)
def test_chart_numbers_use_the_shared_rounding(name):
    charts = open_page(name).get("vega_lite_chart")
    assert charts
    for chart in charts:
        fields = list(text_encodings(json.loads(chart.proto.spec)))
        assert fields and set(fields) == {"label"}


def test_labels_match_the_report_figures():
    labels = dashboard.with_text(pd.DataFrame({"value": [18.4495, 2447.45, 98.35]}), "value", 1)["label"]
    assert labels.tolist() == ["18,4", "2.447,5", "98,4"]
