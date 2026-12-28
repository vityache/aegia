import json

import pytest

from aegia_plugin.core.executor_artifacts import materialize


def rendered(files, tmp_path):
    return materialize(json.dumps({"summary": "Учебный результат", "files": files}).encode(),
                       tmp_path / "result", tmp_path, None)


def test_result_materialization_does_not_replace_project_files(tmp_path):
    existing = tmp_path / "note.md"
    existing.write_text("owner notes")
    assert rendered([{"name": "note.md", "content": "new output"}], tmp_path)[1] == ["note.md"]
    assert (tmp_path / "result/note.md").read_text() == "new output"
    assert existing.read_text() == "owner notes"


@pytest.mark.parametrize("filename,content", [
    ("../escape.md", "text"),
    ("file.html", '<img src="https://example.test/secret">'),
    ("deck.pptx", "# Title\nText"),
])
def test_invalid_or_partial_output_is_never_published(tmp_path, filename, content):
    with pytest.raises(ValueError):
        rendered([{"name": "valid.md", "content": "text"}, {"name": filename, "content": content}], tmp_path)
    assert not (tmp_path / "result").exists()
