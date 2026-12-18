"""L112 (December): the chat opens at the newest message. The first scroll after the history loads is instant (a smooth
scroll over the whole history was cut short), the list stays pinned while late content grows it, scrolling up releases
the pin and sending re-pins. Browser-checked in the house (3 loads, 0 px from the bottom); this test reads the source,
it does not render the page."""

from pathlib import Path

HOME = (Path(__file__).resolve().parent.parent / "frontend" / "src" / "pages" / "user" / "Home.tsx").read_text(
    encoding="utf-8")


def test_the_message_list_is_watched_and_pinned():
    assert "ref={messagesRef}" in HOME
    assert "new ResizeObserver(pin)" in HOME and "new MutationObserver(" in HOME


def test_the_first_scroll_after_the_history_is_instant():
    assert 'behavior: first ? "auto" : "smooth"' in HOME
    assert "if (!historyLoaded || !stickRef.current) return;" in HOME


def test_sending_re_pins_and_scrolling_up_releases():
    assert "if (top < lastTop - 2) stickRef.current = false;" in HOME
    send = HOME.index('setMessages(m => [...m, { role: "user", text, images: imagesToSend }]);')
    assert "stickRef.current = true;" in HOME[send - 80:send]
