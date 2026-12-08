import os

from resources.daemon import docs_ui


def test_read_text_cached_rereads_only_on_change(tmp_path, monkeypatch):
  f = tmp_path / "a.html"
  f.write_text("one")
  docs_ui._file_cache.clear()
  assert docs_ui._read_text_cached(str(f)) == "one"
  opened = []
  real_open = open

  def spy(*a, **k):
    opened.append(a[0])
    return real_open(*a, **k)

  monkeypatch.setattr("builtins.open", spy)
  assert docs_ui._read_text_cached(str(f)) == "one"
  assert opened == []
  f.write_text("three")
  st = os.stat(f)
  os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
  assert docs_ui._read_text_cached(str(f)) == "three"
  assert opened == [str(f)]


def test_render_markdown_memoised(monkeypatch):
  docs_ui._render_cache.clear()
  calls = []
  real = docs_ui._md
  monkeypatch.setattr(docs_ui, "_md", lambda t: calls.append(t) or real(t))
  first = docs_ui._render_markdown_to_html("# Hi")
  second = docs_ui._render_markdown_to_html("# Hi")
  assert first == second and "<h1" in first
  assert calls == ["# Hi"]


def test_loaders_use_cache(tmp_path, monkeypatch):
  f = tmp_path / "d.html"
  f.write_text("dash")
  monkeypatch.setattr(docs_ui, "DASHBOARD_HTML_PATH", str(f))
  docs_ui._file_cache.clear()
  assert docs_ui._load_dashboard_html() == "dash"
