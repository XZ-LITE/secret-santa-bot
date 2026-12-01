from utils import check_deanonymization_text, validate_wish_link, format_days_left


def test_check_deanonymization_text():
    assert check_deanonymization_text("Какой цвет кружки тебе нравится?") is None
    assert check_deanonymization_text("Подойдёт ли размер M?") is None
    assert check_deanonymization_text("Смотри на ozon 1234567890") is None

    assert check_deanonymization_text("Как тебя зовут?") is not None
    assert check_deanonymization_text("Ты мальчик или девочка?") is not None
    assert check_deanonymization_text("Какой твой ключ?") is not None
    assert check_deanonymization_text("Напиши мне в @my_telegram") is not None
    assert check_deanonymization_text("Мой номер +7 999 123-45-67") is not None


def test_validate_wish_link():
    assert validate_wish_link("https://example.com/item") is True
    assert validate_wish_link("http://ozon.ru/product/1") is True
    assert validate_wish_link("not a url") is False
    assert validate_wish_link("ftp://example.com/file") is False
    assert validate_wish_link("https://localhost") is False


def test_format_days_left():
    assert format_days_left(1) == "1 день"
    assert format_days_left(2) == "2 дня"
    assert format_days_left(4) == "4 дня"
    assert format_days_left(5) == "5 дней"
    assert format_days_left(11) == "11 дней"
    assert format_days_left(21) == "21 день"
