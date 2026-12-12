from cmdai.tui.widgets.helpers import classify_step_api_error, is_api_error_message


def test_tool_write_html_with_image_and_400_not_vision_error():
    step_text = (
        "Tworzę ekran logowania w index.html.\n"
        '<tool:write path="index.html">\n'
        "<style>\n"
        "  body { background-image: linear-gradient(135deg, #111, #222); font-weight: 400; }\n"
        "  input:invalid { border-color: red; }\n"
        "</style>\n"
        "<div class='error'>Invalid login or limit reached</div>\n"
        "</tool:write>"
    )
    assert classify_step_api_error(step_text) == (False, False)
    assert is_api_error_message(step_text) is False


def test_fenced_code_block_with_image_and_invalid_not_vision_error():
    step_text = (
        "Here is the CSS snippet:\n"
        "```css\n"
        ".avatar { background-image: url(a.png); font-weight: 400; }\n"
        "input:invalid { outline: none; }\n"
        "```"
    )
    assert classify_step_api_error(step_text) == (False, False)
    assert is_api_error_message(step_text) is False


def test_long_prose_mentioning_image_and_400_not_vision_error():
    long_prose = (
        "When designing the login screen, we should ensure the background image scales cleanly "
        "on 400px viewports and handles invalid credentials gracefully.\n"
        + ("Additional layout explanation and styling notes.\n" * 15)
    )
    assert classify_step_api_error(long_prose) == (False, False)
    assert is_api_error_message(long_prose) is False


def test_real_vision_api_errors_detected():
    err1 = "⚠ API Error [400]: This model does not support image inputs"
    err2 = "API Error [422]: invalid content type for multimodal vision"
    assert classify_step_api_error(err1) == (True, True)
    assert classify_step_api_error(err2) == (True, True)


def test_real_non_vision_api_errors_detected():
    err_rate = "⚠ API Error [429]: Rate limit exceeded"
    err_conn = "Connection error: timed out"
    assert classify_step_api_error(err_rate) == (True, False)
    assert classify_step_api_error(err_conn) == (True, False)
    assert is_api_error_message(err_rate) is True
    assert is_api_error_message(err_conn) is True
