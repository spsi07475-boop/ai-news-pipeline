from app.config import Settings


def test_cors_origin_list_keeps_apk_origins():
    settings = Settings(cors_origins="https://example.com")

    assert "https://example.com" in settings.cors_origin_list
    assert "capacitor://localhost" in settings.cors_origin_list
    assert "ionic://localhost" in settings.cors_origin_list
    assert "http://127.0.0.1:4293" in settings.cors_origin_list
    assert "http://127.0.0.1:4294" in settings.cors_origin_list
