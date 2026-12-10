from app.config import get_settings


def test_settings_read_from_environment(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "abc")
    monkeypatch.setenv("SAFETY_DAYS", "9")
    monkeypatch.setenv("MAX_TRANSFER_DISTANCE_KM", "80.5")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.example, https://b.example")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.groq_api_key == "abc"
        assert settings.safety_days == 9
        assert settings.max_transfer_distance_km == 80.5
        assert settings.allowed_origins == ("https://a.example", "https://b.example")
    finally:
        get_settings.cache_clear()


def test_invalid_numbers_fall_back_to_defaults(monkeypatch):
    monkeypatch.setenv("SAFETY_DAYS", "seven")
    monkeypatch.setenv("MAX_TRANSFER_DISTANCE_KM", "far")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.safety_days == 7
        assert settings.max_transfer_distance_km == 120.0
        assert settings.groq_api_key is None
    finally:
        get_settings.cache_clear()


def test_pasted_key_whitespace_and_quotes_are_removed(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", '  "gsk_abc"\n')
    monkeypatch.setenv("GROQ_MODEL", " ")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.groq_api_key == "gsk_abc"
        assert settings.groq_model == "openai/gpt-oss-120b"
    finally:
        get_settings.cache_clear()


def test_security_settings_from_environment(monkeypatch):
    monkeypatch.setenv("APPROVER_TOKEN", " 'tok-123' ")
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "true")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.approver_token == "tok-123"
        assert settings.trust_proxy_headers is True
    finally:
        get_settings.cache_clear()


def test_security_settings_default_to_safe_values(monkeypatch):
    monkeypatch.delenv("APPROVER_TOKEN", raising=False)
    monkeypatch.delenv("TRUST_PROXY_HEADERS", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.approver_token is None
        assert settings.trust_proxy_headers is False
    finally:
        get_settings.cache_clear()
