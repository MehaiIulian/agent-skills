# Design: Password reset

## Components
- `auth/tokens.py` — `ResetTokenService`: issue(user_id) -> token, consume(token) -> user_id; stores SHA-256 hash + expiry (enforces BR-1, NFR-1).
- `auth/token_store.py` — `TokenStore` port with SQLite adapter (table `reset_tokens`).
- `notifications/mailer.py` — `Mailer.queue_reset_email(email, token)` (existing module, add one method).
- `api/password_reset.py` — HTTP handlers for POST /password-reset and POST /password-reset/confirm (enforces BR-2 by always returning 202).
- `auth/passwords.py` — existing `set_password(user_id, raw)`; no change needed.

## Dependencies
api/password_reset.py -> auth/tokens.py -> auth/token_store.py
api/password_reset.py -> notifications/mailer.py
