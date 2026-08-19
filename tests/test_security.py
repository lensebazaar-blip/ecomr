from app.security_layer.auth import create_session_token, verify_session_token
from app.security_layer.hashing import hash_password, verify_password


def test_password_roundtrip():
    hashed = hash_password("correct-horse")
    assert verify_password("correct-horse", hashed)
    assert not verify_password("wrong", hashed)


def test_session_token_roundtrip():
    token = create_session_token(42)
    assert verify_session_token(token) == 42
    assert verify_session_token("not-a-token") is None
