from streamlit.testing.v1 import AppTest

from src.qa_analyst.ui.components import tables


def test_render_table_omits_height_when_none(monkeypatch):
    captured = {}

    def capture_dataframe(data, **kwargs):
        captured["data"] = data
        captured["kwargs"] = kwargs

    monkeypatch.setattr(tables.st, "dataframe", capture_dataframe)
    tables.render_table([{"Value": "synthetic"}], height=None)

    assert captured["kwargs"] == {"use_container_width": True, "hide_index": True}


def test_render_table_preserves_explicit_height(monkeypatch):
    captured = {}

    def capture_dataframe(data, **kwargs):
        captured["data"] = data
        captured["kwargs"] = kwargs

    monkeypatch.setattr(tables.st, "dataframe", capture_dataframe)
    tables.render_table([{"Value": "synthetic"}], height=240)

    assert captured["kwargs"] == {
        "use_container_width": True,
        "hide_index": True,
        "height": 240,
    }


def test_streamlit_apptest_renders_table_with_none_height():
    app = AppTest.from_string(
        "from src.qa_analyst.ui.components.tables import render_table\n"
        "render_table([{'Value': 'synthetic'}], height=None)"
    ).run()

    assert app.exception == []
    assert len(app.dataframe) == 1


def test_streamlit_apptest_renders_table_with_explicit_height():
    app = AppTest.from_string(
        "from src.qa_analyst.ui.components.tables import render_table\n"
        "render_table([{'Value': 'synthetic'}], height=240)"
    ).run()

    assert app.exception == []
    assert len(app.dataframe) == 1
