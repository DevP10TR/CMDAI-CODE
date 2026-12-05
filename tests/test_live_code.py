import json

from cmdai.core.live_code import (
    canonical_tool_name,
    decode_json_string_fragment,
    extract_code_from_tool_args,
)


def _args(path: str, content: str) -> str:
    # Exactly what a provider streams: compact JSON with escaped newlines/quotes.
    return json.dumps({"path": path, "content": content})


def test_decodes_plain_newlines():
    assert extract_code_from_tool_args(_args("a.py", "print(1)\nprint(2)")) == "print(1)\nprint(2)"


def test_decodes_tabs_and_quotes():
    src = 'line1\nline2\ttab "quoted" end'
    assert extract_code_from_tool_args(_args("a.py", src)) == src


def test_decodes_literal_backslash_and_n():
    src = r"print('\\n')"  # a literal backslash followed by n inside the code
    assert extract_code_from_tool_args(_args("a.py", src)) == src


def test_decodes_nested_json_file_body():
    src = '{\n  "content": "inner"\n}'
    assert extract_code_from_tool_args(_args("d.json", src)) == src


def test_partial_stream_is_decoded_without_closing_quote():
    raw = '{"path":"a.py","content":"print(1)\\npri'
    assert extract_code_from_tool_args(raw) == "print(1)\npri"


def test_partial_unicode_escape_waits_for_more():
    raw = '{"path":"a.py","content":"A\\u00'
    assert extract_code_from_tool_args(raw) == "A"


def test_no_content_key_returns_none():
    assert extract_code_from_tool_args('{"path":"a.py"}') is None


def test_json_without_path_is_not_treated_as_tool_args():
    # A file being written may itself be JSON containing a "content" key.
    assert extract_code_from_tool_args('{"content":"inner"}') is None


def test_decode_handles_double_backslash_before_n():
    # Raw JSON "\\\\n" means a literal backslash + n, not a newline.
    assert decode_json_string_fragment(r"a\\nb") == r"a\nb"


def test_provider_aliases_map_to_internal_tools():
    assert canonical_tool_name("write_file") == "write"
    assert canonical_tool_name("create_file") == "write"
    assert canonical_tool_name("edit_file") == "edit"
    assert canonical_tool_name("apply_patch") == "edit"
    assert canonical_tool_name("read_file") == "read"
    assert canonical_tool_name("Write") == "Write"

