"""Auth module tests: password hashing, session tokens, admin bootstrap."""
import os

from oyorecon import auth, storage


def test_hash_and_verify_roundtrip():
    pass_hash, salt = auth.hash_password("hunter22")
    assert auth.verify_password("hunter22", pass_hash, salt) is True
    assert auth.verify_password("hunter23", pass_hash, salt) is False
    assert auth.verify_password("hunter22", pass_hash, "deadbeef") is False


def test_same_password_gets_different_hashes():
    h1, s1 = auth.hash_password("same")
    h2, s2 = auth.hash_password("same")
    assert (h1, s1) != (h2, s2)     # per-user salts, never a shared hash


def test_token_roundtrip_and_expiry(monkeypatch, tmp_path):
    secret_file = tmp_path / ".oyorecon_secret"
    secret_file.write_bytes(os.urandom(32))      # pre-create: no first-write race
    monkeypatch.setattr(auth, "_SECRET_FILE", secret_file)
    import time
    tok = auth.mint_token(7)
    assert auth.verify_token(tok) == 7
    expired = auth.mint_token(7, expires=int(time.time()) - 5)
    assert auth.verify_token(expired) is None
    assert auth.verify_token("garbage") is None
    assert auth.verify_token("7.99999999.bad") is None


def test_token_is_signed_under_the_server_secret(monkeypatch, tmp_path):
    secret_file = tmp_path / ".oyorecon_secret"
    secret_file.write_bytes(os.urandom(32))
    monkeypatch.setattr(auth, "_SECRET_FILE", secret_file)
    tok = auth.mint_token(7)
    # a different secret (server restarted with the file deleted) invalidates
    monkeypatch.setattr(auth, "_SECRET_FILE", tmp_path / ".other_secret")
    assert auth.verify_token(tok) is None


def test_secret_file_is_created_and_persisted(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "_SECRET_FILE", tmp_path / ".oyorecon_secret")
    s1 = auth.server_secret()
    s2 = auth.server_secret()
    assert s1 == s2                      # same boot, same key
    assert len(s1) == 32
    assert (tmp_path / ".oyorecon_secret").exists()


def test_bootstrap_creates_admin_once(monkeypatch, tmp_path):
    monkeypatch.setenv("OYORECON_PASSWORD", "bootpass")
    conn = storage.connect(tmp_path / "t.db")
    auth.bootstrap_admin(conn)
    admin = storage.get_user_by_username(conn, "admin")
    assert admin is not None
    assert admin["role"] == "admin"
    assert auth.verify_password("bootpass", admin["pass_hash"], admin["salt"])
    # second boot does not create a second admin or change anything
    auth.bootstrap_admin(conn)
    assert storage.user_count(conn) == 1


def test_bootstrap_does_nothing_without_password(monkeypatch, tmp_path):
    monkeypatch.delenv("OYORECON_PASSWORD", raising=False)
    conn = storage.connect(tmp_path / "t.db")
    auth.bootstrap_admin(conn)
    assert storage.user_count(conn) == 0
