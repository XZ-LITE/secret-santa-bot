from types import SimpleNamespace
import pytest

from custom_emojis import emoji_id, emoji_tag, render_text_with_custom_emojis
from middlewares.access import AccessMiddleware


def test_render_text_with_custom_emojis_preserves_time_and_code():
    # Время с двоеточиями не должно превращаться в <tg-emoji emoji-id="30">
    assert render_text_with_custom_emojis("Встреча в 12:30:00") == "Встреча в 12:30:00"
    # Внутри <code> шорткоды не заменяются
    assert render_text_with_custom_emojis("Используйте <code>:gift:</code>") == "Используйте <code>:gift:</code>"
    # Валидные шорткоды и юникод-эмодзи преобразуются
    rendered = render_text_with_custom_emojis("Привет :gift:!")
    assert '<tg-emoji emoji-id="' in rendered


def test_emoji_id_and_tag_validation():
    assert emoji_id("30") == ""
    assert emoji_tag("30") == ""
    assert emoji_id("gift") != ""
    assert emoji_id("6032644646587338669") == "6032644646587338669"


@pytest.mark.asyncio
async def test_access_middleware_ignores_non_private_chats():
    mw = AccessMiddleware(database=None)
    called = False

    async def handler(event, data):
        nonlocal called
        called = True

    group_event = SimpleNamespace(
        message=SimpleNamespace(
            chat=SimpleNamespace(type="group"),
            from_user=SimpleNamespace(id=999),
            text="hello",
        ),
        callback_query=None,
    )
    await mw(handler, group_event, {})
    assert called is False
